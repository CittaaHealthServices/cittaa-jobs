"""Import universities & colleges from the NIRF (National Institutional Ranking Framework) public rankings.

nirfindia.org publishes a ranked list for each category (Overall, University, College, Engineering,
Management, Medical, Pharmacy, Law, ...) as a static HTML table that carries each institution's name, city
and state. We read the latest year's category pages, keep the rows whose city/state belong to one of our
cities — the same coverage as the school directory, where a city's runner owns its whole state (Maharashtra
split between Mumbai and Pune, Delhi taking the NCR) — and upsert them into db.schools as
``segment="university"`` rows with ``source="nirf"``. The nightly runner (app/schools.py) then crawls them
for vacancies and the contact scraper collects their details, exactly like the seed-list institutions
(app/institutions.py) and the CBSE schools (app/cbse.py).

This is the universities' equivalent of the CBSE directory import: the seed file (data/universities.csv)
stays the hand-curated list, and NIRF widens it with every ranked institution in each city — authoritative,
public, and refreshed on its own.

Run by hand:  python -m app.nirf --city hyderabad      or      python -m app.nirf --all
The city runner refreshes a city when its last NIRF import is older than NIRF_REFRESH_DAYS (30).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import select

from . import db
from .cbse import nice_name
from .institutions import _uid
from .roles import CITIES, school_key

log = logging.getLogger("nirf")
UTC = timezone.utc
BASE = "https://www.nirfindia.org/Rankings/{year}/{page}"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")

# Category -> (page stem, institution type). A category's page is "<stem>Ranking.html" with rank-band
# variants "<stem>Ranking150.html", "...200.html" and so on; each is optional and skipped if it 404s.
CATEGORIES: list[tuple[str, str]] = [
    ("Overall", "University"),
    ("University", "University"),
    ("College", "College"),
    ("Engineering", "University"),
    ("Management", "University"),
    ("Medical", "University"),
    ("Dental", "University"),
    ("Pharmacy", "University"),
    ("Law", "University"),
    ("Architecture", "University"),
    ("Agriculture", "University"),
    ("Research", "University"),
]
BANDS = ["", "150", "200", "250", "300"]   # top-100 page, then each rank-band page (optional)


def refresh_days() -> int:
    try:
        return int(os.environ.get("NIRF_REFRESH_DAYS", "30"))
    except ValueError:
        return 30


def years() -> list[str]:
    """The ranking years to try, newest first: NIRF_YEAR (or this year), then the year before."""
    env = os.environ.get("NIRF_YEAR")
    base = int(env) if (env or "").isdigit() else datetime.now(UTC).year
    return [str(base), str(base - 1)]


# ---------- which city an institution belongs to ----------
def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


# a state belongs wholly to one city's runner (that runner covers the whole state, as in app/cbse.py)
STATE_CITY: dict[str, str] = {
    "telangana": "hyderabad",
    "karnataka": "bengaluru",
    "tamil nadu": "chennai",
    "gujarat": "ahmedabad",
    "delhi": "delhi", "nct of delhi": "delhi", "national capital territory of delhi": "delhi",
    "haryana": "delhi",
}
# Maharashtra is split between Mumbai and Pune by city; everything not in Mumbai's region goes to Pune
_MUMBAI_CITIES = {"mumbai", "navi mumbai", "thane", "kalyan", "dombivli", "mira bhayandar", "bhiwandi",
                  "panvel", "powai", "vashi"}
# the only Uttar Pradesh cities Delhi's runner takes (the NCR); the rest of UP is out of scope
_NCR_UP_CITIES = {"noida", "greater noida", "gautam buddha nagar", "ghaziabad", "meerut"}
# a few spellings NIRF/UGC use for our cities
_CITY_ALIASES = {"bangalore": "bengaluru", "new delhi": "delhi", "gurgaon": "gurugram"}


def owning_city(city: str | None, state: str | None) -> str | None:
    """Which of our seven cities an institution in (city, state) belongs to, or None if out of scope."""
    cn = _norm((city or "").split(",")[0])
    cn = _CITY_ALIASES.get(cn, cn)
    sn = _norm(state)
    if sn == "maharashtra":
        return "mumbai" if cn in _MUMBAI_CITIES else "pune"
    if sn in STATE_CITY:
        return STATE_CITY[sn]
    if sn in ("uttar pradesh", "up", "uttarpradesh") and cn in _NCR_UP_CITIES:
        return "delhi"
    return None


# ---------- parsing ----------
# every Indian state and union territory, normalised; used to anchor each ranking row (the state cell tells
# us where name/city sit, so the parse survives extra or missing columns and header changes)
_STATES = {_norm(s) for s in (
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa", "Gujarat", "Haryana",
    "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur",
    "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Orissa", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu",
    "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand", "Uttaranchal", "West Bengal",
    "Andaman and Nicobar Islands", "Chandigarh", "Dadra and Nagar Haveli", "Daman and Diu",
    "Delhi", "NCT of Delhi", "Jammu and Kashmir", "Ladakh", "Lakshadweep", "Puducherry", "Pondicherry")}
_IID = re.compile(r"\bIR[-\s]?[A-Z][-\s]?[A-Z]", re.I)   # NIRF institute id, e.g. "IR-O-U-0001"


def inst_type(category_type: str, name: str) -> str:
    """College vs University, from the category the row came from and the institution's own name."""
    if re.search(r"\buniversity\b", name, re.I):
        return "University"
    if re.search(r"\bcollege\b", name, re.I):
        return "College"
    return category_type


def parse_rows(html: str, category_type: str) -> list[dict]:
    """Institutions in a NIRF ranking page. Each row is anchored on its state cell: the cell before it is the
    city and the one before that the institution name (layouts seen: [id, name, city, state, score, rank] and
    [name, city, state]). Header and non-data rows have no state cell, so they fall out."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for table in soup.find_all("table"):
        for tr in table.find_all("tr"):
            cells = [" ".join(td.get_text(" ").split()) for td in tr.find_all("td")]
            if len(cells) < 3:
                continue
            si = next((i for i, c in enumerate(cells)
                       if _norm(c) in _STATES or _norm(c.split(",")[0]) in _STATES), None)
            if si is None or si < 2:
                continue
            state, city, name = cells[si], cells[si - 1], cells[si - 2]
            if not name or _IID.match(name) or re.fullmatch(r"[\d.]+", name):
                continue
            name = nice_name(name)
            key = school_key(name)
            if not key or key in seen:
                continue
            seen.add(key)
            iid = next((c for c in cells if _IID.match(c)), None)
            out.append({"name": name, "city": city.split(",")[0].strip(), "state": state,
                        "iid": iid, "type": inst_type(category_type, name)})
    return out


# ---------- fetching ----------
def new_session():
    import requests
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9",
                      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"})
    return s


def _page_plan() -> list[tuple[str, str]]:
    """(page file name, institution type) for every category and rank-band, before the year is fixed."""
    plan = []
    for stem, itype in CATEGORIES:
        for band in BANDS:
            plan.append((f"{stem}Ranking{band}.html", itype))
    return plan


def fetch_rows(city: str, session=None, pause: Callable[[float], None] = time.sleep,
               fetch_page: Callable[[str], str | None] | None = None) -> tuple[list[dict], list[str], bool]:
    """Every NIRF institution that belongs to `city`, de-duplicated across categories, plus the pages that
    could not be read and whether the ranking year was found at all."""
    if fetch_page is None:
        session = session or new_session()

        def fetch_page(url: str) -> str | None:   # noqa: F811
            pause(random.uniform(0.5, 1.2))
            r = session.get(url, timeout=60)
            return r.text if r.status_code == 200 else None

    # fix the year on the first page that answers, so a category/band that is simply absent does not
    # push us onto last year's tables
    chosen_year = None
    out, errors, seen = [], [], set()
    for page, itype in _page_plan():
        tried = [chosen_year] if chosen_year else years()
        html = None
        for year in tried:
            url = BASE.format(year=year, page=page)
            try:
                html = fetch_page(url)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{page} ({year}): {type(e).__name__}: {str(e)[:120]}")
                html = None
                continue
            if html:
                chosen_year = year
                break
        if not html:
            continue
        for r in parse_rows(html, itype):
            if owning_city(r["city"], r["state"]) != city:
                continue
            key = r["iid"] or school_key(r["name"])
            if key in seen:
                continue
            seen.add(key)
            out.append(r)
    return out, errors, chosen_year is not None


# ---------- saving ----------
def _domain(url: str | None) -> str:
    if not url:
        return ""
    return urllib.parse.urlsplit(url if "//" in url else "https://" + url).netloc.lower().removeprefix("www.")


def save_city(city: str, rows: list[dict], complete: bool) -> dict:
    """Upsert a city's NIRF institutions as segment="university" rows. A row already present (by name, or by
    a shared website) — including a hand-curated seed entry — is updated, not duplicated. When the read was
    complete, a source="nirf" institution that has dropped off the rankings goes inactive."""
    S = db.schools
    st = {"listed": len(rows), "added": 0, "updated": 0, "matched": 0, "deactivated": 0}
    with db.engine.begin() as conn:
        have = [dict(x) for x in conn.execute(
            select(S).where(S.c.city == city, S.c.segment == "university")).mappings()]
        by_key = {school_key(h["name"]): h for h in have}
        by_dom: dict[str, dict] = {}
        for h in have:
            d = _domain(h.get("website"))
            if d:
                by_dom.setdefault(d, h)
        seen_ids: set[str] = set()
        for r in rows:
            h = by_key.get(school_key(r["name"]))
            if h is None and _domain(r.get("website")):
                h = by_dom.get(_domain(r["website"]))
            if h is not None:
                if h["id"] in seen_ids:
                    continue
                seen_ids.add(h["id"])
                vals = dict(active=True, segment="university")
                if (h.get("type") or "") not in ("University", "College"):
                    vals["type"] = r["type"]
                if r.get("city") and not h.get("area"):
                    vals["area"] = r["city"].title()
                conn.execute(S.update().where(S.c.id == h["id"]).values(**vals))
                st["matched"] += 1
                st["updated"] += 1
                continue
            sid = _uid(city, r["name"])
            if sid in {h["id"] for h in have} or sid in seen_ids:
                continue
            seen_ids.add(sid)
            conn.execute(S.insert().values(
                id=sid, city=city, name=r["name"], area=(r.get("city") or "").title() or None,
                type=r["type"], segment="university", website=None, active=True, source="nirf"))
            st["added"] += 1
        if complete:
            for h in have:
                if h.get("source") == "nirf" and h.get("active") and h["id"] not in seen_ids:
                    conn.execute(S.update().where(S.c.id == h["id"]).values(active=False))
                    st["deactivated"] += 1
    return st


def refresh(city: str, session=None, pause: Callable[[float], None] = time.sleep,
            fetch_page: Callable[[str], str | None] | None = None) -> dict:
    """Read the city's NIRF institutions and save them. Records the time in settings `nirf_at:<city>` when the
    rankings were reached, so a failed import is retried next night rather than waiting out the refresh window."""
    db.init()
    rows, errors, reached = fetch_rows(city, session=session, pause=pause, fetch_page=fetch_page)
    st = save_city(city, rows, complete=reached and not errors)
    st["errors"] = errors
    if reached and not errors:
        with db.engine.begin() as conn:
            db.put_setting(conn, f"nirf_at:{city}", datetime.now(UTC).isoformat())
    return st


def due(city: str, now: datetime | None = None) -> bool:
    now = now or datetime.now(UTC)
    with db.engine.connect() as conn:
        at = db.get_setting(conn, f"nirf_at:{city}", None)
    if not at:
        return True
    try:
        when = datetime.fromisoformat(at)
    except (TypeError, ValueError):
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return now - when >= timedelta(days=refresh_days())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Import NIRF-ranked universities & colleges into the institution list")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--city", choices=sorted(CITIES))
    g.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    for city in (sorted(CITIES) if a.all else [a.city]):
        st = refresh(city)
        log.info("%s: %s", city, json.dumps(st))
    return 0


if __name__ == "__main__":
    sys.exit(main())
