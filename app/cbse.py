"""Import schools from the CBSE affiliated-schools directory (SARAS), city by city.

The directory form at saras.cbse.gov.in lists every affiliated school of a district. Each city's runner
covers its whole state (CITY_STATES: Hyderabad = Telangana, Bengaluru = Karnataka, Chennai = Tamil Nadu,
Ahmedabad = Gujarat, Delhi = Delhi + Haryana + UP's NCR districts, Maharashtra split between Mumbai and
Pune by district). The state's district list is read from the form's own district drop-down endpoint, so
new districts are picked up; if it can't be read, district codes 01..45 are tried one by one. Schools are
kept in db.schools with source="cbse" and their district as the area, so the nightly runner (app.schools)
can look for their vacancies too.

A school already on data/schools.csv (same name, or same website) is not added twice: the CBSE details
(affiliation number, principal, address, level) are attached to that row instead.

Run by hand:  python -m app.cbse --city hyderabad      or      python -m app.cbse --all
The city runner refreshes a city on its own when the last import is older than CBSE_REFRESH_DAYS (30).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import random
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import select

from . import db
from .roles import CITIES, school_key

log = logging.getLogger("cbse")
UTC = timezone.utc
URL = "https://saras.cbse.gov.in/SARAS/AffiliatedList/ListOfSchdirReport"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")

ALL = None   # every district of the state

# Mumbai's share of Maharashtra; Pune takes every other district of the state
_MUMBAI_REGION = {"MUMBAI", "MUMBAI SUBURBAN", "THANE", "PALGHAR", "RAIGAD", "RAIGARH", "RATNAGIRI",
                  "SINDHUDURG", "NASHIK", "NASIK"}
_UP_NCR = {"GAUTAM BUDDHA NAGAR", "GAUTAM BUDH NAGAR", "GHAZIABAD", "MEERUT"}

# city -> [(state code, districts to take: ALL, or a set of district names, exclude: set of names)]
# Each runner covers its whole state (Delhi: all of Delhi and Haryana plus UP's NCR districts, since all
# of UP is too large; Maharashtra split by district between Mumbai and Pune).
CITY_STATES: dict[str, list[tuple[str, set | None, set]]] = {
    "hyderabad": [("36", ALL, set())],                 # Telangana
    "bengaluru": [("8", ALL, set())],                  # Karnataka
    "chennai": [("19", ALL, set())],                   # Tamil Nadu
    "ahmedabad": [("4", ALL, set())],                  # Gujarat
    "delhi": [("27", ALL, set()), ("5", ALL, set()), ("21", _UP_NCR, set())],
    "mumbai": [("11", _MUMBAI_REGION, set())],
    "pune": [("11", ALL, _MUMBAI_REGION)],
}
# district codes verified on the live form, used when a state's district list can't be read
KNOWN_DISTRICTS: dict[str, dict[str, str]] = {
    "36": {"10": "HYDERABAD", "08": "RANGAREDDY", "22": "MEDCHAL MALKAJGIRI", "12": "SANGAREDDY"},
    "11": {"16": "MUMBAI", "37": "MUMBAI SUBURBAN", "30": "THANE", "23": "PUNE"},
    "27": {f"{d:02d}": "DELHI" for d in range(1, 12)},
    "5": {"03": "FARIDABAD", "05": "GURUGRAM"},
    "21": {"30": "GAUTAM BUDDHA NAGAR", "31": "GHAZIABAD"},
    "8": {"01": "BENGALURU URBAN", "37": "BENGALURU RURAL"},
    "19": {"13": "CHENNAI", "03": "CHENGALPATTU", "02": "KANCHIPURAM", "12": "THIRUVALLUR"},
    "4": {"01": "AHMEDABAD", "10": "GANDHINAGAR"},
}
assert set(CITY_STATES) == set(CITIES)
GUESS_UP_TO = 45   # when a whole state's district list can't be read, codes 01..45 are tried


def _dkey(name: str | None) -> str:
    return re.sub(r"[^A-Z]+", " ", (name or "").upper()).strip()


def wanted(rule: tuple[str, set | None, set], district_name: str | None) -> bool:
    """Whether a district (by name) belongs to a city under one of its state rules."""
    _state, include, exclude = rule
    k = _dkey(district_name)
    if k in {_dkey(x) for x in exclude}:
        return False
    return include is ALL or k in {_dkey(x) for x in include}


def refresh_days() -> int:
    try:
        return int(os.environ.get("CBSE_REFRESH_DAYS", "30"))
    except ValueError:
        return 30


def cbse_id(aff_no: str) -> str:
    """Stable id for a CBSE school: its affiliation number, so a renamed school keeps its row."""
    return hashlib.sha1(f"cbse|{aff_no}".encode()).hexdigest()[:16]


# ---------- parsing ----------
_JUNK_SITES = re.compile(r"^(?:na|n/?a|nil|none|null|no|not\s*available|-+|\.+|0|www|http:?|https:?)$", re.I)
_MAIL_DOMAINS = re.compile(r"(?:^|\.)(?:gmail|yahoo|hotmail|rediffmail|outlook|live|ymail|aol)\.", re.I)
_HOST = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")


def clean_website(raw: str | None) -> str | None:
    """A usable website from the directory's free-text field, else None ("http://", "NA", e-mails...)."""
    s = (raw or "").strip().strip(".,;").replace("\\", "/")
    if not s or _JUNK_SITES.match(s) or "@" in s or " " in s.strip():
        return None
    s = re.sub(r"^(?:https?:?/*|h?ttps?:/*)", "", s, flags=re.I)   # also "http:/x", "https//x"
    host = s.split("/", 1)[0].split("?", 1)[0].split(":", 1)[0].lower().strip(".")
    if host.startswith("www.") and host.count(".") == 1:
        return None                                                    # "www.com"
    if not _HOST.match(host) or _MAIL_DOMAINS.search(host + ".") or host in ("cbse.gov.in", "cbse.nic.in"):
        return None
    path = s[len(host):] if s.lower().startswith(host) else ""
    return "https://" + host + path.rstrip("/") if path.strip("/") else "https://" + host


def nice_name(name: str) -> str:
    """'ST. MARY'S HIGH SCHOOL (CBSE)' -> "St. Mary's High School (CBSE)"; names in mixed case stay as they are."""
    name = " ".join(name.split())
    if not name or not name.isupper():
        return name

    def word(m):
        w = m.group(0)
        if len(w) <= 4 and not re.search(r"[AEIOUY]", w) and w.upper() not in ("ST", "SR", "DR", "MT", "SMT", "SHRI", "MR", "MRS", "MS", "SRI"):
            return w            # DPS, KV, CBSE-like initials
        return w[0] + w[1:].lower()
    return re.sub(r"[A-Za-z][A-Za-z']*", word, name)


def _after(label: str, text: str, stop: str | None = None) -> str:
    rx = rf"{label}\s*:\s*(.*?)" + (rf"\s*{stop}\s*:" if stop else r"\s*$")
    m = re.search(rx, text, re.I | re.S)
    if m:
        return " ".join(m.group(1).split())
    m = re.search(rf"{label}\s*:\s*(.*)$", text, re.I | re.S)
    return " ".join(m.group(1).split()) if m and not stop else ""


def parse_rows(html: str) -> list[dict]:
    """Schools in the result table (table#myTable) of a directory search."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", id="myTable")
    if table is None:
        return []
    out = []
    for tr in table.find_all("tr"):
        cells = [" ".join(td.get_text(" ").split()) for td in tr.find_all("td")]
        if len(cells) < 5:
            continue
        row = {"aff_no": None, "school_code": None, "district": None, "level": None, "name": None, "head": None,
               "address": None, "website": None, "phone": None, "email": None}
        for c in cells:
            if re.search(r"Aff\.?\s*No", c, re.I):
                m = re.search(r"Aff\.?\s*No\.?\s*:?\s*(\d+)", c, re.I)
                row["aff_no"] = m and m.group(1)
                m = re.search(r"Sch\.?\s*Code\s*:?\s*(\d+)", c, re.I)
                row["school_code"] = m and m.group(1)
            elif re.match(r"State\s*:", c, re.I) and re.search(r"District\s*:", c, re.I):
                # only the State/District cell; addresses can also contain "District :"
                d = _after("District", c).split(",")[0].strip()
                row["district"] = d or None
            elif re.match(r"Name\s*:", c, re.I):
                if re.search(r"Head\s*/?\s*Principal\s*Name", c, re.I):
                    row["name"] = _after("Name", c, r"Head\s*/?\s*Principal\s*Name")
                    row["head"] = _after(r"Head\s*/?\s*Principal\s*Name", c) or None
                else:
                    row["name"] = _after("Name", c)
            elif re.match(r"Address\s*:", c, re.I):
                if re.search(r"Website\s*:", c, re.I):
                    row["address"] = _after("Address", c, "Website") or None
                    row["website"] = clean_website(_after("Website", c))
                else:
                    row["address"] = _after("Address", c) or None
            elif re.search(r"\blevel\b", c, re.I) and ":" not in c:
                row["level"] = c
        if row["aff_no"] and row["name"]:
            row["name"] = nice_name(row["name"])
            if row["head"] and row["head"].isupper():
                row["head"] = nice_name(row["head"])
            _attach_contacts(row, " ".join(cells))
            out.append(row)
    return out


def _attach_contacts(row: dict, blob: str) -> None:
    """Pull the phone and e-mail the directory lists for a school into its row (for the call sheet)."""
    from . import contacts
    emails = [e for e in contacts.emails_from_text(blob)
              if not e.endswith(("@cbse.gov.in", "@cbse.nic.in"))]
    phones = contacts._labelled(blob, "phone|mobile|contact|tel|std")
    if emails:
        row["email"] = json.dumps(emails[:4])
    if phones:
        row["phone"] = json.dumps(phones[:4])


# ---------- fetching ----------
def _form_fields(html: str) -> dict:
    """Every named field of the directory form, empty as a browser sends it, with the hidden token filled."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    token = soup.find("input", attrs={"name": "__RequestVerificationToken"})
    if token is None or not token.get("value"):
        raise RuntimeError("directory page has no __RequestVerificationToken")
    form = token.find_parent("form") or soup
    fields = {}
    for el in form.find_all(["input", "select", "textarea"]):
        name = el.get("name")
        if not name or el.get("type") in ("submit", "button", "image", "reset"):
            continue
        fields[name] = el.get("value", "") if el.get("type") == "hidden" else ""
    fields["__RequestVerificationToken"] = token["value"]
    return fields


def new_session():
    import requests
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9",
                      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"})
    return s


def _district_options(payload) -> list[tuple[str, str]]:
    """(code, name) pairs from a district-list answer: JSON [{Value, Text}...] or <option> tags."""
    out = []
    if isinstance(payload, list):
        for d in payload:
            if not isinstance(d, dict):
                continue
            low = {str(k).lower(): v for k, v in d.items()}
            code = next((low[k] for k in ("value", "districtcode", "district_code", "code", "id", "distcode")
                         if low.get(k) not in (None, "")), None)
            name = next((low[k] for k in ("text", "districtname", "district_name", "name", "distname")
                         if low.get(k)), "")
            if code is not None and re.fullmatch(r"\d{1,3}", str(code).strip()):
                out.append((str(code).strip().zfill(2), str(name).strip().upper()))
    elif isinstance(payload, str):
        for code, name in re.findall(r"<option[^>]*value=[\"']?(\d{1,3})[\"']?[^>]*>([^<]*)<", payload, re.I):
            out.append((code.zfill(2), " ".join(name.split()).upper()))
    return out


def state_districts(session, page_html: str, state: str) -> list[tuple[str, str]]:
    """Every district of a state as the form offers them. The form fills its district drop-down by an
    ajax call when a state is picked: the endpoint is looked up in the page's script. Empty when it
    can't be found or read (the caller then tries codes 01..40)."""
    m = re.search(r"""['"]((?:https?://[^'"\s]+)?/[\w/]*/\w*Distr?ict\w*)['"]""", page_html, re.I)
    if not m:
        return []
    url = m.group(1)
    if not url.startswith("http"):
        url = "https://saras.cbse.gov.in/" + url.lstrip("/")
    # the parameter name the script sends, e.g. data: { StateId: $(this).val() }
    pm = re.search(r"data\s*:\s*\{\s*['\"]?(\w+)['\"]?\s*:", page_html[m.start():m.start() + 600])
    names = [pm.group(1)] if pm else []
    names += [n for n in ("StateId", "State", "stateId", "id") if n not in names]
    for name in names:
        for method in ("post", "get"):
            try:
                fn = getattr(session, method)
                r = fn(url, **({"data": {name: state}} if method == "post" else {"params": {name: state}}), timeout=40,
                       headers={"X-Requested-With": "XMLHttpRequest", "Referer": URL})
                if r.status_code != 200:
                    continue
                try:
                    payload = r.json()
                except ValueError:
                    payload = r.text
                found = _district_options(payload)
                if found:
                    return found
            except Exception:  # noqa: BLE001
                continue
    return []


def _plan(session, page_html: str, rule) -> tuple[list[tuple[str, str]], bool]:
    """(district code, name) pairs to ask for under one state rule, and whether they are guesses."""
    state, include, _exclude = rule
    listed = state_districts(session, page_html, state) if page_html else []
    if listed:
        return [(c, n) for c, n in listed if wanted(rule, n)], False
    known = KNOWN_DISTRICTS.get(state, {})
    if state == "21":   # UP is far too large to walk code by code: only the NCR districts we know
        return [(c, n) for c, n in known.items() if wanted(rule, n)], False
    # walk every code; rows are filtered by the district name the directory gives them
    return [(f"{i:02d}", known.get(f"{i:02d}", "")) for i in range(1, GUESS_UP_TO + 1)], True


def fetch_city(city: str, session=None, pause: Callable[[float], None] = time.sleep) -> tuple[list[dict], list[str], dict]:
    """All directory schools of a city's area (its whole state, see CITY_STATES), the errors of districts
    that could not be read, and the number of schools per district."""
    session = session or new_session()
    errors, out, per_district = [], [], {}
    r = session.get(URL, timeout=40)
    if r.status_code != 200:
        raise RuntimeError(f"directory page answered {r.status_code}")
    page = r.text
    fields = _form_fields(page)
    for rule in CITY_STATES[city]:
        state = rule[0]
        targets, guessing = _plan(session, page, rule)
        log.info("CBSE %s: state %s, %d districts%s", city, state, len(targets), " (trying every code)" if guessing else "")
        for district, dname in targets:
            for attempt in (1, 2):
                try:
                    if fields is None:
                        r = session.get(URL, timeout=40)
                        if r.status_code != 200:
                            raise RuntimeError(f"directory page answered {r.status_code}")
                        fields = _form_fields(r.text)
                    data = {**fields, "MainRadioValue": "State_wise", "State": state, "District": district,
                            "InstName_orAddress": "", "RegiAffNo": "", "Region": "", "SchoolStatusWise": ""}
                    pause(random.uniform(1.0, 2.0))
                    r = session.post(URL, data=data, timeout=90,
                                     headers={"Referer": URL, "Origin": "https://saras.cbse.gov.in"})
                    if r.status_code != 200:
                        raise RuntimeError(f"search answered {r.status_code}")
                    if 'id="myTable"' not in r.text and "id='myTable'" not in r.text:
                        if guessing and not dname:
                            break      # no district with this code
                        raise RuntimeError("no result table in the answer")
                    rows = [x for x in parse_rows(r.text) if wanted(rule, x["district"] or dname)]
                    for x in rows:
                        x["district"] = x["district"] or dname or None
                        key = x["district"] or f"{state}/{district}"
                        per_district[key] = per_district.get(key, 0) + 1
                    log.info("CBSE %s %s/%s %s: %d schools", city, state, district, dname or "", len(rows))
                    out += rows
                    break
                except Exception as e:  # noqa: BLE001
                    fields = None   # a stale token or cookie: fetch the form again once
                    if attempt == 2:
                        if guessing and not dname:
                            break
                        errors.append(f"{dname or district} ({state}/{district}): {str(e)[:160]}")
                        log.warning("CBSE %s district %s/%s failed: %s", city, state, district, e)
    return out, errors, per_district


# ---------- saving ----------
def _domain(url: str | None) -> str:
    if not url:
        return ""
    return urllib.parse.urlsplit(url if "//" in url else "https://" + url).netloc.lower().removeprefix("www.")


def school_type(name: str) -> str:
    return "International" if re.search(r"\binternational\b", name, re.I) else "K-12"


def save_city(city: str, rows: list[dict], complete: bool) -> dict:
    """Insert or update a city's directory schools. CBSE rows missing from a complete listing go inactive."""
    S = db.schools
    st = {"listed": 0, "added": 0, "updated": 0, "matched_csv": 0, "deactivated": 0}
    by_aff: dict[str, dict] = {}
    for r in rows:
        by_aff.setdefault(r["aff_no"], r)
    st["listed"] = len(by_aff)
    dom_count: dict[str, int] = {}
    for r in by_aff.values():
        d = _domain(r["website"])
        if d:
            dom_count[d] = dom_count.get(d, 0) + 1
    with db.engine.begin() as conn:
        have = [dict(x) for x in conn.execute(select(S).where(S.c.city == city)).mappings()]
        have_ids = {h["id"] for h in have}
        have_aff = {h["aff_no"]: h for h in have if h.get("aff_no")}
        csv_rows = [h for h in have if (h.get("source") or "csv") == "csv" and not h.get("aff_no")]
        csv_by_key = {school_key(h["name"]): h for h in csv_rows}
        csv_by_dom = {}
        for h in csv_rows:
            if _domain(h.get("website")):
                csv_by_dom.setdefault(_domain(h["website"]), h)
        used: set[str] = set()

        def csv_match(r):
            k = school_key(r["name"])
            h = csv_by_key.get(k)
            if h is None and len(k) >= 8:
                # "Delhi Public School" at "..., Nacharam, ..." is the list's "Delhi Public School Nacharam"
                addr = school_key(r.get("address") or "")
                h = next((c for ck, c in csv_by_key.items() if ck.startswith(k) and len(ck) - len(k) >= 4
                          and ck[len(k):] in addr), None)
            d = _domain(r["website"])
            if h is None and d and dom_count.get(d) == 1:   # a chain's shared site says nothing about the branch
                h = csv_by_dom.get(d)
            return h if h is not None and h["id"] not in used else None

        details = lambda r: dict(aff_no=r["aff_no"], head=r["head"], address=r["address"], level=r["level"],  # noqa: E731
                                 district=r["district"])

        def contact_vals(r):
            # the directory's phone/e-mail, but never clobber contacts the website crawl already found
            return dict(phone=r.get("phone"), email=r.get("email"),
                        contact_source="cbse" if (r.get("phone") or r.get("email")) else None)

        def keep_contacts(existing):
            return (existing.get("contact_source") or "") in ("website", "both")
        for aff, r in by_aff.items():
            h = have_aff.get(aff)
            if h is None:
                h = csv_match(r)
                if h is not None:
                    st["matched_csv"] += 1
            if h is not None:
                used.add(h["id"])
                vals = details(r)
                if not keep_contacts(h) and (r.get("phone") or r.get("email")):
                    vals |= contact_vals(r)
                if (h.get("source") or "csv") == "cbse":
                    vals |= dict(name=r["name"], active=True, type=school_type(r["name"]),
                                 area=(r["district"] or "").title() or h.get("area"))
                    if r["website"] and not h.get("website"):
                        vals |= dict(website=r["website"], discovered_at=None)
                conn.execute(S.update().where(S.c.id == h["id"]).values(**vals))
                st["updated"] += 1
                continue
            sid = cbse_id(aff)
            if sid in have_ids:   # cannot happen unless an affiliation number changed hands; keep the row fresh
                conn.execute(S.update().where(S.c.id == sid).values(name=r["name"], active=True,
                                                                    **details(r), **contact_vals(r)))
                st["updated"] += 1
                continue
            conn.execute(S.insert().values(
                id=sid, city=city, name=r["name"], area=(r["district"] or "").title() or None,
                type=school_type(r["name"]), website=r["website"], active=True, source="cbse",
                **details(r), **contact_vals(r)))
            have_ids.add(sid)
            st["added"] += 1
        if complete:
            # only in districts that answered, so a district the guessed-codes walk missed keeps its schools
            seen_districts = {(r["district"] or "").upper() for r in by_aff.values()}
            for h in have:
                if h.get("source") == "cbse" and h.get("active") and h.get("aff_no") not in by_aff \
                        and (h.get("district") or "").upper() in seen_districts:
                    conn.execute(S.update().where(S.c.id == h["id"]).values(active=False))
                    st["deactivated"] += 1
    return st


def refresh(city: str, session=None, pause: Callable[[float], None] = time.sleep) -> dict:
    """Read the city's districts from the directory and save them. Records the time in settings
    `cbse_at:<city>` when every district was read, so a partly failed import is tried again next night."""
    db.init()
    rows, errors, per_district = fetch_city(city, session=session, pause=pause)
    st = save_city(city, rows, complete=not errors) if rows else {"listed": 0}
    st["districts"] = dict(sorted(per_district.items()))
    st["errors"] = errors
    if not errors:
        with db.engine.begin() as conn:
            db.put_setting(conn, f"cbse_at:{city}", datetime.now(UTC).isoformat())
    return st


def due(city: str, now: datetime | None = None) -> bool:
    now = now or datetime.now(UTC)
    with db.engine.connect() as conn:
        at = db.get_setting(conn, f"cbse_at:{city}", None)
    if not at:
        return True
    try:
        when = datetime.fromisoformat(at)
    except (TypeError, ValueError):
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return now - when >= timedelta(days=refresh_days())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Import CBSE affiliated schools into the school list")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--city", choices=sorted(CITIES))
    g.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    failed = 0
    for city in (sorted(CITIES) if a.all else [a.city]):
        st = refresh(city)
        log.info("%s: %s", city, json.dumps(st))
        failed += bool(st["errors"])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
