"""Sign-in, setup links, step-up, and the guards around every request."""

from __future__ import annotations

import time

from app.core import totp
from app.main import create_api
from tests.conftest import EMAIL, PASSWORD, run_setup

PUBLIC = {"/api/v1/health", "/api/v1/auth/status", "/api/v1/auth/login",
          "/api/v1/setup/begin", "/api/v1/setup/finish"}  # fmt: skip


def endpoints(settings):
    """Every (method, path) the API serves, read from its own schema."""
    api = create_api(settings.model_copy(update={"static_dir": None}))
    for path, operations in api.openapi()["paths"].items():
        for method in operations:
            yield method.upper(), path


async def test_every_other_endpoint_needs_a_session(res, http, settings):
    checked = 0
    for method, path in endpoints(settings):
        if path in PUBLIC:
            continue
        url = path.replace("/api/v1", "", 1)
        for name in ("server_id", "account_id", "provider_id", "secret_id", "item_id"):
            url = url.replace(f"{{{name}}}", "00000000-0000-0000-0000-000000000000")
        r = await http.request(method, url, json=None if method == "GET" else {})
        assert r.status_code == 401, f"{method} {path} answered {r.status_code}"
        checked += 1
    assert checked >= 35


async def test_setup_link_works_once(res, http, account):
    status = (await http.get("/auth/status")).json()
    assert status["signed_in"] and status["email"] == EMAIL
    assert len(account.recovery_codes) == 10
    assert account.recovery_key.startswith("AGE-SECRET-KEY-1")
    r = await http.post("/setup/begin", json={"token": "x" * 43})
    assert r.json()["error"]["code"] == "setup_link_invalid"


async def test_expired_setup_link_is_refused(res, http, root, capsys):
    from app.cli import setup_link

    await setup_link(res, False)
    token = capsys.readouterr().out.split("#")[1].split()[0]
    await root.execute("UPDATE setup_tokens SET expires_at = now() - interval '1 second'")
    r = await http.post("/setup/begin", json={"token": token})
    assert r.json()["error"]["code"] == "setup_link_invalid"


async def test_setup_needs_a_matching_code(res, http, capsys):
    from app.cli import setup_link

    await setup_link(res, False)
    token = capsys.readouterr().out.split("#")[1].split()[0]
    secret = (await http.post("/setup/begin", json={"token": token})).json()["totp_secret"]
    wrong = totp.code_at(secret, int(time.time()) // 30 + 50)
    body = {"token": token, "email": EMAIL, "password": PASSWORD, "code": wrong}
    r = await http.post("/setup/finish", json=body)
    assert r.json()["error"]["code"] == "code_wrong"
    assert (await http.get("/auth/status")).json() == {"signed_in": False, "needs_setup": True}


async def test_plain_setup_link_is_refused_once_an_owner_exists(res, http, account, capsys):
    from app.cli import setup_link

    assert await setup_link(res, False) == 1
    assert "#" not in capsys.readouterr().out


async def test_sign_in_and_out(res, http, account, code_now):
    http.cookies.clear()
    assert (await http.get("/servers")).status_code == 401
    code = await code_now(account.totp_secret)
    body = {"email": EMAIL.upper(), "password": PASSWORD, "code": code}
    r = await http.post("/auth/login", json=body)
    assert r.status_code == 204
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert (await http.get("/servers")).status_code == 200
    # the same code again, from another browser
    http.cookies.clear()
    assert (await http.post("/auth/login", json=body)).status_code == 401
    code = await code_now(account.totp_secret)
    await http.post("/auth/login", json={**body, "code": code})
    old = dict(http.cookies)
    assert (await http.post("/auth/logout")).status_code == 204
    http.cookies.update(old)
    assert (await http.get("/servers")).status_code == 401


async def test_failures_look_the_same_and_are_audited(res, http, account, code_now, root):
    http.cookies.clear()
    good = {"email": EMAIL, "password": PASSWORD, "code": await code_now(account.totp_secret)}
    answers = set()
    for change in ({"password": "wrong"}, {"code": "000000"}, {"email": "no@example.com"}):
        r = await http.post("/auth/login", json={**good, **change})
        answers.add((r.status_code, r.text))
    assert len(answers) == 1
    assert await root.fetchval("SELECT count(*) FROM audit_log WHERE action='login.failed'") == 3


async def test_recovery_code_works_once(res, http, account):
    http.cookies.clear()
    body = {"email": EMAIL, "password": PASSWORD, "code": account.recovery_codes[0]}
    assert (await http.post("/auth/login", json=body)).status_code == 204
    assert (await http.get("/auth/status")).json()["recovery_codes_left"] == 9
    http.cookies.clear()
    assert (await http.post("/auth/login", json=body)).status_code == 401


async def test_guessing_is_slowed_down(res, http, account):
    http.cookies.clear()
    body = {"email": EMAIL, "password": "wrong", "code": "000000"}
    codes = [(await http.post("/auth/login", json=body)).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]


async def test_reset_replaces_everything(res, http, account):
    old = dict(http.cookies)
    fresh = await run_setup(res, http, reset=True)
    assert fresh.totp_secret != account.totp_secret
    assert fresh.recovery_key != account.recovery_key
    http.cookies.clear()
    http.cookies.update(old)
    assert (await http.get("/servers")).status_code == 401


async def test_password_change_signs_other_browsers_out(res, http, account, code_now):
    first = dict(http.cookies)
    http.cookies.clear()
    code = await code_now(account.totp_secret)
    await http.post("/auth/login", json={"email": EMAIL, "password": PASSWORD, "code": code})
    new = {"current_password": "nope", "new_password": "another long password"}
    assert (await http.post("/auth/password", json=new)).json()["error"]["code"] == "password_wrong"
    new["current_password"] = PASSWORD
    assert (await http.post("/auth/password", json=new)).status_code == 204
    assert (await http.get("/servers")).status_code == 200
    http.cookies.clear()
    http.cookies.update(first)
    assert (await http.get("/servers")).status_code == 401


async def test_idle_and_old_sessions_end(res, owner, root):
    await root.execute("UPDATE sessions SET last_seen_at = now() - interval '13 hours'")
    assert (await owner.get("/servers")).status_code == 401
    await root.execute(
        "UPDATE sessions SET last_seen_at = now(), created_at = now() - interval '8 days'"
    )
    assert (await owner.get("/servers")).status_code == 401


async def test_request_guards(res, owner):
    r = await owner.post("/providers", json={"name": "x"}, headers={"X-Requested-With": ""})
    assert r.json()["error"]["code"] == "csrf"
    r = await owner.get("/servers", headers={"Host": "evil.example"})
    assert r.status_code == 400
    r = await owner.post("/import", content=b"x" * (1024 * 1024 + 1))
    assert r.status_code == 413
    r = await owner.get("/servers")
    assert r.headers["cache-control"] == "no-store"
    assert "script-src 'self'" in r.headers["content-security-policy"]
    # a second CSP or cache header would weaken the first
    assert len(r.headers.get_list("content-security-policy")) == 1


async def test_console_files(res, http):
    base = "http://localhost"
    page = await http.get(f"{base}/servers/anything")
    assert "console" in page.text and page.headers["cache-control"] == "no-cache"
    assert "immutable" in (await http.get(f"{base}/assets/app-1.js")).headers["cache-control"]
    assert (await http.get(f"{base}/assets/gone.js")).status_code == 404
    assert (await http.get(f"{base}/api/v1/nope")).status_code == 404
    for trick in ("/..%2fsecret.txt", "/%2e%2e/secret.txt", "/assets/..%2f..%2fsecret.txt"):
        assert "outside the web root" not in (await http.get(base + trick)).text
