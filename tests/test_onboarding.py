"""Onboarding a won lead to portal.cittaa.in: signing, admin-only, Won-only, idempotent, no email unless asked."""
import hashlib
import hmac
import json
import os
import tempfile
from datetime import datetime, timezone

import pytest
from sqlalchemy import delete

os.environ.pop("DATABASE_URL", None)
os.environ.setdefault("SQLITE_PATH", os.path.join(tempfile.mkdtemp(), "onboard.db"))
os.environ["LEAD_ALERTS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import auth, db, onboarding, portal_link, team, web  # noqa: E402

UTC = timezone.utc
OWNER = "sairam@cittaa.in"     # admin by default
MEMBER = "rohan@cittaa.in"     # team member, not admin
NOW = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for v in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "AUTH_REQUIRED", "RAILWAY_ENVIRONMENT",
              "ALLOWED_EMAILS", "ADMIN_EMAILS", "PORTAL_URL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("SALES_BRIDGE_SECRET", "s" * 40)
    db.init()
    with db.engine.begin() as c:
        for t in (db.portal_onboardings, db.lead_claims, db.school_posts, db.schools, db.team_members):
            c.execute(delete(t))
        c.execute(db.schools.insert().values(id="sch1", city="hyderabad", name="Green Valley School",
                                             address="Road 1, Kompally", aff_no="3630001", active=True))
        c.execute(db.school_posts.insert().values(
            id="p1", city="hyderabad", school_id="sch1", school_name="Green Valley School", role="psychologist",
            title="School counsellor", url="https://jobs.example/1", source="job_board", sources="[]",
            first_seen=NOW, last_seen=NOW))
    team.ensure_seeded()
    auth._secret_cache = None
    yield


def client(email=None):
    c = TestClient(web.app, base_url="https://leads.test")
    if email:
        c.cookies.set(auth.COOKIE, auth.session_cookie(email, "Tester"))
    return c


def claim(status="won", email=OWNER):
    with db.engine.begin() as c:
        c.execute(db.lead_claims.insert().values(post_id="p1", email=email, name="T", claimed_at=NOW, updated_at=NOW,
                                                 status=status))


class FakePortal:
    """Stands in for portal_link.call; keeps what was sent."""
    def __init__(self):
        self.calls, self.created = [], {}

    def __call__(self, path, body):
        self.calls.append((path, body))
        ref = body["sales_ref"]
        if path.endswith("/onboard"):
            first = ref not in self.created
            if first:
                self.created[ref] = {"slug": body["school"]["slug"] or "greenvalleyschool", "name": body["school"]["name"],
                                     "welcome_sent_at": "2026-12-03T10:00:00Z" if body["send_welcome"] else None}
            s = self.created[ref]
            return (201 if first else 200), {"created": first, "school": {**s, "url": f"https://{s['slug']}.cittaa.in"}}
        if path.endswith("/status"):
            s = self.created[ref]
            return 200, {"school": {**s, "url": f"https://{s['slug']}.cittaa.in", "principal_signed_in": False, "reports_filed": 0}}
        if path.endswith("/welcome"):
            return 200, {"email": {"sent": True}, "school": self.created[ref]}
        raise AssertionError(path)


@pytest.fixture
def portal(monkeypatch):
    f = FakePortal()
    monkeypatch.setattr(portal_link, "call", f)
    return f


FORM = {"post_id": "p1", "name": "Green Valley School", "principal_name": "Dr A Rao",
        "principal_email": "principal@greenvalley.example", "package": "Comprehensive"}


def test_signature_matches_the_portal_scheme(monkeypatch):
    monkeypatch.setenv("SALES_BRIDGE_SECRET", "k" * 40)
    raw = b'{"a":1}'
    h = portal_link.sign(raw, ts=1700000000)
    want = hmac.new(b"k" * 40, b"1700000000." + raw, hashlib.sha256).hexdigest()
    assert h == {"X-Cittaa-Timestamp": "1700000000", "X-Cittaa-Signature": "sha256=" + want}


def test_off_without_secret(monkeypatch):
    monkeypatch.setenv("SALES_BRIDGE_SECRET", "short")
    assert portal_link.enabled() is False
    with pytest.raises(portal_link.PortalError) as e:
        portal_link.call("/api/integrations/sales/onboard", {})
    assert e.value.status == 503


def test_admins_only(portal):
    claim()
    assert client(MEMBER).post("/api/onboarding", json=FORM).status_code == 403
    assert portal.calls == []


def test_lead_must_be_won(portal):
    claim("meeting")
    r = client(OWNER).post("/api/onboarding", json=FORM)
    assert r.status_code == 409 and "Won" in r.json()["detail"]
    assert portal.calls == []


def test_validation(portal):
    claim()
    c = client(OWNER)
    assert c.post("/api/onboarding", json={**FORM, "principal_email": "nope"}).status_code == 400
    assert c.post("/api/onboarding", json={**FORM, "name": ""}).status_code == 400
    assert c.post("/api/onboarding", json={**FORM, "slug": "Bad Slug!"}).status_code == 400
    assert c.post("/api/onboarding", json={**FORM, "post_id": "nope"}).status_code == 404
    assert portal.calls == []


def test_onboard_sends_school_details_and_records_link(portal):
    claim()
    r = client(OWNER).post("/api/onboarding", json=FORM)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["created"] is True
    assert j["onboarding"]["url"] == "https://greenvalleyschool.cittaa.in"
    assert j["onboarding"]["onboarded_by"] == OWNER
    path, body = portal.calls[0]
    assert path == "/api/integrations/sales/onboard"
    assert body["sales_ref"] == "leads:p1"
    assert body["send_welcome"] is False                     # no email to the school unless asked
    assert body["school"]["aff_no"] == "3630001" and body["school"]["address"] == "Road 1, Kompally"
    assert body["principal"] == {"name": "Dr A Rao", "email": "principal@greenvalley.example"}
    lst = client(MEMBER).get("/api/onboarding").json()
    assert lst["enabled"] is True and [o["post_id"] for o in lst["onboarded"]] == ["p1"]


def test_onboard_twice_returns_the_same_school(portal):
    claim()
    c = client(OWNER)
    c.post("/api/onboarding", json=FORM)
    r = c.post("/api/onboarding", json=FORM)
    assert r.json()["created"] is False
    assert len(portal.calls) == 1                           # the second press never reaches the portal


def test_welcome_flag_and_button(portal):
    claim()
    c = client(OWNER)
    j = c.post("/api/onboarding", json={**FORM, "send_welcome": True}).json()
    assert portal.calls[0][1]["send_welcome"] is True
    assert j["onboarding"]["welcome_sent_at"]
    assert client(MEMBER).post("/api/onboarding/p1/welcome").status_code == 403
    w = c.post("/api/onboarding/p1/welcome")
    assert w.status_code == 200 and w.json()["email"]["sent"] is True


def test_status_for_team(portal):
    claim()
    assert client(MEMBER).get("/api/onboarding/p1/status").status_code == 404
    client(OWNER).post("/api/onboarding", json=FORM)
    s = client(MEMBER).get("/api/onboarding/p1/status")
    assert s.status_code == 200 and s.json()["portal"]["reports_filed"] == 0


def test_portal_errors_pass_through(monkeypatch):
    claim()

    def taken(path, body):
        raise portal_link.PortalError(409, "greenvalleyschool.cittaa.in is already taken.", {"slug": "greenvalleyschool"})
    monkeypatch.setattr(portal_link, "call", taken)
    r = client(OWNER).post("/api/onboarding", json=FORM)
    assert r.status_code == 409 and r.json()["slug"] == "greenvalleyschool"
    assert client(OWNER).get("/api/onboarding").json()["onboarded"] == []


def test_real_call_against_a_signed_endpoint(monkeypatch):
    """portal_link.call signs the exact bytes it sends."""
    seen = {}

    class Resp:
        status = 201
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps({"created": True}).encode()

    def fake_urlopen(req, timeout):
        seen["url"], seen["data"], seen["h"] = req.full_url, req.data, dict(req.header_items())
        return Resp()
    monkeypatch.setattr(portal_link.urllib.request, "urlopen", fake_urlopen)
    status, j = portal_link.call("/api/integrations/sales/status", {"sales_ref": "leads:p1"})
    assert status == 201 and j == {"created": True}
    assert seen["url"] == "https://portal.cittaa.in/api/integrations/sales/status"
    ts = seen["h"]["X-cittaa-timestamp"]
    want = hmac.new(("s" * 40).encode(), ts.encode() + b"." + seen["data"], hashlib.sha256).hexdigest()
    assert seen["h"]["X-cittaa-signature"] == "sha256=" + want
