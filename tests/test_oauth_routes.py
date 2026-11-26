"""OAuth discovery, dynamic client registration, MCP 401 hint."""
import hashlib
import json
import base64

import pytest
from fastapi.testclient import TestClient
from helpers import MULTI_BASE, MultiUserEnv

import aliasfox.main as main_mod
from aliasfox.oauth import Grant

ORIGIN = MULTI_BASE
REDIR = "https://claude.ai/api/mcp/auth_callback"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    monkeypatch.delenv("ALIASFOX_PUBLIC_URL", raising=False)
    monkeypatch.delenv("TRUSTED_PROXY", raising=False)
    return MultiUserEnv(tmp_path, monkeypatch, ["a"])


def reg(c, body=None, **kw):
    return c.post("/oauth/register", json=body if body is not None else {"client_name": "X", "redirect_uris": [REDIR]}, **kw)


@pytest.mark.parametrize("path", ["/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"])
def test_protected_resource_metadata(env, path):
    r = env.anonymous().get(path)
    assert r.status_code == 200
    assert r.json()["resource"] == f"{ORIGIN}/mcp"
    assert r.json()["authorization_servers"] == [ORIGIN]
    assert r.json()["bearer_methods_supported"] == ["header"]


def test_authorization_server_metadata(env):
    m = env.anonymous().get("/.well-known/oauth-authorization-server").json()
    assert m["issuer"] == ORIGIN
    assert m["code_challenge_methods_supported"] == ["S256"]
    assert m["token_endpoint_auth_methods_supported"] == ["none"]
    assert m["authorization_endpoint"] == f"{ORIGIN}/oauth/authorize"
    assert m["token_endpoint"] == f"{ORIGIN}/oauth/token"
    assert m["registration_endpoint"] == f"{ORIGIN}/oauth/register"


def test_mcp_401_names_the_metadata_document(env):
    r = env.anonymous().post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    h = r.headers["www-authenticate"]
    assert r.status_code == 401
    assert h.startswith('Bearer resource_metadata="') and h.endswith('/.well-known/oauth-protected-resource"')


def test_register_ok(env):
    r = reg(env.anonymous(), {"client_name": "My App", "redirect_uris": [REDIR]})
    j = r.json()
    assert r.status_code == 201
    assert j["client_id"].startswith("afc1.") and j["client_name"] == "My App"
    assert j["redirect_uris"] == [REDIR] and j["token_endpoint_auth_method"] == "none"


@pytest.mark.parametrize("body,err", [
    ({"redirect_uris": [REDIR] * 6}, "invalid_client_metadata"),
    ({"redirect_uris": ["http://evil.example/cb"]}, "invalid_redirect_uri"),
    ({"redirect_uris": []}, "invalid_client_metadata"),
    ({"redirect_uris": ["https://e.example/" + "a" * 290]}, "invalid_redirect_uri"),
])
def test_register_rejects(env, body, err):
    r = reg(env.anonymous(), body)
    assert r.status_code == 400 and r.json()["error"] == err and "error_description" in r.json()


def test_register_rejects_non_json_and_non_object(env):
    c = env.anonymous()
    for content in (b"nope", b"[1]"):
        r = c.post("/oauth/register", content=content, headers={"content-type": "application/json"})
        assert r.status_code == 400 and r.json()["error"] == "invalid_client_metadata"


def test_register_name_truncated_and_defaulted(env):
    c = env.anonymous()
    assert len(reg(c, {"client_name": "n" * 500, "redirect_uris": [REDIR]}).json()["client_name"]) == 80
    assert reg(c, {"redirect_uris": [REDIR]}).json()["client_name"] == "MCP client"
    assert reg(c, {"client_name": "a\x00b\nc", "redirect_uris": [REDIR]}).json()["client_name"] == "abc"


def test_register_rejects_oversized_client_id(env):
    uris = ["https://e.example/" + "a" * 280] * 5  # 5 x 298 chars -> signed id over 2048
    r = reg(env.anonymous(), {"redirect_uris": uris})
    assert r.status_code == 400 and r.json()["error"] == "invalid_client_metadata"


def test_register_rate_limited(env):
    c = env.anonymous()
    assert all(reg(c).status_code == 201 for _ in range(20))
    r = reg(c)
    assert r.status_code == 429 and r.json()["error"] == "too_many_requests" and "retry-after" in r.headers


def test_cors_preflight_and_origin_guard_on_oauth_paths(env):
    c = env.anonymous()
    r = c.options("/oauth/register", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert r.status_code == 204 and r.headers["access-control-allow-origin"] == "*"
    assert reg(c, headers={"Origin": "https://evil.example"}).status_code == 201


def test_cors_preflight_on_token(env):
    r = env.anonymous().options("/oauth/token", headers={"Origin": "https://claude.ai", "Access-Control-Request-Method": "POST"})
    assert r.status_code == 204 and r.headers["access-control-allow-origin"] == "*"
    allowed = r.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed and "content-type" in allowed


def test_oauth_disabled_by_kill_switch(env):
    off = main_mod.create_app(
        env.settings.model_copy(update={"api_keys_enabled": False}),
        service=env.service, store=env.store, login_flow=env.flow,
    )
    c = TestClient(off, base_url=MULTI_BASE, headers={"X-Forwarded-For": "203.0.113.9"})
    for r in (c.get("/.well-known/oauth-protected-resource"), c.get("/.well-known/oauth-authorization-server"), reg(c)):
        assert r.status_code == 503 and r.json()["error"] == "api_keys_disabled"


def test_register_lone_surrogate_name_is_not_a_500(env):
    r = env.anonymous().post(
        "/oauth/register", headers={"content-type": "application/json"},
        content=b'{"client_name":"\\ud800","redirect_uris":["https://claude.ai/cb"]}',
    )
    assert r.status_code == 201 and r.json()["client_name"] == "MCP client"


@pytest.mark.parametrize("path", ["/oauth/register-evil", "/oauth/register/", "/oauth/authorize"])
def test_foreign_origin_not_exempt_on_near_paths(env, path):
    r = env.anonymous().post(path, json={}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json() == {"detail": "bad_origin"}


VERIFIER = "v" * 50
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
CID = "afc1.test"


def grant_code(env, uid, scopes=("read",), name="My App", client_id=CID, redirect_uri=REDIR, challenge=CHALLENGE):
    return env.app.state.oauth_codes.put(Grant(uid, tuple(scopes), client_id, redirect_uri, challenge, name))


def form(code, /, **over):
    d = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIR, "client_id": CID, "code_verifier": VERIFIER}
    d.update(over)
    return {k: v for k, v in d.items() if v is not None}


def test_token_success_mints_a_working_key(env):
    c, uid = env.sign_in("a")
    r = env.anonymous().post("/oauth/token", data=form(grant_code(env, uid)))
    j = r.json()
    assert r.status_code == 200 and j["token_type"] == "Bearer" and j["scope"] == "read"
    assert r.headers["cache-control"] == "no-store" and r.headers["pragma"] == "no-cache"
    assert j["access_token"].startswith("afk_") and "refresh_token" not in j
    m = env.anonymous().post("/mcp", headers={"Authorization": f"Bearer {j['access_token']}"},
                             json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert [t["name"] for t in m.json()["result"]["tools"]] == ["list_aliases"]
    keys = c.get("/api/keys").json()
    keys = keys["keys"] if isinstance(keys, dict) else keys
    assert [k["name"] for k in keys] == ["My App (OAuth)"] and keys[0]["preset"] is None


def test_token_key_name_truncated_to_80(env):
    c, uid = env.sign_in("a")
    env.anonymous().post("/oauth/token", data=form(grant_code(env, uid, name="n" * 80)))
    keys = c.get("/api/keys").json()
    keys = keys["keys"] if isinstance(keys, dict) else keys
    name = keys[0]["name"]
    assert len(name) <= 80 and name.endswith(" (OAuth)")


@pytest.mark.parametrize("case,over", [
    ("replayed", {}),
    ("unknown", {"code": "nope"}),
    ("client", {"client_id": "afc1.other"}),
    ("redirect", {"redirect_uri": "https://claude.ai/other"}),
    ("verifier", {"code_verifier": "w" * 50}),
    ("short", {"code_verifier": "v" * 42}),
    ("long", {"code_verifier": "v" * 129}),
])
def test_token_failures_are_invalid_grant(env, case, over):
    _, uid = env.sign_in("a")
    c = env.anonymous()
    code = grant_code(env, uid)
    if case == "replayed":
        assert c.post("/oauth/token", data=form(code)).status_code == 200
    r = c.post("/oauth/token", data=form(code, **over))
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    if case not in ("replayed", "unknown"):  # the code is burned even by a bad attempt
        assert c.post("/oauth/token", data=form(code)).json()["error"] == "invalid_grant"


def test_token_expired_code(env):
    _, uid = env.sign_in("a")
    code = grant_code(env, uid)
    codes = env.app.state.oauth_codes
    real = codes._clock
    codes._clock = lambda: real() + 61
    r = env.anonymous().post("/oauth/token", data=form(code))
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


@pytest.mark.parametrize("kw,err", [
    ({"headers": {"content-type": "application/json"}, "content": b'{"grant_type":"authorization_code"}'}, "invalid_request"),
    ({"content": b"\xff\xfe=1", "headers": {"content-type": "application/x-www-form-urlencoded"}}, "invalid_request"),
    ({"content": b"code=%ff&grant_type=authorization_code", "headers": {"content-type": "application/x-www-form-urlencoded"}}, "invalid_request"),
    ({"content": b"grant_type=authorization_code&code=a&code=b", "headers": {"content-type": "application/x-www-form-urlencoded"}}, "invalid_request"),
    ({"data": {"grant_type": "refresh_token", "refresh_token": "x"}}, "unsupported_grant_type"),
    ({"data": {"grant_type": "authorization_code"}}, "invalid_request"),
])
def test_token_malformed_requests(env, kw, err):
    r = env.anonymous().post("/oauth/token", **kw)
    assert r.status_code == 400 and r.json()["error"] == err and "error_description" in r.json()


def test_token_missing_field_with_code_burns_it(env):
    _, uid = env.sign_in("a")
    c, code = env.anonymous(), grant_code(env, uid)
    assert c.post("/oauth/token", data=form(code, code_verifier=None)).json()["error"] == "invalid_request"
    assert c.post("/oauth/token", data=form(code)).json()["error"] == "invalid_grant"


def test_token_too_many_keys(env):
    c, uid = env.sign_in("a")
    for i in range(20):
        assert c.post("/api/keys", json={"name": f"k{i}", "preset": "readonly"}).status_code in (200, 201)
    code = grant_code(env, uid)
    a = env.anonymous()
    r = a.post("/oauth/token", data=form(code))
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    assert a.post("/oauth/token", data=form(code)).json()["error"] == "invalid_grant"


def test_token_failures_rate_limited(env):
    c = env.anonymous()
    rs = [c.post("/oauth/token", data=form("nope")) for _ in range(21)]
    assert [r.status_code for r in rs[:20]] == [400] * 20
    assert rs[20].status_code == 429 and "retry-after" in rs[20].headers


def test_token_success_does_not_count_toward_limit(env):
    _, uid = env.sign_in("a")
    c = env.anonymous()
    for _ in range(3):
        assert c.post("/oauth/token", data=form(grant_code(env, uid, scopes=("read",)))).status_code == 200


def test_token_after_revoking_key_fails_at_mcp(env):
    c, uid = env.sign_in("a")
    tok = env.anonymous().post("/oauth/token", data=form(grant_code(env, uid))).json()["access_token"]
    keys = c.get("/api/keys").json()
    keys = keys["keys"] if isinstance(keys, dict) else keys
    assert c.delete(f"/api/keys/{keys[0]['id']}").status_code in (200, 204)
    r = env.anonymous().post("/mcp", headers={"Authorization": f"Bearer {tok}"}, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert r.status_code == 401


def test_token_disabled_by_kill_switch(env):
    off = main_mod.create_app(
        env.settings.model_copy(update={"api_keys_enabled": False}),
        service=env.service, store=env.store, login_flow=env.flow,
    )
    r = TestClient(off, base_url=MULTI_BASE).post("/oauth/token", data=form("x"))
    assert r.status_code == 503 and r.json()["error"] == "api_keys_disabled"


# ---- consent endpoints (cookie only) ----
from urllib.parse import parse_qs, urlsplit  # noqa: E402


def registered(env):
    return reg(env.anonymous(), {"client_name": "Claude", "redirect_uris": [REDIR]}).json()["client_id"]


def approve_body(cid, **over):
    b = {"client_id": cid, "redirect_uri": REDIR, "state": "st", "code_challenge": CHALLENGE,
         "code_challenge_method": "S256", "preset": "assistant", "decision": "allow"}
    b.update(over)
    return {k: v for k, v in b.items() if v is not None}


def query(redirect):
    return parse_qs(urlsplit(redirect).query)


def test_client_info(env):
    c, _ = env.sign_in("a")
    cid = registered(env)
    r = c.get("/api/oauth/client", params={"client_id": cid, "redirect_uri": REDIR})
    assert r.status_code == 200 and r.json() == {"name": "Claude", "redirect_host": "claude.ai"}
    for p in ({"client_id": cid, "redirect_uri": "https://claude.ai/other"}, {"client_id": cid + "x", "redirect_uri": REDIR}):
        r = c.get("/api/oauth/client", params=p)
        assert r.status_code == 400 and r.json() == {"detail": "invalid_client"}
    assert env.anonymous().get("/api/oauth/client", params={"client_id": cid, "redirect_uri": REDIR}).status_code == 401


def test_approve_allow_then_token_end_to_end(env):
    c, _ = env.sign_in("a")
    r = c.post("/api/oauth/approve", json=approve_body(registered(env), resource=f"{ORIGIN}/mcp"))
    assert r.status_code == 200
    q = query(r.json()["redirect"])
    assert q["state"] == ["st"] and r.json()["redirect"].startswith(REDIR + "?")
    cid = registered(env)
    t = env.anonymous().post("/oauth/token", data=form(q["code"][0], client_id=cid))
    assert t.status_code == 200, t.text
    m = env.anonymous().post("/mcp", headers={"Authorization": f"Bearer {t.json()['access_token']}"},
                             json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {x["name"] for x in m.json()["result"]["tools"]}
    assert len(names) == 4 and "delete_alias" not in names


def test_approve_deny(env):
    c, _ = env.sign_in("a")
    r = c.post("/api/oauth/approve", json=approve_body(registered(env), decision="deny"))
    q = query(r.json()["redirect"])
    assert q == {"error": ["access_denied"], "state": ["st"]}


@pytest.mark.parametrize("case,over,status", [
    ("redirect", {"redirect_uri": "https://claude.ai/other"}, 400),
    ("client", {"client_id": "afc1.bogus"}, 400),
    ("plain", {"code_challenge_method": "plain"}, 422),
    ("challenge", {"code_challenge": "a" * 42}, 400),
    ("preset", {"preset": "admin"}, 422),
    ("resource", {"resource": "https://evil.example/mcp"}, 400),
])
def test_approve_rejects(env, case, over, status):
    c, _ = env.sign_in("a")
    r = c.post("/api/oauth/approve", json=approve_body(registered(env), **over))
    assert r.status_code == status and "redirect" not in r.text
    assert not env.app.state.oauth_codes._items


def test_approve_state_is_encoded(env):
    c, _ = env.sign_in("a")
    state = "a&b#c?d=e"
    r = c.post("/api/oauth/approve", json=approve_body(registered(env), state=state))
    assert query(r.json()["redirect"])["state"] == [state]


@pytest.mark.parametrize("scopes", [None, ["read", "create", "edit", "deactivate", "delete"]])
@pytest.mark.parametrize("header", ["Authorization", "Authentication"])
def test_approve_is_cookie_only(env, scopes, header):
    c, uid = env.sign_in("a")
    key, _ = env.app.state.api_keys.create(uid, "k", scopes or ["read"])
    cid = registered(env)
    r = env.anonymous().post("/api/oauth/approve", json=approve_body(cid), headers={header: f"Bearer {key}"})
    assert r.status_code == 401
    r = env.anonymous().get("/api/oauth/client", params={"client_id": cid, "redirect_uri": REDIR},
                            headers={header: f"Bearer {key}"})
    assert r.status_code == 401


def test_approve_requires_same_origin(env):
    c, _ = env.sign_in("a")
    r = c.post("/api/oauth/approve", json=approve_body(registered(env)), headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json() == {"detail": "bad_origin"}


def test_oauth_endpoints_disabled_by_kill_switch(env):
    c, _ = env.sign_in("a")
    cid = registered(env)
    off = main_mod.create_app(
        env.settings.model_copy(update={"api_keys_enabled": False}),
        service=env.service, store=env.store, login_flow=env.flow,
    )
    c.app = off  # same cookie jar, kill-switched app
    c = TestClient(off, base_url=MULTI_BASE, cookies=c.cookies, headers={"X-Forwarded-For": "203.0.113.9"})
    for r in (c.get("/api/oauth/client", params={"client_id": cid, "redirect_uri": REDIR}),
              c.post("/api/oauth/approve", json=approve_body(cid))):
        assert r.status_code == 503 and r.json()["error"] == "api_keys_disabled"


def test_approve_lone_surrogate_state_is_422(env):
    c, _ = env.sign_in("a")
    body = json.dumps(approve_body(registered(env), state="\\ud800")).replace("\\\\ud800", "\\ud800")
    r = c.post("/api/oauth/approve", content=body, headers={"content-type": "application/json"})
    assert r.status_code == 422 and not env.app.state.oauth_codes._items
