"""City runner: tracks openings for the five roles at schools in one city.

Each night it
  0. refreshes the city's CBSE directory schools when due (app/cbse.py, every CBSE_REFRESH_DAYS),
  1. picks tonight's round-robin buckets of schools (BUCKET_SIZE, BUCKETS_PER_RUN) and finds (once a
     week, or when new) their websites, careers pages and Instagram accounts,
  2. reads their careers pages for the five roles, plus the "hot" schools' known careers pages,
  3. reads their recent Instagram posts for hiring posts that name the roles (Apify when APIFY_TOKEN is set),
  4. searches Indeed, LinkedIn and Naukri city-wide and keeps postings whose employer is a school, or a
     recruiter hiring for one.

Run with:  python -m app.schools --city hyderabad
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
import random
import re
import sys
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from sqlalchemy import select

from . import db
from .collect import _with_retries, jobspy_fetch, normalise
from .roles import (CITIES, HIRING_RX, ROLES, canonical_url, classify, fingerprint, in_city, looks_like_school,
                    looks_like_university, roles_in_text, school_key, vacancy_roles)

log = logging.getLogger("schools")
UTC = timezone.utc
DATA = Path(__file__).resolve().parent.parent / "data" / "schools.csv"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")
REDISCOVER_DAYS = 7
INSTAGRAM_DAYS = 60          # hiring posts older than this are ignored
BOARD_SITES = ["indeed", "linkedin", "naukri"]
CAREERS_WORDS = re.compile(r"career|job|vacanc|recruit|opening|join[\s_-]*us|join[\s_-]*our|work[\s_-]*with[\s_-]*us|"
                           r"faculty[\s_-]*position|employment|hiring|we[\s_-]*are[\s_-]*hiring", re.I)
# links that mention careers but are for students or alumni, not staff vacancies
NOT_CAREERS = re.compile(r"counsel|guidance|placement|alumni|admission|student|college[\s_-]*fair|career[\s_-]*(?:fair|day|week|talk)", re.I)
# a mention that is somebody describing themselves, not a vacancy
_BIO_RX = re.compile(r"^(?:hi\b|hello\b)|\bI(?:'m| am| have|'ve)\b|\bmy (?:journey|name|experience|passion|role)\b|^with an? (?:masters?|degree|bachelor)", re.I)
CAREERS_PATHS = ["/careers", "/career", "/jobs", "/join-us", "/work-with-us", "/vacancies", "/recruitment"]
SKIP_DOMAINS = re.compile(r"(?:facebook|instagram|linkedin|twitter|x\.com|youtube|wikipedia|justdial|sulekha|"
                          r"edustoke|schoolmykids|ezyschooling|yellowslate|skoodle|uniapply|indiaschoolsdirectory|"
                          r"schools\.org\.in|icbse|cbse|google|duckduckgo|bing|indeed|naukri|glassdoor|ambitionbox|"
                          r"shiksha|collegedunia|quora|reddit|maps\.|zaubacorp|tofler|crunchbase)\.", re.I)
IG_RESERVED = {"p", "reel", "reels", "explore", "stories", "accounts", "tv", "about", "legal", "direct", "developer"}


# ---------- small helpers ----------
class Http:
    """Polite HTTP: one session, a pause between requests, short timeouts."""

    def __init__(self, pause: Callable[[float], None] = time.sleep, delay: tuple[float, float] = (1.0, 2.5)):
        import requests
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"})
        self.pause, self.delay = pause, delay

    def get(self, url: str, **kw):
        self.pause(random.uniform(*self.delay))
        return self.s.get(url, timeout=kw.pop("timeout", 20), **kw)


def _sid(city: str, name: str) -> str:
    return hashlib.sha1(f"{city}|{school_key(name)}".encode()).hexdigest()[:16]


def _pid(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:20]


def _domain(url: str) -> str:
    return urllib.parse.urlsplit(url if "//" in url else "https://" + url).netloc.lower().removeprefix("www.")


def _clean(text: str, n: int = 300) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1].rsplit(" ", 1)[0] + "…"


# ---------- the school list ----------
def load_list(city: str) -> list[dict]:
    rows = [r for r in csv.DictReader(DATA.open(encoding="utf-8")) if r["city"] == city]
    return [{"id": _sid(city, r["name"]), **{k: (v or "").strip() for k, v in r.items()}} for r in rows]


def sync_list(city: str) -> None:
    """Add new schools from data/schools.csv, refresh names/areas/types, deactivate removed ones."""
    S = db.schools
    listed = {r["id"]: r for r in load_list(city)}
    with db.engine.begin() as conn:
        have = {r["id"]: r for r in conn.execute(select(S).where(S.c.city == city)).mappings()}
        for sid, r in listed.items():
            vals = dict(city=city, name=r["name"], area=r["area"], type=r["type"], active=True, source="csv")
            if sid in have:
                if r["website"] and r["website"] != (have[sid]["website"] or ""):
                    vals |= dict(website=r["website"], discovered_at=None)  # list changed: look again
                conn.execute(S.update().where(S.c.id == sid).values(**vals))
            else:
                conn.execute(S.insert().values(id=sid, website=r["website"] or None, **vals))
        for sid in set(have) - set(listed):
            # only rows that came from the list; CBSE directory rows are kept up to date by app.cbse
            if (have[sid]["source"] or "csv") == "csv":
                conn.execute(S.update().where(S.c.id == sid).values(active=False))


# ---------- discovery ----------
SEARCH_GIVE_UP = 3  # failures in a row before a search engine is skipped for the rest of the run


def _set(obj, name: str, value) -> None:
    try:
        setattr(obj, name, value)
    except (AttributeError, TypeError):
        pass


def _bing_target(href: str) -> str:
    """Bing sometimes wraps results in a click-tracking link (bing.com/ck/a?...&u=a1<base64 url>)."""
    import base64
    if "bing.com/ck/a" not in href:
        return href
    u = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query).get("u", [""])[0]
    if u.startswith("a1"):
        try:
            b = u[2:]
            return base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)).decode("utf-8", "replace")
        except (ValueError, UnicodeError):
            return ""
    return ""


def _bing(http: Http, query: str) -> list[str]:
    r = http.get("https://www.bing.com/search", params={"q": query, "setlang": "en-IN"}, timeout=12)
    if r.status_code != 200:
        raise RuntimeError(f"bing returned {r.status_code}")
    out = []
    for block in re.findall(r'<li[^>]*class="[^"]*\bb_algo\b[^"]*"[^>]*>(.*?)</li>', r.text, re.S):
        m = re.search(r'<h2[^>]*>\s*<a[^>]*?href="([^"]+)"', block, re.S)
        if m:
            href = _bing_target(m.group(1).replace("&amp;", "&"))
            if href.startswith("http"):
                out.append(href)
    return out


def _duckduckgo(http: Http, query: str) -> list[str]:
    r = http.get("https://html.duckduckgo.com/html/", params={"q": query}, timeout=10)
    if r.status_code != 200:
        raise RuntimeError(f"duckduckgo returned {r.status_code}")
    out = []
    for href in re.findall(r'class="result__a"[^>]*href="([^"]+)"', r.text):
        href = href.replace("&amp;", "&")
        if "uddg=" in href:
            href = urllib.parse.unquote(urllib.parse.parse_qs(urllib.parse.urlsplit(href).query).get("uddg", [""])[0])
        if href.startswith("http"):
            out.append(href)
    return out


SEARCH_ENGINES = [("bing", _bing), ("duckduckgo", _duckduckgo)]


def search_links(http: Http, query: str) -> list[str]:
    """Result links for a web search: Bing first (it answers from Railway; DuckDuckGo mostly doesn't),
    DuckDuckGo when Bing fails or finds nothing. An engine that fails a few times in a row is skipped for
    the rest of the run, so a blocked engine doesn't cost a timeout for every school."""
    errors = []
    for name, engine in SEARCH_ENGINES:
        attr = f"search_fails_{name}"
        fails = getattr(http, attr, 0)
        if fails >= SEARCH_GIVE_UP:
            errors.append(f"{name} skipped")
            continue
        try:
            links = engine(http, query)
        except Exception as e:  # noqa: BLE001
            _set(http, attr, fails + 1)
            errors.append(str(e) or type(e).__name__)
            continue
        _set(http, attr, 0)
        if links:
            return links
        errors.append(f"{name}: no results")
    if all(e.endswith("no results") for e in errors):
        return []
    raise RuntimeError("search unavailable: " + "; ".join(errors))


WIKI_UA = "CittaaJobsBot/1.0 (https://schoolleads.cittaahealth.com; cittaagroups@gmail.com)"
_STOP = {"the", "school", "high", "public", "international", "of", "and", "&", "senior", "secondary", "academy"}


def wiki_website(http: Http, name: str, city_name: str) -> str | None:
    """Official website from Wikidata (P856), via the school's English Wikipedia article."""
    h = {"User-Agent": WIKI_UA}
    r = http.get("https://en.wikipedia.org/w/api.php", headers=h, params={
        "action": "query", "list": "search", "srsearch": f"{name} {city_name}", "srlimit": 3, "format": "json"})
    if r.status_code != 200:
        raise RuntimeError(f"wikipedia answered {r.status_code}")
    want = {w for w in re.findall(r"[a-z]+", name.lower()) if w not in _STOP and len(w) > 2}
    for hit in r.json().get("query", {}).get("search", []):
        got = set(re.findall(r"[a-z]+", hit["title"].lower()))
        # every distinctive word of the school's name, and the article must be about a school
        if not want or not want <= got or not re.search(
                r"school|vidyalaya|vidyalayam|vidyashram|academy|mandir|convent|gurukul|college|institute|society|trust|centre|center",
                hit["title"], re.I):
            continue
        pp = http.get("https://en.wikipedia.org/w/api.php", headers=h, params={
            "action": "query", "prop": "pageprops", "titles": hit["title"], "format": "json"}).json()
        qid = next(iter(pp.get("query", {}).get("pages", {}).values()), {}).get("pageprops", {}).get("wikibase_item")
        if not qid:
            continue
        ent = http.get("https://www.wikidata.org/w/api.php", headers=h, params={
            "action": "wbgetclaims", "entity": qid, "property": "P856", "format": "json"}).json()
        for c in ent.get("claims", {}).get("P856", []):
            v = c.get("mainsnak", {}).get("datavalue", {}).get("value")
            if isinstance(v, str) and v.startswith("http"):
                return v
    return None


def _instagram_from_links(links: list[str]) -> str | None:
    for l in links:
        m = re.match(r"https?://(?:www\.)?instagram\.com/([A-Za-z0-9_.]{2,30})/?(?:[?#].*)?$", l.strip())
        if m and m.group(1).lower() not in IG_RESERVED:
            return m.group(1)
    return None


def page_links(html: str, base: str) -> list[tuple[str, str]]:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for a in soup.find_all("a", href=True):
        href = urllib.parse.urljoin(base, a["href"].strip())
        if href.startswith("http"):
            out.append((href, " ".join(a.get_text(" ").split())[:120]))
    return out


def discover(http: Http, school: dict) -> dict:
    """Website, careers pages and Instagram handle for one school."""
    notes, city_name = [], CITIES[school["city"]]["name"]
    website = school.get("website")
    # a CBSE directory school whose website the directory gives needs no web searches at all
    no_search = bool(school.get("source") == "cbse" and website)
    if not website:
        try:
            website = wiki_website(http, school["name"], city_name)
        except Exception as e:
            notes.append(f"wikipedia lookup failed ({e})")
    if not website:
        try:
            for l in search_links(http, f'{school["name"]} {school["area"] or ""} {city_name} school official website'):
                if not SKIP_DOMAINS.search(_domain(l)):
                    website = _domain(l)
                    break
        except Exception as e:
            notes.append(f"website search failed ({e})")
        if not website:
            notes.append("website not found")
    careers, instagram, home_ok = [], None, False
    if website:
        url = website if website.startswith("http") else "https://" + website
        try:
            r = http.get(url)
            if r.status_code < 400:
                home_ok, base = True, r.url
                links = page_links(r.text, base)
                instagram = _instagram_from_links([h for h, _ in links])
                dom = _domain(base)
                for href, text in links:
                    if (CAREERS_WORDS.search(text) or CAREERS_WORDS.search(urllib.parse.urlsplit(href).path)) \
                            and not NOT_CAREERS.search(text + " " + urllib.parse.urlsplit(href).path) \
                            and (_domain(href) == dom or _domain(href).endswith("." + dom) or re.search(
                                r"zohorecruit|keka|darwinbox|freshteam|greenhouse|lever|workable|recruitee|teachmint", href)):
                        if href not in careers:
                            careers.append(href)
                if not careers:
                    for path in CAREERS_PATHS:
                        try:
                            t = http.get(urllib.parse.urljoin(base, path))
                            if t.status_code == 200 and len(t.text) > 2000 and CAREERS_WORDS.search(t.text[:20000]):
                                careers.append(t.url)
                                break
                        except Exception:
                            pass
            else:
                notes.append(f"website answered {r.status_code}")
        except Exception as e:
            notes.append(f"website unreachable ({type(e).__name__})")
    if not instagram and not no_search:
        try:
            instagram = _instagram_from_links(search_links(http, f'site:instagram.com {school["name"]} {city_name}'))
        except Exception as e:
            notes.append(f"instagram search failed ({e})")
    if not careers:
        notes.append("no careers page found")
    if not instagram:
        notes.append("instagram not found")
    return {"website": website, "careers_urls": json.dumps(careers[:4]), "instagram": instagram,
            "discover_note": "; ".join(notes) or ("ok" if home_ok else None)}


# ---------- reading sources ----------
_HEADING_TAGS = {"h1": 0, "h2": 0, "h3": 0, "h4": 1, "h5": 1, "a": 2, "strong": 2, "option": 2, "li": 3, "td": 3,
                 "span": 4, "p": 5, "div": 6}
_JOB_SELECT = re.compile(r"job|opening|position|vacanc|post\b|role|apply", re.I)


def read_careers(http: Http, school: dict) -> tuple[list[dict], str | None]:
    """One post per role per careers page: the most title-like mention as the title,
    the fullest mention as the details. Ids depend on the page, not the school, so two listed
    schools sharing one website produce one post."""
    from bs4 import BeautifulSoup
    posts, err, seen_pages, seen_roles = [], None, set(), set()
    for page in json.loads(school.get("careers_urls") or "[]"):
        if NOT_CAREERS.search(urllib.parse.urlsplit(page).path):
            continue
        try:
            r = http.get(page)
            if r.status_code >= 400:
                err = f"{page} answered {r.status_code}"
                continue
        except Exception as e:
            err = f"{page}: {type(e).__name__}"
            continue
        page_key = canonical_url(r.url)
        if page_key in seen_pages:
            continue
        seen_pages.add(page_key)
        soup = BeautifulSoup(r.text, "html.parser")
        for t in soup(["script", "style", "noscript", "nav", "footer", "header"]):
            t.decompose()
        found: dict[str, list] = {}
        for el in soup.find_all(list(_HEADING_TAGS)):
            if el.find(["h1", "h2", "h3", "h4", "li", "p", "td", "div", "option", "select"]):
                continue  # use the innermost blocks only
            if el.name == "option":  # a drop-down counts only if it is the list of openings
                sel = el.find_parent("select")
                first = sel.find("option") if sel is not None else None
                label = (first.get_text(" ") if first else "") + " " + (sel.get("name", "") if sel is not None else "")
                if not _JOB_SELECT.search(label) or el is first:
                    continue
            text = " ".join(el.get_text(" ").split())
            if not (4 <= len(text) <= 400) or _BIO_RX.search(text):
                continue
            for role, item in vacancy_roles(text):
                a = el if el.name == "a" else el.find_parent("a")
                link = urllib.parse.urljoin(r.url, a["href"]) if a is not None and a.get("href") else None
                found.setdefault(role, []).append((item, _HEADING_TAGS[el.name], link, text))
        for role, mentions in found.items():
            if role in seen_roles:
                continue  # the same vacancy is often repeated on several of a school's pages
            seen_roles.add(role)
            # title: a short, heading-like mention; details: the longest mention that adds something
            title = min(mentions, key=lambda m: (len(m[0]) > 90, m[1], len(m[0])))
            detail = max(mentions, key=lambda m: len(m[3]))
            link = title[2] or next((m[2] for m in mentions if m[2]), None) or r.url
            posts.append({"role": role, "title": _clean(title[0], 140),
                          "snippet": _clean(detail[3], 300) if detail[3] != title[0] else None, "url": link,
                          "id": _pid("careers", page_key, role), "source": "careers", "site": "careers",
                          "date_posted": None})
    return posts, err


class InstagramBlocked(Exception):
    pass


def read_instagram(http: Http, school: dict, today: date) -> list[dict]:
    handle = school.get("instagram")
    if not handle:
        return []
    r = http.get("https://www.instagram.com/api/v1/users/web_profile_info/",
                 params={"username": handle}, headers={"X-IG-App-ID": "936619743392459", "Accept": "application/json",
                                                       "Referer": f"https://www.instagram.com/{handle}/"})
    if r.status_code in (401, 403, 429) or "login" in r.url:
        raise InstagramBlocked(f"Instagram answered {r.status_code}")
    if r.status_code == 404:
        return []
    try:
        user = r.json()["data"]["user"]
    except (ValueError, KeyError, TypeError):
        raise InstagramBlocked("Instagram returned a login page")
    if not user:
        return []
    posts = []
    for edge in (user.get("edge_owner_to_timeline_media") or {}).get("edges", []):
        n = edge.get("node", {})
        caps = (n.get("edge_media_to_caption") or {}).get("edges") or []
        caption = caps[0]["node"]["text"] if caps else ""
        when = datetime.fromtimestamp(n.get("taken_at_timestamp", 0), UTC).date()
        if (today - when).days > INSTAGRAM_DAYS or not HIRING_RX.search(caption):
            continue
        for role in roles_in_text(caption):
            url = f"https://www.instagram.com/p/{n.get('shortcode')}/"
            posts.append({"role": role, "title": f"{role} – hiring post on Instagram", "snippet": _clean(caption, 300),
                          "url": url, "id": _pid("ig", n.get("shortcode"), role), "source": "instagram",
                          "site": "instagram", "date_posted": when})
    return posts


def read_boards(city: str, fetch: Callable, pause: Callable, listed: dict[str, dict],
                hours: int = 48) -> tuple[list[dict], dict]:
    """Indeed / LinkedIn / Naukri searches in the city, keeping only school employers."""
    stats = {s: {"found": 0, "kept": 0, "failed_searches": 0, "errors": []} for s in BOARD_SITES}
    out = []
    for site in BOARD_SITES:
        for role, cfg in ROLES.items():
            for term in cfg["terms"]:
                rows, err, _ = _with_retries(lambda s, t, h: fetch(s, t, h, CITIES[city]["search"][s]),
                                             site, term, hours, pause)
                st = stats[site]
                st["found"] += len(rows)
                if err:
                    st["failed_searches"] += 1
                    st["errors"].append(f"{term}: {err}")
                for raw in rows:
                    rec = normalise(raw, site)
                    if not rec or not in_city(city, rec["city"]):
                        continue
                    sch = listed.get(school_key(rec["company"] or ""))
                    if not sch:  # also match "Oakridge International School, Gachibowli" to the listed name
                        k = school_key(rec["company"] or "")
                        sch = next((s for key, s in listed.items() if key and len(key) > 8 and (key in k or k in key)), None)
                    recruiter = False
                    is_university = False
                    if not sch and not looks_like_school(rec["company"]):
                        if looks_like_university(rec["company"]):
                            is_university = True   # a university/college employer not yet on our list
                        else:
                            # a placement consultancy hiring for a school is still a lead
                            sch, recruiter = recruiter_for_school(rec, raw, listed)
                            if not recruiter:
                                continue
                    if recruiter:
                        name = sch["name"] if sch else f'{rec["company"] or "Recruiter"} (for a school)'
                        st["recruiter"] = st.get("recruiter", 0) + 1
                    else:
                        name = sch["name"] if sch else rec["company"]
                    segment = (sch.get("segment") if sch else None) or ("university" if is_university else "school")
                    out.append({"role": rec["role"], "title": rec["title"], "snippet": None, "url": rec["url"],
                                "id": _pid("board", fingerprint(rec["title"], rec["company"], rec["city"])),
                                "source": "job_board", "site": site, "date_posted": rec["date_posted"],
                                "school_id": sch["id"] if sch else None, "school_name": name,
                                "recruiter": recruiter, "segment": segment,
                                "location": ", ".join(x for x in (rec["city"], rec["state"]) if x)})
                    st["kept"] += 1
                pause(random.uniform(30, 50) if site == "linkedin" else random.uniform(4, 9))
    return out, stats


RECRUITER_RX = re.compile(
    r"\b(?:recruit\w*|staffing|placements?|manpower|hr\s+(?:services|solutions|consult\w*)|consultan(?:cy|cies|ts?)|"
    r"talent\s+(?:acquisition|solutions|search)|executive\s+search|hiring\s+(?:solutions|partners?)|job\s+(?:hub|zone|point))\b",
    re.I)


def recruiter_for_school(rec: dict, raw: dict, listed: dict[str, dict]) -> tuple[dict | None, bool]:
    """(listed school, True) when a recruiter's posting names one of our schools; (None, True) when it is
    a recruiter's posting for some school; (None, False) otherwise."""
    if not RECRUITER_RX.search(rec.get("company") or ""):
        return None, False
    desc = raw.get("description") if isinstance(raw.get("description"), str) else ""
    blob = f'{rec["title"]} {desc[:8000]}'
    key = school_key(blob)
    sch = next((s for k, s in listed.items() if k and len(k) > 10 and k in key), None)
    if sch is not None:
        return sch, True
    return None, bool(re.search(r"\bschools?\b", blob, re.I))


def board_fetch(site: str, term: str, hours: int, location: str) -> list[dict]:
    from jobspy import scrape_jobs
    kw = dict(site_name=[site], search_term=term, results_wanted=60, hours_old=hours, verbose=0)
    if site == "indeed":
        kw |= dict(country_indeed="India", location=location)
    else:
        kw |= dict(location=location)
    df = scrape_jobs(**kw)
    if df is None or df.empty:
        return []
    df = df.astype(object).where(df.notna(), None)
    return df.to_dict("records")


# ---------- tidying saved postings ----------
def prune_unmatched(city: str) -> int:
    """Remove saved postings that today's role rules no longer accept (e.g. a visa or fitness "counsellor",
    a banking "behavioural analyst"). A posting someone on the team has claimed is left alone."""
    from .roles import _EXCLUDE_RX, _NOT_BEHAVIOUR_THERAPY_RX
    P, C = db.school_posts, db.lead_claims
    gone = []
    with db.engine.begin() as conn:
        claimed = {r[0] for r in conn.execute(select(C.c.post_id))}
        for r in conn.execute(select(P.c.id, P.c.role, P.c.title).where(P.c.city == city)).mappings().all():
            t = " ".join((r["title"] or "").split())
            bad = bool(_EXCLUDE_RX.search(t)) or (r["role"] == "Behaviour Therapist" and _NOT_BEHAVIOUR_THERAPY_RX.search(t))
            if bad and r["id"] not in claimed:
                gone.append((r["id"], t))
        for pid, _ in gone:
            conn.execute(P.delete().where(P.c.id == pid))
    if gone:
        log.info("Removed %d saved postings that are not our roles, e.g. %s", len(gone),
                 " | ".join(t for _, t in gone[:10]))
    return len(gone)


# ---------- saving ----------
def _source(p: dict) -> dict:
    src = {"site": p["site"], "url": p["url"]}
    if p.get("recruiter"):
        src["recruiter"] = True   # posted by a recruiter / consultancy hiring for the school
    return src


def save_posts(conn, city: str, posts: list[dict], run_id: int, now: datetime) -> int:
    P = db.school_posts
    new = 0
    for p in posts:
        row = conn.execute(select(P).where(P.c.id == p["id"])).mappings().first()
        if row is None:
            conn.execute(P.insert().values(
                id=p["id"], city=city, segment=p.get("segment") or "school", school_id=p.get("school_id"),
                school_name=p["school_name"], role=p["role"],
                title=p["title"], snippet=p.get("snippet"), url=p["url"], source=p["source"],
                sources=json.dumps([_source(p)]), location=p.get("location"),
                date_posted=p.get("date_posted"), first_seen=now, last_seen=now, first_run_id=run_id))
            new += 1
        else:
            srcs = json.loads(row["sources"])
            if p["site"] not in {s["site"] for s in srcs}:
                srcs.append(_source(p))
            conn.execute(P.update().where(P.c.id == p["id"]).values(last_seen=now, sources=json.dumps(srcs)))
    return new


# ---------- the run ----------
def bucket_size() -> int:
    try:
        return max(1, int(os.environ.get("BUCKET_SIZE", "60")))
    except ValueError:
        return 60


def _contact_limit() -> int | None:
    """How many school sites the contact step may read in one run (politeness/time). 0 = no cap."""
    try:
        n = int(os.environ.get("CONTACT_LIMIT", "120"))
    except ValueError:
        return 120
    return None if n <= 0 else n


def buckets_per_run() -> list[int]:
    """BUCKETS_PER_RUN, e.g. "4,5": run 1 takes 4 buckets, run 2 takes 5, run 3 takes 4 ..."""
    out = []
    for x in os.environ.get("BUCKETS_PER_RUN", "4,5").split(","):
        try:
            if int(x) > 0:
                out.append(int(x))
        except ValueError:
            pass
    return out or [4, 5]


def assign_buckets(schools: list[dict], n: int) -> dict[str, int]:
    """Bucket of each school: schools sorted by (district, id) and cut into n runs of equal size, so a
    night's buckets stay geographically together. Schools without a district (only on data/schools.csv)
    come first. A school moves only when schools are added or removed before it in that order."""
    order = sorted(schools, key=lambda s: ((s.get("district") or "").upper(), s["id"]))
    total = len(order) or 1
    return {s["id"]: i * n // total for i, s in enumerate(order)}


def pick_buckets(city: str, schools: list[dict]) -> tuple[dict, dict]:
    """Tonight's buckets for a city, round-robin. Saves each school's bucket on its row and the
    cursor in settings `rr:<city>` ({"next", "cycle", "n", "runs"}); the cursor moves on at once, so a
    run that dies part-way doesn't hold the next buckets back for ever."""
    import math
    n = max(1, math.ceil(len(schools) / bucket_size()))
    key = f"rr:{city}"
    S = db.schools
    with db.engine.begin() as conn:
        cur = db.get_setting(conn, key, None) or {}
        nxt, cycle, runs = int(cur.get("next", 0)), int(cur.get("cycle", 1)), int(cur.get("runs", 0))
        if cur.get("n") and int(cur["n"]) != n:
            nxt = (nxt * n) // int(cur["n"])   # list grew or shrank: keep the same place in the cycle
        nxt %= n
        sizes = buckets_per_run()
        take = min(sizes[runs % len(sizes)], n)
        chosen = [(nxt + i) % n for i in range(take)]
        after = nxt + take
        cursor = {"next": after % n, "cycle": cycle + after // n, "n": n, "runs": runs + 1}
        db.put_setting(conn, key, cursor)
        buckets = assign_buckets(schools, n)
        for s in schools:
            b = buckets[s["id"]]
            if s.get("bucket") != b:
                conn.execute(S.update().where(S.c.id == s["id"]).values(bucket=b))
            s["bucket"] = b
    return {"buckets": chosen, "n": n, "cycle": cycle}, cursor


HOT_DAYS = 30


def hot_school_ids(city: str, schools: list[dict], now: datetime) -> set[str]:
    """Schools worth a look every night: a posting first seen in the last 30 days, or a careers page
    that has had one of our roles on it (still seen in the last 120 days)."""
    P = db.school_posts
    with db.engine.connect() as conn:
        recent = {r[0] for r in conn.execute(select(P.c.school_id).where(
            P.c.city == city, P.c.school_id.is_not(None), P.c.first_seen >= now - timedelta(days=HOT_DAYS)))}
        hits = {r[0] for r in conn.execute(select(P.c.school_id).where(
            P.c.city == city, P.c.source == "careers", P.c.school_id.is_not(None),
            P.c.last_seen >= now - timedelta(days=120)))}
    ids = {s["id"] for s in schools}
    with_pages = {s["id"] for s in schools if json.loads(s.get("careers_urls") or "[]")}
    return (recent & ids) | (hits & with_pages)


def run(city: str, *, http: Http | None = None, board: Callable = board_fetch, pause: Callable = time.sleep,
        skip_boards: bool = False, cbse_refresh: Callable | None = None, nirf_refresh: Callable | None = None,
        apify_poster: Callable | None = None) -> dict:
    """One night's run for a city. `cbse_refresh` / `nirf_refresh` (tests) replace the CBSE and NIRF directory
    imports; by default each runs when the city's last import is older than its refresh window. Pass False to
    skip one."""
    if city not in CITIES:
        raise SystemExit(f"Unknown city {city!r}; use one of {', '.join(CITIES)}")
    db.init()
    http = http or Http(pause=pause)
    now = datetime.now(UTC)
    R = db.city_runs
    with db.engine.begin() as conn:
        # Railway never starts a city's cron while its last run is going, so a leftover "running" row
        # means that run was stopped (e.g. by a redeploy): close it out.
        conn.execute(R.update().where(R.c.city == city, R.c.status == "running").values(status="failed", finished_at=now))
        first = not conn.execute(select(R.c.id).where(R.c.city == city, R.c.status != "running")).first()
        run_id = conn.execute(R.insert().values(city=city, started_at=now, status="running", first=first)).inserted_primary_key[0]

    try:
        prune_unmatched(city)
    except Exception as e:  # noqa: BLE001  (tidying is a bonus; the run goes on without it)
        log.warning("tidying saved postings failed: %s", e)
    sync_list(city)
    from . import institutions
    try:
        stats_uni = institutions.sync_list(city)
    except Exception as e:  # noqa: BLE001  (universities are a bonus; the run goes on without them)
        log.warning("university list sync failed: %s", e)
        stats_uni = {"error": f"{type(e).__name__}: {str(e)[:150]}"}
    stats = {"universities": stats_uni,
             "discovery": {"checked": 0, "websites": 0, "careers_pages": 0, "instagram": 0},
             "careers": {"schools": 0, "kept": 0, "errors": 0},
             "instagram": {"schools": 0, "kept": 0, "blocked": None}}
    if cbse_refresh is None:
        from . import cbse
        if cbse.due(city):
            cbse_refresh = cbse.refresh
    if cbse_refresh:
        try:
            stats["cbse"] = cbse_refresh(city)
        except Exception as e:  # noqa: BLE001  (the directory is a bonus; the run goes on without it)
            log.warning("CBSE import failed: %s", e)
            stats["cbse"] = {"errors": [f"{type(e).__name__}: {str(e)[:200]}"]}
    if nirf_refresh is None:
        from . import nirf
        if nirf.due(city):
            nirf_refresh = nirf.refresh
    if nirf_refresh:
        try:
            stats["nirf"] = nirf_refresh(city)
        except Exception as e:  # noqa: BLE001  (the rankings are a bonus; the run goes on without them)
            log.warning("NIRF import failed: %s", e)
            stats["nirf"] = {"errors": [f"{type(e).__name__}: {str(e)[:200]}"]}
    S = db.schools
    with db.engine.connect() as conn:
        everyone = [dict(r) for r in conn.execute(select(S).where(S.c.city == city, S.c.active.is_(True))).mappings()]
    rr, cursor = pick_buckets(city, everyone)
    hot = hot_school_ids(city, everyone, now)
    schools = [s for s in everyone if s["bucket"] in rr["buckets"]]
    in_turn = {s["id"] for s in schools}
    hot_only = [s for s in everyone if s["id"] in hot and s["id"] not in in_turn]
    rr |= {"schools": len(schools), "hot": len(hot_only), "total": len(everyone)}
    stats["rr"] = rr
    log.info("Round-robin: buckets %s of %d (cycle %d), %d schools + %d hot ones", rr["buckets"], rr["n"],
             rr["cycle"], len(schools), len(hot_only))

    # 1. discovery (this run's buckets only)
    for s in schools:
        d = s.get("discovered_at")
        if d is not None and d.tzinfo is None:
            d = d.replace(tzinfo=UTC)
        if d and s.get("website") and now - d < timedelta(days=REDISCOVER_DAYS):
            continue  # schools without a website yet are looked up again on every run
        found = discover(http, s)
        if not found["instagram"] and s.get("instagram"):
            found["instagram"] = s["instagram"]   # a handle found before stays when tonight's look finds none
        s.update(found)
        stats["discovery"]["checked"] += 1
        with db.engine.begin() as conn:
            conn.execute(S.update().where(S.c.id == s["id"]).values(discovered_at=datetime.now(UTC), **found))
        log.info("found %-45s site=%s careers=%d ig=%s %s", s["name"][:45], found["website"],
                 len(json.loads(found["careers_urls"])), found["instagram"], found["discover_note"] or "")
    # counts for the whole city, so the status line shows coverage rather than tonight's slice
    stats["discovery"]["websites"] = sum(1 for s in everyone if s.get("website"))
    stats["discovery"]["careers_pages"] = sum(1 for s in everyone if json.loads(s.get("careers_urls") or "[]"))
    stats["discovery"]["instagram"] = sum(1 for s in everyone if s.get("instagram"))

    # 1b. contact details for the call sheet: phone + e-mail from each school's site (this run's buckets).
    #     enrich() skips schools without a website or read in the last RECONTACT_DAYS, so it stays cheap.
    if os.environ.get("CONTACTS", "on").lower() not in ("0", "off", "false"):
        from . import contacts as _contacts
        try:
            stats["contacts"] = _contacts.enrich(city, schools, http, now, limit=_contact_limit())
        except Exception as e:  # noqa: BLE001  (contacts are a bonus; the run goes on without them)
            log.warning("contact step failed: %s", e)
            stats["contacts"] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
    stats["contacts_coverage"] = {"with_phone": sum(1 for s in everyone if s.get("phone")),
                                  "with_email": sum(1 for s in everyone if s.get("email"))}

    posts: list[dict] = []
    # 2. careers pages: this run's buckets, plus the hot schools' known pages (cheap, and likely to post again)
    for s in schools + hot_only:
        if not json.loads(s.get("careers_urls") or "[]"):
            continue
        found, err = read_careers(http, s)
        with db.engine.begin() as conn:
            conn.execute(S.update().where(S.c.id == s["id"]).values(careers_read_at=datetime.now(UTC)))
        stats["careers"]["schools"] += 1
        stats["careers"]["errors"] += bool(err)
        for p in found:
            p |= {"school_id": s["id"], "school_name": s["name"], "location": f'{s["area"]}, {CITIES[city]["name"]}'}
        posts += found
        stats["careers"]["kept"] += len(found)

    # 3. Instagram: off unless INSTAGRAM=on (logged-out reading is refused from cloud servers).
    #    When on, it stops for the night at the first block so the requests stay polite.
    #    With APIFY_TOKEN set, Apify's Instagram scraper reads them instead (within a monthly budget).
    today = datetime.now(UTC).date()
    instagram_on = os.environ.get("INSTAGRAM", "off").lower() == "on"
    if os.environ.get("APIFY_TOKEN", "").strip():
        from . import apify_ig
        instagram_on = False
        try:
            found, stats["instagram"] = apify_ig.read_schools(city, schools, poster=apify_poster)
            posts += found
        except Exception as e:  # noqa: BLE001
            log.warning("Apify Instagram step failed: %s", apify_ig.redact(str(e)))
            stats["instagram"] = {"via": "apify", "enabled": True, "error": apify_ig.redact(str(e))[:200],
                                  "blocked": None, "schools": 0, "kept": 0}
    else:
        stats["instagram"]["enabled"] = instagram_on
    for s in schools:
        if not instagram_on or not s.get("instagram") or stats["instagram"]["blocked"]:
            continue
        try:
            found = read_instagram(http, s, today)
        except InstagramBlocked as e:
            stats["instagram"]["blocked"] = f"{e} after {stats['instagram']['schools']} schools"
            log.warning("Instagram stopped answering: %s", stats["instagram"]["blocked"])
            continue
        except Exception as e:
            log.info("instagram %s: %s", s["instagram"], type(e).__name__)
            continue
        stats["instagram"]["schools"] += 1
        for p in found:
            p |= {"school_id": s["id"], "school_name": s["name"], "location": f'{s["area"]}, {CITIES[city]["name"]}'}
        posts += found
        stats["instagram"]["kept"] += len(found)
        pause(random.uniform(3, 7))

    # tag every post school vs university: from its school's segment, else from the employer name
    seg_by_id = {s["id"]: (s.get("segment") or "school") for s in everyone}
    for p in posts:
        if p.get("school_id") in seg_by_id:
            p["segment"] = seg_by_id[p["school_id"]]
        elif not p.get("segment"):
            p["segment"] = "university" if looks_like_university(p.get("school_name")) else "school"

    # posts several listed schools share (one website, two entries on the list) are kept once
    merged: dict[str, dict] = {}
    for p in posts:
        if p["id"] in merged:
            q = merged[p["id"]]
            if p["school_name"] not in q["school_name"].split(" / "):
                q["school_name"] += " / " + p["school_name"]
        else:
            merged[p["id"]] = p
    posts = list(merged.values())

    # 4. job boards
    if not skip_boards:
        listed = {school_key(s["name"]): s for s in everyone}   # job boards are city-wide, every school
        P = db.school_posts
        with db.engine.connect() as conn:
            have_board = conn.execute(select(P.c.id).where(P.c.city == city, P.c.source == "job_board")).first()
        hours = 48 if have_board else 24 * 30  # until a city has job-board postings, look back a month
        found, stats["boards"] = read_boards(city, board, pause, listed, hours)
        stats["board_hours"] = hours
        posts += found

    finished = datetime.now(UTC)
    with db.engine.begin() as conn:
        T, P = db.settings, db.school_posts
        flag = f"careers_v4:{city}"
        if not conn.execute(select(T.c.value).where(T.c.key == flag)).first():
            conn.execute(P.delete().where(P.c.city == city, P.c.source == "careers"))
            conn.execute(T.insert().values(key=flag, value="1"))
        for row in conn.execute(select(P.c.id, P.c.school_name, P.c.school_id, P.c.sources)
                                .where(P.c.city == city, P.c.source == "job_board")).all():
            # saved before the school filter got stricter; postings matched to a listed school always stay,
            # and so do recruiters' postings for a school
            if row.school_id is None and not looks_like_school(row.school_name or "") \
                    and not looks_like_university(row.school_name or "") \
                    and '"recruiter": true' not in (row.sources or ""):
                conn.execute(P.delete().where(P.c.id == row.id))
        new = save_posts(conn, city, posts, run_id, finished)
        sources_ok = [bool(stats["careers"]["schools"]), not stats["instagram"]["blocked"]]
        if not skip_boards:
            sources_ok.append(any(v["kept"] or (v["found"] and not v["failed_searches"]) for v in stats["boards"].values()))
        status = "ok" if all(sources_ok) else ("failed" if not any(sources_ok) and not posts else "partial")
        conn.execute(R.update().where(R.c.id == run_id).values(finished_at=finished, status=status, new_posts=new,
                                                              stats=json.dumps(stats)))
    summary = {"city": city, "run_id": run_id, "status": status, "new": new, "posts_seen": len(posts), **stats}
    log.info("Done: %s", json.dumps(summary, default=str))
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", required=True, choices=sorted(CITIES))
    ap.add_argument("--skip-boards", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    for noisy in ("JobSpy", "jobspy", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    delay = int(os.environ.get("START_DELAY_MIN", "0") or 0)
    if delay:  # cities start a few minutes apart so they don't all hit the same sites at once
        log.info("Waiting %d minutes before starting %s", delay, a.city)
        time.sleep(delay * 60)
    res = run(a.city, skip_boards=a.skip_boards)
    return 0 if res.get("skipped") or res.get("status") != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
