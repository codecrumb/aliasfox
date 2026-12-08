"""OAuth for MCP: discovery documents and dynamic client registration."""
import json
import re
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from aliasfox.api import current_account
from aliasfox.apikeys import PRESETS, ApiKeyStore, TooManyKeys
from aliasfox.auth import client_ip, current_user, limiter_key
from aliasfox.config import Settings
from aliasfox.keyauth import KeyAuth
from aliasfox.oauth import (
    ClientError, CodeStore, Grant, append_query, check_redirect_uri, make_client_id, pkce_ok, public_origin,
    read_client_id, valid_challenge,
)
from aliasfox.ratelimit import RateLimiter
from aliasfox.sessions import Ref

MAX_URIS = 5
MAX_NAME = 80
MAX_CLIENT_ID = 2048
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class Approve(BaseModel):
    client_id: Annotated[str, Field(max_length=MAX_CLIENT_ID)]
    redirect_uri: Annotated[str, Field(max_length=2048)]
    state: Annotated[str, Field(max_length=512)] | None = None
    code_challenge: Annotated[str, Field(max_length=128)]
    code_challenge_method: Literal["S256"]
    preset: Literal["readonly", "assistant", "full"]
    decision: Literal["allow", "deny"]
    resource: Annotated[str, Field(max_length=2048)] | None = None

    @field_validator("client_id", "redirect_uri", "state", "code_challenge", "resource")
    @classmethod
    def _encodable(cls, v):  # a lone surrogate would crash urlencode later
        if v is not None:
            v.encode()
        return v


def oauth_error(status: int, error: str, description: str, headers: dict | None = None) -> JSONResponse:
    hdrs = {"Cache-Control": "no-store", **(headers or {})}
    return JSONResponse({"error": error, "error_description": description}, status_code=status, headers=hdrs)


def build_oauth_router(
    store: ApiKeyStore, key_auth: KeyAuth, settings: Settings, secret: str, codes: CodeStore
) -> APIRouter:
    router = APIRouter()
    reg_limiter = RateLimiter(20, 3600)
    fail_limiter = RateLimiter(20, 60)  # failed token attempts per IP
    router.limiters = [reg_limiter, fail_limiter]  # type: ignore[attr-defined]  # main.py tracks these

    def disabled() -> JSONResponse | None:
        if settings.api_keys_enabled:
            return None
        return oauth_error(503, "api_keys_disabled", "API access is disabled on this server")

    @router.get("/.well-known/oauth-protected-resource")
    @router.get("/.well-known/oauth-protected-resource/mcp")
    def protected_resource(request: Request):
        if (off := disabled()) is not None:
            return off
        origin = public_origin(request, settings)
        return {"resource": f"{origin}/mcp", "authorization_servers": [origin],
                "bearer_methods_supported": ["header"]}

    @router.get("/.well-known/oauth-authorization-server")
    def authorization_server(request: Request):
        if (off := disabled()) is not None:
            return off
        o = public_origin(request, settings)
        return {
            "issuer": o,
            "authorization_endpoint": f"{o}/oauth/authorize",
            "token_endpoint": f"{o}/oauth/token",
            "registration_endpoint": f"{o}/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
        }

    User = Annotated[int, Depends(current_user)]

    def bad_client() -> JSONResponse:
        return JSONResponse({"detail": "invalid_client"}, status_code=400)

    @router.get("/api/oauth/client")
    def client_info(client_id: str, redirect_uri: str, user_id: User):
        if (off := disabled()) is not None:
            return off
        try:
            name, uris = read_client_id(secret, client_id)
        except ClientError:
            return bad_client()
        if redirect_uri not in uris:
            return bad_client()
        return {"name": name, "redirect_host": urlsplit(redirect_uri).netloc}

    @router.post("/api/oauth/approve")
    def approve(body: Approve, request: Request, who: Annotated[Ref, Depends(current_account)]):
        if (off := disabled()) is not None:
            return off
        try:
            name, uris = read_client_id(secret, body.client_id)
        except ClientError:
            return bad_client()
        if body.redirect_uri not in uris:
            return bad_client()
        if not valid_challenge(body.code_challenge):
            return JSONResponse({"detail": "invalid_challenge"}, status_code=400)
        if body.resource is not None and body.resource != f"{public_origin(request, settings)}/mcp":
            return JSONResponse({"detail": "invalid_resource"}, status_code=400)
        extra = {"state": body.state} if body.state is not None else {}
        if body.decision == "deny":
            return {"redirect": append_query(body.redirect_uri, {"error": "access_denied", **extra})}
        code = codes.put(Grant(
            who.user_id, PRESETS[body.preset], body.client_id, body.redirect_uri, body.code_challenge,
            name, account_id=who.account_id,
        ))
        return {"redirect": append_query(body.redirect_uri, {"code": code, **extra})}

    @router.post("/oauth/register")
    async def register(request: Request):
        if (off := disabled()) is not None:
            return off
        ip = limiter_key(client_ip(request, trusted_proxy=settings.trusted_proxy, hops=settings.trusted_proxy_hops))
        if not reg_limiter.hit(ip):
            return oauth_error(429, "too_many_requests", "Too many registrations. Try again later.",
                               {"Retry-After": str(max(1, reg_limiter.retry_after(ip)))})
        try:
            body = json.loads(await request.body())
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return oauth_error(400, "invalid_client_metadata", "Body must be a JSON object")
        uris = body.get("redirect_uris")
        if not isinstance(uris, list) or not 1 <= len(uris) <= MAX_URIS or not all(isinstance(u, str) for u in uris):
            return oauth_error(400, "invalid_client_metadata", f"redirect_uris must be 1 to {MAX_URIS} strings")
        try:
            uris = [check_redirect_uri(u) for u in uris]
        except ClientError:
            return oauth_error(400, "invalid_redirect_uri", "Redirect URIs must be https, or http on loopback")
        raw = body.get("client_name")
        name = _CONTROL.sub("", raw.encode("utf-8", "ignore").decode()).strip()[:MAX_NAME].strip() if isinstance(raw, str) else ""
        name = name or "MCP client"
        client_id = make_client_id(secret, name, uris)
        if len(client_id) > MAX_CLIENT_ID:
            return oauth_error(400, "invalid_client_metadata", "Client metadata is too large")
        return JSONResponse(
            {
                "client_id": client_id,
                "client_name": name,
                "redirect_uris": uris,
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code"],
                "response_types": ["code"],
            },
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/oauth/token")
    async def token(request: Request):
        if (off := disabled()) is not None:
            return off
        ip = limiter_key(client_ip(request, trusted_proxy=settings.trusted_proxy, hops=settings.trusted_proxy_hops))
        if fail_limiter.retry_after(ip):
            return oauth_error(429, "too_many_requests", "Too many failed attempts. Try again later.",
                               {"Retry-After": str(fail_limiter.retry_after(ip))})

        def fail(status: int, error: str, description: str) -> JSONResponse:
            fail_limiter.hit(ip)
            return oauth_error(status, error, description, {"Pragma": "no-cache"})

        try:
            if not request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
                raise ValueError
            pairs = parse_qsl((await request.body()).decode(), keep_blank_values=True, errors="strict", max_num_fields=20)
            f = dict(pairs)
            if len(f) != len(pairs):  # repeated field
                raise ValueError
        except ValueError:
            return fail(400, "invalid_request", "Body must be a form-encoded OAuth token request")
        if f.get("grant_type") != "authorization_code":
            return fail(400, "unsupported_grant_type", "Only authorization_code is supported")
        grant = codes.pop(f["code"]) if f.get("code") else None  # popped first: any bad attempt burns the code
        if not f.get("code"):
            return fail(400, "invalid_request", "code is required")
        if not all(f.get(k) for k in ("redirect_uri", "client_id", "code_verifier")):
            return fail(400, "invalid_request", "redirect_uri, client_id and code_verifier are required")
        if (grant is None or f["client_id"] != grant.client_id or f["redirect_uri"] != grant.redirect_uri
                or not pkce_ok(f["code_verifier"], grant.challenge)):
            return fail(400, "invalid_grant", "The authorization code is invalid, expired or already used")
        try:
            key, _ = store.create(grant.user_id, f"{grant.name[:71]} (OAuth)", grant.scopes, preset=None,
                                  account_id=grant.account_id)
        except TooManyKeys:
            return fail(400, "invalid_request", "Too many API keys. Delete an old key and try again.")
        return JSONResponse(
            {"access_token": key, "token_type": "Bearer", "scope": " ".join(grant.scopes)},
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )

    return router
