"""Schools Leads: read Instagram job-post profiles and send school vacancies for the five roles to the site.

Runs on a Mac (Instagram blocks servers such as Railway). Every night at 11:30 PM launchd starts it:
  1. Instaloader (free) reads the recent posts of each profile in profiles.csv.
  2. Apple's built-in text recognition (Vision, through the ocrmac package) reads the job poster images.
  3. app/instagram_posts.py keeps school vacancies for Psychologist, Special Educator, Occupational,
     Speech and Behaviour Therapist in the seven cities.
  4. The postings go to the site's /api/ingest/instagram endpoint.

Settings live in ~/.schools_leads/settings.env (made by setup_mac.sh):
  SITE_URL, INGEST_KEY, and optionally IG_USER (an Instagram account logged in once with
  `instaloader --login <user>`; reading works better when logged in).
Run by hand:  ~/.schools_leads/venv/bin/python instagram/run_instagram.py [--days 30] [--dry-run]
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import random
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from app.instagram_posts import parse_post  # noqa: E402

HOME = Path.home() / ".schools_leads"
CACHE = HOME / "posts_cache.json"          # shortcode -> what the post was read as, so posters are read once
SETTINGS = HOME / "settings.env"
PROFILES = Path(__file__).resolve().parent / "profiles.csv"
log = logging.getLogger("schools_leads.instagram")


def load_settings() -> dict:
    out = {}
    if SETTINGS.exists():
        for line in SETTINGS.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"')
    out.update({k: v for k, v in os.environ.items() if k in ("SITE_URL", "INGEST_KEY", "IG_USER")})
    return out


def load_profiles() -> list[tuple[str, str | None]]:
    rows = []
    with open(PROFILES, newline="") as f:
        for r in csv.DictReader(line for line in f if not line.lstrip().startswith("#")):
            handle = (r.get("handle") or "").strip().lstrip("@")
            if handle:
                rows.append((handle, (r.get("city") or "").strip() or None))
    return rows


def read_poster(path: Path) -> str:
    """Text on a poster image: Apple Vision on a Mac, Tesseract elsewhere."""
    try:
        from ocrmac import ocrmac
        return "\n".join(t for t, _conf, _box in ocrmac.OCR(str(path), recognition_level="accurate").recognize())
    except ImportError:
        pass
    try:
        import pytesseract
        from PIL import Image
        return pytesseract.image_to_string(Image.open(path))
    except ImportError:
        log.warning("No OCR available (pip install ocrmac on a Mac); using captions only")
        return ""


def image_urls(post) -> list[str]:
    if post.typename == "GraphSidecar":
        return [n.display_url for n in post.get_sidecar_nodes()][:6]
    return [post.url]  # for a video this is its cover image


def fetch(session, url: str, dest: Path) -> bool:
    try:
        r = session.get(url, timeout=30)
        if r.status_code == 200 and r.content:
            dest.write_bytes(r.content)
            return True
    except Exception as e:  # noqa: BLE001
        log.info("Image download failed: %s", e)
    return False


def read_profile(L, handle: str, city: str | None, since: datetime, cache: dict,
                 school: str | None = None) -> tuple[list[dict], int]:
    """Postings for the five roles in a profile's recent posts. `school`: the profile is that school's own
    account, so its name stands in for a school name the post doesn't spell out, and is the posting's school."""
    import instaloader
    profile = instaloader.Profile.from_username(L.context, handle)
    found, read = [], 0
    with tempfile.TemporaryDirectory() as tmp:
        for i, post in enumerate(profile.get_posts()):
            when = post.date_utc.replace(tzinfo=timezone.utc)
            if when < since:
                if i < 4:   # pinned posts can be old; keep looking past them
                    continue
                break
            code = post.shortcode
            if code not in cache:
                text = []
                for j, url in enumerate(image_urls(post)):
                    img = Path(tmp) / f"{code}_{j}.jpg"
                    if fetch(L.context._session, url, img):
                        text.append(read_poster(img))
                cache[code] = {"caption": post.caption or "", "poster": "\n".join(text),
                               "posted": when.date().isoformat(), "handle": handle}
                read += 1
                time.sleep(random.uniform(4, 9))  # go slowly; Instagram blocks fast readers
            c = cache[code]
            poster = c["poster"] + ("\n" + school if school else "")
            for p in parse_post(c["caption"], poster, default_city=city):
                found.append({**p, "shortcode": code, "handle": handle, "posted": c["posted"],
                              **({"school": school} if school else {})})
    return found, read


def school_batch(site: str, key: str) -> list[dict]:
    """Today's round-robin share of the schools' own Instagram accounts, from the site
    ([{handle, city, school_id, school}], IG_SCHOOLS_PER_DAY of them)."""
    import requests
    r = requests.get(site.rstrip("/") + "/api/ingest/instagram/state", headers={"X-Ingest-Key": key}, timeout=60)
    r.raise_for_status()
    return [s for s in (r.json().get("schools") or []) if s.get("handle")]


def is_block(e: Exception) -> bool:
    """Instagram turning us away (rate limit, login wall), as opposed to one missing or private profile."""
    import instaloader.exceptions as ie
    if isinstance(e, (ie.ProfileNotExistsException, ie.PrivateProfileNotFollowedException)):
        return False
    kinds = tuple(getattr(ie, n) for n in ("TooManyRequestsException", "LoginRequiredException",
                                            "QueryReturnedForbiddenException", "ConnectionException",
                                            "AbortDownloadException") if hasattr(ie, n))
    return isinstance(e, kinds) or bool(re.search(r"429|401|403|please wait|login", str(e), re.I))


def read_schools(L, schools: list[dict], since: datetime, cache: dict, sleep=time.sleep) -> tuple[list[dict], list[str], str | None]:
    """Read the schools' own accounts politely: 8-20 s between profiles, stop for the night at the first block."""
    found_all, problems = [], []
    for n, s in enumerate(schools):
        handle = str(s["handle"]).lstrip("@")
        try:
            found, read = read_profile(L, handle, s.get("city") or None, since, cache, school=s.get("school"))
            log.info("school @%s (%s): read %d new posts, %d postings", handle, s.get("school"), read, len(found))
            found_all += found
        except Exception as e:  # noqa: BLE001
            if is_block(e):
                log.warning("Instagram stopped answering at @%s (%s); stopping school accounts for tonight", handle, e)
                return found_all, problems, handle
            log.info("school @%s: could not read (%s)", handle, type(e).__name__)
            problems.append(handle)
        finally:
            CACHE.write_text(json.dumps(cache))
        if n < len(schools) - 1:
            sleep(random.uniform(8, 20))
    return found_all, problems, None


def send(site: str, key: str, posts: list[dict]) -> dict:
    import requests
    r = requests.post(site.rstrip("/") + "/api/ingest/instagram", json={"posts": posts},
                      headers={"X-Ingest-Key": key}, timeout=60)
    r.raise_for_status()
    return r.json()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30, help="how far back to read (default 30)")
    ap.add_argument("--dry-run", action="store_true", help="print what would be sent, send nothing")
    ap.add_argument("--only", help="read just this profile")
    a = ap.parse_args(argv)
    HOME.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(HOME / "run.log")])
    cfg = load_settings()
    if not a.dry_run and not (cfg.get("SITE_URL") and cfg.get("INGEST_KEY")):
        log.error("SITE_URL and INGEST_KEY are missing; run instagram/setup_mac.sh first")
        return 1

    import instaloader
    L = instaloader.Instaloader(download_pictures=False, download_videos=False, download_video_thumbnails=False,
                                download_geotags=False, download_comments=False, save_metadata=False,
                                quiet=True, max_connection_attempts=2)
    if cfg.get("IG_USER"):
        try:
            L.load_session_from_file(cfg["IG_USER"])
            log.info("Using the saved Instagram login of %s", cfg["IG_USER"])
        except FileNotFoundError:
            log.warning("No saved login for %s; run: instaloader --login %s", cfg["IG_USER"], cfg["IG_USER"])

    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    since = datetime.now(timezone.utc) - timedelta(days=a.days)
    all_posts, problems = [], []
    profiles = [p for p in load_profiles() if not a.only or p[0] == a.only.lstrip("@")]
    for n, (handle, city) in enumerate(profiles):
        try:
            found, read = read_profile(L, handle, city, since, cache)
            log.info("@%s: read %d new posts, %d postings for the five roles", handle, read, len(found))
            all_posts += found
        except Exception as e:  # noqa: BLE001  (blocked, renamed, private...)
            log.warning("@%s: could not read (%s: %s)", handle, type(e).__name__, str(e)[:200])
            problems.append(handle)
        finally:
            CACHE.write_text(json.dumps(cache))
        if n < len(profiles) - 1:
            time.sleep(random.uniform(20, 40))
    # then today's share of the schools' own accounts (round-robin, chosen by the site)
    if not a.only and cfg.get("SITE_URL") and cfg.get("INGEST_KEY"):
        try:
            batch = school_batch(cfg["SITE_URL"], cfg["INGEST_KEY"])
        except Exception as e:  # noqa: BLE001
            log.warning("Could not get today's school accounts: %s", e)
            batch = []
        if batch:
            time.sleep(random.uniform(8, 20))
            found, bad, blocked = read_schools(L, batch, since, cache)
            all_posts += found
            if blocked:
                log.warning("Stopped at @%s after a block", blocked)
            log.info("School accounts: %d postings from %d accounts", len(found), len(batch))
    # forget posts older than the window so the cache doesn't grow forever
    cutoff = since.date().isoformat()
    cache = {k: v for k, v in cache.items() if v.get("posted", "") >= cutoff}
    CACHE.write_text(json.dumps(cache))

    if a.dry_run:
        print(json.dumps(all_posts, indent=1, ensure_ascii=False))
        return 0
    if all_posts:
        res = send(cfg["SITE_URL"], cfg["INGEST_KEY"], all_posts)
        log.info("Sent to the site: %s", res)
    else:
        log.info("Nothing to send")
    if problems:
        log.warning("Could not read: %s", ", ".join("@" + h for h in problems))
    return 0 if len(problems) < len(profiles) else 2


if __name__ == "__main__":
    sys.exit(main())
