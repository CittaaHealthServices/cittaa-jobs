# Schools Leads (Cittaa)

Daily list of openings for psychologists, special educators, occupational therapists,
speech therapists and behaviour therapists **at schools** in Mumbai, Delhi NCR, Bengaluru,
Hyderabad, Chennai, Pune and Ahmedabad.

## School runners (one per city)

`python -m app.schools --city <mumbai|delhi|bengaluru|hyderabad|chennai|pune|ahmedabad>`

Each runner reads the city's schools from `data/schools.csv` (add, remove or fix schools there;
a `website` column is optional) and every night:

1. finds each school's website, careers pages and Instagram account (new schools at once,
   all schools again weekly),
2. reads the careers pages for the five roles,
3. reads the school's recent Instagram posts (logged out, one request per school, stops for the
   night at the first refusal) for hiring posts that name the roles,
4. searches Indeed, LinkedIn and Naukri in the city and keeps postings whose employer is a school.

On Railway each city is its own cron service (`runner-<city>`) at `0 18 * * *` (11:30 PM IST),
with `START_DELAY_MIN` spacing the cities a few minutes apart.

The older all-India collector (`python -m app.collect`) is no longer scheduled.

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

## Sign-in

Only the people on the team list can sign in with Google: `TEAM` in `app/team.py`, or the addresses in
`ALLOWED_EMAILS` when that is set. Anyone else is told "This account doesn't have access to Schools
Leads. Ask Sairam to add you." Removing someone from the list also ends their current session.

Sign-in is required as soon as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set on the `web`
service, and always on Railway (or wherever `AUTH_REQUIRED=1`), even before Google is set up: then
every page goes to `/login`, which says Google sign-in isn't set up yet. Only local development
without `AUTH_REQUIRED` is open. The Google OAuth client (Web application) needs this redirect URI:
`<PUBLIC_URL>/auth/google/callback`. Sessions last 30 days (`SESSION_DAYS`).

## Emails: welcome and new-lead alerts

Emails go through [Resend](https://resend.com) (set `RESEND_API`).

- **Welcome email**: sent once to each team member who hasn't had it:
  `curl -X POST "https://<site>/api/admin/welcome?key=$RUN_KEY"`. Add `&email=a@cittaa.in,b@cittaa.in`
  for only those people, and `&force=true` to send again. Answers `{"sent": [...], "skipped": [...],
  "failed": [...]}`; 400 if email isn't set up.
- **New-lead alerts**: every `LEAD_ALERT_MINUTES` (default 30) the web service emails the school postings
  found since the last alert, grouped by city, to `LEAD_ALERT_EMAILS` (default: the team list), and posts
  a short summary to Google Chat if `GCHAT_WEBHOOK_URL` is set. The first check only sets the starting
  point, so the existing backlog is not sent. Send one now with
  `curl -X POST "https://<site>/api/admin/lead-alert?key=$RUN_KEY"` (answers `{"alerted": n}`).

## Environment variables

- `DATABASE_URL`: set by Railway from the Postgres service.
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`: Google sign-in (web service).
- `PUBLIC_URL`: the site's address, e.g. `https://schoolleads.cittaahealth.com`.
- `ALLOWED_EMAILS`: comma-separated addresses allowed to sign in; replaces the `TEAM` list in `app/team.py`.
- `AUTH_REQUIRED`: `1` to require sign-in even without the Google settings; `0` to leave the site open
  on Railway (not recommended). Defaults to required on Railway.
- `RESEND_API` (or `RESEND_API_KEY`): Resend API key for sending email.
- `MAIL_FROM`: sender, default `Cittaa Schools Leads <noreply@cittaa.in>` (the domain must be verified in Resend).
- `MAIL_REPLY_TO`: optional reply-to address for the emails.
- `LEAD_ALERT_EMAILS`: comma-separated recipients of new-lead alerts (default: everyone allowed to sign in).
- `LEAD_ALERT_MINUTES`: how often to check for new leads (default 30).
- `LEAD_ALERTS`: `0` to turn new-lead alerts off.
- `GCHAT_WEBHOOK_URL`: optional Google Chat incoming webhook for a short alert summary.
- `RUN_KEY`: secret for starting a run by hand:
  `curl -X POST "https://<site>/api/run?key=$RUN_KEY"` (add `&backfill=true` to refill 30 days).
  Also guards `/api/admin/welcome` and `/api/admin/lead-alert`.

## Changing roles or keywords

Edit `ROLES` in `app/roles.py`: each role has the search terms used on the job sites
and the title pattern a posting must match. Run `python -m pytest tests` afterwards.

## Local development

```
pip install -r requirements.txt
python -m app.collect          # uses a local SQLite file when DATABASE_URL is unset
uvicorn app.web:app --reload
```

## Instagram (runs on a Mac)

Instagram blocks servers, so Instagram job-post profiles are read by a script on a Cittaa Mac, not on Railway.
`instagram/run_instagram.py` uses Instaloader (free) to read recent posts from the profiles in
`instagram/profiles.csv`, reads the job posters with Apple's built-in text recognition, keeps school
vacancies for the five roles in the seven cities, and sends them to `/api/ingest/instagram`
(needs the `INGEST_KEY` set on the web service).

One-time setup on the Mac, from this repo folder:

    bash instagram/setup_mac.sh <INGEST_KEY> [instagram-username]

It schedules the script for 11:30 PM daily with launchd. The log is in `~/.schools_leads/run.log`.
To add or remove a profile, edit `instagram/profiles.csv`.
