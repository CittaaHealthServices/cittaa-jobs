from fastapi.testclient import TestClient

from app import db, web
from app.instagram_posts import parse_post

POSTER = """GMS GLOBAL MODEL SCHOOL
WE ARE HIRING
Kondapur, Hyderabad
• Special Educator (Primary)
• Speech & Language Therapist
• PRT Maths
• Counsellor
CBSE | Apply: hr@gms.edu.in"""


def test_poster_gives_one_posting_per_tracked_role():
    got = parse_post("Apply now! #teacherjobs", POSTER, default_city="hyderabad")
    assert [(p["role"], p["title"]) for p in got] == [("Psychologist", "Counsellor"),
                                                      ("Special Educator", "Special Educator (Primary)"),
                                                      ("Speech Therapist", "Speech & Language Therapist")]
    assert got[0]["school"] == "GMS GLOBAL MODEL SCHOOL" and got[0]["city"] == "hyderabad"


def test_city_comes_from_the_post_and_untracked_cities_are_skipped():
    p = parse_post(None, "Delhi Public School\nPune\nVacancy: Occupational Therapist", default_city=None)
    assert p and p[0]["city"] == "pune"
    assert parse_post(None, "St. Mary's School\nNagpur\nVacancy: Occupational Therapist", default_city=None) == []


def test_non_school_and_other_roles_are_skipped():
    assert parse_post(None, "XYZ Clinic hiring Occupational Therapist, Hyderabad", default_city="hyderabad") == []
    assert parse_post(None, "ABC International School\nHiring: TGT English, PGT Physics", default_city="hyderabad") == []
    assert parse_post(None, "Little Stars Play School\nHiring Special Educator", default_city="hyderabad") == []


def test_ingest_needs_the_key_and_saves(monkeypatch):
    db.meta.drop_all(db.engine)
    db.init()
    monkeypatch.setenv("INGEST_KEY", "k" * 20)
    item = {"shortcode": "DAbc123xyz", "handle": "teacher_jobs_hyderabad", "role": "Special Educator",
            "title": "Special Educator (Primary)", "city": "hyderabad", "school": "GMS Global Model School",
            "posted": "2026-12-01", "snippet": "Special Educator (Primary)"}
    with TestClient(web.app) as c:
        assert c.post("/api/ingest/instagram", json={"posts": [item]}).status_code == 403
        h = {"X-Ingest-Key": "k" * 20}
        r = c.post("/api/ingest/instagram", json={"posts": [item, {**item, "role": "Teacher"}]}, headers=h).json()
        assert r == {"received": 2, "saved": 1, "new": 1, "skipped": 1}
        assert c.post("/api/ingest/instagram", json={"posts": [item]}, headers=h).json()["new"] == 0  # no duplicate
        posts = c.get("/api/schools").json()["posts"]
    assert [(p["source"], p["school"], p["url"]) for p in posts] == [
        ("instagram", "GMS Global Model School", "https://www.instagram.com/p/DAbc123xyz/")]


def test_mac_script_reads_a_profile_once_and_skips_old_posts(monkeypatch, tmp_path):
    import sys
    from datetime import datetime, timedelta, timezone
    sys.path.insert(0, "instagram")
    import instaloader
    import run_instagram as ri

    now = datetime.now(timezone.utc).replace(tzinfo=None)

    class FakePost:
        def __init__(self, code, days, caption):
            self.shortcode, self.date_utc, self.caption = code, now - timedelta(days=days), caption
            self.typename, self.url = "GraphImage", f"https://cdn/{code}.jpg"

    posts = [FakePost("OLDPINNED01", 400, "old"), FakePost("NEWPOST001", 2, "Hiring #jobs"),
             FakePost("OLDPOST001", 90, "too old")]

    class FakeProfile:
        def get_posts(self):
            return iter(posts)

    monkeypatch.setattr(instaloader.Profile, "from_username", staticmethod(lambda ctx, h: FakeProfile()))
    monkeypatch.setattr(ri, "fetch", lambda s, url, dest: dest.write_text("x") or True)
    monkeypatch.setattr(ri, "read_poster", lambda p: POSTER)
    monkeypatch.setattr(ri.time, "sleep", lambda s: None)

    class L:
        class context:
            _session = None

    cache = {}
    found, read = ri.read_profile(L, "teacher_jobs_hyderabad", "hyderabad", datetime.now(timezone.utc) - timedelta(days=30), cache)
    assert read == 1 and list(cache) == ["NEWPOST001"]
    assert {p["role"] for p in found} == {"Psychologist", "Special Educator", "Speech Therapist"}
    assert all(p["shortcode"] == "NEWPOST001" for p in found)
    monkeypatch.setattr(ri, "read_poster", lambda p: (_ for _ in ()).throw(AssertionError("read twice")))
    assert ri.read_profile(L, "teacher_jobs_hyderabad", "hyderabad", datetime.now(timezone.utc) - timedelta(days=30), cache)[1] == 0


def test_raw_posts_from_the_browser_are_parsed_and_remembered(monkeypatch):
    db.meta.drop_all(db.engine)
    db.init()
    monkeypatch.setenv("INGEST_KEY", "k" * 20)
    h = {"X-Ingest-Key": "k" * 20}
    gms = ("GMS MODEL SCHOOLS – WE ARE HIRING! Gowtham Model Schools invites applications for Pre-Primary, Primary "
           "& High School Teacher positions across all branches in Hyderabad. Subjects: Telugu, Hindi, English")
    raw = [{"shortcode": "Dgb2Ik-yh2d", "handle": "teacher_jobs_hyderabad", "caption": gms, "posted": "2026-12-01",
            "default_city": "hyderabad"},
           {"shortcode": "DgOther0001", "handle": "teacher_jobs_hyderabad", "caption": "", "poster_text": POSTER,
            "posted": "2026-12-02", "default_city": "hyderabad"}]
    with TestClient(web.app) as c:
        assert c.get("/api/ingest/instagram/seen").status_code == 403
        r = c.post("/api/ingest/instagram", json={"posts": raw}, headers=h).json()
        assert r["saved"] == 3 and r["new"] == 3          # only the second post has our roles (3 of them)
        assert c.get("/api/ingest/instagram/seen", headers=h).json()["seen"] == ["DgOther0001", "Dgb2Ik-yh2d"]


def test_account_list_grows_and_last_check_is_kept(monkeypatch):
    db.meta.drop_all(db.engine)
    db.init()
    monkeypatch.setenv("INGEST_KEY", "k" * 20)
    h = {"X-Ingest-Key": "k" * 20}
    with TestClient(web.app) as c:
        assert c.get("/api/ingest/instagram/state").status_code == 403
        st = c.get("/api/ingest/instagram/state", headers=h).json()
        assert len(st["accounts"]) == 8 and st["last_check"] is None
        r = c.post("/api/ingest/instagram/state", headers=h, json={
            "add": [{"handle": "@Teacher_Jobs_Pune", "city": "pune"}, {"handle": "eduvacancy"},
                    {"handle": "bad handle!"}, {"handle": "x_jobs", "city": "kolkata"}],
            "remove": ["hyderabadjobs"], "checked": "2026-12-04"}).json()
        assert r == {"accounts": 8, "added": ["teacher_jobs_pune"], "removed": ["hyderabadjobs"]}
        st = c.get("/api/ingest/instagram/state", headers=h).json()
        assert st["last_check"] == "2026-12-04" and "teacher_jobs_pune" in {a["handle"] for a in st["accounts"]}
