"""Onboard a won school to portal.cittaa.in from the lead desk, so it is entered once.

    GET  /api/onboarding                    onboarded leads (for the "On portal" badge), team only
    POST /api/onboarding                    {post_id, name, slug?, principal_name, principal_email, package?,
                                             send_welcome?}  admins only, lead must be Won
    GET  /api/onboarding/{post_id}/status   the school's programme on the portal (signed in? reports filed?)
    POST /api/onboarding/{post_id}/welcome  send the principal's welcome email now, admins only

No email goes to a school unless the admin ticks "send the welcome email" or presses Send welcome.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import auth, db, portal_link, team

UTC = timezone.utc
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,38}[a-z0-9])$")
router = APIRouter()


def _signed_in(request: Request) -> dict:
    u = getattr(request.state, "user", None) or auth.current_user(request)
    if u:
        return u
    if auth.required():
        raise HTTPException(status_code=401, detail="Sign in first")
    return {"email": "local@localhost", "name": "Local user"}


def _admin(request: Request) -> dict:
    u = auth.current_user(request) or getattr(request.state, "user", None)
    if not u or not team.is_admin(u.get("email")):
        raise HTTPException(status_code=403, detail="Admins only")
    return u


def _iso(v):
    if v is None:
        return None
    if v.tzinfo is None:
        v = v.replace(tzinfo=UTC)
    return v.isoformat()


def _out(r) -> dict:
    return {"post_id": r["post_id"], "school": r["school_name"], "slug": r["portal_slug"], "url": r["portal_url"],
            "onboarded_by": r["onboarded_by"], "onboarded_at": _iso(r["onboarded_at"]),
            "welcome_sent_at": _iso(r["welcome_sent_at"])}


def _row(post_id: str):
    with db.engine.connect() as conn:
        return conn.execute(select(db.portal_onboardings).where(db.portal_onboardings.c.post_id == post_id)).mappings().first()


def _fail(e: portal_link.PortalError):
    body = {"error": str(e)}
    if e.body.get("slug"):
        body["slug"] = e.body["slug"]
    return JSONResponse(body, status_code=e.status if e.status in (400, 409, 503) else 502)


@router.get("/api/onboarding")
def onboarding_list(request: Request):
    _signed_in(request)
    with db.engine.connect() as conn:
        rows = conn.execute(select(db.portal_onboardings)).mappings().all()
    return JSONResponse({"enabled": portal_link.enabled(), "onboarded": [_out(r) for r in rows]},
                        headers={"Cache-Control": "no-store"})


@router.post("/api/onboarding")
async def onboard(request: Request):
    admin = _admin(request)
    try:
        b = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Send JSON")
    if not isinstance(b, dict) or not isinstance(b.get("post_id"), str):
        raise HTTPException(status_code=400, detail="post_id is required")
    pid = b["post_id"][:20]
    name = str(b.get("name") or "").strip()[:160]
    slug = str(b.get("slug") or "").strip().lower()[:40]
    p_name = str(b.get("principal_name") or "").strip()[:120]
    p_email = str(b.get("principal_email") or "").strip().lower()[:254]
    package = str(b.get("package") or "").strip()[:80]
    if not name:
        raise HTTPException(status_code=400, detail="Enter the school name.")
    if slug and not SLUG_RE.match(slug):
        raise HTTPException(status_code=400, detail="The portal address must be 3 to 40 lower-case letters or numbers (hyphens allowed inside).")
    if not EMAIL_RE.match(p_email):
        raise HTTPException(status_code=400, detail="Enter the principal's email address.")

    P, C, S = db.school_posts, db.lead_claims, db.schools
    with db.engine.connect() as conn:
        post = conn.execute(select(P).where(P.c.id == pid)).mappings().first()
        if not post:
            raise HTTPException(status_code=404, detail="No such lead")
        claim = conn.execute(select(C).where(C.c.post_id == pid)).mappings().first()
        school = conn.execute(select(S).where(S.c.id == post["school_id"])).mappings().first() if post["school_id"] else None
    if not claim or claim["status"] != "won":
        raise HTTPException(status_code=409, detail="Mark the lead as Won before onboarding it.")
    existing = _row(pid)
    if existing:
        return {"created": False, "onboarding": _out(existing)}

    body = {"sales_ref": f"leads:{pid}", "requested_by": admin.get("email", ""), "package": package,
            "send_welcome": bool(b.get("send_welcome")),
            "school": {"name": name, "slug": slug, "city": post["city"],
                       "address": (school or {}).get("address") or "", "aff_no": (school or {}).get("aff_no") or ""},
            "principal": {"name": p_name, "email": p_email}}
    try:
        _, j = portal_link.call("/api/integrations/sales/onboard", body)
    except portal_link.PortalError as e:
        return _fail(e)
    s = j.get("school") or {}
    if not s.get("slug") or not s.get("url"):
        return JSONResponse({"error": "The portal did not return the new school."}, status_code=502)
    now = datetime.now(UTC)
    sent = s.get("welcome_sent_at")
    with db.engine.begin() as conn:
        try:
            with conn.begin_nested():
                conn.execute(db.portal_onboardings.insert().values(
                    post_id=pid, sales_ref=body["sales_ref"], school_id=post["school_id"], school_name=s.get("name") or name,
                    portal_slug=s["slug"], portal_url=s["url"], onboarded_by=admin.get("email", ""), onboarded_at=now,
                    welcome_sent_at=now if sent else None))
        except IntegrityError:
            pass   # pressed twice at once: the portal returned the same school both times
    return {"created": bool(j.get("created")), "email": j.get("email"), "onboarding": _out(_row(pid)), "portal": s}


@router.get("/api/onboarding/{post_id}/status")
def onboarding_status(post_id: str, request: Request):
    _signed_in(request)
    r = _row(post_id[:20])
    if not r:
        raise HTTPException(status_code=404, detail="This lead has not been onboarded.")
    try:
        _, j = portal_link.call("/api/integrations/sales/status", {"sales_ref": r["sales_ref"]})
    except portal_link.PortalError as e:
        return _fail(e)
    return JSONResponse({"onboarding": _out(r), "portal": j.get("school") or {}}, headers={"Cache-Control": "no-store"})


@router.post("/api/onboarding/{post_id}/welcome")
def onboarding_welcome(post_id: str, request: Request):
    _admin(request)
    r = _row(post_id[:20])
    if not r:
        raise HTTPException(status_code=404, detail="This lead has not been onboarded.")
    try:
        _, j = portal_link.call("/api/integrations/sales/welcome", {"sales_ref": r["sales_ref"]})
    except portal_link.PortalError as e:
        return _fail(e)
    if (j.get("email") or {}).get("sent"):
        with db.engine.begin() as conn:
            conn.execute(db.portal_onboardings.update().where(db.portal_onboardings.c.post_id == r["post_id"])
                         .values(welcome_sent_at=datetime.now(UTC)))
    return {"email": j.get("email"), "onboarding": _out(_row(r["post_id"])), "portal": j.get("school") or {}}
