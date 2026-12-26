import os
import tempfile

# settings must be in place before the app is imported
_tmp = tempfile.mkdtemp()
os.environ.update(DATA_DIR=_tmp, DATABASE_URL=os.getenv("TEST_DATABASE_URL") or f"sqlite:///{_tmp}/test.db", EMBEDDED_WORKER="false",
                  ALLOWED_HOSTS="testserver", JOB_RATE_PER_MINUTE="1000", ENVIRONMENT="development",
                  COOKIE_SECURE="false", MAX_ACTIVE_JOBS_PER_USER="3")

import pytest
from fastapi.testclient import TestClient

from app import auth, jobs, middleware
from app.db import Base, SessionLocal, engine, init_db
from app.main import app
from app.models import User
from app.security import hash_password

PASSWORD = "correct-horse-battery"


@pytest.fixture(autouse=True)
def fresh():
    init_db()
    Base.metadata.drop_all(engine)
    init_db()
    for limiter in (auth.login_by_account, auth.login_by_ip, auth.login_by_name, auth.register_by_ip,
                    jobs.create_limiter, middleware.api_limiter):
        limiter.clear()


@pytest.fixture
def make_client():
    clients = []

    def make(name="alice", role="user"):
        with SessionLocal() as db:
            db.add(User(username=name, password_hash=hash_password(PASSWORD), role=role))
            db.commit()
        c = TestClient(app)
        r = c.post("/api/auth/login", json={"username": name, "password": PASSWORD})
        assert r.status_code == 200, r.text
        c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
        clients.append(c)
        return c

    return make


@pytest.fixture
def anon():
    return TestClient(app)
