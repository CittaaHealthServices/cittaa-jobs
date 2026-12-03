"""Who may sign in to Schools Leads.

TEAM is the default list. Setting ALLOWED_EMAILS (comma separated) on the web service replaces it,
so people can be added or removed without a code change. Removing someone also stops their
existing sign-in cookie from working.
"""
from __future__ import annotations

import os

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


def allowed_emails() -> list[str]:
    """Lower-cased addresses that may sign in: ALLOWED_EMAILS if set, else TEAM."""
    raw = os.environ.get("ALLOWED_EMAILS", "")
    env = [_clean(e) for e in raw.split(",") if _clean(e)]
    if env:
        return list(dict.fromkeys(env))
    return [_clean(m["email"]) for m in TEAM]


def email_allowed(email: str | None) -> bool:
    e = _clean(email)
    return bool(e) and e in allowed_emails()


def team_members() -> list[dict]:
    """{name, email} for everyone allowed: TEAM entries first, then any extra ALLOWED_EMAILS addresses."""
    allowed = allowed_emails()
    known = {_clean(m["email"]): m for m in TEAM}
    out = [{"name": m["name"], "email": _clean(m["email"])} for m in TEAM if _clean(m["email"]) in allowed]
    for e in allowed:
        if e not in known:
            out.append({"name": e.split("@", 1)[0].title(), "email": e})
    return out
