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
from sqlalchemy.exc import IntegrityError

from . import auth, collect, db, mailer, notify, outreach, team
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
    u = getattr(request.state, "user", None) or auth.current_user(request)
    out = {"auth": auth.enabled(), "email": u and u["email"], "name": u and u.get("name")}
    if u:
        out["team"] = team.team_members()
        out["is_admin"] = team.is_admin(u["email"])
        out["cities"] = [{"key": k, "name": v["name"]} for k, v in CITIES.items()]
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


def _aware(v):
    if v is not None and v.tzinfo is None:
        return v.replace(tzinfo=UTC)
    return v


def _chunks(seq, n=500):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _segment_cond(segment: str):
    """DB filter for a vertical. 'school' (default) also matches rows with no segment set (all legacy rows)."""
    S = db.schools
    if segment == "university":
        return S.c.segment == "university"
    return or_(S.c.segment.is_(None), S.c.segment == "school")


def _city_counts(conn, segment: str = "school") -> dict[str, dict]:
    """Per city: institutions tracked, checked at least once, with a website / careers page / Instagram, CBSE."""
    from sqlalchemy import case, func
    S = db.schools
    one = lambda cond: func.sum(case((cond, 1), else_=0))  # noqa: E731
    rows = conn.execute(select(
        S.c.city, func.count().label("total"),
        one(S.c.discovered_at.is_not(None)).label("checked"),
        one(S.c.careers_read_at.is_not(None)).label("read"),
        one(S.c.website.is_not(None) & (S.c.website != "")).label("websites"),
        one(S.c.careers_urls.is_not(None) & (S.c.careers_urls != "[]") & (S.c.careers_urls != "")).label("careers"),
        one(S.c.instagram.is_not(None) & (S.c.instagram != "")).label("instagram"),
        one(S.c.aff_no.is_not(None)).label("cbse"),
    ).where(S.c.active.is_(True), _segment_cond(segment)).group_by(S.c.city)).mappings().all()
    return {r["city"]: {k: int(r[k] or 0) for k in ("total", "checked", "read", "websites", "careers", "instagram", "cbse")}
            for r in rows}


def _build_schools() -> dict:
    """Leads (postings) plus per-city run status and counts. The school directory itself is paged
    separately (/api/schools/directory) so this stays small with 10,000+ schools."""
    P, S, R = db.school_posts, db.schools, db.city_runs
    cutoff = datetime.now(UTC) - timedelta(days=KEEP_DAYS)
    with db.engine.connect() as conn:
        posts = conn.execute(select(P).where(P.c.last_seen >= cutoff).order_by(desc(P.c.first_seen))).mappings().all()
        runs = conn.execute(select(R).order_by(desc(R.c.id)).limit(200)).mappings().all()
        ids = {p["school_id"] for p in posts if p["school_id"]}
        info = {}
        cols = (S.c.id, S.c.type, S.c.careers_read_at, S.c.website, S.c.aff_no, S.c.head, S.c.district, S.c.area,
                S.c.instagram)
        for part in _chunks(ids):
            for x in conn.execute(select(*cols).where(S.c.id.in_(part))).mappings():
                info[x["id"]] = x
        counts = _city_counts(conn, "school")
        ucounts = _city_counts(conn, "university")
        rr = {k: db.get_setting(conn, f"rr:{k}", None) for k in CITIES}
    latest, running = {}, set()
    for r in runs:
        if r["status"] == "running":
            running.add(r["city"])
        elif r["city"] not in latest:
            latest[r["city"]] = {"id": r["id"], "status": r["status"], "first": bool(r["first"]),
                                 "started_at": _iso(r["started_at"]), "finished_at": _iso(r["finished_at"]),
                                 "new_posts": r["new_posts"] or 0, "stats": json.loads(r["stats"]) if r["stats"] else None}

    def still(p):
        """A careers posting is still listed if it was there the last time its school's pages were read
        (schools are read in round-robin buckets, not all every night). None: let the page decide."""
        x = info.get(p["school_id"]) if p["source"] == "careers" else None
        at = _aware(x["careers_read_at"]) if x else None
        if at is None:
            return None
        return _aware(p["last_seen"]) >= at - timedelta(hours=6)

    def post(p):
        x = info.get(p["school_id"]) or {}
        return {"id": p["id"], "city": p["city"], "segment": p["segment"] or "school",
                "school_id": p["school_id"], "school": p["school_name"],
                "type": x.get("type"), "role": p["role"], "title": p["title"], "snippet": p["snippet"],
                "url": p["url"], "source": p["source"], "sources": json.loads(p["sources"]), "location": p["location"],
                "posted": p["date_posted"].isoformat() if p["date_posted"] else None,
                "first_seen": _iso(p["first_seen"]), "last_seen": _iso(p["last_seen"]), "run": p["first_run_id"],
                "still": still(p), "website": x.get("website"), "aff_no": x.get("aff_no"), "head": x.get("head"),
                "district": x.get("district") or x.get("area"), "instagram": x.get("instagram")}

    cities = []
    for k, v in CITIES.items():
        zeros = {"total": 0, "checked": 0, "read": 0, "websites": 0, "careers": 0, "instagram": 0, "cbse": 0}
        c = {"key": k, "name": v["name"], **(counts.get(k) or zeros), "uni": ucounts.get(k) or zeros}
        cur = rr.get(k) or {}
        c["rr"] = {"done": int(cur.get("next", 0)), "n": int(cur["n"]), "cycle": int(cur.get("cycle", 1)),
                   "runs": int(cur.get("runs", 0))} if cur.get("n") else None
        cities.append(c)
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "cities": cities,
        "posts": [post(p) for p in posts],
        "latest": latest, "running": sorted(running),
    }


@app.get("/api/schools")
def api_schools():
    now = time.time()
    if _cache.get("schools") is None or now - _cache.get("schools_at", 0) > 60:
        _cache["schools"], _cache["schools_at"] = _build_schools(), now
    return JSONResponse(_cache["schools"], headers={"Cache-Control": "no-store"})


DIRECTORY_PAGE = 100
SCHOOL_TYPES = ("K-12", "International", "Special")
UNI_TYPES = ("University", "College")


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@app.get("/api/schools/directory")
def api_school_directory(city: str = "", q: str = "", district: str = "", type: str = "", page: int = 1,
                         csv: bool = False, segment: str = "school"):
    """The schools we track, 100 a page, searched and filtered on the server. Schools with openings in
    the last 30 days come first. `type` is K-12 / International / Special, or CBSE for directory schools.
    `districts` lists the districts (with school counts) for the chosen city's filter.
    With csv=true answers every matching school as a CSV file instead."""
    from sqlalchemy import func
    S, P = db.schools, db.school_posts
    if city and city not in CITIES:
        raise HTTPException(status_code=400, detail="Unknown city")
    q = q.strip()[:80]
    conds = [S.c.active.is_(True), _segment_cond(segment)]
    if city:
        conds.append(S.c.city == city)
    if district:
        conds.append(func.upper(func.coalesce(S.c.district, S.c.area, "")) == district.strip().upper())
    if type == "CBSE":
        conds.append(S.c.aff_no.is_not(None))
    elif type in SCHOOL_TYPES or type in UNI_TYPES:
        conds.append(S.c.type == type)
    elif type:
        raise HTTPException(status_code=400, detail="Unknown type")
    if q:
        pat = _like(q)
        conds.append(or_(*(col.ilike(pat, escape="\\") for col in (S.c.name, S.c.area, S.c.district, S.c.aff_no,
                                                                     S.c.website, S.c.address))))
    since = datetime.now(UTC) - timedelta(days=30)
    opens = (select(P.c.school_id, func.count().label("n")).where(P.c.school_id.is_not(None), P.c.first_seen >= since)
             .group_by(P.c.school_id).subquery())
    n_open = func.coalesce(opens.c.n, 0)
    base = select(S, n_open.label("open")).select_from(S.outerjoin(opens, opens.c.school_id == S.c.id)).where(*conds)
    page = max(1, page)
    with db.engine.connect() as conn:
        total = conn.execute(select(func.count()).select_from(S).where(*conds)).scalar() or 0
        ordered = base.order_by(desc(n_open), S.c.name, S.c.id)
        if not csv:
            ordered = ordered.limit(DIRECTORY_PAGE).offset((page - 1) * DIRECTORY_PAGE)
        rows = conn.execute(ordered).mappings().all()
        districts = []
        if city:
            dcol = func.coalesce(S.c.district, S.c.area)
            districts = [{"name": d, "schools": n} for d, n in conn.execute(
                select(dcol, func.count()).where(S.c.active.is_(True), S.c.city == city, dcol.is_not(None), dcol != "")
                .group_by(dcol).order_by(dcol)).all()]

    def out(x):
        return {"id": x["id"], "city": x["city"], "name": x["name"], "area": x["area"], "type": x["type"],
                "website": x["website"], "careers": json.loads(x["careers_urls"] or "[]"), "instagram": x["instagram"],
                "note": x["discover_note"], "checked": _iso(x["discovered_at"]), "read": _iso(x["careers_read_at"]),
                "source": x["source"] or "csv", "aff_no": x["aff_no"], "head": x["head"], "district": x["district"],
                "address": x["address"], "level": x["level"], "open": int(x["open"] or 0)}
    if csv:
        import csv as _csv
        import io
        buf = io.StringIO()
        w = _csv.writer(buf)
        w.writerow(["City", "School", "Area", "District", "Type", "CBSE affiliation", "Principal", "Address",
                    "Website", "Careers pages", "Instagram", "Openings (30 days)"])
        for x in map(out, rows):
            w.writerow([CITIES[x["city"]]["name"] if x["city"] in CITIES else x["city"], x["name"], x["area"],
                        x["district"], x["type"], x["aff_no"], x["head"], x["address"], x["website"],
                        " | ".join(x["careers"]), f"https://www.instagram.com/{x['instagram']}/" if x["instagram"] else "",
                        x["open"]])
        name = f"cittaa-schools-{city or 'all'}-{date.today().isoformat()}.csv"
        from fastapi.responses import Response
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
    return JSONResponse({"total": total, "page": page, "per_page": DIRECTORY_PAGE,
                         "pages": max(1, -(-total // DIRECTORY_PAGE)), "schools": [out(x) for x in rows],
                         "districts": districts}, headers={"Cache-Control": "no-store"})


# ---------- claims: who on the team is working which lead ----------
CLAIM_STATUSES = ("new", "contacted", "meeting", "won", "lost")
LOCAL_USER = {"email": "local@localhost", "name": "Local user"}


def _user(request: Request) -> dict:
    u = getattr(request.state, "user", None)
    if u:
        return u
    if auth.required():  # the sign-in middleware should already have stopped this request
        raise HTTPException(status_code=401, detail="Sign in first")
    return LOCAL_USER  # local development without sign-in


def _claim_out(r) -> dict:
    return {"post_id": r["post_id"], "email": r["email"], "name": r["name"], "status": r["status"],
            "note": r["note"], "claimed_at": _iso(r["claimed_at"]), "updated_at": _iso(r["updated_at"])}


@app.get("/api/claims")
def api_claims(request: Request):
    u = _user(request)
    C = db.lead_claims
    with db.engine.connect() as conn:
        rows = conn.execute(select(C).order_by(desc(C.c.claimed_at))).mappings().all()
    return JSONResponse({"me": u["email"], "statuses": list(CLAIM_STATUSES), "claims": [_claim_out(r) for r in rows]},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/claims")
async def api_claim(request: Request):
    """{post_id, status?, note?, release?}: claim a lead (status "new" unless given), change its status or
    note, or release it. Only the person who claimed a lead can change or release it (409 otherwise)."""
    u = _user(request)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Send JSON")
    if not isinstance(body, dict) or not isinstance(body.get("post_id"), str):
        raise HTTPException(status_code=400, detail="post_id is required")
    pid = body["post_id"][:20]
    status = body.get("status")
    if status is not None and status not in CLAIM_STATUSES:
        raise HTTPException(status_code=400, detail="status must be one of " + ", ".join(CLAIM_STATUSES))
    note = body.get("note")
    if note is not None:
        note = str(note).strip()[:500] or None
    C, P = db.lead_claims, db.school_posts
    now = datetime.now(UTC)
    with db.engine.begin() as conn:
        if not conn.execute(select(P.c.id).where(P.c.id == pid)).first():
            raise HTTPException(status_code=404, detail="No such lead")
        cur = conn.execute(select(C).where(C.c.post_id == pid)).mappings().first()
        if cur and cur["email"].lower() != u["email"].lower():
            return JSONResponse({"error": f"Already claimed by {cur['name'] or cur['email']}",
                                 "claim": _claim_out(cur)}, status_code=409)
        if body.get("release"):
            if cur:
                conn.execute(C.delete().where(C.c.post_id == pid))
            return {"released": True, "post_id": pid}
        if cur:
            vals = {"updated_at": now}
            if status:
                vals["status"] = status
            if "note" in body:
                vals["note"] = note
            conn.execute(C.update().where(C.c.post_id == pid).values(**vals))
        else:
            try:
                with conn.begin_nested():
                    conn.execute(C.insert().values(post_id=pid, email=u["email"], name=u.get("name") or u["email"],
                                                   claimed_at=now, updated_at=now, status=status or "new", note=note))
            except IntegrityError:  # someone claimed it a moment ago
                cur = conn.execute(select(C).where(C.c.post_id == pid)).mappings().first()
                return JSONResponse({"error": f"Already claimed by {cur['name'] or cur['email']}",
                                     "claim": _claim_out(cur)}, status_code=409)
        row = conn.execute(select(C).where(C.c.post_id == pid)).mappings().first()
    return {"claim": _claim_out(row)}


# ---------- contacts: the call sheet, and outreach drafts (nothing is sent here) ----------
def _phones(v):
    return outreach.as_json_phones(v)


@app.get("/api/contacts")
def api_contacts(request: Request, city: str = "", district: str = "", q: str = "", have: str = "",
                 page: int = 1, csv: bool = False, segment: str = "school"):
    """The call sheet: active schools with phone, e-mail, principal and current openings. Schools with
    open roles come first, then those we can reach by phone, then by name. `have`=phone|email|any limits
    it to schools with that contact. With csv=true, downloads the whole filtered sheet."""
    _user(request)   # team only
    from sqlalchemy import func
    S, P = db.schools, db.school_posts
    if city and city not in CITIES:
        raise HTTPException(status_code=400, detail="Unknown city")
    q = q.strip()[:80]
    conds = [S.c.active.is_(True), _segment_cond(segment)]
    if city:
        conds.append(S.c.city == city)
    if district:
        conds.append(func.upper(func.coalesce(S.c.district, S.c.area, "")) == district.strip().upper())
    if have == "phone":
        conds.append(S.c.phone.is_not(None))
    elif have == "email":
        conds.append(S.c.email.is_not(None))
    elif have == "any":
        conds.append(or_(S.c.phone.is_not(None), S.c.email.is_not(None)))
    elif have:
        raise HTTPException(status_code=400, detail="have must be phone, email or any")
    if q:
        pat = _like(q)
        conds.append(or_(*(col.ilike(pat, escape="\\") for col in
                           (S.c.name, S.c.area, S.c.district, S.c.head, S.c.phone, S.c.email))))
    since = datetime.now(UTC) - timedelta(days=30)
    opens = (select(P.c.school_id, func.count().label("n")).where(P.c.school_id.is_not(None), P.c.first_seen >= since)
             .group_by(P.c.school_id).subquery())
    n_open = func.coalesce(opens.c.n, 0)
    base = select(S, n_open.label("open")).select_from(S.outerjoin(opens, opens.c.school_id == S.c.id)).where(*conds)
    page = max(1, page)
    with db.engine.connect() as conn:
        total = conn.execute(select(func.count()).select_from(S).where(*conds)).scalar() or 0
        reachable = conn.execute(select(func.count()).select_from(S).where(
            *conds, or_(S.c.phone.is_not(None), S.c.email.is_not(None)))).scalar() or 0
        ordered = base.order_by(desc(n_open), desc(S.c.phone.is_not(None)), desc(S.c.email.is_not(None)),
                                S.c.name, S.c.id)
        if not csv:
            ordered = ordered.limit(DIRECTORY_PAGE).offset((page - 1) * DIRECTORY_PAGE)
        rows = conn.execute(ordered).mappings().all()
        ids = [x["id"] for x in rows]
        roles_by: dict[str, list[str]] = {}
        if ids:
            for sid, role in conn.execute(select(P.c.school_id, P.c.role).where(
                    P.c.school_id.in_(ids), P.c.first_seen >= since).distinct()):
                roles_by.setdefault(sid, []).append(role)
        districts = []
        if city:
            dcol = func.coalesce(S.c.district, S.c.area)
            districts = [{"name": d, "schools": n} for d, n in conn.execute(
                select(dcol, func.count()).where(S.c.active.is_(True), S.c.city == city, dcol.is_not(None), dcol != "")
                .group_by(dcol).order_by(dcol)).all()]

    def out(x):
        roles = outreach.openings_for([{"role": r} for r in roles_by.get(x["id"], [])])
        return {"id": x["id"], "city": x["city"], "name": x["name"], "area": x["area"],
                "district": x["district"], "type": x["type"], "head": x["head"], "website": x["website"],
                "phone": _phones(x["phone"]), "email": _phones(x["email"]),
                "contact_source": x["contact_source"], "open": int(x["open"] or 0), "open_roles": roles}
    if csv:
        import csv as _csv
        import io
        buf = io.StringIO()
        w = _csv.writer(buf)
        w.writerow(["City", "School", "Area", "District", "Type", "Principal", "Phone", "Email", "Website",
                    "Open roles (30d)", "Openings (30d)", "Contact source"])
        for x in map(out, rows):
            w.writerow([CITIES[x["city"]]["name"] if x["city"] in CITIES else x["city"], x["name"], x["area"],
                        x["district"], x["type"], x["head"], "; ".join(x["phone"]), "; ".join(x["email"]),
                        x["website"], ", ".join(x["open_roles"]), x["open"], x["contact_source"] or ""])
        name = f"cittaa-call-sheet-{city or 'all'}-{date.today().isoformat()}.csv"
        from fastapi.responses import Response
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
    return JSONResponse({"total": total, "reachable": reachable, "page": page, "per_page": DIRECTORY_PAGE,
                         "pages": max(1, -(-total // DIRECTORY_PAGE)), "schools": [out(x) for x in rows],
                         "districts": districts}, headers={"Cache-Control": "no-store"})


@app.get("/api/outreach")
def api_outreach(request: Request, school_id: str = "", post_id: str = ""):
    """Draft outreach for one school: an intro e-mail, a follow-up and a phone call script, personalised.
    Pass school_id (a directory school) or post_id (a lead). Nothing is sent — these are drafts to review."""
    _user(request)
    S, P = db.schools, db.school_posts
    since = datetime.now(UTC) - timedelta(days=90)
    with db.engine.connect() as conn:
        school = None
        if school_id:
            school = conn.execute(select(S).where(S.c.id == school_id)).mappings().first()
        elif post_id:
            post = conn.execute(select(P).where(P.c.id == post_id)).mappings().first()
            if not post:
                raise HTTPException(status_code=404, detail="No such lead")
            if post["school_id"]:
                school = conn.execute(select(S).where(S.c.id == post["school_id"])).mappings().first()
            if not school:   # a job-board lead with no matched directory school
                school = {"name": post["school_name"], "city": post["city"], "area": post["location"],
                          "head": None, "phone": None, "email": None, "website": None}
        else:
            raise HTTPException(status_code=400, detail="Pass school_id or post_id")
        if not school:
            raise HTTPException(status_code=404, detail="No such school")
        school = dict(school)
        roles = []
        if school.get("id"):
            roles = [r for (r,) in conn.execute(select(P.c.role).where(
                P.c.school_id == school["id"], P.c.first_seen >= since).distinct())]
    openings = outreach.openings_for([{"role": r} for r in roles])
    return JSONResponse({
        "school": {"name": school.get("name"), "head": school.get("head"),
                   "phone": _phones(school.get("phone")), "email": _phones(school.get("email")),
                   "website": school.get("website"), "open_roles": openings},
        "intro": outreach.intro(school, openings), "follow_up": outreach.follow_up(school),
        "call_script": outreach.call_script(school, openings),
        "note": "Drafts only — review and send yourself; nothing is sent automatically."},
        headers={"Cache-Control": "no-store"})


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


# ---------- admin: team management + per-city run (signed-in admins only) ----------
def _require_admin(request: Request) -> dict:
    u = auth.current_user(request) or getattr(request.state, "user", None)
    if not u or not team.is_admin(u.get("email")):
        raise HTTPException(status_code=403, detail="Admins only")
    return u


@app.get("/api/team")
def team_list(request: Request):
    _require_admin(request)
    return JSONResponse({"members": team.team_members(), "owner": team.admin_defaults()},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/team")
async def team_add(request: Request):
    admin = _require_admin(request)
    body = await request.json()
    try:
        m = team.add_member(body.get("email", ""), body.get("name", ""), bool(body.get("admin")),
                            by=admin["email"])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "member": m, "members": team.team_members()}


@app.post("/api/team/remove")
async def team_remove(request: Request):
    admin = _require_admin(request)
    body = await request.json()
    email = (body.get("email") or "").strip().lower()
    if email == (admin.get("email") or "").lower():
        raise HTTPException(status_code=400, detail="You can't remove your own access.")
    try:
        team.remove_member(email)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "members": team.team_members()}


_city_lock = threading.Lock()
_cities_running: set[str] = set()


@app.post("/api/run/city")
async def run_city(request: Request):
    """Start one city's collection now (admin only), in the web process, like the nightly runner.
    No-ops if that city is already running (here or on its cron runner)."""
    _require_admin(request)
    body = await request.json()
    city = (body.get("city") or "").strip().lower()
    if city not in CITIES:
        raise HTTPException(status_code=400, detail="Unknown city")
    with _city_lock:
        if city in _cities_running:
            return {"started": False, "city": city, "reason": "A run for this city is already going."}
        with db.engine.connect() as conn:
            row = conn.execute(select(db.city_runs).where(
                db.city_runs.c.city == city, db.city_runs.c.status == "running"
            ).order_by(desc(db.city_runs.c.id)).limit(1)).mappings().first()
        started_at = row["started_at"] if row else None
        if started_at is not None:
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=UTC)
            if datetime.now(UTC) - started_at < timedelta(hours=2):
                return {"started": False, "city": city, "reason": "A run for this city is already going."}
        _cities_running.add(city)

    def work():
        from . import schools
        try:
            schools.run(city)
        except Exception:
            log.exception("Manual city run failed: %s", city)
        finally:
            _cities_running.discard(city)
            _cache["body"] = None

    threading.Thread(target=work, daemon=True).start()
    return {"started": True, "city": city}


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


# ---------- onboarding a won school to portal.cittaa.in (app/onboarding.py) ----------
from . import onboarding  # noqa: E402

app.include_router(onboarding.router)
