"""Paged school directory, the slimmer /api/schools, and lead claims."""
import csv
import io
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

os.environ.pop("DATABASE_URL", None)
os.environ.setdefault("SQLITE_PATH", os.path.join(tempfile.mkdtemp(), "ent.db"))
os.environ["LEAD_ALERTS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import auth, db, web  # noqa: E402

UTC = timezone.utc
REP1, REP2 = "rep.one@cittaa.test", "rep.two@cittaa.test"


@pytest.fixture
def fresh(monkeypatch):
    for v in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "AUTH_REQUIRED", "RAILWAY_ENVIRONMENT", "ALLOWED_EMAILS"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("LEAD_ALERTS", "0")
    db.meta.drop_all(db.engine)
    with db.engine.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS schools"))
    db.init()
    auth._secret_cache = None
    web._cache["schools"] = None
    now = datetime.now(UTC)
    with db.engine.begin() as c:
        for i in range(250):
            city = "hyderabad" if i < 230 else "pune"
            district = ("RANGAREDDY", "MEDCHAL MALKAJGIRI", "HYDERABAD")[i % 3] if city == "hyderabad" else "PUNE"
            c.execute(db.schools.insert().values(
                id=f"s{i:04d}", city=city, name=f"School {i:04d}", area=district.title(), district=district,
                type="International" if i % 10 == 0 else "K-12", active=True, source="cbse" if i % 2 else "csv",
                aff_no=f"36{i:05d}" if i % 2 else None, website=f"https://school{i}.edu.in" if i % 4 == 0 else None,
                discovered_at=now if i < 100 else None, careers_urls='["https://x/careers"]' if i % 5 == 0 else "[]"))
        c.execute(db.schools.insert().values(id="gone", city="hyderabad", name="Closed School", active=False))
        c.execute(db.schools.insert().values(id="pct", city="pune", name="100% Kids_Academy", active=True))
        for pid, sid, days in (("p1", "s0007", 1), ("p2", "s0007", 3), ("p3", "s0011", 2), ("p4", "s0013", 60)):
            c.execute(db.school_posts.insert().values(
                id=pid, city="hyderabad", school_id=sid, school_name=f"School {sid[1:]}", role="Psychologist",
                title="School Counsellor", url=f"https://jobs.example/{pid}", source="job_board",
                sources=json.dumps([{"site": "naukri", "url": f"https://jobs.example/{pid}"}]),
                first_seen=now - timedelta(days=days), last_seen=now))
        db.put_setting(c, "rr:hyderabad", {"next": 2, "cycle": 3, "n": 4, "runs": 9})
    yield


@pytest.fixture
def client(fresh):
    with TestClient(web.app, base_url="https://leads.test") as c:
        yield c


# ---------- /api/schools ----------
def test_schools_payload_has_posts_and_counts_but_no_school_list(client):
    body = client.get("/api/schools").json()
    assert "schools" not in body
    city = {c["key"]: c for c in body["cities"]}
    hyd = city["hyderabad"]
    assert hyd["total"] == 230 and hyd["checked"] == 100 and hyd["cbse"] == 115
    assert hyd["rr"] == {"done": 2, "n": 4, "cycle": 3, "runs": 9}
    assert city["pune"]["total"] == 21 and city["pune"]["rr"] is None and city["mumbai"]["total"] == 0
    p1 = next(p for p in body["posts"] if p["id"] == "p1")
    assert p1["district"] == "MEDCHAL MALKAJGIRI" and p1["aff_no"] == "3600007" and p1["type"] == "K-12"


# ---------- /api/schools/directory ----------
def test_directory_pages_of_100_with_openings_first(client):
    r = client.get("/api/schools/directory", params={"city": "hyderabad"}).json()
    assert r["total"] == 230 and r["pages"] == 3 and r["per_page"] == 100 and len(r["schools"]) == 100
    assert [s["id"] for s in r["schools"][:2]] == ["s0007", "s0011"]   # 2 then 1 openings in 30 days
    assert r["schools"][0]["open"] == 2 and r["schools"][2]["open"] == 0
    assert {d["name"]: d["schools"] for d in r["districts"]} == {"HYDERABAD": 76, "MEDCHAL MALKAJGIRI": 77,
                                                                 "RANGAREDDY": 77}
    last = client.get("/api/schools/directory", params={"city": "hyderabad", "page": 3}).json()
    assert len(last["schools"]) == 30 and last["page"] == 3
    seen = {s["id"] for p in (1, 2, 3) for s in client.get(
        "/api/schools/directory", params={"city": "hyderabad", "page": p}).json()["schools"]}
    assert len(seen) == 230 and "gone" not in seen


def test_directory_search_and_filters(client):
    get = lambda **p: client.get("/api/schools/directory", params=p).json()  # noqa: E731
    assert get()["total"] == 251                                   # every city, active only
    assert get(q="school 012")["total"] == 10                      # name, case-insensitive
    assert get(q="3600013")["schools"][0]["id"] == "s0013"         # CBSE affiliation number
    assert get(q="medchal", city="hyderabad")["total"] == 77       # district
    assert get(city="hyderabad", district="rangareddy")["total"] == 77
    assert get(city="hyderabad", type="International")["total"] == 23
    assert get(city="hyderabad", type="CBSE")["total"] == 115
    assert [s["id"] for s in get(q="100%")["schools"]] == ["pct"]  # % and _ are literal
    assert get(q="_")["total"] == 1
    assert client.get("/api/schools/directory", params={"city": "atlantis"}).status_code == 400
    assert client.get("/api/schools/directory", params={"type": "Boarding"}).status_code == 400


def test_directory_csv_has_every_matching_school(client):
    r = client.get("/api/schools/directory", params={"city": "hyderabad", "csv": "true"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(r.text.lstrip("﻿"))))
    assert rows[0][:2] == ["City", "School"] and len(rows) == 231


# ---------- claims ----------
def test_claims_open_mode_claim_update_release(client):
    assert client.get("/api/claims").json()["claims"] == []
    r = client.post("/api/claims", json={"post_id": "p1"})
    assert r.status_code == 200 and r.json()["claim"]["status"] == "new"
    assert r.json()["claim"]["email"] == web.LOCAL_USER["email"]
    r = client.post("/api/claims", json={"post_id": "p1", "status": "meeting", "note": "  Call Monday  "})
    assert r.json()["claim"]["status"] == "meeting" and r.json()["claim"]["note"] == "Call Monday"
    claims = client.get("/api/claims").json()
    assert claims["me"] == web.LOCAL_USER["email"] and [c["post_id"] for c in claims["claims"]] == ["p1"]
    assert client.post("/api/claims", json={"post_id": "p1", "release": True}).json()["released"] is True
    assert client.get("/api/claims").json()["claims"] == []


def test_claims_validation(client):
    assert client.post("/api/claims", json={"post_id": "nope"}).status_code == 404
    assert client.post("/api/claims", json={"post_id": "p1", "status": "maybe"}).status_code == 400
    assert client.post("/api/claims", json={}).status_code == 400
    assert client.post("/api/claims", content=b"not json", headers={"content-type": "application/json"}).status_code == 400
    long = client.post("/api/claims", json={"post_id": "p2", "note": "x" * 900}).json()["claim"]
    assert len(long["note"]) == 500


def test_claims_belong_to_the_signed_in_user(client, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setenv("ALLOWED_EMAILS", f"{REP1},{REP2}")
    assert client.get("/api/claims").status_code == 401
    assert client.post("/api/claims", json={"post_id": "p1"}).status_code == 401

    client.cookies.set(auth.COOKIE, auth.session_cookie(REP1, "Rep One"))
    c = client.post("/api/claims", json={"post_id": "p1", "status": "contacted"}).json()["claim"]
    assert (c["email"], c["name"], c["status"]) == (REP1, "Rep One", "contacted")

    client.cookies.set(auth.COOKIE, auth.session_cookie(REP2, "Rep Two"))
    for attempt in ({"post_id": "p1"}, {"post_id": "p1", "status": "won"}, {"post_id": "p1", "release": True}):
        r = client.post("/api/claims", json=attempt)
        assert r.status_code == 409 and r.json()["claim"]["name"] == "Rep One"
    body = client.get("/api/claims").json()
    assert body["me"] == REP2 and body["claims"][0]["status"] == "contacted"
    assert client.post("/api/claims", json={"post_id": "p3"}).json()["claim"]["email"] == REP2
