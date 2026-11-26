"""OAuth for MCP: discovery documents and dynamic client registration."""
import json
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from aliasfox.apikeys import ApiKeyStore
from aliasfox.auth import client_ip, limiter_key
from aliasfox.config import Settings
from aliasfox.keyauth import KeyAuth
from aliasfox.oauth import ClientError, CodeStore, check_redirect_uri, make_client_id, public_origin
from aliasfox.ratelimit import RateLimiter

MAX_URIS = 5
MAX_NAME = 80
MAX_CLIENT_ID = 2048
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def oauth_error(status: int, error: str, description: str, headers: dict | None = None) -> JSONResponse:
    hdrs = {"Cache-Control": "no-store", **(headers or {})}
    return JSONResponse({"error": error, "error_description": description}, status_code=status, headers=hdrs)


def build_oauth_router(
    store: ApiKeyStore, key_auth: KeyAuth, settings: Settings, secret: str, codes: CodeStore
) -> APIRouter:
    router = APIRouter()
    reg_limiter = RateLimiter(20, 3600)
    router.limiters = [reg_limiter]  # type: ignore[attr-defined]  # main.py tracks these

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
        return {"resource": f"{origin}/mcp", "authorization_servers": [origin]}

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

    return router
