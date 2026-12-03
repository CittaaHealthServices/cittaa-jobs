"""Who may sign in to Schools Leads, and who is an admin.

Three layers, in order of precedence:
  1. ALLOWED_EMAILS (comma separated) on the web service — if set, it is the exact list and the DB is ignored.
     Kept for an emergency override from the environment.
  2. The team_members table — the normal case: admins add/remove people and grant admin from the Admin area
     in the app. Seeded once from TEAM below.
  3. TEAM below — the built-in default, used only to seed an empty table.

ADMIN_EMAILS (comma separated, default sairam@cittaa.in) are always allowed and always admin, so the owner
can never be locked out of the Admin area.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from sqlalchemy import select

from . import db

TEAM: list[dict] = [
    {"name": "Sairam", "email": "sairam@cittaa.in"},
    {"name": "Manav", "email": "manav.g@cittaa.in"},
    {"name": "Divyanshi", "email": "divyanshi@cittaa.in"},
    {"name": "Khushi", "email": "khushi@cittaa.in"},
    {"name": "Snigdha", "email": "snigdaparuchuri@cittaa.in"},
    {"name": "Rohan", "email": "rohan@cittaa.in"},
    {"name": "Abhijay", "email": "abhijay@cittaa.in"},
]


def _clean(email: str | None) -> str:
    return (email or "").strip().lower()


def _env_list() -> list[str]:
    raw = os.environ.get("ALLOWED_EMAILS", "")
    return list(dict.fromkeys(_clean(e) for e in raw.split(",") if _clean(e)))


def admin_defaults() -> list[str]:
    """Addresses that are always admin (and always allowed), from ADMIN_EMAILS or the owner by default."""
    raw = os.environ.get("ADMIN_EMAILS", "sairam@cittaa.in")
    return list(dict.fromkeys(_clean(e) for e in raw.split(",") if _clean(e)))


def _nice_name(email: str) -> str:
    return email.split("@", 1)[0].title()


def ensure_seeded() -> None:
    """Fill the team_members table from TEAM the first time, so the DB is the source of truth afterwards.
    Does nothing once the table has any row."""
    T = db.team_members
    admins = set(admin_defaults())
    with db.engine.begin() as conn:
        if conn.execute(select(T.c.email).limit(1)).first():
            return
        now = datetime.now(timezone.utc)
        for m in TEAM:
            e = _clean(m["email"])
            conn.execute(T.insert().values(email=e, name=m["name"], is_admin=e in admins,
                                           active=True, added_by="seed", added_at=now))


def _db_members() -> list[dict]:
    """Active members from the table, or [] if the table is missing/empty/unreadable."""
    T = db.team_members
    try:
        with db.engine.connect() as conn:
            rows = conn.execute(select(T).where(T.c.active.is_(True))).mappings().all()
    except Exception:  # noqa: BLE001  (table not created yet, etc.)
        return []
    return [{"name": r["name"], "email": _clean(r["email"]), "is_admin": bool(r["is_admin"])} for r in rows]


def allowed_emails() -> list[str]:
    """Lower-cased addresses that may sign in. ALLOWED_EMAILS wins if set; else the DB; else TEAM."""
    env = _env_list()
    if env:
        return env
    members = _db_members()
    emails = [m["email"] for m in members] if members else [_clean(m["email"]) for m in TEAM]
    return list(dict.fromkeys(emails + admin_defaults()))


def email_allowed(email: str | None) -> bool:
    e = _clean(email)
    return bool(e) and e in allowed_emails()


def is_admin(email: str | None) -> bool:
    e = _clean(email)
    if not e:
        return False
    if e in admin_defaults():
        return True
    return any(m["email"] == e and m["is_admin"] for m in _db_members())


def team_members() -> list[dict]:
    """[{name, email, is_admin}] for everyone allowed. Mirrors allowed_emails()'s source."""
    env = _env_list()
    if env:
        known = {_clean(m["email"]): m for m in TEAM}
        admins = set(admin_defaults())
        return [{"name": known[e]["name"] if e in known else _nice_name(e),
                 "email": e, "is_admin": e in admins} for e in env]
    members = _db_members()
    if members:
        members.sort(key=lambda m: (not m["is_admin"], m["name"].lower()))
        return members
    admins = set(admin_defaults())
    return [{"name": m["name"], "email": _clean(m["email"]), "is_admin": _clean(m["email"]) in admins}
            for m in TEAM]


# ---------- mutations (used by the admin API) ----------
def add_member(email: str, name: str, admin: bool, by: str) -> dict:
    """Add a new member or re-activate / update an existing one. Returns the member."""
    e, by = _clean(email), _clean(by)
    if "@" not in e:
        raise ValueError("That doesn't look like an email address.")
    nm = (name or "").strip() or _nice_name(e)
    T = db.team_members
    now = datetime.now(timezone.utc)
    with db.engine.begin() as conn:
        existing = conn.execute(select(T).where(T.c.email == e)).mappings().first()
        if existing:
            conn.execute(T.update().where(T.c.email == e).values(name=nm, is_admin=bool(admin), active=True))
        else:
            conn.execute(T.insert().values(email=e, name=nm, is_admin=bool(admin), active=True,
                                           added_by=by or None, added_at=now))
    return {"email": e, "name": nm, "is_admin": bool(admin)}


def set_admin(email: str, admin: bool) -> None:
    e = _clean(email)
    with db.engine.begin() as conn:
        conn.execute(db.team_members.update().where(db.team_members.c.email == e).values(is_admin=bool(admin)))


def remove_member(email: str) -> None:
    """Deactivate a member (keeps the row, so their sign-in cookie stops working). Owner can't be removed."""
    e = _clean(email)
    if e in admin_defaults():
        raise ValueError("The owner account can't be removed.")
    with db.engine.begin() as conn:
        conn.execute(db.team_members.update().where(db.team_members.c.email == e).values(active=False))
