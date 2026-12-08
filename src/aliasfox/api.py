"""JSON API for Hide My Email aliases. Every route requires `current_user`; the
user id handed to the service comes only from there, never from request input."""

import base64
import time
from typing import Annotated

from fastapi.exceptions import RequestValidationError
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Path, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints
from starlette.concurrency import run_in_threadpool

from aliasfox.apple.connect import AppleUnreachable, InvalidCookie, connect_with_cookie
from aliasfox.apple.hme import Alias, HmeError, SessionExpired
from aliasfox.apple.login import (
    AppleAccountLocked,
    AppleLoginFailed,
    AppleLoginUnsupported,
    FlowExpired,
    InvalidCode,
    LoginFlow,
    TooManyFlows,
    TooManyResends,
)
from aliasfox.auth import COOKIE_NAME, _cookie_secure, client_ip, current_user, limiter_key
from aliasfox.createguard import CreateGuard
from aliasfox.crypto import derive_cache_key
from aliasfox.ratelimit import RateLimiter
from aliasfox.service import (
    AccountDeleted,
    AccountNotFound,
    AliasService,
    HmeUnavailable,
    NotConnected,
    TooManyAccounts,
    WrongAppleAccount,
)
from aliasfox.sessions import Ref, SessionStore, SessionUnreadable
from aliasfox.users import UserDirectory

APPLE_WINDOW_SECONDS = 15 * 60
LOGIN_PER_IP = 5
LOGIN_GLOBAL = 15
LOGIN_PER_USER = 5
LOGIN_USER_WINDOW_SECONDS = 3600
VERIFY_PER_IP = 10
HME_MESSAGE_MAX = 200
REFRESH_MIN_INTERVAL = 5.0
CREATE_PER_MINUTE = 10


def _now() -> float:
    return time.monotonic()


def default_create_guard() -> CreateGuard:
    return CreateGuard(per_user=CREATE_PER_MINUTE, clock=lambda: _now())

AliasId = Annotated[str, Path(min_length=1, max_length=128)]


ACCOUNT_HEADER = "X-AliasFox-Account"


def requested_account(
    value: Annotated[str | None, Header(alias=ACCOUNT_HEADER)] = None,
) -> int | None:
    """The account id named by the request header, unchecked. Absent: None."""
    if value is None:
        return None
    if not (value.isascii() and value.isdigit() and len(value) <= 10 and 0 < int(value) < 2**31):
        raise HTTPException(404, "account_not_found")
    return int(value)


def current_account(
    request: Request,
    user_id: Annotated[int, Depends(current_user)],
    wanted: Annotated[int | None, Depends(requested_account)],
) -> Ref:
    """The signed-in user's chosen Apple account. A named account that is not
    theirs is refused, never replaced. No header: their oldest account."""
    ids = [a for a, _ in request.app.state.session_store.accounts(user_id)]
    if wanted is None:
        return Ref(user_id, ids[0] if ids else 1)
    if wanted not in ids:
        raise HTTPException(404, "account_not_found")
    return Ref(user_id, wanted)


class RenameBody(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class ReserveBody(BaseModel):
    hme: str = Field(min_length=1, max_length=320)
    label: str = Field(max_length=256)
    note: str = Field("", max_length=2048)


class PatchBody(BaseModel):
    label: str = Field(max_length=256)
    note: str | None = Field(None, max_length=2048)


class ActiveBody(BaseModel):
    active: bool


class ForwardBody(BaseModel):
    address: str = Field(min_length=1, max_length=320)


class CookieBody(BaseModel):
    cookie: str = Field(max_length=16384)


class AppleLoginBody(BaseModel):
    apple_id: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=1024)
    china: bool = False


class VerifyBody(BaseModel):
    flow_id: str = Field(min_length=1, max_length=128)
    code: str = Field(pattern=r"^[0-9]{6}$")


class ResendBody(BaseModel):
    flow_id: str = Field(min_length=1, max_length=128)


def _rate_limited(retry_after: int) -> JSONResponse:
    return JSONResponse(
        {"detail": "rate_limited"},
        status_code=429,
        headers={"Retry-After": str(max(1, retry_after))},
    )


def alias_json(a: Alias) -> dict:
    return {
        "anonymous_id": a.anonymous_id,
        "hme": a.hme,
        "label": a.label,
        "note": a.note,
        "is_active": a.is_active,
        "forward_to": a.forward_to,
        "origin": a.origin,
        "domain": a.domain,
        "created_ms": a.created_ms,
        "origin_app_name": a.raw.get("originAppName"),
        "app_bundle_id": a.raw.get("appBundleId"),
    }


def build_router(
    service: AliasService,
    store: SessionStore | None,
    settings,
    login_flow: LoginFlow | None = None,
    directory: UserDirectory | None = None,
    *,
    limiters: list[RateLimiter] | None = None,
    create_guard: CreateGuard | None = None,
    key_auth=None,
) -> APIRouter:
    """`limiters`, when given, receives every RateLimiter made here so the
    lifespan sweep can prune them."""
    if store is None:
        raise RuntimeError("the connect routes need a SessionStore")
    login_flow = login_flow or LoginFlow()
    login_ip = RateLimiter(LOGIN_PER_IP, APPLE_WINDOW_SECONDS)
    login_global = RateLimiter(LOGIN_GLOBAL, APPLE_WINDOW_SECONDS)
    login_user = RateLimiter(LOGIN_PER_USER, LOGIN_USER_WINDOW_SECONDS)
    per_user_cap = settings.aliasfox_mode == "multi"  # single mode: one fixed user, unchanged
    verify_ip = RateLimiter(VERIFY_PER_IP, APPLE_WINDOW_SECONDS)
    cookie_ip = RateLimiter(VERIFY_PER_IP, APPLE_WINDOW_SECONDS)
    global_key = "global"
    guard = create_guard or default_create_guard()
    last_refresh: dict[Ref, float] = {}
    if limiters is not None:
        limiters.extend(
            (login_ip, login_global, login_user, verify_ip, cookie_ip)
        )
        if create_guard is None:  # an injected guard is tracked by whoever built it
            limiters.extend(guard.limiters)

    def key_of(request: Request) -> str:
        return limiter_key(client_ip(
                request, trusted_proxy=settings.trusted_proxy, hops=settings.trusted_proxy_hops
            ))

    def _create_limited(user_id: int) -> JSONResponse | None:
        wait = guard.check(user_id)
        return None if wait is None else _rate_limited(wait)

    router = APIRouter(prefix="/api")
    User = Annotated[int, Depends(current_user)]
    Account = Annotated[Ref, Depends(current_account)]
    Target = Annotated[int | None, Depends(requested_account)]

    @router.get("/config")
    def public_config():
        multi = settings.aliasfox_mode == "multi"
        return {
            "mode": settings.aliasfox_mode,
            "signups_open": multi and settings.signups_enabled,
            "neon_auth_url": settings.neon_auth_base_url if multi else None,
            "contact": settings.contact_email,
        }

    @router.get("/session")
    def session(request: Request, user_id: User):
        if not settings.secret_key:
            raise HTTPException(status_code=500, detail="internal_error")
        epoch = request.state.session_epoch  # the one current_user validated
        key = derive_cache_key(settings.secret_key, user_id, epoch)
        return {
            "cache_key": base64.urlsafe_b64encode(key).rstrip(b"=").decode(),
            "mode": settings.aliasfox_mode,
            "auth_enabled": settings.auth_required,
        }

    @router.get("/aliases")
    async def list_aliases(who: Account, refresh: bool = False):
        if refresh:
            now = _now()
            last = last_refresh.get(who)
            if last is not None and now - last < REFRESH_MIN_INTERVAL:
                refresh = False  # too soon: serve the cache
            else:
                last_refresh[who] = now
        return [alias_json(a) for a in await service.list_aliases(who, refresh=refresh)]

    @router.post("/aliases/generate")
    async def generate(who: Account):
        if (limited := _create_limited(who.user_id)) is not None:
            return limited
        try:
            return {"hme": await service.generate(who)}
        except SessionExpired:
            raise  # the user's session, not an Apple outage: no cooldown
        except HmeError:
            guard.record_error(who.user_id)
            raise

    @router.post("/aliases")
    async def reserve(body: ReserveBody, who: Account):
        if (limited := _create_limited(who.user_id)) is not None:
            return limited
        try:
            alias = await service.reserve(who, body.hme, body.label, body.note)
        except SessionExpired:
            raise  # the user's session, not an Apple outage: no cooldown
        except HmeError:
            guard.record_error(who.user_id)
            raise
        guard.record_success(who.user_id)
        return alias_json(alias)

    @router.patch("/aliases/{alias_id}")
    async def patch(alias_id: AliasId, body: PatchBody, who: Account):
        await service.update(who, alias_id, body.label, body.note)
        return {"ok": True}

    @router.post("/aliases/{alias_id}/active")
    async def set_active(alias_id: AliasId, body: ActiveBody, who: Account):
        await service.set_active(who, alias_id, body.active)
        return {"ok": True}

    @router.delete("/aliases/{alias_id}")
    async def delete(alias_id: AliasId, who: Account):
        await service.delete(who, alias_id)
        return {"ok": True}

    @router.get("/forward-to")
    async def forward_options(who: Account):
        options, selected = await service.forward_options(who)
        return {"options": options, "selected": selected}

    @router.put("/forward-to")
    async def forward_to(body: ForwardBody, who: Account):
        await service.set_forward_to(who, body.address)
        return {"ok": True}

    @router.get("/status")
    async def status(who: Account):
        body: dict = {
            "connected": False,
            "hme_available": None,
            "mode": settings.aliasfox_mode,
            "auth_enabled": settings.auth_required,
        }
        try:
            connected = await service.is_connected(who)
            body["connected"] = connected
            if connected:
                body["account_id"] = who.account_id
                try:
                    body["hme_available"] = await service.availability(who)
                except NotConnected:
                    body["hme_available"] = None
        except SessionUnreadable:
            body["account_id"] = who.account_id
            body["reason"] = "session_unreadable"
        return body

    @router.post("/status/recheck")
    async def status_recheck(who: Account):
        """Ask Apple again whether Hide My Email is enabled (iCloud+) for this account."""
        return {"connected": True, "hme_available": await service.recheck(who)}

    # --- Apple connect -------------------------------------------------------
    # Limiter slots are reserved BEFORE touching Apple and are NOT given back on
    # failure (each attempt can push a 2FA prompt and failures can lock the
    # account). They are released only if the attempt never reached Apple.

    @router.post("/connect/cookie")
    async def connect_cookie(body: CookieBody, request: Request, user_id: User, target: Target):
        key = key_of(request)
        if not cookie_ip.hit(key):
            return _rate_limited(cookie_ip.retry_after(key))
        account_gen = service.account_generation(user_id)
        try:
            state = await run_in_threadpool(connect_with_cookie, body.cookie)
        except InvalidCookie as exc:
            return JSONResponse(
                {"detail": "invalid_cookie", "message": str(exc)}, status_code=400
            )
        account_id = await service.connect(
            user_id, state, target=target, expected_account_gen=account_gen
        )
        return {"status": "ok", "account_id": account_id}

    @router.post("/connect/login")
    async def connect_login(body: AppleLoginBody, request: Request, user_id: User, target: Target):
        key = key_of(request)
        if not login_ip.hit(key):
            return _rate_limited(login_ip.retry_after(key))
        if not login_global.hit(global_key):
            login_ip.release(key)
            return _rate_limited(login_global.retry_after(global_key))
        user_key = str(user_id)
        if per_user_cap and not login_user.hit(user_key):
            login_ip.release(key)
            login_global.release(global_key)
            return _rate_limited(login_user.retry_after(user_key))
        account_gen = service.account_generation(user_id)
        try:
            result = await run_in_threadpool(
                login_flow.start,
                user_id,
                body.apple_id,
                body.password,
                china=body.china,
            )
        except TooManyFlows:
            login_ip.release(key)  # never reached Apple
            login_global.release(global_key)
            if per_user_cap:
                login_user.release(user_key)
            raise
        if result.status == "ok":
            account_id = await service.connect(
                user_id, result.state, target=target, expected_account_gen=account_gen
            )
            return {"status": "ok", "account_id": account_id}
        return {"status": "needs_2fa", "flow_id": result.flow_id}

    @router.post("/connect/verify")
    async def connect_verify(body: VerifyBody, request: Request, user_id: User, target: Target):
        key = key_of(request)
        if not verify_ip.hit(key):
            return _rate_limited(verify_ip.retry_after(key))
        account_gen = service.account_generation(user_id)
        state = await run_in_threadpool(login_flow.verify, user_id, body.flow_id, body.code)
        account_id = await service.connect(
            user_id, state, target=target, expected_account_gen=account_gen
        )
        return {"status": "ok", "account_id": account_id}

    @router.post("/connect/resend")
    async def connect_resend(body: ResendBody, request: Request, user_id: User):
        key = key_of(request)
        if not verify_ip.hit(key):
            return _rate_limited(verify_ip.retry_after(key))
        await run_in_threadpool(login_flow.resend, user_id, body.flow_id)
        return {"status": "ok"}

    @router.delete("/connect")
    async def disconnect(request: Request, who: Account):
        await run_in_threadpool(login_flow.cancel_user, who.user_id)
        await service.disconnect(who)
        last_refresh.pop(who, None)
        keys = getattr(request.app.state, "api_keys", None)
        if keys is not None:
            await run_in_threadpool(keys.delete_for_account, who.user_id, who.account_id)
            if key_auth is not None:
                key_auth.invalidate_user(who.user_id)
        return {"status": "disconnected"}

    @router.get("/accounts")
    async def list_accounts(user_id: User):
        out = []
        for account_id, name in await service.accounts(user_id):
            try:
                available = await service.availability(Ref(user_id, account_id))
            except (NotConnected, SessionUnreadable):
                available = None
            out.append({"id": account_id, "name": name, "hme_available": available})
        return out

    @router.patch("/accounts/{account_id}")
    def rename_account(
        account_id: Annotated[int, Path(ge=1, le=2**31 - 1)], body: RenameBody, user_id: User
    ):
        if not store.rename(Ref(user_id, account_id), body.name):
            raise HTTPException(404, "account_not_found")
        return {"ok": True}

    if settings.aliasfox_mode == "multi" and directory is not None:
        # Multi mode only: in single mode this would delete the owner row.

        @router.delete("/account")
        async def delete_account(request: Request, response: Response, user_id: User):
            # Order matters: stop in-flight work and drop in-process state before
            # the rows go, so nothing can write a session for a deleted user.
            await service.purge(user_id)  # first: connects already in flight now fail
            await run_in_threadpool(login_flow.cancel_user, user_id)
            await service.disconnect_all(user_id)
            for who in [r for r in last_refresh if r.user_id == user_id]:
                del last_refresh[who]
            guard.reset_user(user_id)
            if key_auth is not None:
                key_auth.invalidate_user(user_id)  # hot-cached keys must not outlive the rows
            login_user.reset(str(user_id))
            await run_in_threadpool(directory.delete, user_id)
            if key_auth is not None:
                key_auth.invalidate_user(user_id)  # again: a key resolved mid-delete may have re-cached the row
            response.delete_cookie(
                COOKIE_NAME,
                httponly=True,
                samesite="strict",
                secure=_cookie_secure(request, settings),
                path="/",
            )
            return {"status": "deleted"}

    return router


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # FastAPI's default echoes `input` (and `ctx`): that would leak submitted
        # passwords, cookies and 2FA codes. Keep only loc/msg/type.
        detail = [
            {"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
            for e in exc.errors()
        ]
        return JSONResponse({"detail": detail}, status_code=422)

    @app.exception_handler(SessionUnreadable)
    async def session_unreadable(request: Request, exc: SessionUnreadable):
        return JSONResponse({"detail": "session_unreadable"}, status_code=409)

    @app.exception_handler(AppleUnreachable)
    async def apple_unreachable(request: Request, exc: AppleUnreachable):
        return JSONResponse({"detail": "apple_unreachable"}, status_code=502)

    @app.exception_handler(AccountDeleted)
    async def account_deleted(request: Request, exc: AccountDeleted):
        return JSONResponse({"detail": "account_deleted"}, status_code=409)

    @app.exception_handler(AccountNotFound)
    async def account_not_found(request: Request, exc: AccountNotFound):
        return JSONResponse({"detail": "account_not_found"}, status_code=404)

    @app.exception_handler(WrongAppleAccount)
    async def wrong_apple_account(request: Request, exc: WrongAppleAccount):
        return JSONResponse({"detail": "wrong_apple_account"}, status_code=409)

    @app.exception_handler(TooManyAccounts)
    async def too_many_accounts(request: Request, exc: TooManyAccounts):
        return JSONResponse({"detail": "too_many_accounts"}, status_code=409)

    @app.exception_handler(NotConnected)
    async def not_connected(request: Request, exc: NotConnected):
        return JSONResponse({"detail": "not_connected"}, status_code=409)

    @app.exception_handler(HmeUnavailable)
    async def hme_unavailable(request: Request, exc: HmeUnavailable):
        return JSONResponse({"detail": "hme_unavailable"}, status_code=403)

    @app.exception_handler(SessionExpired)
    async def session_expired(request: Request, exc: SessionExpired):
        return JSONResponse({"detail": "session_expired"}, status_code=401)

    @app.exception_handler(HmeError)
    async def apple_error(request: Request, exc: HmeError):
        return JSONResponse(
            {"detail": "apple_error", "code": exc.code, "message": (exc.message or "")[:HME_MESSAGE_MAX]},
            status_code=502,
        )

    @app.exception_handler(AppleLoginFailed)
    async def apple_login_failed(request: Request, exc: AppleLoginFailed):
        return JSONResponse({"detail": "apple_login_failed"}, status_code=401)

    @app.exception_handler(AppleAccountLocked)
    async def apple_account_locked(request: Request, exc: AppleAccountLocked):
        return JSONResponse({"detail": "apple_account_locked"}, status_code=401)

    @app.exception_handler(AppleLoginUnsupported)
    async def apple_login_unsupported(request: Request, exc: AppleLoginUnsupported):
        return JSONResponse({"detail": "apple_login_unsupported"}, status_code=401)

    @app.exception_handler(InvalidCode)
    async def invalid_code(request: Request, exc: InvalidCode):
        return JSONResponse({"detail": "invalid_code"}, status_code=401)

    @app.exception_handler(FlowExpired)
    async def flow_expired(request: Request, exc: FlowExpired):
        return JSONResponse({"detail": "flow_expired"}, status_code=410)

    @app.exception_handler(TooManyResends)
    async def too_many_resends(request: Request, exc: TooManyResends):
        return JSONResponse({"detail": "resend_limit"}, status_code=429)

    @app.exception_handler(TooManyFlows)
    async def too_many_flows(request: Request, exc: TooManyFlows):
        return JSONResponse({"detail": "too_many_attempts"}, status_code=429)
