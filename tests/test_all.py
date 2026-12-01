import json
import os
import tempfile
from datetime import date, datetime, timedelta, timezone

import pytest

os.environ.pop("DATABASE_URL", None)
os.environ["SQLITE_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["RUN_KEY"] = "testkey"

from app import collect, db  # noqa: E402
from app.roles import canonical_url, classify, fingerprint, parse_location  # noqa: E402


@pytest.mark.parametrize("title,role", [
    ("Clinical Psychologist", "Psychologist"),
    ("Child Psychologist - Hyderabad", "Psychologist"),
    ("Counselling Psychologist (Female)", "Psychologist"),
    ("Psychotherapist", "Psychologist"),
    ("Special Educator", "Special Educator"),
    ("Special Education Teacher", "Special Educator"),
    ("Shadow Teacher for autism", "Special Educator"),
    ("SPED Teacher", "Special Educator"),
    ("Occupational Therapist", "Occupational Therapist"),
    ("Paediatric Occupational Therapy Lead", "Occupational Therapist"),
    ("Speech Therapist", "Speech Therapist"),
    ("Speech Language Pathologist", "Speech Therapist"),
    ("Speech-Language Pathologist (SLP)", "Speech Therapist"),
    ("Audiologist & Speech Therapist", "Speech Therapist"),
    ("Behaviour Therapist", "Behaviour Therapist"),
    ("Behavior Therapist", "Behaviour Therapist"),
    ("ABA Therapist", "Behaviour Therapist"),
    ("RBT - Registered Behavior Technician", "Behaviour Therapist"),
    ("BCBA", "Behaviour Therapist"),
])
def test_classify_matches(title, role):
    assert classify(title) == role


@pytest.mark.parametrize("title", [
    "Sales Executive - Psychologist Clinic", "Physiotherapist", "Software Engineer", "Psychology Teacher",
    "Telecaller for speech therapy centre", "Nurse", "", None,
])
def test_classify_rejects(title):
    assert classify(title) is None


def test_location():
    assert parse_location("Hyderabad, Telangana, India")[:3] == ("Hyderabad", "Telangana", True)
    assert parse_location("Bangalore, KA, IN")[:2] == ("Bengaluru", "Karnataka")
    assert parse_location("Gurgaon")[:2] == ("Gurugram", "Haryana")
    assert parse_location("Dubai, UAE")[2] is False
    assert parse_location("London, UK")[2] is False
    assert parse_location("")[2] is True
    assert parse_location("Remote, India")[3] is True
    assert parse_location("Mumbai, Maharashtra")[2] is True
    assert parse_location("Navi Mumbai, Maharashtra, India")[:2] == ("Navi Mumbai", "Maharashtra")
    assert parse_location("CH, India")[:2] == ("", "Chandigarh")
    assert parse_location("UL, India")[:2] == ("", "Uttarakhand")
    assert parse_location("New Delhi(Civil Lines), India")[:2] == ("Delhi", "Delhi")
    assert parse_location("Atlanta, GA")[2] is True and parse_location("Atlanta, GA")[1] == ""
    assert parse_location("Panaji, GA, India")[:2] == ("Panaji", "Goa")
    assert parse_location("Chennai(Perambur), India")[:2] == ("Chennai", "Tamil Nadu")
    assert parse_location("Greater Bengaluru Area, India")[:2] == ("Bengaluru", "Karnataka")
    assert parse_location("Kukatpalli, Telangana, India")[:2] == ("Hyderabad", "Telangana")
    assert parse_location("Gachibowli, Hyderabad, Telangana")[:2] == ("Hyderabad", "Telangana")
    assert parse_location("New Delhi, Delhi, India")[:2] == ("Delhi", "Delhi")
    assert parse_location("Adoor, Kerala, India")[:2] == ("Adoor", "Kerala")


def test_renormalise_fixes_saved_rows():
    reset_db()
    now = datetime.now(timezone.utc)
    with db.engine.begin() as c:
        c.execute(db.jobs.insert().values(id="x1", role="Psychologist", title="Psychologist", url="u", sources="[]",
                                          location_raw="CH, India", city="CH", state=None, first_seen=now, last_seen=now))
    assert collect.renormalise() == 1
    with db.engine.connect() as c:
        r = c.execute(db.jobs.select()).mappings().first()
    assert (r["city"], r["state"]) == (None, "Chandigarh")


def test_url_and_fingerprint():
    a = canonical_url("https://in.linkedin.com/jobs/view/123/?trk=abc&refId=x")
    b = canonical_url("https://www.linkedin.com/jobs/view/123")
    assert a == b
    assert canonical_url("https://in.indeed.com/viewjob?jk=abc&from=serp") == "https://in.indeed.com/viewjob?jk=abc"
    assert fingerprint("Speech Therapist", "Foo Pvt Ltd", "Pune") == fingerprint("speech  therapist", "Foo", "PUNE")


def raw(title, company, loc, url, posted=None, **kw):
    return {"title": title, "company": company, "location": loc, "job_url": url,
            "date_posted": posted or date.today(), **kw}


def fake_fetch_factory(data, fail=()):
    calls = []

    def fetch(site, term, hours):
        calls.append((site, term, hours))
        if site in fail:
            raise RuntimeError("blocked 429")
        return data.get((site, term), [])
    return fetch, calls


def reset_db():
    db.meta.drop_all(db.engine)
    db.init()


def test_run_merges_and_tracks_sources():
    reset_db()
    data = {
        ("indeed", "psychologist"): [
            raw("Clinical Psychologist", "Mind Clinic", "Hyderabad, Telangana", "https://in.indeed.com/viewjob?jk=1",
                min_amount=400000, max_amount=600000, interval="yearly", currency="INR"),
            raw("Sales Manager", "X", "Pune", "https://in.indeed.com/viewjob?jk=2"),
            raw("Clinical Psychologist", "Abroad Co", "Dubai, UAE", "https://in.indeed.com/viewjob?jk=3"),
        ],
        ("naukri", "psychologist"): [
            raw("Clinical Psychologist", "Mind Clinic Pvt Ltd", "Hyderabad", "https://www.naukri.com/job-1?src=x"),
        ],
        ("linkedin", "speech therapist"): [
            raw("Speech Therapist", "Talk Centre", "Pune, Maharashtra, India", "https://in.linkedin.com/jobs/view/9?trk=a"),
            raw("Speech Therapist", "Talk Centre", "Pune, Maharashtra, India", "https://www.linkedin.com/jobs/view/9"),
        ],
    }
    fetch, calls = fake_fetch_factory(data)
    s = collect.run(fetch=fetch, pause=lambda _: None)
    assert s["backfill"] is True and s["new"] == 2
    assert all(h == collect.BACKFILL_HOURS for _, _, h in calls)
    with db.engine.connect() as c:
        rows = {r["role"]: r for r in c.execute(db.jobs.select()).mappings()}
    psy = rows["Psychologist"]
    assert {x["site"] for x in json.loads(psy["sources"])} == {"indeed", "naukri"}
    assert psy["salary_min"] == 400000 and psy["state"] == "Telangana"
    assert len(json.loads(rows["Speech Therapist"]["sources"])) == 1

    # Second night: one repeat, one new. Not a backfill now.
    data2 = {("indeed", "psychologist"): [raw("Clinical Psychologist", "Mind Clinic", "Hyderabad, Telangana",
                                              "https://in.indeed.com/viewjob?jk=1")],
             ("indeed", "behaviour therapist"): [raw("ABA Therapist", "Spectrum", "Chennai", "https://in.indeed.com/viewjob?jk=7")]}
    fetch2, calls2 = fake_fetch_factory(data2)
    s2 = collect.run(fetch=fetch2, pause=lambda _: None)
    assert s2["backfill"] is False and s2["new"] == 1 and s2["seen_again"] == 1
    assert all(h == collect.NIGHTLY_HOURS for _, _, h in calls2)
    assert s2["status"] == "partial"  # linkedin/naukri found nothing


def test_failing_site_is_retried_and_partial():
    reset_db()
    data = {("indeed", "psychologist"): [raw("Psychologist", "A", "Pune", "https://in.indeed.com/viewjob?jk=p")],
            ("linkedin", "psychologist"): [raw("Psychologist", "B", "Pune", "https://linkedin.com/jobs/view/1")]}
    fetch, calls = fake_fetch_factory(data, fail=("naukri",))
    s = collect.run(fetch=fetch, pause=lambda _: None)
    assert s["status"] == "partial" and s["new"] == 2
    assert len([c for c in calls if c[0] == "naukri"]) == 6 * collect.ATTEMPTS


def test_all_sites_fail_marks_failed():
    reset_db()
    fetch, _ = fake_fetch_factory({}, fail=tuple(collect.SITES))
    s = collect.run(fetch=fetch, pause=lambda _: None)
    assert s["status"] == "failed" and s["new"] == 0


def test_stale_run_is_cleared_and_fresh_run_blocks():
    reset_db()
    now = datetime.now(timezone.utc)
    with db.engine.begin() as c:
        c.execute(db.runs.insert().values(started_at=now - timedelta(minutes=10), status="running"))
    fetch, calls = fake_fetch_factory({})
    assert collect.run(fetch=fetch, pause=lambda _: None) == {"skipped": True}
    assert calls == []
    with db.engine.begin() as c:
        c.execute(db.runs.update().values(started_at=now - timedelta(hours=5)))
    s = collect.run(fetch=fetch, pause=lambda _: None)
    assert "run_id" in s


def test_web_api():
    reset_db()
    data = {("indeed", "occupational therapist"): [raw("Occupational Therapist", "OT Hub", "Kochi", "https://in.indeed.com/viewjob?jk=ot")]}
    fetch, _ = fake_fetch_factory(data)
    collect.run(fetch=fetch, pause=lambda _: None)
    from fastapi.testclient import TestClient
    from app import web
    web._cache["body"] = None
    with TestClient(web.app) as client:
        r = client.get("/api/jobs")
        assert r.status_code == 200
        body = r.json()
        assert body["jobs"][0]["role"] == "Occupational Therapist"
        assert body["jobs"][0]["state"] == "Kerala"
        assert body["latest_run"]["stats"]["indeed"]["kept"] == 1
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/healthz").json() == {"ok": True}
        assert client.post("/api/run?key=wrong").status_code == 403
