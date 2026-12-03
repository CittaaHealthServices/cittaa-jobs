"""Sign in with Google, limited to the team (app/team.py, or ALLOWED_EMAILS).

Sign-in is required once GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are set on the web service, and always
on Railway (or with AUTH_REQUIRED=1), so the site is never open just because the Google settings are missing.
The session is one signed, httpOnly cookie that lasts SESSION_DAYS.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from fastapi import Request
from sqlalchemy import select

from . import db, team

log = logging.getLogger("auth")
COOKIE = "cj_session"
STATE_COOKIE = "cj_state"
SESSION_DAYS = int(os.environ.get("SESSION_DAYS", "30"))
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = os.environ.get("GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com/token")
USERINFO_URL = os.environ.get("GOOGLE_USERINFO_URL", "https://openidconnect.googleapis.com/v1/userinfo")
_secret_cache: bytes | None = None


def client_id() -> str:
    return os.environ.get("GOOGLE_CLIENT_ID", "").strip()


def client_secret() -> str:
    return os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()


def enabled() -> bool:
    return bool(client_id() and client_secret())


def required() -> bool:
    """Whether every page needs a signed-in team member. True once Google sign-in is set up, with
    AUTH_REQUIRED=1, and on Railway unless AUTH_REQUIRED=0."""
    if enabled():
        return True
    flag = os.environ.get("AUTH_REQUIRED", "").strip().lower()
    if flag in ("1", "true", "yes"):
        return True
    if flag in ("0", "false", "no"):
        return False
    return bool(os.environ.get("RAILWAY_ENVIRONMENT"))


def user_allowed(email: str | None) -> bool:
    """Whether this address may use the site (the team list)."""
    return team.email_allowed(email)


def allowed_domains() -> list[str]:
    raw = os.environ.get("ALLOWED_DOMAINS", "cittaa.in")
    return [d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip()]


def domain_ok(email: str) -> bool:  # kept for older callers; sign-in uses user_allowed
    return email.lower().rsplit("@", 1)[-1] in allowed_domains()


def _secret() -> bytes:
    """SESSION_SECRET if set, otherwise a random key made once and kept in the database."""
    global _secret_cache
    if _secret_cache:
        return _secret_cache
    env = os.environ.get("SESSION_SECRET", "").strip()
    if len(env) >= 32:
        _secret_cache = env.encode()
        return _secret_cache
    S = db.settings
    with db.engine.begin() as conn:
        row = conn.execute(select(S.c.value).where(S.c.key == "session_secret")).scalar()
        if not row:
            row = secrets.token_hex(32)
            try:
                conn.execute(S.insert().values(key="session_secret", value=row))
            except Exception:  # another process made it first
                pass
    with db.engine.connect() as conn:
        row = conn.execute(select(S.c.value).where(S.c.key == "session_secret")).scalar()
    _secret_cache = row.encode()
    return _secret_cache


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sign(payload: dict) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    mac = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{mac}"


def unsign(token: str | None) -> dict | None:
    if not token or token.count(".") != 1:
        return None
    body, mac = token.split(".")
    want = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(mac, want):
        return None
    try:
        p = json.loads(_unb64(body))
    except ValueError:
        return None
    if not isinstance(p, dict) or p.get("exp", 0) < time.time():
        return None
    return p


def current_user(request: Request) -> dict | None:
    p = unsign(request.cookies.get(COOKIE))
    if not p or not p.get("email") or not user_allowed(p["email"]):
        return None
    return p


def session_cookie(email: str, name: str) -> str:
    return sign({"email": email.lower(), "name": name, "exp": int(time.time()) + SESSION_DAYS * 86400})


def base_url(request: Request) -> str:
    env = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
    if env:
        return env
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", request.url.netloc))
    return f"{proto}://{host}"


def google_redirect(request: Request, state: str) -> str:
    params = {
        "client_id": client_id(), "redirect_uri": base_url(request) + "/auth/google/callback",
        "response_type": "code", "scope": "openid email profile", "state": state,
        "prompt": "select_account",
    }
    doms = {e.rsplit("@", 1)[-1] for e in team.allowed_emails()}
    if len(doms) == 1:
        params["hd"] = doms.pop()  # Google shows only accounts from this domain
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def _post_form(url: str, data: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def _get_json(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def finish_google(request: Request, code: str) -> tuple[dict | None, str | None]:
    """Swap Google's code for the person's verified email. Returns (user, error message)."""
    try:
        tok = _post_form(TOKEN_URL, {
            "code": code, "client_id": client_id(), "client_secret": client_secret(),
            "redirect_uri": base_url(request) + "/auth/google/callback", "grant_type": "authorization_code"})
        info = _get_json(USERINFO_URL, tok["access_token"])
    except (urllib.error.URLError, KeyError, ValueError, TimeoutError) as e:
        log.warning("Google sign-in failed: %s", e)
        return None, "Google sign-in didn't complete. Try again."
    email = str(info.get("email", "")).lower()
    if not email or not info.get("email_verified"):
        return None, "Google didn't confirm that email address."
    if not user_allowed(email):
        return None, "This account doesn't have access to Schools Leads. Ask Sairam to add you."
    return {"email": email, "name": info.get("name") or email.split("@")[0]}, None


def safe_next(nxt: str | None) -> str:
    n = nxt or "/"
    return n if n.startswith("/") and not n.startswith("//") and "\\" not in n else "/"
