"""Team allowlist sign-in, Resend mailer, welcome emails and lead alerts (see SPEC: team login, alerts)."""
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

os.environ.pop("DATABASE_URL", None)
# Only takes effect if this module is imported before app.db (e.g. when run on its own).
os.environ.setdefault("SQLITE_PATH", os.path.join(tempfile.mkdtemp(), "auth_notify.db"))
if "app.db" not in __import__("sys").modules:
    os.environ["SQLITE_PATH"] = os.path.join(tempfile.mkdtemp(), "auth_notify.db")
os.environ.setdefault("RUN_KEY", "testkey")
os.environ["LEAD_ALERTS"] = "0"

from sqlalchemy import delete, select  # noqa: E402

from app import auth, db, mailer, notify, team  # noqa: E402

UTC = timezone.utc
RUN_KEY = os.environ["RUN_KEY"]
ENV_VARS = ["ALLOWED_EMAILS", "AUTH_REQUIRED", "RAILWAY_ENVIRONMENT", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
            "RESEND_API", "RESEND_API_KEY", "MAIL_FROM", "MAIL_REPLY_TO", "RESEND_URL", "LEAD_ALERT_EMAILS",
            "GCHAT_WEBHOOK_URL", "PUBLIC_URL"]


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for v in ENV_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("LEAD_ALERTS", "0")
    monkeypatch.setenv("RUN_KEY", RUN_KEY)
    db.init()
    with db.engine.begin() as c:
        c.execute(delete(db.settings).where(db.settings.c.key.in_(["welcomed", "lead_alert_at"])))
        c.execute(delete(db.school_posts))
    auth._secret_cache = None
    yield
    with db.engine.begin() as c:
        c.execute(delete(db.settings).where(db.settings.c.key.in_(["welcomed", "lead_alert_at"])))
        c.execute(delete(db.school_posts))


def _setting(key):
    with db.engine.connect() as c:
        return c.execute(select(db.settings.c.value).where(db.settings.c.key == key)).scalar()


def _put_setting(key, value):
    with db.engine.begin() as c:
        c.execute(delete(db.settings).where(db.settings.c.key == key))
        c.execute(db.settings.insert().values(key=key, value=value))


def _parse(iso):
    d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=UTC)


# ---------- allowlist ----------
TEAM_DEFAULT = {"sairam@cittaa.in", "manav.g@cittaa.in", "divyanshi@cittaa.in", "khushi@cittaa.in",
                "snigdaparuchuri@cittaa.in", "rohan@cittaa.in", "abhijay@cittaa.in"}


def test_allowlist_defaults():
    emails = team.allowed_emails()
    assert set(emails) == {m["email"].lower() for m in team.TEAM}
    assert TEAM_DEFAULT <= set(emails)  # orchestrator may add more, but the initial list is there
    assert all(e == e.lower() for e in emails)
    assert team.email_allowed("sairam@cittaa.in")
    assert team.email_allowed("Sairam@Cittaa.IN")
    assert not team.email_allowed("someone@cittaa.in")
    assert not team.email_allowed("sairam@gmail.com")
    assert not team.email_allowed("")
    members = team.team_members()
    assert {m["email"].lower() for m in members} == set(emails)
    assert all(m["name"] for m in members)


def test_allowed_emails_env_override(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", " Sairam@cittaa.in , new.person@cittaa.in,,")
    assert sorted(team.allowed_emails()) == ["new.person@cittaa.in", "sairam@cittaa.in"]
    assert team.email_allowed("new.person@cittaa.in")
    assert not team.email_allowed("rohan@cittaa.in")  # in TEAM but not in the override
    members = {m["email"].lower(): m["name"] for m in team.team_members()}
    assert set(members) == {"sairam@cittaa.in", "new.person@cittaa.in"}
    assert members["sairam@cittaa.in"] == next(t["name"] for t in team.TEAM if t["email"].lower() == "sairam@cittaa.in")
    assert members["new.person@cittaa.in"] == "New.Person"  # local part, title-cased


def test_empty_allowed_emails_falls_back_to_team(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", "  ")
    assert set(team.allowed_emails()) == {m["email"].lower() for m in team.TEAM}


# ---------- auth helpers ----------
def _request_with_cookie(token):
    from starlette.requests import Request
    return Request({"type": "http", "method": "GET", "path": "/", "query_string": b"",
                    "headers": [(b"cookie", f"{auth.COOKIE}={token}".encode())]})


def test_user_allowed_and_current_user(monkeypatch):
    assert auth.user_allowed("sairam@cittaa.in")
    assert not auth.user_allowed("someone@cittaa.in")
    assert auth.domain_ok("someone@cittaa.in")  # back-compat helper unchanged
    good = auth.session_cookie("sairam@cittaa.in", "Sairam")
    bad = auth.session_cookie("someone@cittaa.in", "Someone")  # validly signed, but not on the list
    assert auth.current_user(_request_with_cookie(good))["email"] == "sairam@cittaa.in"
    assert auth.current_user(_request_with_cookie(bad)) is None
    # removing a person from the list stops their existing cookie working
    monkeypatch.setenv("ALLOWED_EMAILS", "rohan@cittaa.in")
    assert auth.current_user(_request_with_cookie(good)) is None


@pytest.mark.parametrize("env,expected", [
    ({}, False),
    ({"GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "cs"}, True),
    ({"AUTH_REQUIRED": "1"}, True),
    ({"AUTH_REQUIRED": "true"}, True),
    ({"AUTH_REQUIRED": "yes"}, True),
    ({"AUTH_REQUIRED": "0"}, False),
    ({"RAILWAY_ENVIRONMENT": "production"}, True),
    ({"RAILWAY_ENVIRONMENT": "production", "AUTH_REQUIRED": "0"}, False),
    ({"RAILWAY_ENVIRONMENT": "production", "AUTH_REQUIRED": "false"}, False),
    ({"GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "cs", "AUTH_REQUIRED": "0"}, True),
])
def test_auth_required(monkeypatch, env, expected):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert auth.required() is expected


# ---------- web gate ----------
@pytest.fixture
def web_client():
    from fastapi.testclient import TestClient
    from app import web
    web._cache["body"] = None
    with TestClient(web.app, base_url="https://jobs.test") as c:
        yield c


@pytest.mark.parametrize("env", [{"AUTH_REQUIRED": "1"}, {"RAILWAY_ENVIRONMENT": "production"}])
def test_required_without_google_sends_everyone_to_login(monkeypatch, web_client, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    c = web_client
    r = c.get("/", follow_redirects=False)
    assert r.status_code in (302, 303, 307) and r.headers["location"].startswith("/login")
    assert c.get("/api/jobs").status_code == 401
    assert c.get("/api/schools").status_code == 401
    assert c.get("/healthz").status_code == 200
    assert c.get("/login").status_code == 200
    r = c.get("/api/auth-status")
    assert r.status_code == 200 and r.json()["enabled"] is False
    # an outsider's validly signed cookie never gets in
    c.cookies.set(auth.COOKIE, auth.session_cookie("someone@cittaa.in", "X"))
    assert c.get("/api/jobs").status_code == 401


def test_open_when_not_required(web_client):
    assert web_client.get("/api/jobs").status_code == 200
    assert web_client.get("/api/auth-status").json()["enabled"] is False


def _google_env(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
    monkeypatch.setenv("PUBLIC_URL", "https://jobs.test")


def _fake_google(monkeypatch, email):
    monkeypatch.setattr(auth, "_post_form", lambda url, data: {"access_token": "at"})
    monkeypatch.setattr(auth, "_get_json", lambda url, tok: {"email": email, "email_verified": True, "name": "P"})


def _start(c):
    from urllib.parse import parse_qs, urlsplit
    r = c.get("/auth/google", params={"next": "/"}, follow_redirects=False)
    assert r.status_code == 303
    loc = r.headers["location"]
    return parse_qs(urlsplit(loc).query)["state"][0], loc


def test_google_callback_refuses_unlisted_email(monkeypatch, web_client):
    _google_env(monkeypatch)
    c = web_client
    assert c.get("/api/auth-status").json()["enabled"] is True
    _fake_google(monkeypatch, "someone@cittaa.in")  # right domain, not on the list
    state, loc = _start(c)
    assert "hd=cittaa.in" in loc
    r = c.get("/auth/google/callback", params={"code": "c", "state": state}, follow_redirects=False)
    assert r.status_code == 303 and "/login?error=" in r.headers["location"]
    from urllib.parse import parse_qs, urlsplit
    msg = parse_qs(urlsplit(r.headers["location"]).query)["error"][0]
    assert msg == "This account doesn't have access to Schools Leads. Ask Sairam to add you."
    assert c.get("/api/jobs").status_code == 401

    _fake_google(monkeypatch, "Sairam@cittaa.in")
    state, _ = _start(c)
    r = c.get("/auth/google/callback", params={"code": "c", "state": state}, follow_redirects=False)
    assert r.status_code == 303 and "error=" not in r.headers["location"]
    assert c.get("/api/jobs").status_code == 200


def test_hd_only_when_one_domain(monkeypatch, web_client):
    _google_env(monkeypatch)
    monkeypatch.setenv("ALLOWED_EMAILS", "sairam@cittaa.in,friend@gmail.com")
    _, loc = _start(web_client)
    assert "hd=" not in loc
    monkeypatch.setenv("ALLOWED_EMAILS", "sairam@cittaa.in,rohan@cittaa.in")
    _, loc = _start(web_client)
    assert "hd=cittaa.in" in loc


# ---------- mailer ----------
class _Resp:
    status = 200

    def __init__(self, body=b'{"id":"abc"}'):
        self.body = body

    def read(self):
        return self.body

    def getcode(self):
        return 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_mailer_not_configured(monkeypatch):
    called = []
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: called.append(1) or _Resp())
    assert mailer.configured() is False
    assert mailer.send(["a@cittaa.in"], "s", "<p>h</p>") is False
    assert called == []


@pytest.mark.parametrize("var", ["RESEND_API", "RESEND_API_KEY"])
def test_mailer_send_posts_json(monkeypatch, var):
    monkeypatch.setenv(var, "re_key")
    monkeypatch.setenv("RESEND_URL", "https://mail.test/emails")
    monkeypatch.setenv("MAIL_REPLY_TO", "help@cittaa.in")
    seen = {}

    def fake_urlopen(req, *a, **k):
        seen["req"], seen["timeout"] = req, k.get("timeout", a[1] if len(a) > 1 else None)
        return _Resp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert mailer.configured() is True
    assert mailer.send(["a@cittaa.in", "b@cittaa.in"], "Hello", "<p>Hi</p>", "Hi") is True
    req = seen["req"]
    assert req.full_url == "https://mail.test/emails"
    assert req.get_method() == "POST"
    assert req.get_header("Authorization") == "Bearer re_key"
    assert "json" in (req.get_header("Content-type") or "").lower()
    body = json.loads(req.data)
    assert body["from"] == "Cittaa Schools Leads <noreply@cittaa.in>"
    assert body["to"] == ["a@cittaa.in", "b@cittaa.in"]
    assert body["subject"] == "Hello" and body["html"] == "<p>Hi</p>" and body["text"] == "Hi"
    assert body["reply_to"] == "help@cittaa.in"
    assert seen["timeout"] == 15


def test_mailer_defaults_and_optional_fields(monkeypatch):
    monkeypatch.setenv("RESEND_API", "re_key")
    monkeypatch.setenv("MAIL_FROM", "X <x@cittaa.in>")
    seen = {}
    monkeypatch.setattr("urllib.request.urlopen", lambda req, *a, **k: seen.setdefault("req", req) and _Resp())
    assert mailer.send(["a@cittaa.in"], "S", "<p>h</p>") is True
    assert seen["req"].full_url == "https://api.resend.com/emails"
    body = json.loads(seen["req"].data)
    assert body["from"] == "X <x@cittaa.in>"
    assert "reply_to" not in body
    assert not body.get("text")


@pytest.mark.parametrize("exc", [
    __import__("urllib.error").error.URLError("down"),
    TimeoutError("slow"),
    ValueError("bad"),
    RuntimeError("anything"),
])
def test_mailer_send_returns_false_on_error(monkeypatch, exc):
    monkeypatch.setenv("RESEND_API", "re_key")

    def boom(*a, **k):
        raise exc

    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert mailer.send(["a@cittaa.in"], "S", "<p>h</p>") is False


def test_mailer_send_returns_false_on_http_error(monkeypatch):
    import io
    import urllib.error
    monkeypatch.setenv("RESEND_API", "re_key")

    def boom(req, *a, **k):
        raise urllib.error.HTTPError(req.full_url, 422, "Unprocessable", {}, io.BytesIO(b'{"message":"bad"}'))

    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert mailer.send(["a@cittaa.in"], "S", "<p>h</p>") is False


# ---------- notify: welcome ----------
class Outbox:
    def __init__(self, ok=True):
        self.ok, self.sent = ok, []

    def __call__(self, to, subject, html, text=None, **kw):
        self.sent.append({"to": list(to), "subject": subject, "html": html, "text": text})
        return self.ok(to) if callable(self.ok) else self.ok


@pytest.fixture
def outbox(monkeypatch):
    box = Outbox()
    monkeypatch.setenv("RESEND_API", "re_key")
    monkeypatch.setattr(mailer, "send", box)
    if hasattr(notify, "send"):
        monkeypatch.setattr(notify, "send", box)
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: pytest.fail("no real network in tests"))
    return box


def test_site_url(monkeypatch):
    assert notify.site_url().rstrip("/") == "https://schoolleads.cittaahealth.com"
    monkeypatch.setenv("PUBLIC_URL", "https://x.test")
    assert notify.site_url().rstrip("/") == "https://x.test"


def test_welcome_message():
    subject, html, text = notify.welcome_message("Rohan")
    assert subject == "Welcome to Cittaa Schools Leads"
    for part in (html, text):
        assert "Rohan" in part
        assert "https://schoolleads.cittaahealth.com/login" in part
        assert "Team Cittaa" in part
        for city in ("Mumbai", "Bengaluru", "Hyderabad", "Chennai", "Pune", "Ahmedabad"):
            assert city in part
    assert "#5d468e" in html.lower()


def test_send_welcome_once_per_person(outbox):
    members = team.team_members()
    res = notify.send_welcome()
    assert sorted(res["sent"]) == sorted(m["email"] for m in members)
    assert res["skipped"] == [] and res["failed"] == []
    assert len(outbox.sent) == len(members)
    assert all(len(m["to"]) == 1 for m in outbox.sent)  # one email per person, not a group blast
    assert all(m["subject"] == "Welcome to Cittaa Schools Leads" for m in outbox.sent)
    welcomed = json.loads(_setting("welcomed"))
    assert set(welcomed) == {m["email"] for m in members}

    res = notify.send_welcome()
    assert res["sent"] == [] and sorted(res["skipped"]) == sorted(m["email"] for m in members)
    assert len(outbox.sent) == len(members)

    res = notify.send_welcome(["rohan@cittaa.in"], force=True)
    assert res["sent"] == ["rohan@cittaa.in"]
    assert len(outbox.sent) == len(members) + 1 and outbox.sent[-1]["to"] == ["rohan@cittaa.in"]


def test_send_welcome_subset_and_failures(outbox):
    outbox.ok = lambda to: to != ["khushi@cittaa.in"]
    res = notify.send_welcome(["rohan@cittaa.in", "khushi@cittaa.in"])
    assert res["sent"] == ["rohan@cittaa.in"] and res["failed"] == ["khushi@cittaa.in"]
    assert set(json.loads(_setting("welcomed"))) == {"rohan@cittaa.in"}
    outbox.ok = True
    res = notify.send_welcome(["rohan@cittaa.in", "khushi@cittaa.in"])
    assert res["sent"] == ["khushi@cittaa.in"] and res["skipped"] == ["rohan@cittaa.in"]


# ---------- notify: lead alerts ----------
_n = [0]


def _post(city, role, first_seen, school="Some School", title=None):
    _n[0] += 1
    with db.engine.begin() as c:
        c.execute(db.school_posts.insert().values(
            id=f"p{_n[0]}", city=city, school_name=school, role=role, title=title or f"{role} wanted",
            url=f"https://jobs.example/{_n[0]}", source="job_board", sources="[]",
            first_seen=first_seen, last_seen=first_seen))


T0 = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)


def test_recipients(monkeypatch):
    assert set(notify.lead_alert_recipients()) == set(team.allowed_emails())
    monkeypatch.setenv("LEAD_ALERT_EMAILS", "a@cittaa.in, b@cittaa.in")
    assert notify.lead_alert_recipients() == ["a@cittaa.in", "b@cittaa.in"]


def test_first_run_sets_watermark_and_sends_nothing(outbox):
    _post("Mumbai", "Psychologist", T0 - timedelta(days=3))
    assert notify.send_lead_alert(now=T0) == 0
    assert outbox.sent == []
    assert _parse(_setting("lead_alert_at")) == T0


def test_alerts_only_newer_posts_and_advances_watermark(outbox, monkeypatch):
    monkeypatch.setenv("LEAD_ALERT_EMAILS", "a@cittaa.in,b@cittaa.in")
    _put_setting("lead_alert_at", T0.isoformat())
    _post("Mumbai", "Psychologist", T0 - timedelta(hours=1), school="Old School")
    _post("Pune", "Speech Therapist", T0 + timedelta(minutes=5), school="Pune Prep", title="Speech Therapist")
    _post("Chennai", "Special Educator", T0 + timedelta(minutes=10), school="Chennai High")
    _post("Chennai", "Behaviour Therapist", T0 + timedelta(minutes=20), school="Chennai Global")
    n = notify.send_lead_alert(now=T0 + timedelta(hours=1))
    assert n == 3
    assert len(outbox.sent) == 1
    mail = outbox.sent[0]
    assert sorted(mail["to"]) == ["a@cittaa.in", "b@cittaa.in"]
    assert mail["subject"].startswith("3 new school leads") and "Schools Leads" in mail["subject"]
    html = mail["html"]
    assert "Old School" not in html
    for s in ("Pune Prep", "Chennai High", "Chennai Global", "https://schoolleads.cittaahealth.com"):
        assert s in html
    # grouped by city: both Chennai rows sit together, before Pune (ordered by city)
    assert html.index("Chennai") < html.index("Chennai High") < html.index("Pune")
    assert html.index("Chennai Global") < html.index("Pune")
    assert _parse(_setting("lead_alert_at")) == T0 + timedelta(minutes=20)

    # nothing new since: no email
    assert notify.send_lead_alert(now=T0 + timedelta(hours=2)) == 0
    assert len(outbox.sent) == 1


def test_failed_send_keeps_watermark(outbox):
    outbox.ok = False
    _put_setting("lead_alert_at", T0.isoformat())
    _post("Mumbai", "Psychologist", T0 + timedelta(minutes=5))
    assert not notify.send_lead_alert(now=T0 + timedelta(hours=1))
    assert _parse(_setting("lead_alert_at")) == T0
    outbox.ok = True
    assert notify.send_lead_alert(now=T0 + timedelta(hours=2)) == 1
    assert _parse(_setting("lead_alert_at")) == T0 + timedelta(minutes=5)


def test_alert_caps_rows(outbox):
    _put_setting("lead_alert_at", T0.isoformat())
    for i in range(105):
        _post("Mumbai", "Psychologist", T0 + timedelta(seconds=i + 1), school=f"School {i:03d}")
    n = notify.send_lead_alert(now=T0 + timedelta(hours=1))
    assert n == 105
    mail = outbox.sent[0]
    assert mail["subject"].startswith("105 new school leads")
    assert "5 more" in mail["html"]
    assert mail["html"].count("https://jobs.example/") == 100


def test_gchat_webhook(outbox, monkeypatch):
    monkeypatch.setenv("GCHAT_WEBHOOK_URL", "https://chat.test/hook")
    posted = []

    def fake_urlopen(req, *a, **k):
        posted.append((req.full_url, json.loads(req.data)))
        return _Resp(b"{}")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    _put_setting("lead_alert_at", T0.isoformat())
    _post("Pune", "Psychologist", T0 + timedelta(minutes=1))
    assert notify.send_lead_alert(now=T0 + timedelta(hours=1)) == 1
    assert [u for u, _ in posted] == ["https://chat.test/hook"]
    assert isinstance(posted[0][1]["text"], str) and posted[0][1]["text"]


def test_alert_loop_disabled_under_tests(monkeypatch):
    import threading
    before = threading.active_count()
    notify.start_alert_loop()  # LEAD_ALERTS=0
    assert threading.active_count() == before


# ---------- admin endpoints ----------
def test_admin_endpoints_need_key(monkeypatch, web_client):
    monkeypatch.setenv("AUTH_REQUIRED", "1")  # still reachable: they check their own key
    c = web_client
    assert c.post("/api/admin/welcome", params={"key": "wrong"}).status_code == 403
    assert c.post("/api/admin/lead-alert", params={"key": "wrong"}).status_code == 403
    assert c.post("/api/admin/welcome", params={"key": RUN_KEY}).status_code == 400  # mailer not configured


def test_admin_endpoints_with_key(monkeypatch, web_client, outbox):
    c = web_client
    r = c.post("/api/admin/welcome", params={"key": RUN_KEY, "email": "rohan@cittaa.in,khushi@cittaa.in"})
    assert r.status_code == 200
    assert sorted(r.json()["sent"]) == ["khushi@cittaa.in", "rohan@cittaa.in"]
    r = c.post("/api/admin/welcome", params={"key": RUN_KEY, "email": "rohan@cittaa.in", "force": "true"})
    assert r.json()["sent"] == ["rohan@cittaa.in"]
    r = c.post("/api/admin/lead-alert", params={"key": RUN_KEY})
    assert r.status_code == 200 and r.json() == {"alerted": 0}
