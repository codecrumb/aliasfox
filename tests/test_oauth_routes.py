"""OAuth discovery, dynamic client registration, MCP 401 hint."""
import pytest
from fastapi.testclient import TestClient
from helpers import MULTI_BASE, MultiUserEnv

import aliasfox.main as main_mod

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
