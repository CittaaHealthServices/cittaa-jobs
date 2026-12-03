"""Web server: the Schools Leads page plus a small JSON API it reads from."""
from __future__ import annotations

import json
import re
import logging
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import urllib.parse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import desc, or_, select

from . import auth, collect, db, mailer, notify, team
from .roles import CITIES

STATIC = Path(__file__).resolve().parent.parent / "static"
UTC = timezone.utc
KEEP_DAYS = 120

@asynccontextmanager
async def lifespan(_app):
    db.init()
    try:
        collect.renormalise()
    except Exception:
        log.exception("Could not tidy saved locations")
    if os.environ.get("LEAD_ALERTS", "1").strip().lower() not in ("0", "false"):
        try:
            notify.start_alert_loop()
        except Exception:
            log.exception("Could not start lead alerts")
    yield


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
for _noisy in ("JobSpy", "jobspy", "urllib3", "httpx"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

app = FastAPI(title="Schools Leads", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
IS_HTTPS = os.environ.get("RAILWAY_ENVIRONMENT") is not None or os.environ.get("PUBLIC_URL", "").startswith("https")
OPEN_PATHS = {"/login", "/auth/google", "/auth/google/callback", "/healthz", "/api/run", "/favicon.ico",
              "/api/ingest/instagram", "/api/ingest/instagram/seen",
              "/api/ingest/instagram/state", "/api/auth-status",
              "/api/admin/welcome", "/api/admin/lead-alert"}  # the /api ones check their own key


@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    path = request.url.path
    if not auth.required() or path in OPEN_PATHS or path.startswith("/static/"):
        return await call_next(request)
    user = auth.current_user(request)
    if user is None:
        if path.startswith("/api/"):
            return JSONResponse({"error": "Sign in first"}, status_code=401)
        nxt = path + (("?" + request.url.query) if request.url.query else "")
        return RedirectResponse("/login?next=" + urllib.parse.quote(nxt), status_code=303)
    request.state.user = user
    return await call_next(request)


@app.get("/login")
def login_page(request: Request):
    if auth.enabled() and auth.current_user(request):
        return RedirectResponse(auth.safe_next(request.query_params.get("next")), status_code=303)
    return FileResponse(STATIC / "login.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/auth-status")
def auth_status():
    """For the sign-in page: whether Google sign-in is set up."""
    return JSONResponse({"enabled": auth.enabled()}, headers={"Cache-Control": "no-store"})


@app.get("/auth/google")
def google_start(request: Request, next: str = "/"):
    if not auth.enabled():
        return RedirectResponse("/login?error=" + urllib.parse.quote("Google sign-in isn't set up yet."), status_code=303)
    state = secrets.token_urlsafe(24)
    resp = RedirectResponse(auth.google_redirect(request, state), status_code=303)
    resp.set_cookie(auth.STATE_COOKIE, auth.sign({"s": state, "next": auth.safe_next(next), "exp": int(time.time()) + 600}),
                    max_age=600, httponly=True, secure=IS_HTTPS, samesite="lax")
    return resp


@app.get("/auth/google/callback")
def google_done(request: Request, code: str = "", state: str = "", error: str = ""):
    def fail(msg):
        r = RedirectResponse("/login?error=" + urllib.parse.quote(msg), status_code=303)
        r.delete_cookie(auth.STATE_COOKIE)
        return r
    if error:
        return fail("Google sign-in was cancelled.")
    st = auth.unsign(request.cookies.get(auth.STATE_COOKIE))
    if not st or not code or not secrets.compare_digest(str(st.get("s", "")), state):
        return fail("That sign-in took too long or came from another tab. Try again.")
    user, err = auth.finish_google(request, code)
    if err:
        log.info("Sign-in refused: %s", err)
        return fail(err)
    log.info("Signed in: %s", user["email"])
    resp = RedirectResponse(auth.safe_next(st.get("next")), status_code=303)
    resp.delete_cookie(auth.STATE_COOKIE)
    resp.set_cookie(auth.COOKIE, auth.session_cookie(user["email"], user["name"]), max_age=auth.SESSION_DAYS * 86400,
                    httponly=True, secure=IS_HTTPS, samesite="lax")
    return resp


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login?signed_out=1", status_code=303)
    resp.delete_cookie(auth.COOKIE)
    return resp


@app.get("/api/me")
def me(request: Request):
    u = getattr(request.state, "user", None)
    out = {"auth": auth.enabled(), "email": u and u["email"], "name": u and u.get("name")}
    if u:
        out["team"] = team.team_members()
    return out
log = logging.getLogger("web")
_cache: dict = {"at": 0.0, "body": None}
_run_lock = threading.Lock()


def _iso(v):
    if v is None:
        return None
    if isinstance(v, datetime) and v.tzinfo is None:
        v = v.replace(tzinfo=UTC)
    return v.isoformat()


def _run_out(r) -> dict:
    return {"id": r["id"], "started_at": _iso(r["started_at"]), "finished_at": _iso(r["finished_at"]),
            "status": r["status"], "backfill": bool(r["backfill"]), "new_jobs": r["new_jobs"] or 0,
            "seen_jobs": r["seen_jobs"] or 0, "stats": json.loads(r["stats"]) if r["stats"] else None}


def _build() -> dict:
    J, R = db.jobs, db.runs
    cutoff = datetime.now(UTC) - timedelta(days=KEEP_DAYS)
    with db.engine.connect() as conn:
        rows = conn.execute(
            select(J).where(or_(J.c.last_seen >= cutoff, J.c.first_seen >= cutoff)).order_by(desc(J.c.first_seen))
        ).mappings().all()
        runs = conn.execute(select(R).order_by(desc(R.c.id)).limit(14)).mappings().all()
    jobs = [{
        "id": r["id"], "role": r["role"], "title": r["title"], "company": r["company"], "city": r["city"],
        "state": r["state"], "location": r["location_raw"], "remote": bool(r["is_remote"]),
        "type": r["job_type"], "exp": r["experience"], "smin": r["salary_min"], "smax": r["salary_max"],
        "sint": r["salary_interval"], "scur": r["salary_currency"], "url": r["url"],
        "sources": json.loads(r["sources"]), "posted": r["date_posted"].isoformat() if r["date_posted"] else None,
        "first_seen": _iso(r["first_seen"]), "run": r["first_run_id"],
    } for r in rows]
    done = [r for r in runs if r["status"] != "running"]
    return {"generated_at": datetime.now(UTC).isoformat(), "jobs": jobs,
            "latest_run": _run_out(done[0]) if done else None,
            "running": any(r["status"] == "running" for r in runs),
            "runs": [_run_out(r) for r in runs]}


def _build_schools() -> dict:
    P, S, R = db.school_posts, db.schools, db.city_runs
    cutoff = datetime.now(UTC) - timedelta(days=KEEP_DAYS)
    with db.engine.connect() as conn:
        posts = conn.execute(select(P).where(P.c.last_seen >= cutoff).order_by(desc(P.c.first_seen))).mappings().all()
        sch = conn.execute(select(S).where(S.c.active.is_(True))).mappings().all()
        runs = conn.execute(select(R).order_by(desc(R.c.id)).limit(200)).mappings().all()
    latest, running = {}, set()
    for r in runs:
        if r["status"] == "running":
            running.add(r["city"])
        elif r["city"] not in latest:
            latest[r["city"]] = {"id": r["id"], "status": r["status"], "first": bool(r["first"]),
                                 "started_at": _iso(r["started_at"]), "finished_at": _iso(r["finished_at"]),
                                 "new_posts": r["new_posts"] or 0, "stats": json.loads(r["stats"]) if r["stats"] else None}
    types = {x["id"]: x["type"] for x in sch}
    read_at = {x["id"]: x["careers_read_at"] for x in sch}

    def still(p):
        """A careers posting is still listed if it was there the last time its school's pages were read
        (schools are read in round-robin buckets, not all every night). None: let the page decide."""
        at = read_at.get(p["school_id"]) if p["source"] == "careers" else None
        if at is None:
            return None
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        seen = p["last_seen"] if p["last_seen"].tzinfo else p["last_seen"].replace(tzinfo=UTC)
        return seen >= at - timedelta(hours=6)
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "cities": [{"key": k, "name": v["name"]} for k, v in CITIES.items()],
        "posts": [{"id": p["id"], "city": p["city"], "school_id": p["school_id"], "school": p["school_name"],
                   "type": types.get(p["school_id"]), "role": p["role"], "title": p["title"], "snippet": p["snippet"],
                   "url": p["url"], "source": p["source"], "sources": json.loads(p["sources"]), "location": p["location"],
                   "posted": p["date_posted"].isoformat() if p["date_posted"] else None,
                   "first_seen": _iso(p["first_seen"]), "last_seen": _iso(p["last_seen"]), "run": p["first_run_id"],
                   "still": still(p)}
                  for p in posts],
        "schools": [{"id": x["id"], "city": x["city"], "name": x["name"], "area": x["area"], "type": x["type"],
                     "website": x["website"], "careers": json.loads(x["careers_urls"] or "[]"), "instagram": x["instagram"],
                     "note": x["discover_note"], "checked": _iso(x["discovered_at"]),
                     "source": x["source"] or "csv", "aff_no": x["aff_no"], "head": x["head"],
                     "district": x["district"]} for x in sch],
        "latest": latest, "running": sorted(running),
    }


@app.get("/api/schools")
def api_schools():
    now = time.time()
    if _cache.get("schools") is None or now - _cache.get("schools_at", 0) > 60:
        _cache["schools"], _cache["schools_at"] = _build_schools(), now
    return JSONResponse(_cache["schools"], headers={"Cache-Control": "no-store"})


@app.get("/api/jobs")
def api_jobs():
    now = time.time()
    if _cache["body"] is None or now - _cache["at"] > 60:
        _cache["body"], _cache["at"] = _build(), now
    return JSONResponse(_cache["body"], headers={"Cache-Control": "no-store"})


@app.get("/healthz")
def health():
    with db.engine.connect() as conn:
        conn.execute(select(1))
    return {"ok": True}


@app.post("/api/run")
def trigger(key: str = Query(...), backfill: bool = False):
    """Start a collection now (used once after deploying, and for re-runs). Needs RUN_KEY."""
    expected = os.environ.get("RUN_KEY", "")
    if not expected or not secrets.compare_digest(key, expected):
        raise HTTPException(status_code=403, detail="Wrong key")
    if not _run_lock.acquire(blocking=False):
        return {"started": False, "reason": "a run is already going"}

    def work():
        try:
            collect.run(backfill=True if backfill else None)
        except Exception:
            log.exception("Manual run failed")
        finally:
            _cache["body"] = None
            _run_lock.release()

    threading.Thread(target=work, daemon=True).start()
    return {"started": True}


def _check_run_key(key: str) -> None:
    expected = os.environ.get("RUN_KEY", "")
    if not expected or not secrets.compare_digest(key, expected):
        raise HTTPException(status_code=403, detail="Wrong key")


@app.post("/api/admin/welcome")
def admin_welcome(key: str = Query(...), force: bool = False, email: str = ""):
    """Send the welcome email to team members who haven't had it (all of them with force=true,
    or only the comma-separated `email` addresses). Needs RUN_KEY."""
    _check_run_key(key)
    if not mailer.configured():
        raise HTTPException(status_code=400, detail="Email isn't set up (RESEND_API)")
    emails = [e.strip().lower() for e in email.split(",") if e.strip()] or None
    return notify.send_welcome(emails, force=force)


@app.post("/api/admin/lead-alert")
def admin_lead_alert(key: str = Query(...)):
    """Send the new-leads alert now. Needs RUN_KEY."""
    _check_run_key(key)
    return {"alerted": notify.send_lead_alert()}


@app.post("/api/ingest/instagram")
async def ingest_instagram(request: Request):
    """Postings found on Instagram by the script that runs on a Cittaa Mac (instagram/run_instagram.py).
    Needs the INGEST_KEY header. Each item: shortcode, handle, role, title, city, and optionally school,
    location, snippet, posted (YYYY-MM-DD)."""
    expected = os.environ.get("INGEST_KEY", "")
    key = request.headers.get("X-Ingest-Key", "")
    if not expected or not secrets.compare_digest(key, expected):
        raise HTTPException(status_code=403, detail="Wrong key")
    body = await request.json()
    items = body.get("posts") if isinstance(body, dict) else None
    if not isinstance(items, list) or len(items) > 2000:
        raise HTTPException(status_code=400, detail="Send {\"posts\": [...]}")
    from .instagram_posts import parse_post
    from .roles import ROLES
    from .schools import _pid, save_posts
    # Items may be raw posts (caption and/or poster_text, as read in a browser): the site picks out the roles.
    expanded, seen = [], {}
    for it in items:
        if isinstance(it, dict) and ("caption" in it or "poster_text" in it) and "role" not in it:
            seen[str(it.get("shortcode"))] = str(it.get("posted") or date.today().isoformat())
            for p in parse_post(it.get("caption"), it.get("poster_text"), default_city=it.get("default_city") or None):
                expanded.append({**p, "shortcode": it.get("shortcode"), "handle": it.get("handle"), "posted": it.get("posted")})
        else:
            expanded.append(it)
    if seen:
        _remember_seen(seen)
    items = expanded
    by_city: dict[str, list] = {}
    skipped = 0
    for it in items:
        try:
            code, handle = str(it["shortcode"]), str(it["handle"]).lstrip("@")
            role, city, title = it["role"], it["city"], str(it["title"])[:140]
        except (KeyError, TypeError):
            skipped += 1
            continue
        if role not in ROLES or city not in CITIES or not re.fullmatch(r"[\w-]{5,40}", code) \
                or not re.fullmatch(r"[\w.]{1,40}", handle):
            skipped += 1
            continue
        posted = None
        try:
            posted = date.fromisoformat(it.get("posted") or "")
        except ValueError:
            pass
        school = (it.get("school") or "").strip()[:120]
        by_city.setdefault(city, []).append({
            "id": _pid("instagram", code, role), "school_name": school or f"School (via @{handle})", "role": role,
            "title": title, "snippet": (it.get("snippet") or None) and str(it["snippet"])[:300],
            "url": f"https://www.instagram.com/p/{code}/", "source": "instagram", "site": "instagram",
            "location": (it.get("location") or None) and str(it["location"])[:120], "date_posted": posted})
    now = datetime.now(UTC)
    new = 0
    with db.engine.begin() as conn:
        for city, posts in by_city.items():
            new += save_posts(conn, city, posts, None, now)
    _cache["schools"] = None
    return {"received": len(items), "saved": sum(map(len, by_city.values())), "new": new, "skipped": skipped}


def _ig_key_ok(request: Request) -> bool:
    expected = os.environ.get("INGEST_KEY", "")
    key = request.headers.get("X-Ingest-Key", "") or request.query_params.get("key", "")
    return bool(expected) and secrets.compare_digest(key, expected)


def _remember_seen(new: dict[str, str]) -> None:
    """Shortcodes of Instagram posts already read (kept 60 days), so a daily check skips them."""
    T = db.settings
    cutoff = (date.today() - timedelta(days=60)).isoformat()
    with db.engine.begin() as conn:
        row = conn.execute(select(T.c.value).where(T.c.key == "ig_seen")).first()
        seen = json.loads(row[0]) if row else {}
        seen.update(new)
        seen = {k: v for k, v in seen.items() if v >= cutoff}
        if row:
            conn.execute(T.update().where(T.c.key == "ig_seen").values(value=json.dumps(seen)))
        else:
            conn.execute(T.insert().values(key="ig_seen", value=json.dumps(seen)))


_DEFAULT_IG_ACCOUNTS = [
    {"handle": "teacher_jobs_hyderabad", "city": "hyderabad", "note": "MySchoolHR Hyderabad"},
    {"handle": "hyderabadjobs", "city": "hyderabad", "note": "general Hyderabad jobs"},
    {"handle": "teachingvacancydelhincr", "city": "delhi", "note": ""},
    {"handle": "schoolshiring", "city": "delhi", "note": ""},
    {"handle": "eduvacancy", "city": "", "note": "all India"},
    {"handle": "teachersrecruiter", "city": "", "note": "all India"},
    {"handle": "teachersjob.ind", "city": "", "note": "all India"},
    {"handle": "jobsyouprefer", "city": "", "note": "all India"},
]


_setting, _put_setting = db.get_setting, db.put_setting


@app.get("/api/ingest/instagram/state")
def instagram_state(request: Request):
    """What the daily Instagram check needs: the accounts to read and the last day it ran."""
    if not _ig_key_ok(request):
        raise HTTPException(status_code=403, detail="Wrong key")
    with db.engine.begin() as conn:
        accounts = _setting(conn, "ig_accounts", _DEFAULT_IG_ACCOUNTS)
        return {"accounts": accounts,
                "last_check": _setting(conn, "ig_last_check", None),
                "seen": sorted(_setting(conn, "ig_seen", {})),
                "schools": _ig_school_batch(conn, {a["handle"].lower() for a in accounts})}


def _ig_school_batch(conn, skip: set[str]) -> list[dict]:
    """Today's share of the schools' own Instagram accounts, round-robin over every city
    (IG_SCHOOLS_PER_DAY, default 40; cursor in settings `ig_rr`). Asking again the same day gives the
    same batch, so a re-run of the Mac script doesn't skip ahead."""
    try:
        per_day = max(0, int(os.environ.get("IG_SCHOOLS_PER_DAY", "40")))
    except ValueError:
        per_day = 40
    S = db.schools
    rows = conn.execute(select(S.c.id, S.c.city, S.c.name, S.c.instagram)
                        .where(S.c.active.is_(True), S.c.instagram.is_not(None)).order_by(S.c.id)).all()
    seen, cand = set(), []
    for r in rows:
        h = (r.instagram or "").strip().lstrip("@").lower()
        if h and h not in skip and h not in seen and re.fullmatch(r"[\w.]{1,40}", h):
            seen.add(h)
            cand.append({"handle": h, "city": r.city, "school_id": r.id, "school": r.name})
    if not cand or not per_day:
        return []
    today = date.today().isoformat()
    cur = _setting(conn, "ig_rr", None) or {}
    if cur.get("date") == today:
        start = int(cur.get("start", 0))
    else:
        start = int(cur.get("next", 0))
        start = start % len(cand)
        _put_setting(conn, "ig_rr", {"date": today, "start": start, "next": (start + per_day) % len(cand),
                                     "of": len(cand)})
    start %= len(cand)
    return [cand[(start + i) % len(cand)] for i in range(min(per_day, len(cand)))]


@app.post("/api/ingest/instagram/state")
async def instagram_state_update(request: Request):
    """{add: [{handle, city, note}], remove: [handle], checked: "YYYY-MM-DD", blocked: [handle]}"""
    if not _ig_key_ok(request):
        raise HTTPException(status_code=403, detail="Wrong key")
    body = await request.json()
    with db.engine.begin() as conn:
        accounts = _setting(conn, "ig_accounts", _DEFAULT_IG_ACCOUNTS)
        have = {a["handle"] for a in accounts}
        added = []
        for a in (body.get("add") or [])[:10]:
            h = str(a.get("handle", "")).strip().lstrip("@").lower()
            city = a.get("city") or ""
            if re.fullmatch(r"[\w.]{1,40}", h) and h not in have and (city == "" or city in CITIES):
                accounts.append({"handle": h, "city": city, "note": str(a.get("note") or "")[:120],
                                 "added": date.today().isoformat()})
                have.add(h)
                added.append(h)
        drop = {str(h).lstrip("@").lower() for h in (body.get("remove") or [])}
        accounts = [a for a in accounts if a["handle"] not in drop]
        for a in accounts:
            if a["handle"] in set(body.get("blocked") or []):
                a["blocked"] = date.today().isoformat()
        _put_setting(conn, "ig_accounts", accounts)
        if body.get("checked"):
            _put_setting(conn, "ig_last_check", str(body["checked"])[:10])
    return {"accounts": len(accounts), "added": added, "removed": sorted(drop & have)}


@app.get("/api/ingest/instagram/seen")
def instagram_seen(request: Request):
    if not _ig_key_ok(request):
        raise HTTPException(status_code=403, detail="Wrong key")
    with db.engine.connect() as conn:
        row = conn.execute(select(db.settings.c.value).where(db.settings.c.key == "ig_seen")).first()
    return {"seen": sorted(json.loads(row[0])) if row else []}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
