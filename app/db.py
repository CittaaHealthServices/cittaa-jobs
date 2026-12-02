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


# ---------- school tracking (one runner per city) ----------
schools = Table(
    "schools", meta,
    Column("id", String(16), primary_key=True),            # hash of city + name
    Column("city", String(20), nullable=False),
    Column("name", Text, nullable=False),
    Column("area", Text),
    Column("type", String(20)),                             # K-12 | International | Special
    Column("website", Text),                                # from the list, or found by search
    Column("careers_urls", Text),                           # JSON list of careers/vacancy pages found on the site
    Column("instagram", Text),                              # handle, without @
    Column("discovered_at", DateTime(timezone=True)),
    Column("discover_note", Text),                          # what discovery found or couldn't find
    Column("active", Boolean, default=True),
)

school_posts = Table(
    "school_posts", meta,
    Column("id", String(20), primary_key=True),
    Column("city", String(20), nullable=False),
    Column("school_id", String(16)),                        # null when a job-board school isn't on our list
    Column("school_name", Text, nullable=False),
    Column("role", String(40), nullable=False),
    Column("title", Text, nullable=False),
    Column("snippet", Text),
    Column("url", Text, nullable=False),
    Column("source", String(20), nullable=False),           # job_board | careers | instagram
    Column("sources", Text, nullable=False),                # JSON list of {"site": ..., "url": ...}
    Column("location", Text),
    Column("date_posted", Date),
    Column("first_seen", DateTime(timezone=True), nullable=False),
    Column("last_seen", DateTime(timezone=True), nullable=False),
    Column("first_run_id", Integer),
)
Index("ix_school_posts_city", school_posts.c.city)

city_runs = Table(
    "city_runs", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("city", String(20), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("status", String(20), nullable=False),           # running | ok | partial | failed
    Column("first", Boolean, default=False),
    Column("new_posts", Integer, default=0),
    Column("stats", Text),                                  # JSON per source
)

settings = Table(  # small key/value store, e.g. the key that signs sign-in cookies
    "settings", meta,
    Column("key", String(64), primary_key=True),
    Column("value", Text, nullable=False),
)


def init() -> None:
    meta.create_all(engine)
