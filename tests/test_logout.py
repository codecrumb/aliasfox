"""Logging out one device versus all of them."""
import pytest
from helpers import MULTI_SECRET, MultiUserEnv, session_cookie

from aliasfox.auth import COOKIE_NAME


@pytest.fixture
def env(tmp_path, monkeypatch):
    return MultiUserEnv(tmp_path, monkeypatch, ["a"])


def replayed(env, cookie):
    c = env.anonymous()
    c.cookies.set(COOKIE_NAME, cookie)
    return c


def test_logout_ends_only_this_device_even_for_a_copied_cookie(env):
    laptop, uid = env.sign_in("a")
    phone, _ = env.sign_in("a")
    copied = laptop.cookies[COOKIE_NAME]
    epoch = env.users.get(uid)
    assert laptop.post("/api/auth/logout").status_code == 200
    assert replayed(env, copied).get("/api/status").status_code == 401
    assert phone.get("/api/status").status_code == 200
    assert env.users.get(uid) == epoch


def test_logout_all_ends_every_device(env):
    laptop, _ = env.sign_in("a")
    phone, _ = env.sign_in("a")
    assert laptop.post("/api/auth/logout-all").status_code == 200
    assert phone.get("/api/status").status_code == 401


def test_logged_out_cookie_cannot_log_out_everything(env):
    laptop, uid = env.sign_in("a")
    phone, _ = env.sign_in("a")
    copied = laptop.cookies[COOKIE_NAME]
    laptop.post("/api/auth/logout")
    assert replayed(env, copied).post("/api/auth/logout-all").status_code == 401
    assert phone.get("/api/status").status_code == 200


def test_cookie_from_before_the_upgrade_still_works_and_can_be_logged_out(env):
    _, uid = env.sign_in("a")
    old = session_cookie(MULTI_SECRET, uid, env.users.get(uid))
    c = replayed(env, old)
    assert c.get("/api/status").status_code == 200
    assert c.post("/api/auth/logout").status_code == 200
    assert replayed(env, old).get("/api/status").status_code == 401
