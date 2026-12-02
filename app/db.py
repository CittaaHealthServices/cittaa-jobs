"""Database access. Postgres on Railway (DATABASE_URL); SQLite file when run locally."""
from __future__ import annotations

import os

from sqlalchemy import (Boolean, Column, Date, DateTime, Float, Integer, MetaData, String, Table, Text,
                        create_engine, Index)


def _url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return "sqlite:///" + os.environ.get("SQLITE_PATH", "cittaa_jobs.db")
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


engine = create_engine(_url(), pool_pre_ping=True, future=True)
meta = MetaData()

jobs = Table(
    "jobs", meta,
    Column("id", String(16), primary_key=True),          # fingerprint of title + organisation + city
    Column("role", String(40), nullable=False),
    Column("title", Text, nullable=False),
    Column("company", Text),
    Column("city", Text),
    Column("state", Text),
    Column("location_raw", Text),
    Column("is_remote", Boolean, default=False),
    Column("job_type", Text),
    Column("experience", Text),
    Column("salary_min", Float),
    Column("salary_max", Float),
    Column("salary_interval", String(20)),
    Column("salary_currency", String(8)),
    Column("url", Text, nullable=False),                  # link to the first site it was seen on
    Column("sources", Text, nullable=False),              # JSON list of {"site": ..., "url": ...}
    Column("date_posted", Date),
    Column("first_seen", DateTime(timezone=True), nullable=False),
    Column("last_seen", DateTime(timezone=True), nullable=False),
    Column("first_run_id", Integer),
)
Index("ix_jobs_first_seen", jobs.c.first_seen)

urls = Table(  # every canonical URL we've seen, pointing at its job, so re-scrapes merge cleanly
    "job_urls", meta,
    Column("url", Text, primary_key=True),
    Column("job_id", String(16), nullable=False),
)

runs = Table(
    "runs", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("status", String(20), nullable=False),         # running | ok | partial | failed
    Column("backfill", Boolean, default=False),
    Column("new_jobs", Integer, default=0),
    Column("seen_jobs", Integer, default=0),
    Column("stats", Text),                                # JSON: per source and search term counts / errors
)


settings = Table(  # small key/value store, e.g. the key that signs sign-in cookies
    "settings", meta,
    Column("key", String(64), primary_key=True),
    Column("value", Text, nullable=False),
)


def init() -> None:
    meta.create_all(engine)
