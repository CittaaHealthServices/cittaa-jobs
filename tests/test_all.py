import json
import os
import tempfile
from datetime import date, datetime, timedelta, timezone

import pytest

os.environ.pop("DATABASE_URL", None)
os.environ["SQLITE_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["RUN_KEY"] = "testkey"

from app import collect, db  # noqa: E402
from app.roles import canonical_url, classify, fingerprint, is_sales_counsellor, parse_location  # noqa: E402


@pytest.mark.parametrize("title,role", [
    ("Clinical Psychologist", "Psychologist"),
    ("Child Psychologist - Hyderabad", "Psychologist"),
    ("Counselling Psychologist (Female)", "Psychologist"),
    ("Psychotherapist", "Psychologist"),
    ("School Counsellor", "Psychologist"),
    ("Social Emotional Counsellor (Grade 9-12)", "Psychologist"),
    ("Guidance Counselor", "Psychologist"),
    ("Counselling Psychologist", "Psychologist"),
    ("Wellbeing Counsellor", "Psychologist"),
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
    "Sales Executive - Psychologist Clinic", "Physiotherapist", "Software Engineer",
    "Telecaller for speech therapy centre", "Nurse", "", None,
    "Admission Counsellor", "Career Counselor", "Academic Counsellor", "Sales Counsellor", "Education Counsellor",
])
def test_classify_rejects(title):
    assert classify(title) is None


# A university/EdTech "Counsellor" that is really inside-sales / admissions, not the wellbeing role.
_SALES_COUNSELLOR_JD = (
    "Handle inbound and outbound calls with prospective learners. Explain the programme, curriculum, fee and "
    "admission process. Drive leads from enquiry to application and enrolment. 1-4 years in EdTech / Education "
    "sales. Strong experience in inside sales and counselling. Role: Telesales. Department: Sales & Business "
    "Development. Role Category: Retail & B2C Sales.")
_WELLBEING_COUNSELLOR_JD = (
    "Provide individual and group counselling to students. Support social-emotional wellbeing and mental health, "
    "run life-skills sessions, and liaise with parents and teachers. Master's in Psychology / Counselling.")


@pytest.mark.parametrize("title,desc,flagged", [
    ("Counsellor", _SALES_COUNSELLOR_JD, True),               # the Ahmedabad University telesales example
    ("Counsellor", "Admission counsellor, achieve enrolment targets, EdTech", True),
    ("Counsellor", _WELLBEING_COUNSELLOR_JD, False),          # a genuine school wellbeing counsellor
    ("School Counsellor", _SALES_COUNSELLOR_JD, False),       # explicit wellbeing title: never dropped
    ("Wellbeing Counsellor", _SALES_COUNSELLOR_JD, False),
    ("Counselling Psychologist", _SALES_COUNSELLOR_JD, False),
    ("Special Educator", _SALES_COUNSELLOR_JD, False),        # not a counsellor title at all
    ("Counsellor", None, False),                              # no description -> keep
])
def test_is_sales_counsellor(title, desc, flagged):
    assert is_sales_counsellor(title, desc) is flagged


def test_normalise_drops_sales_counsellor_keeps_wellbeing():
    base = {"location": "Ahmedabad, Gujarat, India", "job_url": "https://www.naukri.com/job-123",
            "company": "Ahmedabad University", "date_posted": date.today()}
    sales = collect.normalise({**base, "title": "Counsellor", "description": _SALES_COUNSELLOR_JD}, "naukri")
    assert sales is None
    good = collect.normalise({**base, "title": "Counsellor", "description": _WELLBEING_COUNSELLOR_JD}, "naukri")
    assert good and good["role"] == "Psychologist"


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
    assert len([c for c in calls if c[0] == "naukri"]) == sum(len(r["terms"]) for r in collect.ROLES.values()) * collect.ATTEMPTS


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


# ---------- sign-in ----------
@pytest.fixture
def client(monkeypatch):
    reset_db()
    from fastapi.testclient import TestClient
    from app import auth, web
    auth._secret_cache = None
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    monkeypatch.setenv("PUBLIC_URL", "https://jobs.test")
    web._cache["body"] = None
    with TestClient(web.app, base_url="https://jobs.test") as c:
        yield c, auth, monkeypatch


def _google(auth, monkeypatch, email, verified=True):
    monkeypatch.setattr(auth, "_post_form", lambda url, data: {"access_token": "at"} if data["code"] == "good" else {})
    monkeypatch.setattr(auth, "_get_json", lambda url, tok: {"email": email, "email_verified": verified, "name": "Test Person"})


def _start(c, nxt="/"):
    r = c.get("/auth/google", params={"next": nxt}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://accounts.google.com/")
    loc = r.headers["location"]
    assert "hd=cittaa.in" in loc and "redirect_uri=https%3A%2F%2Fjobs.test%2Fauth%2Fgoogle%2Fcallback" in loc
    from urllib.parse import parse_qs, urlsplit
    return parse_qs(urlsplit(loc).query)["state"][0]


def test_everything_needs_sign_in(client):
    c, auth, mp = client
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")
    assert c.get("/api/jobs").status_code == 401
    assert c.get("/login").status_code == 200
    assert c.get("/healthz").status_code == 200
    assert c.get("/static/login.html").status_code == 200
    assert c.post("/api/run?key=wrong").status_code == 403  # still guarded by its own key


def test_cittaa_account_signs_in_and_out(client):
    c, auth, mp = client
    _google(auth, mp, "Sairam@cittaa.in")
    state = _start(c, "/?x=1")
    r = c.get("/auth/google/callback", params={"code": "good", "state": state}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?x=1"
    assert auth.COOKIE in r.cookies or auth.COOKIE in c.cookies
    assert c.get("/api/jobs").status_code == 200
    assert c.get("/api/me").json()["email"] == "sairam@cittaa.in"
    assert c.get("/", follow_redirects=False).status_code == 200
    c.get("/logout", follow_redirects=False)
    c.cookies.clear()
    assert c.get("/api/jobs").status_code == 401


def test_other_domains_and_bad_states_refused(client):
    c, auth, mp = client
    _google(auth, mp, "someone@gmail.com")
    state = _start(c)
    r = c.get("/auth/google/callback", params={"code": "good", "state": state}, follow_redirects=False)
    assert "/login?error=" in r.headers["location"] and "access" in r.headers["location"]
    assert c.get("/api/jobs").status_code == 401

    _google(auth, mp, "notonlist@cittaa.in")  # right domain, not on the team list
    state = _start(c)
    r = c.get("/auth/google/callback", params={"code": "good", "state": state}, follow_redirects=False)
    assert "/login?error=" in r.headers["location"]
    assert c.get("/api/jobs").status_code == 401

    _google(auth, mp, "someone@cittaa.in", verified=False)
    state = _start(c)
    r = c.get("/auth/google/callback", params={"code": "good", "state": state}, follow_redirects=False)
    assert "error=" in r.headers["location"]

    _google(auth, mp, "someone@cittaa.in")
    _start(c)
    r = c.get("/auth/google/callback", params={"code": "good", "state": "forged"}, follow_redirects=False)
    assert "error=" in r.headers["location"]
    assert c.get("/api/jobs").status_code == 401

    c.cookies.set(auth.COOKIE, "eyJlbWFpbCI6ImFAY2l0dGFhLmluIiwiZXhwIjo5OTk5OTk5OTk5fQ.forged")
    assert c.get("/api/jobs").status_code == 401


def test_session_helpers():
    from app import auth
    auth._secret_cache = None
    db.init()
    tok = auth.session_cookie("a@cittaa.in", "A")
    assert auth.unsign(tok)["email"] == "a@cittaa.in"
    assert auth.unsign(tok[:-2] + "xx") is None
    expired = auth.sign({"email": "a@cittaa.in", "exp": 1})
    assert auth.unsign(expired) is None
    assert auth.safe_next("//evil.com") == "/" and auth.safe_next("https://evil.com") == "/"
    assert auth.safe_next("/x?y=1") == "/x?y=1"


def test_site_open_when_google_not_set_up(monkeypatch):
    reset_db()
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    from fastapi.testclient import TestClient
    from app import web
    with TestClient(web.app) as c:
        assert c.get("/api/jobs").status_code == 200


@pytest.mark.parametrize("title", [
    "Visa Counsellor", "Study Abroad Counsellor", "Travel Counsellor", "Fitness Counsellor", "Diet Counsellor",
    "Beauty Counsellor", "Insurance Counsellor", "Real Estate Counsellor", "Credit Counsellor", "Customer Counsellor",
    "Patient Counsellor", "IVF Counsellor", "Genetic Counsellor", "HIV Counsellor", "De-addiction Counsellor",
    "Marriage Counsellor", "Enrollment Counsellor", "Behavioural Analyst - Fraud Risk", "Behavioral Analyst (Credit Risk)",
])
def test_classify_rejects_non_school_roles(title):
    assert classify(title) is None


@pytest.mark.parametrize("title,role", [
    ("PGT Psychology", "Psychologist"), ("Psychology Teacher", "Psychologist"),
    ("Remedial Teacher", "Special Educator"), ("Learning Support Teacher", "Special Educator"),
    ("Inclusion Coordinator", "Special Educator"), ("Special Education Coordinator", "Special Educator"),
    ("SENCO", "Special Educator"), ("Occupational Therapy Intern", "Occupational Therapist"),
    ("Behaviour Analyst (BCBA)", "Behaviour Therapist"),
])
def test_classify_new_school_roles(title, role):
    assert classify(title) == role


def test_plain_counsellor_needs_school_or_wellbeing_jd():
    from app.roles import is_school_counsellor
    assert is_school_counsellor("Counsellor", None, "Delhi Public School")
    assert not is_school_counsellor("Counsellor", None, "ABC Placements")
    assert is_school_counsellor("Counsellor", "Individual and group counselling for students; socio-emotional support", "XYZ Consultants")
    assert not is_school_counsellor("Counsellor", "Handle parent enquiries and the admission process", "Oakridge International School")
    assert is_school_counsellor("School Counsellor", "Handle parent enquiries", "ABC Placements")
