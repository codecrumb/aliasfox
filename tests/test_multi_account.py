"""Several Apple accounts for one AliasFox user."""
import pytest
from helpers import MultiUserEnv
from sqlalchemy import text

from aliasfox.db import init_db, make_engine
from aliasfox.sessions import Ref

HEADER = "X-AliasFox-Account"


@pytest.fixture
def env(tmp_path, monkeypatch):
    return MultiUserEnv(tmp_path, monkeypatch, ["a", "b"])


def add(env, c, name, headers=None):
    if name not in env.world.accounts:
        env.world.add_account(name)
    return c.post("/api/connect/cookie", json={"cookie": name}, headers=headers or {})


def on(account_id):
    return {HEADER: str(account_id)}


def owners(response):
    assert response.status_code == 200, response.text
    return {a["anonymous_id"].split("-id-")[0] for a in response.json()}


@pytest.fixture
def two(env):
    c, uid = env.sign_in("a")
    first = add(env, c, "home").json()["account_id"]
    second = add(env, c, "work").json()["account_id"]
    assert first == 1 and second != 1
    return c, uid, first, second


def test_each_account_is_listed_and_addressed_separately(env, two):
    c, _, first, second = two
    assert [(a["id"], a["name"]) for a in c.get("/api/accounts").json()] == [
        (first, "Account 1"), (second, "Account 2"),
    ]
    assert owners(c.get("/api/aliases")) == {"home"}  # no header: the oldest
    assert owners(c.get("/api/aliases", headers=on(second))) == {"work"}
    assert owners(c.get("/api/aliases", headers=on(first))) == {"home"}
    c.delete("/api/aliases/work-id-0", headers=on(second))
    assert len(env.world.accounts["work"]["aliases"]) == 1
    assert len(env.world.accounts["home"]["aliases"]) == 2


@pytest.mark.parametrize("value", ["0", "999", "-1", "abc", "1.0", "9999999999999"])
def test_unknown_account_header_never_falls_back(env, two, value):
    c = two[0]
    for r in (
        c.get("/api/aliases", headers={HEADER: value}),
        c.post("/api/aliases/generate", headers={HEADER: value}),
        c.delete("/api/connect", headers={HEADER: value}),
        add(env, c, "other", {HEADER: value}),
    ):
        assert r.status_code == 404 and r.json()["detail"] == "account_not_found", r.text
    assert len(c.get("/api/accounts").json()) == 2


def test_another_users_account_id_is_not_found(env, two):
    _, a, _, second = two
    cb, _ = env.sign_in("b")
    add(env, cb, "bee")
    r = cb.get("/api/aliases", headers=on(second))
    assert r.status_code == 404
    assert cb.patch(f"/api/accounts/{second}", json={"name": "mine"}).status_code == 404
    assert env.store.accounts(a)[1] == (second, "Account 2")


def test_connecting_the_same_apple_account_again_updates_it(env, two):
    c, _, _, second = two
    assert add(env, c, "work").json()["account_id"] == second
    assert len(c.get("/api/accounts").json()) == 2


def test_reconnect_refuses_a_different_apple_account(env, two):
    c, uid, first, _ = two
    r = add(env, c, "stranger", on(first))
    assert r.status_code == 409 and r.json()["detail"] == "wrong_apple_account"
    assert env.store.load(Ref(uid, first)).dsid == "home"
    assert add(env, c, "home", on(first)).json()["account_id"] == first


def test_account_cap(env, two):
    c = two[0]
    for name in ("c", "d", "e"):
        assert add(env, c, name).status_code == 200
    r = add(env, c, "f")
    assert r.status_code == 409 and r.json()["detail"] == "too_many_accounts"


def test_rename(env, two):
    c, _, _, second = two
    assert c.patch(f"/api/accounts/{second}", json={"name": "  School  "}).status_code == 200
    assert c.get("/api/accounts").json()[1]["name"] == "School"
    assert c.patch(f"/api/accounts/{second}", json={"name": "  "}).status_code == 422
    assert c.patch(f"/api/accounts/{second}", json={"name": "x" * 41}).status_code == 422


def test_key_is_bound_to_its_account_and_revoked_with_it(env, two):
    c, _, first, second = two
    made = c.post("/api/keys", json={"name": "k", "preset": "full"}, headers=on(second)).json()
    other = c.post("/api/keys", json={"name": "k1", "preset": "full"}, headers=on(first)).json()
    assert made["account_id"] == second
    auth = {"Authorization": f"Bearer {made['key']}"}
    bot = env.anonymous()
    # the header cannot move a key to another account
    assert owners(bot.get("/api/v1/aliases", headers={**auth, **on(first)})) == {"work"}
    assert c.delete("/api/connect", headers=on(second)).status_code == 200
    assert bot.get("/api/v1/aliases", headers=auth).status_code == 401
    assert [k["id"] for k in c.get("/api/keys").json()] == [other["id"]]
    assert owners(c.get("/api/aliases")) == {"home"}


def test_disconnect_leaves_the_other_account(env, two):
    c, uid, first, second = two
    assert c.delete("/api/connect", headers=on(first)).status_code == 200
    assert [a["id"] for a in c.get("/api/accounts").json()] == [second]
    assert owners(c.get("/api/aliases")) == {"work"}
    assert c.get("/api/aliases", headers=on(first)).status_code == 404


def test_deleting_the_user_removes_every_account(env, two):
    c, uid, _, _ = two
    assert c.delete("/api/account").status_code == 200
    assert env.store.accounts(uid) == []


def test_migration_keeps_an_existing_connection_and_key(tmp_path):
    from alembic import command
    from helpers import multi_mode_settings

    from aliasfox.db import _alembic_config

    engine = make_engine(multi_mode_settings(tmp_path))
    with engine.begin() as conn:
        command.upgrade(_alembic_config(conn), "0003")
        conn.execute(text(
            "insert into apple_sessions (user_id, blob, updated_at) values (7, x'0102', '2026-01-01')"
        ))
        conn.execute(text(
            "insert into api_keys (user_id, name, scopes, key_hash, prefix, created_at) "
            "values (7, 'k', 'read', x'00', 'p', '2026-01-01')"
        ))
    init_db(engine)
    with engine.connect() as conn:
        row = conn.execute(text("select user_id, account_id, name, blob from apple_sessions")).one()
        assert tuple(row) == (7, 1, "Account 1", b"\x01\x02")
        assert conn.execute(text("select account_id from api_keys")).scalar() == 1
