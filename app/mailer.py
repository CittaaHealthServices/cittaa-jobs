"""Sending email through Resend (https://resend.com) with the standard library only.

Env: RESEND_API (or RESEND_API_KEY), MAIL_FROM, MAIL_REPLY_TO (optional), RESEND_URL (for tests).
"""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request

log = logging.getLogger("mailer")
DEFAULT_FROM = "Cittaa Schools Leads <noreply@cittaa.in>"


def api_key() -> str:
    return (os.environ.get("RESEND_API") or os.environ.get("RESEND_API_KEY") or "").strip()


def configured() -> bool:
    return bool(api_key())


def send(to: list[str], subject: str, html: str, text: str | None = None) -> bool:
    """Send one email to `to`. True when Resend accepted it; False (logged) otherwise. Never raises."""
    try:
        key = api_key()
        if not key:
            log.info("Email not sent (RESEND_API isn't set): %s", subject)
            return False
        to = [t.strip() for t in (to or []) if t and t.strip()]
        if not to:
            return False
        body: dict = {"from": os.environ.get("MAIL_FROM", "").strip() or DEFAULT_FROM,
                      "to": to, "subject": subject, "html": html}
        if text:
            body["text"] = text
        reply_to = os.environ.get("MAIL_REPLY_TO", "").strip()
        if reply_to:
            body["reply_to"] = reply_to
        url = os.environ.get("RESEND_URL", "").strip() or "https://api.resend.com/emails"
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json",
            "User-Agent": "schools-leads/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            ok = 200 <= r.status < 300
        if not ok:
            log.warning("Resend answered %s for %r", r.status, subject)
        return ok
    except urllib.error.HTTPError as e:
        try:
            detail = e.read()[:300].decode("utf-8", "replace")
        except Exception:
            detail = ""
        log.warning("Resend refused %r: %s %s", subject, e.code, detail)
    except Exception as e:  # network, timeout, bad input
        log.warning("Email %r not sent: %s", subject, e)
    return False
