"""Universities + colleges vertical: the ``looks_like_university`` filter, the seed-list sync
(app/institutions.py), segment tagging in a city run, and the segment-aware web endpoints."""
import json
import os
import tempfile
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

os.environ.pop("DATABASE_URL", None)
os.environ.setdefault("SQLITE_PATH", os.path.join(tempfile.mkdtemp(), "uni.db"))
os.environ["LEAD_ALERTS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import db, institutions, roles, schools, web  # noqa: E402

UTC = timezone.utc


# ---------- the name filter ----------
@pytest.mark.parametrize("name", [
    "University of Hyderabad", "Osmania University", "Christ University",
    "Indian Institute of Technology Madras", "IIT Delhi", "IIM Bangalore",
    "RV College of Engineering", "Loyola College", "Fergusson College",
    "Symbiosis Institute of Management", "Vishwakarma Institute of Technology",
    "Government Polytechnic", "Gandhi Medical College",
])
def test_looks_like_university_true(name):
    assert roles.looks_like_university(name) is True


@pytest.mark.parametrize("name", [
    "Delhi Public School", "Greenwood High International School", "Oakridge World School",
    "Bright Future Coaching", "Narayana Tutorials", "ABC Recruitment Consultants",
    "Little Scholars Preschool", "", None,
])
def test_looks_like_university_false(name):
    assert roles.looks_like_university(name) is False


# ---------- seed-list sync ----------
@pytest.fixture
def uni_csv(tmp_path, monkeypatch):
    csv = tmp_path / "universities.csv"
    monkeypatch.setattr(institutions, "DATA", csv)
    return csv


def _fresh_db():
    db.meta.drop_all(db.engine)
    with db.engine.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS schools"))
        c.execute(text("DROP TABLE IF EXISTS school_posts"))
    db.init()


def test_sync_list_inserts_universities_and_colleges(uni_csv):
    _fresh_db()
    uni_csv.write_text("city,name,area,type,website\n"
                       "pune,Example University,Kothrud,University,https://eu.ac.in\n"
                       "pune,Example College,Camp,College,https://ec.ac.in\n", encoding="utf-8")
    st = institutions.sync_list("pune")
    assert st == {"listed": 2, "added": 2, "updated": 0, "deactivated": 0}
    with db.engine.connect() as c:
        rows = {r["name"]: r for r in c.execute(select(db.schools).where(db.schools.c.city == "pune")).mappings()}
    assert set(rows) == {"Example University", "Example College"}
    assert all(r["segment"] == "university" and r["source"] == "list" and r["active"] for r in rows.values())
    assert rows["Example University"]["type"] == "University"
    assert rows["Example College"]["type"] == "College"


def test_sync_list_updates_website_and_deactivates_removed(uni_csv):
    _fresh_db()
    uni_csv.write_text("city,name,area,type,website\n"
                       "pune,Example University,Kothrud,University,https://old.ac.in\n"
                       "pune,Gone University,Camp,University,https://gone.ac.in\n", encoding="utf-8")
    institutions.sync_list("pune")
    uid = institutions._uid("pune", "Example University")
    with db.engine.begin() as c:
        c.execute(db.schools.update().where(db.schools.c.id == uid).values(discovered_at=datetime.now(UTC)))

    # drop "Gone University", point "Example University" at a new site
    uni_csv.write_text("city,name,area,type,website\n"
                       "pune,Example University,Kothrud,University,https://new.ac.in\n", encoding="utf-8")
    st = institutions.sync_list("pune")
    assert st["deactivated"] == 1 and st["updated"] == 1 and st["added"] == 0
    with db.engine.connect() as c:
        ex = c.execute(select(db.schools).where(db.schools.c.id == uid)).mappings().first()
        gone = c.execute(select(db.schools).where(
            db.schools.c.name == "Gone University")).mappings().first()
    assert ex["website"] == "https://new.ac.in" and ex["discovered_at"] is None  # changed site: discover again
    assert gone["active"] is False


def test_sync_list_leaves_school_rows_untouched(uni_csv):
    _fresh_db()
    with db.engine.begin() as c:
        c.execute(db.schools.insert().values(id="sch1", city="pune", name="A School", type="K-12",
                                              active=True, source="list", segment="school"))
    uni_csv.write_text("city,name,area,type,website\n"
                       "pune,Example University,Kothrud,University,https://eu.ac.in\n", encoding="utf-8")
    institutions.sync_list("pune")
    with db.engine.connect() as c:
        sch = c.execute(select(db.schools).where(db.schools.c.id == "sch1")).mappings().first()
    assert sch["active"] is True and sch["segment"] == "school"  # not deactivated by the university sync


def test_uid_is_stable_and_distinct_from_school_id():
    a = institutions._uid("pune", "Example University")
    assert a == institutions._uid("pune", "example   university")  # normalised by school_key
    assert a != schools._sid("pune", "Example University")          # universities never collide with schools


# ---------- segment tagging in a run ----------
def test_run_tags_board_university_employer_as_university(monkeypatch, tmp_path):
    _fresh_db()
    monkeypatch.setattr(schools, "DATA", tmp_path / "none.csv")
    (tmp_path / "none.csv").write_text("city,name,area,type,website\n", encoding="utf-8")
    monkeypatch.setattr(institutions, "DATA", tmp_path / "none-uni.csv")
    (tmp_path / "none-uni.csv").write_text("city,name,area,type,website\n", encoding="utf-8")

    def board(site, term, hours, location):
        if site == "indeed" and term == "psychologist":
            return [{"title": "Campus Psychologist", "company": "Symbiosis International University",
                     "location": "Pune, MH, India", "job_url": "https://in.indeed.com/viewjob?jk=u1",
                     "date_posted": date.today()}]
        return []

    class Http404:
        def __init__(self): self.calls = []
        def get(self, url, params=None, headers=None, **kw):
            self.calls.append((url, params)); return _R(url)

    s = schools.run("pune", http=Http404(), board=board, pause=lambda _: None, cbse_refresh=False)
    with db.engine.connect() as c:
        posts = list(c.execute(select(db.school_posts)).mappings())
    uni = [p for p in posts if p["school_name"] == "Symbiosis International University"]
    assert uni and uni[0]["segment"] == "university"
    assert s["boards"]  # the board step ran


class _R:
    def __init__(self, url): self.status_code, self.text, self.url, self._js = 404, "", url, None
    def json(self): raise ValueError("no json")


# ---------- segment-aware endpoints ----------
@pytest.fixture
def client(monkeypatch):
    for v in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "AUTH_REQUIRED", "RAILWAY_ENVIRONMENT", "ALLOWED_EMAILS"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("LEAD_ALERTS", "0")
    _fresh_db()
    web._cache["schools"] = None
    now = datetime.now(UTC)
    with db.engine.begin() as c:
        c.execute(db.schools.insert().values(id="s1", city="pune", name="A School", area="Baner",
                  district="PUNE", type="K-12", active=True, source="cbse", segment="school",
                  website="https://a.edu.in", discovered_at=now))
        c.execute(db.schools.insert().values(id="u1", city="pune", name="Example University", area="Kothrud",
                  district="PUNE", type="University", active=True, source="list", segment="university",
                  website="https://eu.ac.in", discovered_at=now,
                  phone=json.dumps(["+91 98765 43210"]), email=json.dumps(["jobs@eu.ac.in"]),
                  contact_source="website"))
        c.execute(db.schools.insert().values(id="c1", city="pune", name="Example College", area="Camp",
                  district="PUNE", type="College", active=True, source="list", segment="university"))
        c.execute(db.school_posts.insert().values(id="p1", city="pune", segment="university", school_id="u1",
                  school_name="Example University", role="Psychologist", title="Campus Counsellor",
                  url="https://jobs/p1", source="job_board",
                  sources=json.dumps([{"site": "naukri", "url": "https://jobs/p1"}]),
                  first_seen=now - timedelta(days=1), last_seen=now))
    with TestClient(web.app, base_url="https://leads.test") as c:
        yield c


def test_directory_segment_filters(client):
    uni = client.get("/api/schools/directory?segment=university&city=pune").json()
    names = {s["name"] for s in uni["schools"]}
    assert names == {"Example University", "Example College"}
    sch = client.get("/api/schools/directory?segment=school&city=pune").json()
    assert {s["name"] for s in sch["schools"]} == {"A School"}


def test_directory_type_filter_within_universities(client):
    body = client.get("/api/schools/directory?segment=university&type=College").json()
    assert {s["name"] for s in body["schools"]} == {"Example College"}


def test_contacts_segment_filter(client):
    body = client.get("/api/contacts?segment=university&have=phone").json()
    assert body["total"] == 1 and body["schools"][0]["name"] == "Example University"


def test_schools_payload_has_per_city_university_counts(client):
    body = client.get("/api/schools").json()
    pune = next(c for c in body["cities"] if c["key"] == "pune")
    assert pune["total"] == 1                 # one school in the default (school) counts
    assert pune["uni"]["total"] == 2          # university + college
    assert any(p["segment"] == "university" for p in body["posts"])
