"""Nightly collector: searches each job site for each role, keeps matching Indian postings,
merges duplicates across sites and records how every source did.

Run with:  python -m app.collect            (normal nightly run)
           python -m app.collect --backfill (first run: last 30 days)
"""
from __future__ import annotations

import json
import logging
import math
import random
import sys
import time
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import func, select

from . import db
from .roles import ROLES, canonical_url, classify, fingerprint, is_sales_counsellor, is_school_counsellor, parse_location

log = logging.getLogger("collector")
UTC = timezone.utc

SITES = ["indeed", "linkedin", "naukri"]  # Google Jobs returns nothing from cloud servers
RESULTS = {"indeed": 100, "linkedin": 100, "naukri": 100, "google": 60}
NIGHTLY_HOURS = 48          # overlap with the previous night so late-listed postings aren't missed
BACKFILL_HOURS = 24 * 30
ATTEMPTS = 3


def jobspy_fetch(site: str, term: str, hours_old: int) -> list[dict]:
    """One search on one site, returned as plain dicts."""
    from jobspy import scrape_jobs  # imported lazily so tests don't need network libraries

    kwargs = dict(site_name=[site], search_term=term, results_wanted=RESULTS[site], hours_old=hours_old,
                  verbose=0, description_format="markdown")
    if site == "indeed":
        kwargs |= dict(country_indeed="India", location="India")
    elif site == "linkedin":
        kwargs |= dict(location="India")
    elif site == "google":
        when = "since yesterday" if hours_old <= 72 else "in the last month"
        kwargs |= dict(google_search_term=f"{term} jobs in India {when}", location="India")
    # naukri searches all of India by default
    df = scrape_jobs(**kwargs)
    if df is None or df.empty:
        return []
    df = df.astype(object).where(df.notna(), None)
    return df.to_dict("records")


def _with_retries(fetch: Callable, site: str, term: str, hours_old: int, pause: Callable[[float], None]):
    last_err = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return fetch(site, term, hours_old), None, attempt
        except Exception as e:  # sites block, time out, change their pages
            last_err = f"{type(e).__name__}: {str(e)[:200]}"
            log.warning("%s / %s attempt %d failed: %s", site, term, attempt, last_err)
            if attempt < ATTEMPTS:
                pause(20 * attempt + random.uniform(0, 10))
    return [], last_err, ATTEMPTS


def _num(v):
    try:
        f = float(v)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def _date(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _str(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def normalise(raw: dict, site: str) -> dict | None:
    """Turn one scraped row into a job record, or None if it isn't a matching Indian posting."""
    title = _str(raw.get("title"))
    role = classify(title)
    if not role:
        return None
    # a "Counsellor" whose description is really inside-sales / admissions / EdTech is not the wellbeing role
    if role == "Psychologist" and is_sales_counsellor(title, _str(raw.get("description"))):
        return None
    # a plain "Counsellor" counts only when it is the school counsellor (school employer or a student-wellbeing JD)
    if role == "Psychologist" and not is_school_counsellor(title, _str(raw.get("description")), _str(raw.get("company"))):
        return None
    city, state, is_india, remote = parse_location(_str(raw.get("location")))
    if not is_india:
        return None
    url = _str(raw.get("job_url")) or _str(raw.get("job_url_direct"))
    if not url:
        return None
    posted = _date(raw.get("date_posted"))
    today = datetime.now(UTC).date()
    if posted and posted > today + timedelta(days=1):
        posted = None
    company = _str(raw.get("company"))
    smin, smax = _num(raw.get("min_amount")), _num(raw.get("max_amount"))
    interval, currency = _str(raw.get("interval")), _str(raw.get("currency"))
    if smin is not None or smax is not None:
        currency = currency or "INR"
        top = max(v for v in (smin, smax) if v is not None)
        if top <= 0:
            smin = smax = interval = None
        elif not interval:  # site gave amounts without a period: Indian monthly pay is under ₹2 lakh
            interval = "monthly" if currency == "INR" and top < 200000 else "yearly"
    return {
        "role": role,
        "title": " ".join(title.split()),
        "company": company,
        "city": city or None,
        "state": state or None,
        "location_raw": _str(raw.get("location")),
        "is_remote": bool(raw.get("is_remote")) or remote,
        "job_type": _str(raw.get("job_type")),
        "experience": _str(raw.get("experience_range")),
        "salary_min": smin,
        "salary_max": smax,
        "salary_interval": interval,
        "salary_currency": currency,
        "url": url,
        "curl": canonical_url(url),
        "site": site,
        "date_posted": posted,
        "fp": fingerprint(title, company, city or state),
    }


def save(conn, recs: list[dict], run_id: int, now: datetime) -> tuple[int, int]:
    """Insert new postings and merge repeats. Returns (new, seen)."""
    J, U = db.jobs, db.urls
    new = seen = 0
    for r in recs:
        job_id = conn.execute(select(U.c.job_id).where(U.c.url == r["curl"])).scalar()
        row = None
        if job_id:
            row = conn.execute(select(J).where(J.c.id == job_id)).mappings().first()
        if row is None:
            row = conn.execute(select(J).where(J.c.id == r["fp"])).mappings().first()
        if row is None:
            conn.execute(J.insert().values(
                id=r["fp"], role=r["role"], title=r["title"], company=r["company"], city=r["city"],
                state=r["state"], location_raw=r["location_raw"], is_remote=r["is_remote"],
                job_type=r["job_type"], experience=r["experience"], salary_min=r["salary_min"],
                salary_max=r["salary_max"], salary_interval=r["salary_interval"],
                salary_currency=r["salary_currency"], url=r["url"],
                sources=json.dumps([{"site": r["site"], "url": r["url"]}]),
                date_posted=r["date_posted"], first_seen=now, last_seen=now, first_run_id=run_id))
            job_id = r["fp"]
            new += 1
        else:
            job_id = row["id"]
            sources = json.loads(row["sources"])
            if r["site"] not in {s["site"] for s in sources}:
                sources.append({"site": r["site"], "url": r["url"]})
            upd = {"last_seen": now, "sources": json.dumps(sources)}
            for k in ("company", "city", "state", "job_type", "experience", "salary_min", "salary_max",
                      "salary_interval", "salary_currency"):
                if row[k] in (None, "") and r[k] not in (None, ""):
                    upd[k] = r[k]
            if r["date_posted"] and (row["date_posted"] is None or r["date_posted"] < row["date_posted"]):
                upd["date_posted"] = r["date_posted"]
            conn.execute(J.update().where(J.c.id == job_id).values(**upd))
            seen += 1
        if not conn.execute(select(U.c.url).where(U.c.url == r["curl"])).first():
            conn.execute(U.insert().values(url=r["curl"], job_id=job_id))
    return new, seen


def renormalise() -> int:
    """Re-read every saved posting's location with the current rules (city names, state codes)."""
    J = db.jobs
    changed = 0
    with db.engine.begin() as conn:
        for r in conn.execute(select(J.c.id, J.c.location_raw, J.c.city, J.c.state)).mappings().all():
            city, state, _, _ = parse_location(r["location_raw"])
            city, state = city or None, state or None
            if (city, state) != (r["city"], r["state"]):
                conn.execute(J.update().where(J.c.id == r["id"]).values(city=city, state=state))
                changed += 1
    if changed:
        log.info("Tidied the location of %d saved postings", changed)
    return changed


def run(backfill: bool | None = None, fetch: Callable = jobspy_fetch,
        pause: Callable[[float], None] = time.sleep) -> dict:
    db.init()
    renormalise()
    now = datetime.now(UTC)
    with db.engine.begin() as conn:
        R = db.runs
        active = conn.execute(select(R).where(R.c.status == "running")).mappings().all()
        for a in active:
            started = a["started_at"] if a["started_at"].tzinfo else a["started_at"].replace(tzinfo=UTC)
            if now - started < timedelta(hours=3):
                log.info("Run %s is still going; not starting another.", a["id"])
                return {"skipped": True}
            conn.execute(R.update().where(R.c.id == a["id"]).values(status="failed", finished_at=now))
        if backfill is None:  # first ever run fills in the last 30 days
            backfill = (conn.execute(select(func.count()).select_from(db.jobs)).scalar() or 0) == 0
        run_id = conn.execute(R.insert().values(started_at=now, status="running", backfill=backfill)).inserted_primary_key[0]

    hours = BACKFILL_HOURS if backfill else NIGHTLY_HOURS
    stats: dict[str, dict] = {s: {"found": 0, "kept": 0, "errors": [], "searches": 0, "failed_searches": 0}
                              for s in SITES}
    records: list[dict] = []
    for site in SITES:
        for role, cfg in ROLES.items():
            for term in cfg["terms"]:
                rows, err, attempts = _with_retries(fetch, site, term, hours, pause)
                st = stats[site]
                st["searches"] += 1
                st["found"] += len(rows)
                if err:
                    st["failed_searches"] += 1
                    st["errors"].append(f"{term}: {err}")
                dropped = []
                for raw in rows:
                    rec = normalise(raw, site)
                    if rec:
                        records.append(rec)
                        st["kept"] += 1
                    else:
                        dropped.append(f"{raw.get('title')} @ {raw.get('location')}")
                if dropped:
                    log.info("  dropped %d, e.g. %s", len(dropped), " | ".join(dropped[:12]))
                log.info("%-8s %-24s found %3d  kept so far %4d  %s", site, term, len(rows), st["kept"], err or "")
                pause(random.uniform(30, 50) if site == "linkedin" else random.uniform(4, 9))

    finished = datetime.now(UTC)
    with db.engine.begin() as conn:
        new, seen = save(conn, records, run_id, finished)
        working = [s for s in SITES if stats[s]["kept"] > 0 or (stats[s]["found"] > 0 and not stats[s]["errors"])]
        if not records:
            status = "failed"
        elif len(working) < len(SITES) or any(stats[s]["failed_searches"] for s in SITES):
            status = "partial"
        else:
            status = "ok"
        conn.execute(db.runs.update().where(db.runs.c.id == run_id).values(
            finished_at=finished, status=status, new_jobs=new, seen_jobs=seen, stats=json.dumps(stats)))
    summary = {"run_id": run_id, "status": status, "new": new, "seen_again": seen, "backfill": backfill,
               "by_site": {s: {k: stats[s][k] for k in ("found", "kept", "failed_searches")} for s in SITES}}
    log.info("Done: %s", json.dumps(summary))
    return summary


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    for noisy in ("JobSpy", "jobspy", "urllib3", "httpx"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    flag = True if "--backfill" in sys.argv else None
    result = run(backfill=flag)
    sys.exit(0 if result.get("skipped") or result.get("status") != "failed" else 1)
