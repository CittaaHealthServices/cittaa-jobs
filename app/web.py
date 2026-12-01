"""Web server: the Cittaa Jobs page plus a small JSON API it reads from."""
from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import desc, or_, select

from . import collect, db

STATIC = Path(__file__).resolve().parent.parent / "static"
UTC = timezone.utc
KEEP_DAYS = 120

@asynccontextmanager
async def lifespan(_app):
    db.init()
    try:
        collect.renormalise()
    except Exception:
        log.exception("Could not tidy saved locations")
    yield


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
for _noisy in ("JobSpy", "jobspy", "urllib3", "httpx"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

app = FastAPI(title="Cittaa Jobs", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
log = logging.getLogger("web")
_cache: dict = {"at": 0.0, "body": None}
_run_lock = threading.Lock()


def _iso(v):
    if v is None:
        return None
    if isinstance(v, datetime) and v.tzinfo is None:
        v = v.replace(tzinfo=UTC)
    return v.isoformat()


def _run_out(r) -> dict:
    return {"id": r["id"], "started_at": _iso(r["started_at"]), "finished_at": _iso(r["finished_at"]),
            "status": r["status"], "backfill": bool(r["backfill"]), "new_jobs": r["new_jobs"] or 0,
            "seen_jobs": r["seen_jobs"] or 0, "stats": json.loads(r["stats"]) if r["stats"] else None}


def _build() -> dict:
    J, R = db.jobs, db.runs
    cutoff = datetime.now(UTC) - timedelta(days=KEEP_DAYS)
    with db.engine.connect() as conn:
        rows = conn.execute(
            select(J).where(or_(J.c.last_seen >= cutoff, J.c.first_seen >= cutoff)).order_by(desc(J.c.first_seen))
        ).mappings().all()
        runs = conn.execute(select(R).order_by(desc(R.c.id)).limit(14)).mappings().all()
    jobs = [{
        "id": r["id"], "role": r["role"], "title": r["title"], "company": r["company"], "city": r["city"],
        "state": r["state"], "location": r["location_raw"], "remote": bool(r["is_remote"]),
        "type": r["job_type"], "exp": r["experience"], "smin": r["salary_min"], "smax": r["salary_max"],
        "sint": r["salary_interval"], "scur": r["salary_currency"], "url": r["url"],
        "sources": json.loads(r["sources"]), "posted": r["date_posted"].isoformat() if r["date_posted"] else None,
        "first_seen": _iso(r["first_seen"]), "run": r["first_run_id"],
    } for r in rows]
    done = [r for r in runs if r["status"] != "running"]
    return {"generated_at": datetime.now(UTC).isoformat(), "jobs": jobs,
            "latest_run": _run_out(done[0]) if done else None,
            "running": any(r["status"] == "running" for r in runs),
            "runs": [_run_out(r) for r in runs]}


@app.get("/api/jobs")
def api_jobs():
    now = time.time()
    if _cache["body"] is None or now - _cache["at"] > 60:
        _cache["body"], _cache["at"] = _build(), now
    return JSONResponse(_cache["body"], headers={"Cache-Control": "no-store"})


@app.get("/healthz")
def health():
    with db.engine.connect() as conn:
        conn.execute(select(1))
    return {"ok": True}


@app.post("/api/run")
def trigger(key: str = Query(...), backfill: bool = False):
    """Start a collection now (used once after deploying, and for re-runs). Needs RUN_KEY."""
    expected = os.environ.get("RUN_KEY", "")
    if not expected or not secrets.compare_digest(key, expected):
        raise HTTPException(status_code=403, detail="Wrong key")
    if not _run_lock.acquire(blocking=False):
        return {"started": False, "reason": "a run is already going"}

    def work():
        try:
            collect.run(backfill=True if backfill else None)
        except Exception:
            log.exception("Manual run failed")
        finally:
            _cache["body"] = None
            _run_lock.release()

    threading.Thread(target=work, daemon=True).start()
    return {"started": True}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
