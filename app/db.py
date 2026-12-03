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
    Column("segment", String(12)),                          # school | university (null = school; see app/institutions)
    Column("type", String(20)),                             # K-12 | International | Special | University | College
    Column("website", Text),                                # from the list, or found by search
    Column("careers_urls", Text),                           # JSON list of careers/vacancy pages found on the site
    Column("instagram", Text),                              # handle, without @
    Column("discovered_at", DateTime(timezone=True)),
    Column("discover_note", Text),                          # what discovery found or couldn't find
    Column("active", Boolean, default=True),
    # from the CBSE affiliated-schools directory (app/cbse.py); null for rows only on data/schools.csv
    Column("source", String(10)),                           # csv | cbse
    Column("aff_no", String(20)),                           # CBSE affiliation number
    Column("head", Text),                                   # head / principal named in the directory
    Column("address", Text),
    Column("level", Text),                                  # e.g. Senior Secondary Level
    Column("district", Text),
    Column("bucket", Integer),                              # round-robin bucket within the city (schools.run)
    Column("careers_read_at", DateTime(timezone=True)),     # last time its careers pages were read
    # contact details for outreach (app/contacts.py); phone/email from the CBSE directory and the website
    Column("phone", Text),                                  # JSON list of phone numbers, best first
    Column("email", Text),                                  # JSON list of e-mail addresses, best first
    Column("contact_source", Text),                         # where the contacts came from: cbse / website / both
    Column("contact_read_at", DateTime(timezone=True)),     # last time contacts were gathered
)

school_posts = Table(
    "school_posts", meta,
    Column("id", String(20), primary_key=True),
    Column("city", String(20), nullable=False),
    Column("segment", String(12)),                          # school | university (null = school)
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

lead_claims = Table(  # who on the team is working a lead, so a school isn't contacted twice
    "lead_claims", meta,
    Column("post_id", String(20), primary_key=True),       # school_posts.id
    Column("email", Text, nullable=False),
    Column("name", Text),
    Column("claimed_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True)),
    Column("status", String(12), nullable=False, default="new"),   # new | contacted | meeting | won | lost
    Column("note", Text),
)

portal_onboardings = Table(  # won leads that were onboarded to portal.cittaa.in (app/onboarding.py)
    "portal_onboardings", meta,
    Column("post_id", String(20), primary_key=True),       # school_posts.id (the won lead)
    Column("sales_ref", String(100), nullable=False),      # leads:<post id>, the key the portal knows it by
    Column("school_id", String(16)),                        # schools.id, when the lead is on our list
    Column("school_name", Text, nullable=False),
    Column("portal_slug", String(40), nullable=False),
    Column("portal_url", Text, nullable=False),
    Column("onboarded_by", Text, nullable=False),           # email of the admin who pressed Onboard
    Column("onboarded_at", DateTime(timezone=True), nullable=False),
    Column("welcome_sent_at", DateTime(timezone=True)),
)

Index("ix_schools_city_active", schools.c.city, schools.c.active)
Index("ix_school_posts_school", school_posts.c.school_id)

settings = Table(  # small key/value store, e.g. the key that signs sign-in cookies
    "settings", meta,
    Column("key", String(64), primary_key=True),
    Column("value", Text, nullable=False),
)

team_members = Table(  # who may sign in and who is an admin; managed from the Admin area in the app
    "team_members", meta,
    Column("email", String(200), primary_key=True),        # lower-cased
    Column("name", Text, nullable=False),
    Column("is_admin", Boolean, nullable=False, default=False),
    Column("active", Boolean, nullable=False, default=True),
    Column("added_by", Text),                               # email of the admin who added them
    Column("added_at", DateTime(timezone=True)),
)


def _add_missing_columns() -> None:
    """create_all() makes missing tables but never changes existing ones: add any column the code
    knows about that an older database lacks (all such columns are nullable). Safe to run every time."""
    from sqlalchemy import inspect, text
    insp = inspect(engine)
    existing = set(insp.get_table_names())
    with engine.begin() as conn:
        for table in meta.sorted_tables:
            if table.name not in existing:
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in have:
                    ddl = col.type.compile(dialect=engine.dialect)
                    # several city runners may start together: IF NOT EXISTS keeps Postgres from tripping
                    guard = "IF NOT EXISTS " if engine.dialect.name == "postgresql" else ""
                    conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {guard}{col.name} {ddl}"))


def init() -> None:
    meta.create_all(engine)
    _add_missing_columns()
    try:
        from . import team
        team.ensure_seeded()
    except Exception:  # noqa: BLE001  (the app still runs on the env/default list if seeding fails)
        import logging
        logging.getLogger("db").warning("team seed skipped", exc_info=True)


def get_setting(conn, key: str, default=None):
    """A JSON value from the settings table."""
    import json
    from sqlalchemy import select
    row = conn.execute(select(settings.c.value).where(settings.c.key == key)).first()
    if not row:
        return default
    try:
        return json.loads(row[0])
    except ValueError:
        return row[0]


def put_setting(conn, key: str, value) -> None:
    import json
    from sqlalchemy import select
    if conn.execute(select(settings.c.key).where(settings.c.key == key)).first():
        conn.execute(settings.update().where(settings.c.key == key).values(value=json.dumps(value)))
    else:
        conn.execute(settings.insert().values(key=key, value=json.dumps(value)))
