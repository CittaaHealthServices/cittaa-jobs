# Schools Leads (Cittaa)

Daily list of openings for psychologists, special educators, occupational therapists,
speech therapists and behaviour therapists **at schools, universities and colleges** in Mumbai, Delhi NCR,
Bengaluru, Hyderabad, Chennai, Pune and Ahmedabad.

## School runners (one per city)

`python -m app.schools --city <mumbai|delhi|bengaluru|hyderabad|chennai|pune|ahmedabad>`

Each runner covers its city's schools from two lists: `data/schools.csv` (hand-picked; add, remove or fix
schools there, a `website` column is optional) and the **CBSE affiliated-schools directory** (see below).
Every night it is three agents in a row:

1. **Website agent**: for tonight's round-robin buckets of schools, finds each school's website,
   careers pages and Instagram account (again at most weekly) and reads the careers pages for the five
   roles. "Hot" schools (a posting first seen in the last 30 days, or a careers page that has listed one
   of our roles) have their known careers pages re-read every night, whatever their bucket.
2. **Instagram agent**: reads tonight's schools' recent Instagram posts for hiring posts that name the
   roles, through Apify when `APIFY_TOKEN` is set (see below), else directly when `INSTAGRAM=on`.
3. **Job-board agent**: searches Indeed, LinkedIn and Naukri across the whole city every night and keeps
   postings whose employer is a school, plus postings by recruiters / placement consultancies that are
   for a school (labelled "via recruiter").

Web searches (finding a school's website or Instagram) use Bing, which answers from Railway, and fall back
to DuckDuckGo; an engine that fails three times in a row is skipped for the rest of the run. CBSE schools
whose directory entry has a website get no web searches at all.

### Universities and colleges

Universities and colleges are the same pipeline as schools, not a separate one. They live in the `schools`
table tagged `segment="university"`, seeded from `data/universities.csv` (`city,name,area,type,website`, where
`type` is `University` or `College`), and the nightly city runner crawls them with the same three agents and the
contact scraper, in the same round-robin. `app/institutions.sync_list(city)` runs at the start of each city run
to add new institutions, refresh changed details and deactivate removed ones (touching only `segment="university"`
rows). Alongside that hand-curated list, `app/nirf.py` imports the public **NIRF** rankings
(nirfindia.org) as a directory — the universities' equivalent of the CBSE import for schools: it reads the
latest year's category pages (Overall, University, College, Engineering, Management, Medical, …), keeps the
institutions whose city/state fall in a city's coverage (the same whole-state coverage as schools, with
Maharashtra split Mumbai/Pune and Delhi taking the NCR), and upserts them as `segment="university"`,
`source="nirf"` rows, merging with — never duplicating — the seed entries. It refreshes per city when the
last import is older than `NIRF_REFRESH_DAYS` (default 30). The job-board agent also surfaces any
university/college employer in a city (via `app.roles.looks_like_university`), even one on neither list, and
tags its postings `segment="university"`. The app shows them all under a **Schools / Universities** toggle
that runs across the leads, directory and call-sheet views. By hand: `python -m app.institutions --city
hyderabad` or `python -m app.nirf --city hyderabad` (or `--all`).

### CBSE directory import

`app/cbse.py` reads the CBSE affiliated-schools directory
(https://saras.cbse.gov.in/SARAS/AffiliatedList/ListOfSchdirReport) state by state, district by district,
and keeps each school with its affiliation number, principal, address, level and district (shown as the
school's area). Each runner covers its whole state:

| Runner | Area |
|---|---|
| hyderabad | all of Telangana |
| bengaluru | all of Karnataka |
| chennai | all of Tamil Nadu |
| ahmedabad | all of Gujarat |
| delhi | all of Delhi and Haryana, plus UP's NCR districts (Gautam Buddha Nagar, Ghaziabad, Meerut) |
| mumbai | Maharashtra: Mumbai, Mumbai Suburban, Thane, Palghar, Raigad, Ratnagiri, Sindhudurg, Nashik |
| pune | Maharashtra: every other district |

The state's district list comes from the form's own district drop-down endpoint, so new districts are
picked up; if it can't be read, district codes 01-45 are tried one by one. A directory school already on
`data/schools.csv` (same name, the list's "School Branch" name with the branch in the address, or the
same website) is not added twice: the CBSE details are attached to the list's row. Directory schools
that disappear from a district get inactive; the CSV never deactivates directory schools.

The runner refreshes its city at the start of a run when the last full import is older than
`CBSE_REFRESH_DAYS` (default 30); a failed or partial import is logged in the run's stats and tried again
the next night, never failing the run. By hand: `python -m app.cbse --city hyderabad` or `--all`.

### Round-robin buckets

The city's active schools are sorted by (district, id) and cut into `ceil(schools / BUCKET_SIZE)` buckets,
so a night's buckets stay geographically together. Each run takes the next buckets in turn, alternating
`BUCKETS_PER_RUN` (default `4,5`: 4 buckets tonight, 5 tomorrow, 4 the night after...) and wrapping round
to the first bucket at the end of a cycle. The cursor is kept in settings `rr:<city>`; when the number of
buckets changes, the cursor keeps its relative place. The page shows "buckets a–b of n, cycle k" per city.

Rough sizes at the defaults (60 schools a bucket, 4.5 buckets ≈ 270 schools a night; the directory
counts are estimates until the first import):

| City | Schools (CBSE + list) | Buckets | Nights per cycle |
|---|---|---|---|
| Hyderabad (Telangana) | ~900 | ~15 | ~3-4 |
| Bengaluru (Karnataka) | ~1,700 | ~29 | ~6-7 |
| Chennai (Tamil Nadu) | ~1,800 | ~30 | ~7 |
| Ahmedabad (Gujarat) | ~1,100 | ~19 | ~4 |
| Delhi NCR (Delhi, Haryana, UP NCR) | ~4,300 | ~72 | ~16 |
| Mumbai region | ~800 | ~14 | ~3 |
| Pune (rest of Maharashtra) | ~1,000 | ~17 | ~4 |

### Instagram through Apify

With `APIFY_TOKEN` set on the runners, the Instagram step sends tonight's schools' handles to Apify's
`apify/instagram-scraper` (one synchronous call per 25 profiles) and reads the returned captions. Budget:
results used are counted per month in settings `apify:<YYYY-MM>` and calls stop at
`APIFY_MONTHLY_RESULTS` (default 6000, about $16/month at $2.70 per 1,000); each city run reads at most
`APIFY_PROFILES_PER_RUN` (default 15) profiles, `APIFY_POSTS_PER_PROFILE` (default 6) posts each, from
the last 21 days, taken round-robin. The token is never logged.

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

Only the people on the team list can sign in with Google. The list lives in the `team_members` table and
is managed from the **Admin** area in the app (see below); it is seeded once from `TEAM` in `app/team.py`.
Setting `ALLOWED_EMAILS` on the `web` service is an emergency override that replaces the table entirely.
Anyone else is told "This account doesn't have access to Schools Leads. Ask Sairam to add you." Removing
someone (deactivating them) also ends their current session.

## Admin area

Admins get an **Admin** tab in the app (`team.is_admin`; the `ADMIN_EMAILS` owners — default
`sairam@cittaa.in` — are always admin and can't be locked out). It has two panels:

- **Run a city now**: a per-city button that starts that city's collection immediately in the `web`
  process, exactly like the nightly runner (`POST /api/run/city {city}`, admin only). It no-ops if that
  city is already running (here or on its cron runner). Instagram runs only if the `web` service also has
  `APIFY_TOKEN`; otherwise that step is skipped and the website/careers, job-board and contact steps run.
- **Team access**: add or remove people and grant/revoke admin (`GET/POST /api/team`,
  `POST /api/team/remove`, admin only). Changes take effect immediately, including ending a removed
  person's session.

Sign-in is required as soon as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set on the `web`
service, and always on Railway (or wherever `AUTH_REQUIRED=1`), even before Google is set up: then
every page goes to `/login`, which says Google sign-in isn't set up yet. Only local development
without `AUTH_REQUIRED` is open. The Google OAuth client (Web application) needs this redirect URI:
`<PUBLIC_URL>/auth/google/callback`. Sessions last 30 days (`SESSION_DAYS`).

## Onboarding a won school to the portal

When a lead is marked **Won**, admins see **Onboard to portal** on it. The form (school name, optional portal
address, principal's name and email, package) creates the school's workspace and principal login on
portal.cittaa.in, the same as the portal's own Admin → Schools, plus a kick-off follow-up for customer success.
The lead then shows **On portal ↗** with a **Programme status** button (has the principal signed in, how many
reports are filed). Pressing Onboard twice returns the same school. Nothing is emailed to the school unless the
admin ticks "Email the principal their sign-in now" or later presses **Send welcome email**.

Only the school's name, address, CBSE number, package and principal contact go to the portal; nothing clinical
comes back. Calls are signed with `SALES_BRIDGE_SECRET` (the portal side is `sales-bridge.js` in
cittaa-report-agent, documented in its `docs/sales-link.md`). Code: `app/onboarding.py`, `app/portal_link.py`.

## Emails: welcome and new-lead alerts

Emails go through [Resend](https://resend.com) (set `RESEND_API`).

- **Welcome email**: sent once to each team member who hasn't had it:
  `curl -X POST "https://<site>/api/admin/welcome?key=$RUN_KEY"`. Add `&email=a@cittaa.in,b@cittaa.in`
  for only those people, and `&force=true` to send again. Answers `{"sent": [...], "skipped": [...],
  "failed": [...]}`; 400 if email isn't set up.
- **New-lead alerts**: every `LEAD_ALERT_MINUTES` (default 30) the web service emails the school postings
  found since the last alert, grouped by city, to `LEAD_ALERT_EMAILS` (default: the team list), and posts
  a short summary to Google Chat if `GCHAT_WEBHOOK_URL` is set. The first check only sets the starting
  point, so the existing backlog is not sent.
- **Run problems**: once a day after 09:00 IST the same thread checks every city's latest run and, if one
  failed, was partial, or no run finished in the last 26 hours, emails "Schools Leads: run problems"
  (city, status, last finished time, failing stages: cbse / discovery / careers / instagram / boards) to
  `HEALTH_ALERT_EMAILS` or the lead-alert recipients. At most one email a day. Send one now with
  `curl -X POST "https://<site>/api/admin/lead-alert?key=$RUN_KEY"` (answers `{"alerted": n}`).

## The page and its API

- **Leads** (`GET /api/schools`): every posting from the last 120 days, newest first, with the school's district,
  website and CBSE details, plus per-city counts (schools tracked / checked / with website, careers page,
  Instagram), the round-robin cursor (`rr`: buckets done of n in the current cycle) and the latest run per city.
  The page groups leads into New today / This week / Earlier, shows hours since first seen, and filters by
  region, district, role, source (careers page, Instagram, job board, via recruiter) and claim status.
- **School directory** (`GET /api/schools/directory?city=&district=&type=&q=&page=&segment=`): 100 institutions a
  page, searched on the server (name, area, district, CBSE number, website, address), those with openings in the
  last 30 days first; `districts` lists the chosen city's districts; `csv=true` downloads every match. `segment`
  is `school` (default; `type` filters K-12/International/Special/CBSE) or `university` (`type` filters
  University/College). `GET /api/schools` returns both a per-city `school` count block and a `uni` block.
- **Claims** (`GET /api/claims`, `POST /api/claims {post_id, status?, note?, release?}`): the signed-in team member
  claims a lead so nobody else contacts the same school; status is new, contacted, meeting, won or lost. Only
  the person who claimed a lead can change or release it (others get 409 with the owner). Kept in `lead_claims`.
- **Call sheet** (`GET /api/contacts?city=&district=&have=&q=&page=&segment=`): each active institution with its
  phone, e-mail, principal and current openings. Those with openings and a phone come first; `have`=phone|email|any
  limits it to reachable ones; `segment`=school (default) or university; `districts` lists the city's districts;
  `csv=true` downloads the whole filtered sheet.
- **Outreach drafts** (`GET /api/outreach?school_id=` or `?post_id=`): an intro e-mail, a follow-up and a phone
  call script for one school, personalised with its name, principal and open roles. **Drafts only — nothing is
  sent.** The team reviews and sends them. Rendering lives in `app/outreach.py`.

### Contact collection

Each night, for that run's round-robin buckets, `app/contacts.py` gathers each school's phone and e-mail: the
CBSE directory row carries them (parsed in `app/cbse.py`), and the school's own site (home + a contact/about page)
is read for `tel:`/`mailto:` links, e-mail text and Indian phone numbers. The two are merged, best first, and a
later CBSE refresh never clobbers a number found on the website. A school is re-read at most every 45 days. By
hand: `python -m app.contacts --city hyderabad [--limit N]`.

## Environment variables

- `DATABASE_URL`: set by Railway from the Postgres service.
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`: Google sign-in (web service).
- `PUBLIC_URL`: the site's address, e.g. `https://schoolleads.cittaahealth.com`.
- `ALLOWED_EMAILS`: comma-separated addresses allowed to sign in — an emergency override that replaces the
  `team_members` table. Normally unset, so the Admin area (the table) is the source of truth.
- `ADMIN_EMAILS`: comma-separated owners who are always admin and always allowed (default `sairam@cittaa.in`).
- `AUTH_REQUIRED`: `1` to require sign-in even without the Google settings; `0` to leave the site open
  on Railway (not recommended). Defaults to required on Railway.
- `RESEND_API` (or `RESEND_API_KEY`): Resend API key for sending email.
- `SALES_BRIDGE_SECRET`: 32+ characters, the same value as on the portal service; turns on Onboard to portal (web service only).
- `PORTAL_URL`: defaults to `https://portal.cittaa.in`.
- `MAIL_FROM`: sender, default `Cittaa Schools Leads <noreply@cittaa.in>` (the domain must be verified in Resend).
- `MAIL_REPLY_TO`: optional reply-to address for the emails.
- `LEAD_ALERT_EMAILS`: comma-separated recipients of new-lead alerts (default: everyone allowed to sign in).
- `LEAD_ALERT_MINUTES`: how often to check for new leads (default 30).
- `LEAD_ALERTS`: `0` to turn new-lead alerts off.
- `GCHAT_WEBHOOK_URL`: optional Google Chat incoming webhook for a short alert summary.
- `BUCKET_SIZE`: schools per round-robin bucket (default 60).
- `BUCKETS_PER_RUN`: buckets per run, cycled run by run (default `4,5`).
- `CBSE_REFRESH_DAYS`: days between CBSE directory imports per city (default 30).
- `NIRF_REFRESH_DAYS`: days between NIRF rankings imports per city (default 30).
- `NIRF_YEAR`: NIRF ranking year to read (default the current year, falling back to the year before).
- `CONTACTS`: `off` to skip the nightly contact (phone/e-mail) collection.
- `CONTACT_LIMIT`: how many school sites the contact step reads per run (default 120; `0` = no cap).
- `APIFY_TOKEN`: Apify API token for per-school Instagram on Railway (unset: Apify is not used).
- `APIFY_MONTHLY_RESULTS` (default 6000), `APIFY_PROFILES_PER_RUN` (default 15),
  `APIFY_POSTS_PER_PROFILE` (default 6): the Apify budget.
- `IG_SCHOOLS_PER_DAY`: school Instagram accounts the Mac script reads a day (default 40).
- `HEALTH_ALERT_EMAILS`: recipients of the daily run-problems email (default: the lead-alert recipients).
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

After the job-post profiles it reads today's share of the schools' own accounts, which the site hands out
round-robin across all cities (`GET /api/ingest/instagram/state` → `schools`, `IG_SCHOOLS_PER_DAY` a day,
the same batch all day). It waits 8-20 s between profiles and stops for the night at the first block.
Logging in is done once with `instaloader --login <user>`, which saves a session file on the Mac; no
password is stored by the script.
