"""Signed calls to portal.cittaa.in, where a won school gets its workspace (portal repo: sales-bridge.js).

Same signing as the portal's timesheet bridge, with its own secret SALES_BRIDGE_SECRET (32+ characters),
set on this `web` service and on the portal service in Railway:
    X-Cittaa-Timestamp: <unix s>    X-Cittaa-Signature: sha256=<hex HMAC-SHA256(secret, ts + "." + raw body)>
Only the school's name, address and principal contact go out; nothing clinical ever comes back.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request

TIMEOUT = 20


def secret() -> str:
    return os.environ.get("SALES_BRIDGE_SECRET", "")


def portal_url() -> str:
    return (os.environ.get("PORTAL_URL") or "https://portal.cittaa.in").rstrip("/")


def enabled() -> bool:
    return len(secret()) >= 32


def sign(raw: bytes, ts: int | None = None) -> dict:
    ts = str(int(ts if ts is not None else time.time()))
    sig = hmac.new(secret().encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return {"X-Cittaa-Timestamp": ts, "X-Cittaa-Signature": "sha256=" + sig}


class PortalError(Exception):
    def __init__(self, status: int, message: str, body: dict | None = None):
        super().__init__(message)
        self.status, self.body = status, body or {}


def call(path: str, body: dict) -> tuple[int, dict]:
    """POST a signed JSON body to the portal. Returns (status, json) for 2xx; raises PortalError otherwise."""
    if not enabled():
        raise PortalError(503, "The portal link is not set up yet (SALES_BRIDGE_SECRET).")
    raw = json.dumps(body, separators=(",", ":")).encode()
    req = urllib.request.Request(portal_url() + path, data=raw, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "cittaa-schools-leads",
                                          **sign(raw)})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read() or b"{}")
        except ValueError:
            j = {}
        raise PortalError(e.code, j.get("error") or f"The portal answered {e.code}.", j) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise PortalError(502, f"Could not reach the portal: {e}") from None
