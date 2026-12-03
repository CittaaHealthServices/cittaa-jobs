"""Recruiters hiring for schools on job boards, and the daily run-health email."""
import json
import os
import tempfile
from datetime import date, datetime, timedelta, timezone

import pytest

os.environ.pop("DATABASE_URL", None)
os.environ.setdefault("SQLITE_PATH", os.path.join(tempfile.mkdtemp(), "t.db"))

from app import db, mailer, notify, schools  # noqa: E402

UTC = timezone.utc


@pytest.fixture
def fresh(monkeypatch, tmp_path):
    db.meta.drop_all(db.engine)
    db.init()
    csv = tmp_path / "s.csv"
    csv.write_text("city,name,area,type,website\npune,Hillcrest International School,Baner,International,\n")
    monkeypatch.setattr(schools, "DATA", csv)


def board(site, term, hours, location):
    if site != "indeed" or term != "special educator":
        return []
    row = lambda t, c, d, jk: {"title": t, "company": c, "location": "Pune, MH, India", "description": d,  # noqa: E731
                               "job_url": f"https://in.indeed.com/viewjob?jk={jk}", "date_posted": date.today()}
    return [row("Special Educator", "EduStaff Placement Consultants", "For a reputed CBSE school in Baner.", 1),
            row("Special Educator", "TalentBridge HR Services", "Our client Hillcrest International School, Baner, needs...", 2),
            row("Special Educator", "Bright Minds Recruitment", "Child development centre, therapy clinic.", 3),
            row("Special Educator", "Sunrise Therapy Clinic", "school readiness programme", 4)]


def test_recruiters_hiring_for_schools_are_kept_and_labelled(fresh):
    s = schools.run("pune", http=type("H", (), {"get": lambda self, *a, **k: type("R", (), {"status_code": 404, "text": "", "url": ""})()})(),
                    board=board, pause=lambda _: None, cbse_refresh=False)
    assert s["boards"]["indeed"]["recruiter"] == 2
    with db.engine.connect() as c:
        posts = {p["school_name"]: dict(p) for p in c.execute(db.school_posts.select()).mappings()}
    assert set(posts) == {"EduStaff Placement Consultants (for a school)", "Hillcrest International School"}
    gen = posts["EduStaff Placement Consultants (for a school)"]
    assert gen["school_id"] is None and json.loads(gen["sources"])[0]["recruiter"] is True
    assert posts["Hillcrest International School"]["school_id"] == schools._sid("pune", "Hillcrest International School")
    # a second run keeps the recruiter's posting (the tidy-up of non-school employers leaves it alone)
    schools.run("pune", http=type("H", (), {"get": lambda self, *a, **k: type("R", (), {"status_code": 404, "text": "", "url": ""})()})(),
                board=lambda *a: [], pause=lambda _: None, cbse_refresh=False)
    with db.engine.connect() as c:
        assert c.execute(db.school_posts.select()).mappings().all().__len__() == 2


# ---------- run health ----------
def add_run(city, status, finished, stats=None):
    with db.engine.begin() as c:
        c.execute(db.city_runs.insert().values(city=city, started_at=finished - timedelta(hours=1), finished_at=finished,
                                               status=status, stats=json.dumps(stats or {})))


@pytest.fixture
def box(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "configured", lambda: True)
    monkeypatch.setattr(mailer, "send", lambda to, subject, html, text=None: sent.append((to, subject, html, text)) or True)
    monkeypatch.setenv("HEALTH_ALERT_EMAILS", "ops@cittaa.in")
    return sent


def test_health_email_once_a_day_after_nine_ist(fresh, box):
    morning = datetime(2026, 12, 3, 3, 0, tzinfo=UTC)      # 08:30 IST
    for city in ("mumbai", "bengaluru", "hyderabad", "chennai", "ahmedabad"):
        add_run(city, "ok", morning - timedelta(hours=5))
    add_run("pune", "partial", morning - timedelta(hours=5),
            {"cbse": {"errors": ["PUNE: down"]}, "instagram": {"blocked": "401"},
             "boards": {"indeed": {"kept": 0, "failed_searches": 2}, "naukri": {"kept": 0, "failed_searches": 1}},
             "careers": {"schools": 4, "errors": 1}})
    add_run("delhi", "ok", morning - timedelta(hours=40))   # overdue
    assert notify.check_run_health(morning) == 0 and not box   # before 09:00 IST
    nine = morning + timedelta(minutes=45)
    assert notify.check_run_health(nine) == 2
    to, subject, html, text = box[0]
    assert to == ["ops@cittaa.in"] and subject == "Schools Leads: run problems"
    assert "Pune: partial" in text and "cbse, instagram, boards" in text
    assert "Delhi NCR: ok" in text and "no run finished in the last 26 hours" in text
    assert "Mumbai" not in text
    assert notify.check_run_health(nine + timedelta(hours=3)) == 0 and len(box) == 1   # once a day
    assert notify.check_run_health(nine + timedelta(days=1)) == 7 and len(box) == 2   # all overdue by then


def test_health_all_good_sends_nothing(fresh, box):
    now = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
    for city in ("mumbai", "delhi", "bengaluru", "hyderabad", "chennai", "pune", "ahmedabad"):
        add_run(city, "ok", now - timedelta(hours=8))
    assert notify.check_run_health(now) == 0 and not box
    with db.engine.connect() as c:
        assert notify._get(c, notify.HEALTH_KEY) == "2026-12-03"


def test_failing_stages():
    assert notify.failing_stages(None) == []
    assert notify.failing_stages({"discovery": {"checked": 5, "websites": 0}, "careers": {"schools": 2, "errors": 2},
                                  "instagram": {"via": "apify", "errors": ["x"]}}) == ["discovery", "careers", "instagram"]
