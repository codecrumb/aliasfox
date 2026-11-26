from urllib.parse import parse_qs, urlsplit

import pytest

from aliasfox.oauth import (
    ClientError,
    CodeStore,
    Grant,
    append_query,
    check_redirect_uri,
    make_client_id,
    pkce_ok,
    read_client_id,
    valid_challenge,
)

SECRET = "s" * 40
URIS = ["https://claude.ai/api/mcp/auth_callback", "http://127.0.0.1:53682/cb"]


def test_client_id_round_trip():
    cid = make_client_id(SECRET, "Claude", URIS)
    assert cid.startswith("afc1.")
    assert read_client_id(SECRET, cid) == ("Claude", URIS)


def test_client_id_tamper_rejected():
    cid = make_client_id(SECRET, "Claude", URIS)
    prefix, payload, sig = cid.split(".")
    flipped = payload[:-1] + ("A" if payload[-1] != "A" else "B")
    bad_sig = sig[:-1] + ("A" if sig[-1] != "A" else "B")
    for bad in (
        f"{prefix}.{flipped}.{sig}",
        f"{prefix}.{payload}.{bad_sig}",
        "x" + cid,
        cid[len("afc1.") :],
        "afc1." + "a" * 2050,
    ):
        with pytest.raises(ClientError):
            read_client_id(SECRET, bad)
    with pytest.raises(ClientError):
        read_client_id("other" * 10, cid)


@pytest.mark.parametrize(
    "uri",
    [
        "https://claude.ai/api/mcp/auth_callback",
        "http://127.0.0.1:53682/cb",
        "http://localhost/cb",
        "http://[::1]:9/cb",
    ],
)
def test_redirect_ok(uri):
    assert check_redirect_uri(uri) == uri


@pytest.mark.parametrize(
    "uri",
    [
        "http://example.com/cb",
        "cursor://x/y",
        "javascript:alert(1)",
        "https://u:p@example.com/cb",
        "https://example.com/cb#f",
        "https:///cb",
        "https://example.com/" + "a" * 281,
        "https://exa\nmple.com/cb\n",
        "https://example.com/cb ",
        "https://example.com/cb#",
        "https://exämple.com/cb",
        "http://localhost:99999/cb",
        "",
    ],
)
def test_redirect_rejected(uri):
    with pytest.raises(ClientError):
        check_redirect_uri(uri)


def test_pkce():
    v = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    c = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    assert pkce_ok(v, c)
    assert not pkce_ok("a" * 42, c)
    assert not pkce_ok("a" * 129, c)
    assert not pkce_ok("b" * 43, c)
    assert not pkce_ok("é" * 43, c)
    assert not pkce_ok(v, "é" * 43)


def test_client_id_non_ascii_is_client_error():
    cid = make_client_id(SECRET, "Claude", URIS)
    _, payload, _ = cid.split(".")
    for bad in ("afc1.x.é", f"afc1.{payload}é.x", "afc1.x.\ud800", "afc1.\ud800.x"):
        with pytest.raises(ClientError):
            read_client_id(SECRET, bad)


def test_public_origin(tmp_path, monkeypatch):
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    monkeypatch.delenv("TRUSTED_PROXY", raising=False)
    from starlette.requests import Request

    from aliasfox.config import Settings
    from aliasfox.oauth import public_origin

    def req(scheme="http", host=b"h.example"):
        return Request({"type": "http", "scheme": scheme, "server": ("h.example", 80),
                        "path": "/", "query_string": b"", "headers": [(b"host", host)]})

    kw = dict(secret_key=SECRET, data_dir=tmp_path)
    assert public_origin(req(), Settings(public_url="https://a.example/", **kw)) == "https://a.example"
    assert public_origin(req(), Settings(**kw)) == "http://h.example"
    assert public_origin(req("https"), Settings(**kw)) == "https://h.example"


def test_valid_challenge():
    assert valid_challenge("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
    assert not valid_challenge("short")
    assert not valid_challenge("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-c+")
    assert not valid_challenge("E" * 44)


def test_append_query():
    assert append_query("https://a.b/cb", {"code": "x"}) == "https://a.b/cb?code=x"
    out = append_query("https://a.b/cb?k=1", {"code": "x"})
    assert parse_qs(urlsplit(out).query) == {"k": ["1"], "code": ["x"]}
    out = append_query("https://a.b/cb", {"state": "a&b#c?d"})
    assert parse_qs(urlsplit(out).query) == {"state": ["a&b#c?d"]}


def _grant(n=0):
    return Grant(1, ("read",), "cid", "https://a.b/cb", "c" * 43, f"n{n}")


def test_code_store_single_use():
    s = CodeStore()
    code = s.put(_grant())
    assert s.pop(code) == _grant()
    assert s.pop(code) is None


def test_code_store_expires():
    now = [0.0]
    s = CodeStore(clock=lambda: now[0])
    code = s.put(_grant())
    now[0] = 61.0
    assert s.pop(code) is None


def test_code_store_cap():
    s = CodeStore()
    codes = [s.put(_grant(i)) for i in range(1001)]
    assert s.pop(codes[0]) is None
    assert s.pop(codes[-1]) == _grant(1000)
