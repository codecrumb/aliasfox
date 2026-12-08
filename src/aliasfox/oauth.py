"""Pure OAuth helpers for the MCP endpoint: stateless client ids, PKCE, one-shot codes."""
import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import Request

from aliasfox.config import Settings
from aliasfox.crypto import derive_key
from aliasfox.middleware import scope_is_https

_PREFIX = "afc1."
_MAX_CLIENT_ID = 2048
_MAX_REDIRECT = 300
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_VERIFIER_RE = re.compile(r"[A-Za-z0-9._~-]{43,128}")


class ClientError(ValueError):
    pass


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise ClientError("invalid client_id") from None


def _sign(secret: str, payload: str) -> str:
    key = derive_key(secret, info=b"aliasfox-oauth-client-v1")
    return _b64(hmac.new(key, payload.encode(), hashlib.sha256).digest())


def make_client_id(secret: str, name: str, redirect_uris: list[str]) -> str:
    payload = _b64(json.dumps({"n": name, "r": redirect_uris}, separators=(",", ":")).encode())
    return f"{_PREFIX}{payload}.{_sign(secret, payload)}"


def read_client_id(secret: str, client_id: str) -> tuple[str, list[str]]:
    if len(client_id) > _MAX_CLIENT_ID or not client_id.isascii() or not client_id.startswith(_PREFIX):
        raise ClientError("invalid client_id")
    payload, dot, sig = client_id[len(_PREFIX):].partition(".")
    if not dot or not hmac.compare_digest(sig.encode(), _sign(secret, payload).encode()):
        raise ClientError("invalid client_id")
    try:
        data = json.loads(_unb64(payload))
        name, uris = data["n"], data["r"]
    except (ValueError, KeyError, TypeError):
        raise ClientError("invalid client_id") from None
    if not isinstance(name, str) or not isinstance(uris, list) or not all(isinstance(u, str) for u in uris):
        raise ClientError("invalid client_id")
    return name, uris


def check_redirect_uri(uri: str) -> str:
    if not uri or len(uri) > _MAX_REDIRECT or "#" in uri or not all("!" <= c <= "~" for c in uri):
        raise ClientError("invalid redirect_uri")
    try:
        parts = urlsplit(uri)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError:
        raise ClientError("invalid redirect_uri") from None
    if parts.fragment or parts.username is not None or parts.password is not None or not host:
        raise ClientError("invalid redirect_uri")
    if parts.scheme == "https" or (parts.scheme == "http" and host in _LOOPBACK):
        return uri
    raise ClientError("invalid redirect_uri")


def valid_challenge(challenge: str) -> bool:
    return _CHALLENGE_RE.fullmatch(challenge) is not None


def pkce_ok(verifier: str, challenge: str) -> bool:
    if not (verifier.isascii() and challenge.isascii() and _VERIFIER_RE.fullmatch(verifier)):
        return False
    digest = _b64(hashlib.sha256(verifier.encode()).digest())
    return hmac.compare_digest(digest, challenge)


def append_query(uri: str, params: dict[str, str]) -> str:
    parts = urlsplit(uri)
    query = urlencode(parse_qsl(parts.query, keep_blank_values=True) + list(params.items()))
    return urlunsplit(parts._replace(query=query))


@dataclass(frozen=True)
class Grant:
    user_id: int
    scopes: tuple[str, ...]
    client_id: str
    redirect_uri: str
    challenge: str
    name: str
    account_id: int = 1


class CodeStore:
    """In-memory, single-use authorization codes. Lost on restart, which just
    fails an in-flight login (shortcut: single process only)."""

    def __init__(self, *, clock=time.monotonic, ttl: float = 60.0, cap: int = 1000):
        self._clock, self._ttl, self._cap = clock, ttl, cap
        self._items: dict[str, tuple[float, Grant]] = {}
        self._lock = threading.Lock()

    def _expire(self) -> None:
        now = self._clock()
        for k in [k for k, (exp, _) in self._items.items() if exp <= now]:
            del self._items[k]

    def put(self, grant: Grant) -> str:
        code = secrets.token_urlsafe(32)
        with self._lock:
            self._expire()
            while len(self._items) >= self._cap:
                del self._items[next(iter(self._items))]
            self._items[code] = (self._clock() + self._ttl, grant)
        return code

    def pop(self, code: str) -> Grant | None:
        with self._lock:
            self._expire()
            entry = self._items.pop(code, None)
        return entry[1] if entry else None


def public_origin(request: Request, settings: Settings) -> str:
    if settings.public_url:
        return settings.public_url.strip().rstrip("/")
    scheme = "https" if scope_is_https(request.scope, settings.trusted_proxy) else "http"
    return f"{scheme}://{request.headers.get('host', request.url.netloc)}"
