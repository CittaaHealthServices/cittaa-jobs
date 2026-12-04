"""Per-school Instagram reading through Apify's Instagram scraper (apify/instagram-scraper).

Instagram turns servers away when they read profiles themselves, so when APIFY_TOKEN is set the city
runner hands tonight's schools' Instagram handles to Apify instead (one synchronous call per 25
profiles) and reads the returned captions for vacancies with the same parser the Mac script uses.

Budget: Apify charges per result (about $2.70 per 1,000). Results used are counted per UTC month in
settings `apify:<YYYY-MM>`; calls stop when APIFY_MONTHLY_RESULTS (default 6000) is reached. Each city
run reads at most APIFY_PROFILES_PER_RUN (default 15) profiles, APIFY_POSTS_PER_PROFILE (default 6)
posts each, taken round-robin (settings `apify_rr:<city>`) from its schools that have a handle.
The token is never logged: redact() strips it from any message.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from . import db
from .instagram_posts import parse_post
from .roles import CITIES

log = logging.getLogger("apify_ig")
UTC = timezone.utc
ACTOR_URL = "https://api.apify.com/v2/acts/apify~instagram-scraper/run-sync-get-dataset-items"
CHUNK = 25
NEWER_THAN_DAYS = 21


def _int_env(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, str(default))))
    except ValueError:
        return default


def redact(text: str) -> str:
    token = os.environ.get("APIFY_TOKEN", "").strip()
    if token:
        text = text.replace(token, "***")
    return re.sub(r"(token=)[^&\s'\"]+", r"\1***", text)


def post_json(url: str, body: dict, timeout: int) -> list[dict]:
    """POST to Apify and return the dataset items. Errors never carry the token."""
    import requests
    try:
        r = requests.post(url, json=body, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(redact(f"{type(e).__name__}: {e}")) from None
    if r.status_code >= 400:
        raise RuntimeError(redact(f"Apify answered {r.status_code}: {r.text[:200]}"))
    items = r.json()
    if not isinstance(items, list):
        raise RuntimeError("Apify answered without a list of items")
    return items


def _month_key(today: date) -> str:
    return f"apify:{today:%Y-%m}"


def _when(item: dict) -> date | None:
    ts = item.get("timestamp")
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _handle(raw: str) -> str:
    """Normalise a stored Instagram handle ("@Foo", "foo/", "instagram.com/foo") to "foo"."""
    h = str(raw or "").strip().rstrip("/")
    h = h.rsplit("instagram.com/", 1)[-1]
    return h.split("?", 1)[0].strip("/@ ").lower()


def read_schools(city: str, schools: list[dict], *, poster: Callable | None = None,
                 today: date | None = None) -> tuple[list[dict], dict]:
    """Instagram vacancies of up to APIFY_PROFILES_PER_RUN of these schools (those with a handle)."""
    from .schools import _clean, _pid
    poster = poster or post_json
    today = today or datetime.now(UTC).date()
    token = os.environ.get("APIFY_TOKEN", "").strip()
    monthly = _int_env("APIFY_MONTHLY_RESULTS", 6000)
    per_run = _int_env("APIFY_PROFILES_PER_RUN", 15)
    per_profile = max(1, _int_env("APIFY_POSTS_PER_PROFILE", 6))
    stats = {"via": "apify", "enabled": True, "profiles": 0, "items": 0, "kept": 0, "budget_left": None,
             "blocked": None, "schools": 0, "errors": []}

    # One school per handle: chain branches often share an account (narayana_schools, sri_intl), and Apify
    # rejects a call whose directUrls repeat ("must NOT have duplicate items"), losing the whole batch.
    candidates, seen = [], set()
    for s in sorted((s for s in schools if s.get("instagram")), key=lambda s: s["id"]):
        handle = _handle(s["instagram"])
        if handle and handle not in seen:
            seen.add(handle)
            candidates.append({**s, "instagram": handle})
    with db.engine.begin() as conn:
        used = int(db.get_setting(conn, _month_key(today), 0) or 0)
        left = max(0, monthly - used)
        stats["budget_left"] = left
        can = min(per_run, len(candidates), left // per_profile)
        if not token or can <= 0:
            if candidates and left // per_profile <= 0:
                stats["skipped"] = "monthly Apify budget used up"
            return [], stats
        start = int(db.get_setting(conn, f"apify_rr:{city}", 0) or 0) % len(candidates)
        batch = [candidates[(start + i) % len(candidates)] for i in range(can)]
        db.put_setting(conn, f"apify_rr:{city}", (start + can) % len(candidates))

    by_handle = {s["instagram"].lower(): s for s in batch}
    newer = (today - timedelta(days=NEWER_THAN_DAYS)).isoformat()
    posts: list[dict] = []
    for i in range(0, len(batch), CHUNK):
        chunk = batch[i:i + CHUNK]
        body = {"directUrls": [f"https://www.instagram.com/{s['instagram']}/" for s in chunk],
                "resultsType": "posts", "resultsLimit": per_profile, "onlyPostsNewerThan": newer,
                "addParentData": False}
        try:
            items = poster(f"{ACTOR_URL}?token={token}", body, 300)
        except Exception as e:  # noqa: BLE001
            msg = redact(str(e))[:200]
            log.warning("Apify call for %d profiles failed: %s", len(chunk), msg)
            stats["errors"].append(msg)
            continue
        stats["profiles"] += len(chunk)
        stats["items"] += len(items)
        with db.engine.begin() as conn:   # count what was paid for, call by call
            used = int(db.get_setting(conn, _month_key(today), 0) or 0) + len(items)
            db.put_setting(conn, _month_key(today), used)
        stats["budget_left"] = max(0, monthly - used)
        for it in items:
            if not isinstance(it, dict) or it.get("error"):
                continue
            s = by_handle.get(str(it.get("ownerUsername") or "").lower())
            code = it.get("shortCode") or it.get("shortcode")
            when = _when(it)
            if s is None or not code or (when and (today - when).days > NEWER_THAN_DAYS):
                continue
            # the school's own account: its name stands in for the poster text, so the post counts as a school's
            for p in parse_post(it.get("caption") or "", s["name"], default_city=city):
                posts.append({"role": p["role"], "title": p["title"], "snippet": _clean(it.get("caption") or "", 300),
                              "url": it.get("url") or f"https://www.instagram.com/p/{code}/",
                              "id": _pid("ig", code, p["role"]), "source": "instagram", "site": "instagram",
                              "date_posted": when, "school_id": s["id"], "school_name": s["name"],
                              "location": f'{s.get("area") or ""}, {CITIES[city]["name"]}'.lstrip(", ")})
    stats["schools"] = stats["profiles"]
    stats["kept"] = len(posts)
    if stats["errors"] and not stats["profiles"]:
        stats["blocked"] = "Apify: " + stats["errors"][0]
    if not stats["errors"]:
        del stats["errors"]
    log.info("Apify Instagram: %d profiles, %d posts read, %d vacancies, %s results left this month",
             stats["profiles"], stats["items"], stats["kept"], stats["budget_left"])
    return posts, stats
