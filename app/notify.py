"""Emails to the team: a welcome note when someone is given access, and an alert when new leads arrive.

Lead alerts run in a background thread of the web service every LEAD_ALERT_MINUTES (default 30).
Set LEAD_ALERTS=0 to turn them off. The same thread checks the city runs once a day after 09:00 IST
and emails "Schools Leads: run problems" when a city's last run failed, was partial, or is overdue.
"""
from __future__ import annotations

import html as _html
import json
import logging
import os
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from . import db, mailer, team
from .roles import CITIES, ROLE_ORDER

log = logging.getLogger("notify")
UTC = timezone.utc
PURPLE = "#5d468e"
MAX_ROWS = 100
WELCOMED_KEY = "welcomed"
WATERMARK_KEY = "lead_alert_at"


def site_url() -> str:
    return (os.environ.get("PUBLIC_URL", "").strip() or "https://schoolleads.cittaahealth.com").rstrip("/")


# ---------- settings ----------
def _get(conn, key: str) -> str | None:
    row = conn.execute(select(db.settings.c.value).where(db.settings.c.key == key)).first()
    return row[0] if row else None


def _put(conn, key: str, value: str) -> None:
    T = db.settings
    if conn.execute(select(T.c.key).where(T.c.key == key)).first():
        conn.execute(T.update().where(T.c.key == key).values(value=value))
    else:
        conn.execute(T.insert().values(key=key, value=value))


def _utc(v) -> datetime | None:
    """A datetime (or ISO text) as an aware UTC datetime; SQLite gives naive values, which are UTC."""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip().strip('"')
        if not v:
            return None
        v = datetime.fromisoformat(v.replace("Z", "+00:00"))
    if v.tzinfo is None:
        return v.replace(tzinfo=UTC)
    return v.astimezone(UTC)


def _esc(s) -> str:
    return _html.escape(str(s if s is not None else ""))


def _button(href: str, label: str) -> str:
    return (f'<a href="{_esc(href)}" style="display:inline-block;background:{PURPLE};color:#ffffff;'
            f'text-decoration:none;font-weight:600;padding:11px 20px;border-radius:8px">{_esc(label)}</a>')


def _wrap(inner: str) -> str:
    return (f'<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.55;color:#1f1d24;'
            f'max-width:640px;margin:0 auto;padding:8px">'
            f'<div style="border-top:4px solid {PURPLE};padding-top:16px">'
            f'<div style="font-size:13px;letter-spacing:.04em;text-transform:uppercase;color:{PURPLE};font-weight:700">'
            f'Cittaa Schools Leads</div>{inner}</div></div>')


# ---------- welcome ----------
CITY_LIST = "Mumbai, Delhi NCR, Bengaluru, Hyderabad, Chennai, Pune and Ahmedabad"


def welcome_message(name: str) -> tuple[str, str, str]:
    """(subject, html, text) for a new team member."""
    subject = "Welcome to Cittaa Schools Leads"
    first = (name or "").strip() or "there"
    login = site_url() + "/login"
    text = (
        f"Hi {first},\n\n"
        "You now have access to Cittaa Schools Leads, the tool our team uses to find schools that are hiring "
        "for the roles Cittaa supports through its work with schools and hospitals.\n\n"
        f"Sign in at {login} with your Google @cittaa.in account.\n\n"
        "Every day the site collects school openings for psychologists, special educators, occupational "
        f"therapists, speech therapists and behaviour therapists in {CITY_LIST}, from school careers pages, "
        "job boards and Instagram.\n\n"
        "You'll get an email whenever new leads arrive, so you can follow up with those schools quickly.\n\n"
        "If you have any questions or can't sign in, just reply to this email.\n\n"
        "Team Cittaa\n"
    )
    html = _wrap(
        f'<h1 style="font-size:22px;margin:10px 0 14px;color:#1f1d24">Welcome, {_esc(first)}</h1>'
        "<p>You now have access to <b>Cittaa Schools Leads</b>, the tool our team uses to find schools that are "
        "hiring for the roles Cittaa supports through its work with schools and hospitals.</p>"
        f'<p style="margin:22px 0">{_button(login, "Sign in to Schools Leads")}</p>'
        f'<p>Sign in at <a href="{_esc(login)}" style="color:{PURPLE}">{_esc(login)}</a> with your Google '
        "<b>@cittaa.in</b> account.</p>"
        "<p><b>What you'll find there:</b> daily school openings for psychologists, special educators, "
        f"occupational, speech and behaviour therapists in {CITY_LIST}, collected from school careers pages, "
        "job boards and Instagram.</p>"
        "<p>You'll get an email whenever new leads arrive, so you can follow up with those schools quickly.</p>"
        "<p>If you have any questions or can't sign in, just reply to this email.</p>"
        f'<p style="margin-top:24px">Team Cittaa</p>'
    )
    return subject, html, text


def send_welcome(emails: list[str] | None = None, force: bool = False) -> dict:
    """Welcome each team member (or only `emails`) who hasn't been welcomed yet (all of them with force)."""
    members = team.team_members()
    if emails:
        want = {e.strip().lower() for e in emails if e and e.strip()}
        members = [m for m in members if m["email"] in want]
    with db.engine.connect() as conn:
        raw = _get(conn, WELCOMED_KEY)
    try:
        welcomed = json.loads(raw) if raw else {}
    except ValueError:
        welcomed = {}
    if not isinstance(welcomed, dict):
        welcomed = {}
    out: dict = {"sent": [], "skipped": [], "failed": []}
    for m in members:
        if m["email"] in welcomed and not force:
            out["skipped"].append(m["email"])
            continue
        subject, html, text = welcome_message(m["name"])
        if mailer.send([m["email"]], subject, html, text):
            out["sent"].append(m["email"])
            welcomed[m["email"]] = datetime.now(UTC).isoformat()
        else:
            out["failed"].append(m["email"])
    if out["sent"]:
        with db.engine.begin() as conn:
            _put(conn, WELCOMED_KEY, json.dumps(welcomed))
    return out


# ---------- lead alerts ----------
def lead_alert_recipients() -> list[str]:
    raw = os.environ.get("LEAD_ALERT_EMAILS", "")
    env = [e.strip().lower() for e in raw.split(",") if e.strip()]
    return list(dict.fromkeys(env)) if env else team.allowed_emails()


def _post_chat(url: str, text: str) -> bool:
    try:
        req = urllib.request.Request(url, data=json.dumps({"text": text}).encode(), method="POST",
                                     headers={"Content-Type": "application/json; charset=UTF-8"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return 200 <= r.status < 300
    except Exception as e:
        log.warning("Google Chat alert not sent: %s", e)
        return False


def _alert_email(posts: list[dict]) -> tuple[str, str, str]:
    n = len(posts)
    subject = f"{n} new school lead{'' if n == 1 else 's'} · Schools Leads"
    shown, more = posts[:MAX_ROWS], n - min(n, MAX_ROWS)
    site = site_url()
    by_city: dict[str, list[dict]] = {}
    for p in shown:
        by_city.setdefault(p["city"], []).append(p)
    html_parts = [f'<h1 style="font-size:21px;margin:10px 0 6px;color:#1f1d24">{n} new school lead'
                  f'{"" if n == 1 else "s"}</h1>'
                  '<p style="margin:0 0 16px;color:#55505f">New openings found since the last alert.</p>']
    text_parts = [f"{n} new school lead{'' if n == 1 else 's'} since the last alert.", ""]
    for city, rows in by_city.items():
        cname = CITIES.get(city, {}).get("name", city)
        html_parts.append(f'<h2 style="font-size:16px;margin:20px 0 6px;color:{PURPLE}">{_esc(cname)} '
                          f'<span style="color:#8a8494;font-weight:400">({len(rows)})</span></h2>'
                          '<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;'
                          'border-collapse:collapse;font-size:14px">')
        text_parts.append(f"{cname} ({len(rows)})")
        for p in rows:
            html_parts.append(
                '<tr><td style="padding:7px 0;border-bottom:1px solid #ece9f2;vertical-align:top">'
                f'<div style="font-size:12px;color:#8a8494">{_esc(p["role"])}</div>'
                f'<div><b>{_esc(p["school_name"])}</b> · {_esc(p["title"])}</div></td>'
                '<td style="padding:7px 0 7px 12px;border-bottom:1px solid #ece9f2;vertical-align:top;'
                f'white-space:nowrap;text-align:right"><a href="{_esc(p["url"])}" style="color:{PURPLE}">Open</a>'
                '</td></tr>')
            text_parts.append(f"- {p['role']}: {p['school_name']} · {p['title']}\n  {p['url']}")
        html_parts.append("</table>")
        text_parts.append("")
    if more:
        html_parts.append(f'<p style="margin:16px 0 0">and {more} more on the site.</p>')
        text_parts.append(f"and {more} more on the site.")
    html_parts.append(f'<p style="margin:24px 0">{_button(site, "Open Schools Leads")}</p>'
                      '<p style="color:#8a8494;font-size:13px">Team Cittaa</p>')
    text_parts.append(f"Open Schools Leads: {site}\n\nTeam Cittaa")
    return subject, _wrap("".join(html_parts)), "\n".join(text_parts)


def send_lead_alert(now: datetime | None = None) -> int:
    """Email (and Google Chat, if set) the leads first seen since the last alert. Returns how many."""
    now = _utc(now) or datetime.now(UTC)
    with db.engine.begin() as conn:
        raw = _get(conn, WATERMARK_KEY)
        try:
            mark = _utc(raw)
        except ValueError:
            mark = None
        if mark is None:  # first time: start from now rather than sending the whole backlog
            _put(conn, WATERMARK_KEY, now.isoformat())
            return 0
    P = db.school_posts
    # SQLite keeps datetimes without a zone, so look back a day in SQL and compare exactly here
    with db.engine.connect() as conn:
        rows = conn.execute(select(P.c.city, P.c.role, P.c.school_name, P.c.title, P.c.url, P.c.first_seen)
                            .where(P.c.first_seen > mark - timedelta(days=1))).mappings().all()
    city_order = {k: i for i, k in enumerate(CITIES)}
    role_order = {r: i for i, r in enumerate(ROLE_ORDER)}
    posts = [dict(r, first_seen=_utc(r["first_seen"])) for r in rows]
    posts = [p for p in posts if p["first_seen"] and p["first_seen"] > mark]
    if not posts:
        return 0
    posts.sort(key=lambda p: (city_order.get(p["city"], 99), p["city"], role_order.get(p["role"], 99),
                              p["role"], (p["school_name"] or "").lower()))
    subject, html, text = _alert_email(posts)
    sent = False
    to = lead_alert_recipients()
    if to and mailer.configured():
        sent = mailer.send(to, subject, html, text)
    chat = os.environ.get("GCHAT_WEBHOOK_URL", "").strip()
    if chat:
        counts: dict[str, int] = {}
        for p in posts:
            counts[p["city"]] = counts.get(p["city"], 0) + 1
        summary = (f"*{subject}*\n" + ", ".join(f"{CITIES.get(c, {}).get('name', c)}: {k}" for c, k in counts.items())
                   + f"\n{site_url()}")
        sent = _post_chat(chat, summary) or sent
    if not sent:
        return 0
    newest = max(p["first_seen"] for p in posts)
    with db.engine.begin() as conn:
        _put(conn, WATERMARK_KEY, newest.isoformat())
    log.info("Lead alert sent: %d posts", len(posts))
    return len(posts)


# ---------- run health ----------
HEALTH_KEY = "health_alert_day"
HEALTH_HOUR_IST = 9
STALE_HOURS = 26
IST = timezone(timedelta(hours=5, minutes=30))


def health_recipients() -> list[str]:
    env = [e.strip().lower() for e in os.environ.get("HEALTH_ALERT_EMAILS", "").split(",") if e.strip()]
    return list(dict.fromkeys(env)) if env else lead_alert_recipients()


def failing_stages(stats: dict | None) -> list[str]:
    """Which parts of a city run went wrong, from its stats."""
    st, out = stats or {}, []
    if (st.get("cbse") or {}).get("errors"):
        out.append("cbse")
    d = st.get("discovery") or {}
    if d.get("checked") and not d.get("websites"):
        out.append("discovery")
    c = st.get("careers") or {}
    if c.get("schools") and c.get("errors", 0) >= c["schools"]:
        out.append("careers")
    ig = st.get("instagram") or {}
    if ig.get("blocked") or ig.get("error") or ig.get("errors"):
        out.append("instagram")
    boards = list((st.get("boards") or {}).values())
    if boards and all(not b.get("kept") and b.get("failed_searches") for b in boards):
        out.append("boards")
    return out


def run_problems(now: datetime) -> list[dict]:
    R = db.city_runs
    with db.engine.connect() as conn:
        rows = conn.execute(select(R).where(R.c.started_at >= now - timedelta(days=14)).order_by(R.c.id.desc())).mappings().all()
    out = []
    for city, cfg in CITIES.items():
        mine = [r for r in rows if r["city"] == city]
        done = next((r for r in mine if r["status"] != "running"), None)
        running = any(r["status"] == "running" for r in mine)
        finished = _utc(done["finished_at"]) if done else None
        stats = json.loads(done["stats"]) if done and done["stats"] else None
        issues = []
        if done is None or finished is None or now - finished > timedelta(hours=STALE_HOURS):
            if not running:
                issues.append(f"no run finished in the last {STALE_HOURS} hours")
        if done is not None and done["status"] in ("failed", "partial"):
            issues.append(f"last run {done['status']}")
        if issues:
            out.append({"city": city, "name": cfg["name"], "status": done["status"] if done else "never run",
                        "finished": finished, "issues": issues, "stages": failing_stages(stats)})
    return out


def _health_email(problems: list[dict]) -> tuple[str, str, str]:
    subject = "Schools Leads: run problems"
    rows_html, rows_text = [], []
    for p in problems:
        when = p["finished"].astimezone(IST).strftime("%d %b %H:%M IST") if p["finished"] else "never"
        stages = ", ".join(p["stages"]) or "–"
        rows_html.append(f'<tr><td style="padding:6px 8px;border-bottom:1px solid #ece9f2"><b>{_esc(p["name"])}</b></td>'
                         f'<td style="padding:6px 8px;border-bottom:1px solid #ece9f2">{_esc(p["status"])}</td>'
                         f'<td style="padding:6px 8px;border-bottom:1px solid #ece9f2">{_esc(when)}</td>'
                         f'<td style="padding:6px 8px;border-bottom:1px solid #ece9f2">{_esc(stages)}</td>'
                         f'<td style="padding:6px 8px;border-bottom:1px solid #ece9f2">{_esc("; ".join(p["issues"]))}</td></tr>')
        rows_text.append(f"- {p['name']}: {p['status']}, last finished {when}; failing: {stages}; {'; '.join(p['issues'])}")
    head = "".join(f'<th style="text-align:left;padding:6px 8px;font-size:12px;color:#8a8494">{h}</th>'
                   for h in ("City", "Status", "Last finished", "Failing stages", "Problem"))
    html = _wrap(f'<h1 style="font-size:21px;margin:10px 0 6px">Run problems</h1>'
                 f'<p style="margin:0 0 14px;color:#55505f">{len(problems)} of {len(CITIES)} cities need a look.</p>'
                 f'<table role="presentation" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:14px">'
                 f'<tr>{head}</tr>{"".join(rows_html)}</table>'
                 f'<p style="margin:24px 0">{_button(site_url(), "Open Schools Leads")}</p>')
    text = "Run problems:\n" + "\n".join(rows_text) + f"\n\n{site_url()}"
    return subject, html, text


def check_run_health(now: datetime | None = None) -> int:
    """Once a day after 09:00 IST: email the run problems, if any. Returns how many cities had problems
    (0 when it was not time yet, already done today, or all is well)."""
    now = _utc(now) or datetime.now(UTC)
    local = now.astimezone(IST)
    if local.hour < HEALTH_HOUR_IST:
        return 0
    today = local.date().isoformat()
    with db.engine.connect() as conn:
        if _get(conn, HEALTH_KEY) == today:
            return 0
    problems = run_problems(now)
    sent = True
    if problems:
        to = health_recipients()
        sent = bool(to) and mailer.configured() and mailer.send(to, *_health_email(problems))
        if sent:
            log.warning("Run problems emailed: %s", ", ".join(p["city"] for p in problems))
    if sent:   # a failed send is tried again on the next check
        with db.engine.begin() as conn:
            _put(conn, HEALTH_KEY, today)
    return len(problems) if sent else 0


def alerts_enabled() -> bool:
    if os.environ.get("LEAD_ALERTS", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    return mailer.configured() or bool(os.environ.get("GCHAT_WEBHOOK_URL", "").strip())


_started = False


def start_alert_loop() -> bool:
    """Start the background alert thread once. Returns whether it is running."""
    global _started
    if _started:
        return True
    if not alerts_enabled():
        log.info("Lead alerts off (LEAD_ALERTS=0, or no RESEND_API / GCHAT_WEBHOOK_URL)")
        return False
    try:
        minutes = max(1.0, float(os.environ.get("LEAD_ALERT_MINUTES", "30")))
    except ValueError:
        minutes = 30.0

    def loop():
        while True:
            try:
                send_lead_alert()
            except Exception:
                log.exception("Lead alert failed")
            try:
                check_run_health()
            except Exception:
                log.exception("Run health check failed")
            time.sleep(minutes * 60)

    threading.Thread(target=loop, name="lead-alerts", daemon=True).start()
    _started = True
    log.info("Lead alerts every %g minutes", minutes)
    return True
