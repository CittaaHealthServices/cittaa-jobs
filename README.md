# Cittaa Jobs

Daily list of openings for psychologists, special educators, occupational therapists,
speech therapists and behaviour therapists across India, collected from LinkedIn,
Indeed, Naukri and Google Jobs with the open-source JobSpy scraper.

## How it runs on Railway

| Service | Start command | Notes |
|---|---|---|
| `web` | `uvicorn app.web:app --host 0.0.0.0 --port $PORT` | The site and its `/api/jobs` feed |
| `collector` | `python -m app.collect` | Cron `0 18 * * *` (11:30 PM IST); exits when done |
| `Postgres` | Railway database | Both services read `DATABASE_URL` |

The first run with an empty database collects the last 30 days. Later runs collect the
last 48 hours, so a posting listed late on any site is still picked up. Each posting is
matched to a role by its title, kept only if it's in India, and merged with the same
posting from other sites (same link, or same title + organisation + city).

Every run records how each site did. The page shows this at the top, so a site that
blocked the scraper that night is visible instead of silently missing.

## Environment variables

- `DATABASE_URL`: set by Railway from the Postgres service.
- `RUN_KEY`: secret for starting a run by hand:
  `curl -X POST "https://<site>/api/run?key=$RUN_KEY"` (add `&backfill=true` to refill 30 days).

## Changing roles or keywords

Edit `ROLES` in `app/roles.py`: each role has the search terms used on the job sites
and the title pattern a posting must match. Run `python -m pytest tests` afterwards.

## Local development

```
pip install -r requirements.txt
python -m app.collect          # uses a local SQLite file when DATABASE_URL is unset
uvicorn app.web:app --reload
```
