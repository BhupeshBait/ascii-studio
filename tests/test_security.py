import base64
import hashlib

from sqlalchemy import event, select

from app.db import SessionLocal, engine
from app.models import Job, User
from tests.conftest import PASSWORD


def words(client, **opts):
    import json
    return client.post("/api/jobs", data={"source": "text", "options": json.dumps({"text": "HI", "cols": 40, **opts})})


def test_passwords_are_argon2id(anon):
    r = anon.post("/api/auth/register", json={"username": "bob", "password": PASSWORD})
    assert r.status_code == 201
    with SessionLocal() as db:
        assert db.scalar(select(User.password_hash)).startswith("$argon2id$")


def test_old_scrypt_hash_is_upgraded_on_login(anon):
    salt = b"0123456789abcdef"
    key = hashlib.scrypt(PASSWORD.encode(), salt=salt, n=2**14, r=8, p=1)
    old = f"scrypt${2**14}$8$1${base64.b64encode(salt).decode()}${base64.b64encode(key).decode()}"
    with SessionLocal() as db:
        db.add(User(username="old", password_hash=old))
        db.commit()
    assert anon.post("/api/auth/login", json={"username": "old", "password": PASSWORD}).status_code == 200
    with SessionLocal() as db:
        assert db.scalar(select(User.password_hash)).startswith("$argon2id$")


def test_cookie_flags(anon):
    r = anon.post("/api/auth/register", json={"username": "bob", "password": PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "max-age" not in cookie
    r = anon.post("/api/auth/login", json={"username": "bob", "password": PASSWORD, "remember": True})
    assert "max-age" in r.headers["set-cookie"].lower()


def test_weak_password_and_injection_in_login(anon):
    assert anon.post("/api/auth/register", json={"username": "bob", "password": "password123"}).status_code == 400
    for attack in ("' OR '1'='1", "admin'--", "x'; DROP TABLE users;--"):
        assert anon.post("/api/auth/login", json={"username": attack, "password": attack}).status_code == 401


def test_injection_in_parameters(make_client):
    c = make_client()
    assert c.get("/api/jobs/1' OR '1'='1").status_code == 404
    assert c.get("/api/jobs/status?ids=' OR 1=1 --").json() == []
    assert c.get("/api/jobs?cursor=' OR 1=1").status_code == 400


def test_login_rate_limit(anon):
    codes = [anon.post("/api/auth/login", json={"username": "no", "password": "x"}).status_code for _ in range(7)]
    assert codes == [401] * 5 + [429] * 2


def test_csrf_and_origin(make_client):
    c = make_client()
    assert c.post("/api/jobs", data={"source": "text"}, headers={"X-CSRF-Token": "bad"}).status_code == 403
    assert c.post("/api/auth/logout", headers={"Origin": "https://evil.example"}).status_code == 403


def test_rbac(make_client, anon):
    assert anon.get("/api/jobs").status_code == 401
    owner, other = make_client("owner"), make_client("other")
    viewer, admin = make_client("vera", "viewer"), make_client("root", "admin")
    job = words(owner).json()
    assert other.get(f"/api/jobs/{job['id']}").status_code == 404
    assert other.delete(f"/api/jobs/{job['id']}").status_code == 404
    assert other.get("/api/jobs?everyone=true").status_code == 403
    assert other.get("/api/admin/users").status_code == 403
    assert words(viewer).status_code == 403
    assert viewer.get("/api/jobs").status_code == 200
    assert len(admin.get("/api/jobs?everyone=true").json()["items"]) == 1
    assert admin.delete(f"/api/jobs/{job['id']}").status_code == 204


def test_option_validation(make_client):
    c = make_client()
    for bad in ({"palette": "nope"}, {"cols": 10_000}, {"filter": "x"}, {"custom_color": "red"}, {"extra": 1}):
        assert words(c, **bad).status_code == 400, bad
    assert words(c, text="नमस्ते").status_code == 400       # not in the bundled font


def test_pagination(make_client):
    c = make_client()
    with SessionLocal() as db:
        uid = db.scalar(select(User.id))
        db.add_all([Job(user_id=uid, source="text", output="image", title=str(i), options={}) for i in range(30)])
        db.commit()
    seen, cursor = [], None
    while True:
        page = c.get("/api/jobs", params={"limit": 12, **({"cursor": cursor} if cursor else {})}).json()
        seen += [j["id"] for j in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 30 == len(set(seen))


def count_queries(client, url):
    n = []
    hook = lambda *a: n.append(1)
    event.listen(engine, "before_cursor_execute", hook)
    try:
        assert client.get(url).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", hook)
    return len(n)


def test_no_n_plus_one(make_client):
    admin = make_client("root", "admin")

    def add(start, count):
        with SessionLocal() as db:
            for i in range(start, start + count):
                u = User(username=f"u{i}", password_hash="x")
                db.add(u)
                db.flush()
                db.add(Job(user_id=u.id, source="text", output="image", title="t", options={}))
            db.commit()

    add(0, 2)
    small = [count_queries(admin, u) for u in ("/api/jobs?everyone=true", "/api/admin/users")]
    add(2, 10)
    big = [count_queries(admin, u) for u in ("/api/jobs?everyone=true", "/api/admin/users")]
    assert small == big, (small, big)


def test_brotli_and_headers(anon):
    r = anon.get("/app.js", headers={"Accept-Encoding": "br"})
    assert r.headers["content-encoding"] == "br"
    assert "Accept-Encoding" in r.headers["vary"]
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-request-id"]
    assert anon.get("/app.js", headers={"Accept-Encoding": "identity"}).headers.get("content-encoding") is None


def test_api_rate_limit(anon, monkeypatch):
    from app import middleware
    monkeypatch.setattr(middleware.api_limiter, "limit", 3)
    codes = [anon.get("/api/auth/config").status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


def test_timeout(anon, monkeypatch):
    import time
    from app import config, main
    monkeypatch.setattr(config, "REQUEST_TIMEOUT_SECONDS", 0.2)

    class Slow:
        def __enter__(self):
            time.sleep(1)
            raise RuntimeError

        def __exit__(self, *a):
            pass

    monkeypatch.setattr(main.engine, "connect", Slow)
    assert anon.get("/ready").status_code == 504


def test_disabled_user_is_signed_out(make_client):
    admin, c = make_client("root", "admin"), make_client()
    uid = c.get("/api/auth/me").json()["user"]["id"]
    assert admin.patch(f"/api/admin/users/{uid}", json={"is_active": False}).status_code == 200
    assert c.get("/api/jobs").status_code == 401
    assert admin.delete(f"/api/admin/users/{uid}").status_code == 204


def test_login_limit_holds_across_addresses(anon):
    from app import auth
    codes = []
    for i in range(22):
        auth.login_by_ip.clear()
        auth.login_by_account.clear()            # as if every try came from a new address
        codes.append(anon.post("/api/auth/login", json={"username": "victim", "password": "x"}).status_code)
    assert codes == [401] * 20 + [429] * 2
