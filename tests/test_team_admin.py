"""DB-backed team allow-list with an admin role, and the admin API: team management + per-city run."""
import os
import tempfile
from datetime import datetime, timezone

import pytest
from sqlalchemy import delete

os.environ.pop("DATABASE_URL", None)
os.environ.setdefault("SQLITE_PATH", os.path.join(tempfile.mkdtemp(), "admin.db"))
os.environ["LEAD_ALERTS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import auth, db, schools, team, web  # noqa: E402

UTC = timezone.utc
OWNER = "sairam@cittaa.in"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for v in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "AUTH_REQUIRED", "RAILWAY_ENVIRONMENT",
              "ALLOWED_EMAILS", "ADMIN_EMAILS"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("LEAD_ALERTS", "0")
    db.init()
    with db.engine.begin() as c:
        c.execute(delete(db.team_members))
        c.execute(delete(db.city_runs))
    team.ensure_seeded()
    web._cities_running.clear()
    auth._secret_cache = None
    yield


def client(email=None, name="Tester"):
    c = TestClient(web.app, base_url="https://leads.test")
    if email:
        c.cookies.set(auth.COOKIE, auth.session_cookie(email, name))
    return c


# ---------- team model ----------
def test_seed_sets_owner_admin_and_allowlist():
    assert set(team.allowed_emails()) == {m["email"].lower() for m in team.TEAM}
    assert team.is_admin(OWNER) is True              # owner by default
    assert team.is_admin("rohan@cittaa.in") is False  # a member, not an admin
    assert team.email_allowed("rohan@cittaa.in") is True


def test_add_grant_and_remove():
    team.add_member("new@cittaa.in", "New Person", False, OWNER)
    assert team.email_allowed("new@cittaa.in") and not team.is_admin("new@cittaa.in")
    team.set_admin("new@cittaa.in", True)
    assert team.is_admin("new@cittaa.in") is True
    team.remove_member("new@cittaa.in")
    assert team.email_allowed("new@cittaa.in") is False


def test_owner_cannot_be_removed():
    with pytest.raises(ValueError):
        team.remove_member(OWNER)


def test_add_member_rejects_bad_email():
    with pytest.raises(ValueError):
        team.add_member("not-an-email", "X", False, OWNER)


# ---------- /api/me ----------
def test_me_exposes_is_admin_and_cities():
    body = client(OWNER).get("/api/me").json()
    assert body["is_admin"] is True and body["email"] == OWNER
    assert any(c["key"] == "pune" for c in body["cities"])
    assert client("rohan@cittaa.in").get("/api/me").json()["is_admin"] is False


# ---------- /api/team ----------
def test_team_endpoint_is_admin_only():
    assert client().get("/api/team").status_code in (401, 403)        # anonymous
    assert client("rohan@cittaa.in").get("/api/team").status_code == 403  # member
    r = client(OWNER).get("/api/team")
    assert r.status_code == 200 and any(m["email"] == OWNER for m in r.json()["members"])


def test_admin_can_add_and_new_admin_has_access():
    r = client(OWNER).post("/api/team", json={"email": "lead@cittaa.in", "name": "Lead", "admin": True})
    assert r.status_code == 200 and r.json()["member"]["is_admin"] is True
    assert team.is_admin("lead@cittaa.in") is True
    # the newly-made admin can now reach the admin API
    assert client("lead@cittaa.in").get("/api/team").status_code == 200


def test_admin_can_remove_but_not_self_or_owner():
    client(OWNER).post("/api/team", json={"email": "temp@cittaa.in", "name": "Temp"})
    assert client(OWNER).post("/api/team/remove", json={"email": "temp@cittaa.in"}).status_code == 200
    assert team.email_allowed("temp@cittaa.in") is False
    assert client(OWNER).post("/api/team/remove", json={"email": OWNER}).status_code == 400  # self
    client(OWNER).post("/api/team", json={"email": "ad@cittaa.in", "admin": True})
    # an admin removing the owner is blocked by the model
    assert client("ad@cittaa.in").post("/api/team/remove", json={"email": OWNER}).status_code == 400


def test_member_cannot_mutate_team():
    assert client("rohan@cittaa.in").post("/api/team", json={"email": "x@cittaa.in"}).status_code == 403


# ---------- /api/run/city ----------
def test_run_city_admin_only_and_starts(monkeypatch):
    calls = []
    monkeypatch.setattr(schools, "run", lambda city, *a, **k: calls.append(city))
    assert client("rohan@cittaa.in").post("/api/run/city", json={"city": "pune"}).status_code == 403
    r = client(OWNER).post("/api/run/city", json={"city": "pune"})
    assert r.status_code == 200 and r.json()["started"] is True and r.json()["city"] == "pune"


def test_run_city_rejects_unknown_city(monkeypatch):
    monkeypatch.setattr(schools, "run", lambda city, *a, **k: None)
    assert client(OWNER).post("/api/run/city", json={"city": "atlantis"}).status_code == 400


def test_run_city_noop_when_already_running(monkeypatch):
    monkeypatch.setattr(schools, "run", lambda city, *a, **k: None)
    with db.engine.begin() as c:
        c.execute(db.city_runs.insert().values(city="pune", started_at=datetime.now(UTC), status="running"))
    body = client(OWNER).post("/api/run/city", json={"city": "pune"}).json()
    assert body["started"] is False and "already" in body["reason"].lower()
