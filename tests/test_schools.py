import json
import os
import tempfile
from datetime import date, datetime, timedelta, timezone

import pytest

os.environ.pop("DATABASE_URL", None)
os.environ.setdefault("SQLITE_PATH", os.path.join(tempfile.mkdtemp(), "t.db"))

from app import db, schools  # noqa: E402


class Resp:
    def __init__(self, status=200, text="", url="", js=None):
        self.status_code, self.text, self.url, self._js = status, text, url, js

    def json(self):
        if self._js is None:
            raise ValueError("no json")
        return self._js


NOW_TS = int(datetime.now(timezone.utc).timestamp())


class FakeHttp:
    """Serves made-up school sites, search results and Instagram profiles."""

    def __init__(self, ig_block=False):
        self.calls, self.ig_block = [], ig_block

    def get(self, url, params=None, headers=None, **kw):
        self.calls.append((url, params))
        if "duckduckgo" in url:
            q = params["q"]
            if "site:instagram.com" in q:
                return Resp(text='<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.instagram.com%2Fsearched_ig%2F">x</a>')
            return Resp(text='<a class="result__a" href="https://www.justdial.com/x">jd</a>'
                             '<a class="result__a" href="https://found-school.edu.in/">site</a>')
        if url == "https://found-school.edu.in":
            return Resp(text='<a href="/about">About</a><a href="https://instagram.com/found_ig/">IG</a>'
                             '<a href="/careers">Careers</a>', url="https://found-school.edu.in/")
        if url == "https://found-school.edu.in/careers":
            return Resp(text="<h2>Current openings</h2><ul><li>Special Educator (Primary) – apply by 20 Dec</li>"
                             "<li>Mathematics Teacher</li><li><a href='/jobs/7'>School Counselling Psychologist</a></li></ul>"
                             "<p>Send your CV to hr@found-school.edu.in</p>", url=url)
        if url == "https://listed.org":
            return Resp(text='<a href="/join-us">Work with us</a>', url="https://listed.org/")
        if url == "https://listed.org/join-us":
            return Resp(text="<p>No openings right now.</p>", url=url)
        if "instagram.com/api" in url:
            if self.ig_block:
                return Resp(status=401, url=url)
            u = params["username"]
            posts = [
                {"node": {"shortcode": u + "AAA", "taken_at_timestamp": NOW_TS - 86400,
                          "edge_media_to_caption": {"edges": [{"node": {"text": "We are hiring! Occupational Therapist and Speech Therapist. Send your resume."}}]}}},
                {"node": {"shortcode": u + "BBB", "taken_at_timestamp": NOW_TS - 86400,
                          "edge_media_to_caption": {"edges": [{"node": {"text": "Annual day with our speech therapist guests"}}]}}},
                {"node": {"shortcode": u + "OLD", "taken_at_timestamp": NOW_TS - 200 * 86400,
                          "edge_media_to_caption": {"edges": [{"node": {"text": "Hiring Psychologist"}}]}}},
            ]
            return Resp(js={"data": {"user": {"username": u, "edge_owner_to_timeline_media": {"edges": posts}}}}, url=url)
        return Resp(status=404, url=url)


def fake_board(site, term, hours, location):
    if site == "indeed" and term == "psychologist":
        return [
            {"title": "School Psychologist", "company": "Listed School Pune", "location": "Pune, MH, India",
             "job_url": "https://in.indeed.com/viewjob?jk=1", "date_posted": date.today()},
            {"title": "Clinical Psychologist", "company": "Mind Clinic", "location": "Pune, MH, India",
             "job_url": "https://in.indeed.com/viewjob?jk=2", "date_posted": date.today()},
            {"title": "Psychologist", "company": "Sunrise International School", "location": "Mumbai, MH, India",
             "job_url": "https://in.indeed.com/viewjob?jk=3", "date_posted": date.today()},
            {"title": "Counselling Psychologist", "company": "Hillview Public School", "location": "Hinjewadi, Pune, MH, India",
             "job_url": "https://in.indeed.com/viewjob?jk=4", "date_posted": date.today()},
            {"title": "Psychologist", "company": "Kidzee Preschool", "location": "Pune, MH, India",
             "job_url": "https://in.indeed.com/viewjob?jk=5", "date_posted": date.today()},
        ]
    return []


@pytest.fixture
def fresh(monkeypatch, tmp_path):
    db.meta.drop_all(db.engine)
    db.init()
    csv = tmp_path / "s.csv"
    csv.write_text("city,name,area,type,website\n"
                   "pune,Found School,Baner,K-12,\n"
                   "pune,Listed School Pune,Camp,International,listed.org\n"
                   "mumbai,Other City School,Juhu,K-12,\n")
    monkeypatch.setattr(schools, "DATA", csv)


def test_first_run_discovers_and_collects(fresh, monkeypatch):
    monkeypatch.setenv("INSTAGRAM", "on")
    http = FakeHttp()
    s = schools.run("pune", http=http, board=fake_board, pause=lambda _: None)
    assert s["status"] in ("ok", "partial")
    with db.engine.connect() as c:
        sch = {r["name"]: r for r in c.execute(db.schools.select()).mappings()}
        posts = list(c.execute(db.school_posts.select()).mappings())
    assert set(sch) == {"Found School", "Listed School Pune"}  # only this city's schools
    f = sch["Found School"]
    assert f["website"] == "found-school.edu.in" and f["instagram"] == "found_ig"
    assert json.loads(f["careers_urls"]) == ["https://found-school.edu.in/careers"]
    assert sch["Listed School Pune"]["instagram"] == "searched_ig"  # not on its site, found by search
    by = {(p["source"], p["role"], p["school_name"]) for p in posts}
    assert ("careers", "Special Educator", "Found School") in by
    assert ("careers", "Psychologist", "Found School") in by
    assert ("instagram", "Occupational Therapist", "Found School") in by
    assert ("instagram", "Speech Therapist", "Found School") in by
    assert ("job_board", "Psychologist", "Listed School Pune") in by          # matched to the list
    assert ("job_board", "Psychologist", "Hillview Public School") in by      # school-like employer in Pune
    names = {p["school_name"] for p in posts}
    assert not names & {"Mind Clinic", "Sunrise International School", "Kidzee Preschool"}
    careers_link = [p for p in posts if p["source"] == "careers" and p["role"] == "Psychologist"][0]
    assert careers_link["url"] == "https://found-school.edu.in/jobs/7"
    assert not any("BBB" in p["url"] or "OLD" in p["url"] for p in posts)    # not a hiring post / too old

    # Second night: nothing new, no rediscovery, posts seen again.
    http2 = FakeHttp()
    s2 = schools.run("pune", http=http2, board=fake_board, pause=lambda _: None)
    assert s2["new"] == 0 and s2["discovery"]["checked"] == 0  # both schools have websites now
    assert not any("duckduckgo" in u for u, _ in http2.calls)


def test_instagram_block_stops_politely(fresh, monkeypatch):
    monkeypatch.setenv("INSTAGRAM", "on")
    http = FakeHttp(ig_block=True)
    s = schools.run("pune", http=http, board=fake_board, pause=lambda _: None)
    assert s["instagram"]["blocked"] and s["status"] == "partial"
    assert sum(1 for u, _ in http.calls if "instagram.com/api" in u) == 1  # stops after the first refusal
    with db.engine.connect() as c:
        assert any(p["source"] == "careers" for p in c.execute(db.school_posts.select()).mappings())


def test_school_detection():
    from app.roles import looks_like_school
    assert looks_like_school("Delhi Public School, Gurugram")
    assert looks_like_school("Chinmaya Vidyalaya")
    assert not looks_like_school("EuroKids Preschool")
    assert not looks_like_school("ABC Placement Consultants (for schools)")
    assert not looks_like_school(None)


def test_real_list_is_well_formed():
    import csv
    from pathlib import Path
    from app.roles import CITIES
    rows = list(csv.DictReader((Path(__file__).parent.parent / "data" / "schools.csv").open(encoding="utf-8")))
    assert {r["city"] for r in rows} == set(CITIES)
    assert all(r["name"] and r["type"] in ("K-12", "International", "Special") for r in rows)
    assert len({(r["city"], r["name"].lower()) for r in rows}) == len(rows)


def test_wikidata_website(fresh):
    class WikiHttp(FakeHttp):
        def get(self, url, params=None, headers=None, **kw):
            if "wikipedia.org" in url and params.get("list") == "search":
                return Resp(js={"query": {"search": [{"title": "Unrelated Place"}, {"title": "Found School (Pune)"}]}}, url=url)
            if "wikipedia.org" in url:
                return Resp(js={"query": {"pages": {"1": {"pageprops": {"wikibase_item": "Q1"}}}}}, url=url)
            if "wikidata.org" in url:
                return Resp(js={"claims": {"P856": [{"mainsnak": {"datavalue": {"value": "https://found-school.edu.in"}}}]}}, url=url)
            return super().get(url, params=params, headers=headers, **kw)
    http = WikiHttp()
    schools.run("pune", http=http, board=fake_board, pause=lambda _: None)
    with db.engine.connect() as c:
        f = c.execute(db.schools.select().where(db.schools.c.name == "Found School")).mappings().first()
    assert f["website"] == "https://found-school.edu.in" and f["instagram"] == "found_ig"
    assert not any("duckduckgo" in u and "official website" in (p or {}).get("q", "") and "Found School" in (p or {}).get("q", "")
                   for u, p in http.calls)


def test_careers_page_gives_one_post_per_role_and_shared_sites_merge(fresh, tmp_path, monkeypatch):
    csv = tmp_path / "s2.csv"
    csv.write_text("city,name,area,type,website\n"
                   "pune,Gateway Pune,Baner,Special,gw.org\n"
                   "pune,Gateway Pune Junior,Baner,Special,gw.org\n")
    monkeypatch.setattr(schools, "DATA", csv)

    class GwHttp(FakeHttp):
        def get(self, url, params=None, headers=None, **kw):
            if url == "https://gw.org":
                return Resp(text='<a href="/careers">Careers</a>', url="https://gw.org/")
            if url == "https://gw.org/careers":
                return Resp(url=url, text="<h3>Speech and Language Therapist</h3>"
                            "<p>Job Description: At Gateway, speech and language therapists work with children...</p>"
                            "<p>Positions: Subject Teachers, Special Educators, Speech Therapists, Occupational Therapists</p>")
            return super().get(url, params=params, headers=headers, **kw)

    schools.run("pune", http=GwHttp(), board=lambda *a: [], pause=lambda _: None)
    with db.engine.connect() as c:
        posts = [p for p in c.execute(db.school_posts.select()).mappings() if p["source"] == "careers"]
    by_role = {}
    for p in posts:
        by_role.setdefault(p["role"], []).append(p)
    assert set(by_role) == {"Speech Therapist", "Special Educator", "Occupational Therapist"}
    assert all(len(v) == 1 for v in by_role.values())                  # one card per role
    st = by_role["Speech Therapist"][0]
    assert st["title"] == "Speech and Language Therapist"               # the heading, not the paragraph
    assert st["school_name"] == "Gateway Pune / Gateway Pune Junior"    # shared site shown once


def test_instagram_off_by_default(fresh, monkeypatch):
    monkeypatch.delenv("INSTAGRAM", raising=False)
    http = FakeHttp()
    s = schools.run("pune", http=http, board=fake_board, pause=lambda _: None)
    assert not any("instagram.com/api" in u for u, _ in http.calls)
    assert s["instagram"]["enabled"] is False and not s["instagram"]["blocked"]


def test_repeat_vacancies_bios_and_student_career_pages(fresh, tmp_path, monkeypatch):
    csv = tmp_path / "s3.csv"
    csv.write_text("city,name,area,type,website\ndelhi,DPS Test,Mathura Road,K-12,dps.test\n")
    monkeypatch.setattr(schools, "DATA", csv)

    class DpsHttp(FakeHttp):
        def get(self, url, params=None, headers=None, **kw):
            if url == "https://dps.test":
                return Resp(url="https://dps.test/", text='<a href="/vacancy.php">Vacancy</a>'
                            '<a href="/career-placements.php">Careers</a><a href="/career-counselling.php">Career Counselling</a>'
                            '<a href="/team">Join our team</a>')
            if url in ("https://dps.test/vacancy.php", "https://dps.test/career-placements.php"):
                return Resp(url=url, text="<h3>Senior School Special Educator</h3>")
            if url == "https://dps.test/career-counselling.php":
                return Resp(url=url, text="<h3>Meet our Counselling Psychologist</h3>")
            if url == "https://dps.test/team":
                return Resp(url=url, text="<p>Hi, I'm Dr. Asha, a psychologist with ten years in schools.</p>"
                            "<p>My journey as a speech therapist began in 2010.</p>")
            return super().get(url, params=params, headers=headers, **kw)

    schools.run("delhi", http=DpsHttp(), board=lambda *a: [], pause=lambda _: None)
    with db.engine.connect() as c:
        posts = [p for p in c.execute(db.school_posts.select()).mappings() if p["source"] == "careers"]
        urls = json.loads(c.execute(db.schools.select()).mappings().first()["careers_urls"])
    assert not any("counselling" in u for u in urls)
    assert [(p["role"], p["title"]) for p in posts] == [("Special Educator", "Senior School Special Educator")]


def test_only_real_vacancies_count_on_careers_pages():
    from app.roles import vacancy_roles
    cases = {
        "Occupational Therapy": [],
        "Children receive therapeutic interventions such as physiotherapy, occupational therapy, speech therapy": [],
        "An English teacher to join the team. Prior experience working with special educators preferred": [],
        "Which class levels would you prefer to teach? * Special Educator Nursery to 2": [],
        "Work with Special educators at cooperative teaching so as to enable a truly inclusive experience.": [],
        "• Teachers – Kindergarten, Primary • Instructors – PE, Yoga • Coordinator – Admissions": [],
        "Time to time we look out for special educators specialized in various fields.": ["Special Educator"],
        "Positions: Subject Teachers, Special Educators, Speech Therapists, Occupational Therapists, and Physical Therapists.":
            ["Occupational Therapist", "Special Educator", "Speech Therapist"],
        "Special Educator - Must be RCI qualified": ["Special Educator"],
        "Speech and Language Therapist": ["Speech Therapist"],
        "Counselling Psychologist": ["Psychologist"],
        "Social Emotional Counsellor (Grade 9-12)": ["Psychologist"],
        "School Counsellor": ["Psychologist"],
        "Positions: School Counsellor, Special Educator": ["Psychologist", "Special Educator"],
        "Admissions Counsellor": [],
        "Career Counselor - help students pick a stream": [],
        "We are hiring a Behaviour Therapist for our inclusion team": ["Behaviour Therapist"],
    }
    for text, want in cases.items():
        assert sorted(r for r, _ in vacancy_roles(text)) == sorted(want), text


def test_job_dropdown_counts_but_other_dropdowns_do_not(fresh, tmp_path, monkeypatch):
    csv = tmp_path / "s4.csv"
    csv.write_text("city,name,area,type,website\nbengaluru,BIS Test,Yelahanka,International,bis.test\n")
    monkeypatch.setattr(schools, "DATA", csv)

    class BisHttp(FakeHttp):
        def get(self, url, params=None, headers=None, **kw):
            if url == "https://bis.test":
                return Resp(url="https://bis.test/", text='<a href="/join-us">Join us</a>')
            if url == "https://bis.test/join-us":
                return Resp(url=url, text='<div><select name="opening"><option>Select Job Opening</option>'
                            "<option>Early Years Teacher</option><option>Special Educator</option></select></div>"
                            '<div><select name="grade"><option>Preferred grade</option>'
                            "<option>Occupational Therapist</option></select></div>")
            return super().get(url, params=params, headers=headers, **kw)

    schools.run("bengaluru", http=BisHttp(), board=lambda *a: [], pause=lambda _: None)
    with db.engine.connect() as c:
        posts = [p for p in c.execute(db.school_posts.select()).mappings() if p["source"] == "careers"]
    assert [(p["role"], p["title"]) for p in posts] == [("Special Educator", "Special Educator")]
