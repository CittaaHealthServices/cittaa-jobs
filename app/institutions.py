"""University + college vertical.

Universities and colleges live in the same `schools` table as schools, tagged ``segment="university"``, so
the nightly city runner (app/schools.py) crawls them with the same three agents — website/careers pages,
Instagram, and the LinkedIn/Naukri/Indeed job boards — and the contact scraper, exactly like schools. They
show up under their own "Universities" section in the app.

The seed list is data/universities.csv (city,name,area,type,website); `type` is University or College. There
is no public directory import yet (unlike CBSE for schools), so the list grows from this file or one the team
supplies; the job boards still surface any university/college employer in a city via looks_like_university,
even one not yet on the list.

By hand:  python -m app.institutions --city hyderabad   (or --all)
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import logging
import sys
from pathlib import Path

from sqlalchemy import select

from . import db
from .roles import CITIES, school_key

log = logging.getLogger("institutions")
DATA = Path(__file__).resolve().parent.parent / "data" / "universities.csv"


def _uid(city: str, name: str) -> str:
    """Stable id for a university row; the 'uni|' prefix keeps it clear of school ids (app/schools._sid)."""
    return hashlib.sha1(f"uni|{city}|{school_key(name)}".encode()).hexdigest()[:16]


def load_list(city: str) -> list[dict]:
    rows = [r for r in csv.DictReader(DATA.open(encoding="utf-8")) if r.get("city") == city]
    return [{"id": _uid(city, r["name"]), **{k: (v or "").strip() for k, v in r.items()}} for r in rows]


def sync_list(city: str) -> dict:
    """Add new universities/colleges from the seed file, refresh name/area/type/website, deactivate removed
    ones. Only touches segment="university" rows, so school rows are untouched."""
    S = db.schools
    listed = {r["id"]: r for r in load_list(city)}
    st = {"listed": len(listed), "added": 0, "updated": 0, "deactivated": 0}
    with db.engine.begin() as conn:
        have = {r["id"]: dict(r) for r in conn.execute(
            select(S).where(S.c.city == city, S.c.segment == "university")).mappings()}
        for sid, r in listed.items():
            vals = dict(city=city, name=r["name"], area=r.get("area") or None,
                        type=r.get("type") or "University", segment="university", active=True, source="list")
            if sid in have:
                if r.get("website") and r["website"] != (have[sid].get("website") or ""):
                    vals |= dict(website=r["website"], discovered_at=None)  # list changed: look again
                conn.execute(S.update().where(S.c.id == sid).values(**vals))
                st["updated"] += 1
            else:
                conn.execute(S.insert().values(id=sid, website=r.get("website") or None, **vals))
                st["added"] += 1
        for sid in set(have) - set(listed):
            conn.execute(S.update().where(S.c.id == sid).values(active=False))
            st["deactivated"] += 1
    return st


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Load the university/college seed list into the schools table")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--city", choices=sorted(CITIES))
    g.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    db.init()
    import json
    for city in (sorted(CITIES) if a.all else [a.city]):
        log.info("%s: %s", city, json.dumps(sync_list(city)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
