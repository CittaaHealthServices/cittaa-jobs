"""Gather contact details (phone, e-mail) for schools, for the sales team's call sheet.

Two sources feed each school's contacts:
  - the CBSE affiliated-schools directory row (app/cbse.py parses it; the principal, phone and e-mail
    are on the same page), and
  - the school's own website: its home page and a contact / about page, read for ``tel:`` and ``mailto:``
    links, e-mail text and Indian phone numbers.

Everything is cleaned and de-duplicated, best first. Nothing is contacted here: this only collects the
details so the team can reach out. Outreach itself (app/outreach.py) is drafted, never sent automatically.

Wired into the nightly run (app/schools.run) for that night's round-robin buckets, so contacts fill in
city by city on their own. Can also be run by hand:  python -m app.contacts --city hyderabad
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Iterable

from sqlalchemy import select

from . import db

log = logging.getLogger("contacts")
UTC = timezone.utc
RECONTACT_DAYS = 45          # don't re-read a school's contacts more often than this
CONTACT_PATHS = ["/contact", "/contact-us", "/contactus", "/contact-us.html", "/reach-us",
                 "/about", "/about-us", "/admission", "/admissions"]

# ---------- e-mail ----------
EMAIL_RX = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?\.[A-Za-z]{2,}")
# an address that is really an image/asset name, a sentry/wix placeholder, or an example
_BAD_EMAIL = re.compile(r"\.(?:png|jpe?g|gif|webp|svg|css|js|ico)$|@(?:example|sentry|wixpress|email|domain|yoursite|"
                        r"test)\.|^(?:user|name|email|info)@(?:example|domain|email)", re.I)


def emails_from_text(text: str) -> list[str]:
    out: list[str] = []
    for m in EMAIL_RX.finditer(text or ""):
        e = m.group(0).strip(".").lower()
        if _BAD_EMAIL.search(e) or len(e) > 100 or e in out:
            continue
        out.append(e)
    return out


# ---------- phone ----------
# a run of digits with the usual separators, optionally +91 / 0 prefixed; validated by normalise_phone
_PHONE_CAND = re.compile(r"(?:\+?91[\s\-.]*)?(?:\(?0\d{1,4}\)?[\s\-.]*)?\d[\d\s\-.]{7,16}\d")
_JUNK_RUN = re.compile(r"(\d)\1{6,}")        # 0000000.., 1111111.. are not phone numbers


def normalise_phone(raw: str) -> str | None:
    """A displayable Indian phone number from a candidate string, or None if it isn't one.
    Mobiles come back as '+91 98765 43210'; landlines keep a leading 0 and their STD code."""
    d = re.sub(r"\D", "", raw or "")
    if d.startswith("0091"):
        d = d[4:]
    elif d.startswith("91") and len(d) >= 12:
        d = d[2:]
    elif d.startswith("0") and len(d) in (11, 12):
        d = d[1:]
    if _JUNK_RUN.search(d) or len(set(d)) <= 1:
        return None
    if len(d) == 10 and d[0] in "6789":                 # mobile
        return f"+91 {d[:5]} {d[5:]}"
    if 10 <= len(d) <= 11 and d[0] not in "6789":        # landline: STD code + number
        return "0" + d
    return None


def phones_from_text(text: str, *, anchored: bool = False) -> list[str]:
    """Phone numbers in free text. When ``anchored`` is False (a website), a candidate must carry a
    separator, a +91 or a 0 prefix, so a bare id or pincode run isn't mistaken for a number. When True
    (a 'Phone:' labelled field), bare 10-digit mobiles are accepted too."""
    out: list[str] = []
    for m in _PHONE_CAND.finditer(text or ""):
        raw = m.group(0)
        if not anchored and not (re.search(r"[\s\-.()]", raw) or raw.lstrip().startswith(("+", "0", "9", "8", "7", "6"))):
            continue
        n = normalise_phone(raw)
        if n and n not in out:
            out.append(n)
    return out


def _labelled(text: str, labels: str) -> list[str]:
    """Phone numbers that follow a label like 'Phone' / 'Mobile' / 'Contact No'."""
    out: list[str] = []
    for m in re.finditer(rf"(?:{labels})\s*(?:no\.?|number)?\s*[:\-]?\s*([+\d][\d\s\-.()/,]{{7,40}})", text, re.I):
        for part in re.split(r"[,/]| and ", m.group(1)):
            out += phones_from_text(part, anchored=True)
    return out


# ---------- website ----------
def contacts_from_html(html: str, base: str) -> tuple[list[str], list[str]]:
    """(phones, emails) from one page: tel:/mailto: links first (most reliable), then labelled fields,
    then a conservative scan of the visible text."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    phones: list[str] = []
    emails: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        low = href.lower()
        if low.startswith("tel:"):
            n = normalise_phone(urllib.parse.unquote(href[4:]))
            if n and n not in phones:
                phones.append(n)
        elif low.startswith("mailto:"):
            addr = urllib.parse.unquote(href[7:]).split("?", 1)[0].strip().lower()
            for e in emails_from_text(addr):
                if e not in emails:
                    emails.append(e)
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    text = " ".join(soup.get_text(" ").split())
    for e in emails_from_text(text):
        if e not in emails:
            emails.append(e)
    for n in _labelled(text, "phone|mobile|contact|call|tel|ph") + phones_from_text(text):
        if n not in phones:
            phones.append(n)
    return phones, emails


def _domain(url: str) -> str:
    return urllib.parse.urlsplit(url if "//" in url else "https://" + url).netloc.lower().removeprefix("www.")


def from_website(http, school: dict, *, max_pages: int = 3) -> tuple[list[str], list[str], str | None]:
    """Read a school's home page and a contact/about page for phone numbers and e-mails."""
    website = school.get("website")
    if not website:
        return [], [], "no website"
    url = website if website.startswith("http") else "https://" + website
    phones: list[str] = []
    emails: list[str] = []
    note = None
    try:
        r = http.get(url)
        if r.status_code >= 400:
            return [], [], f"home answered {r.status_code}"
        base = r.url
        dom = _domain(base)
        p, e = contacts_from_html(r.text, base)
        phones += p
        emails += e
        # follow up to a couple of likely contact pages on the same site
        from .schools import page_links  # same link helper the crawler uses
        links = page_links(r.text, base)
        contact_links = [h for h, txt in links
                         if re.search(r"contact|reach|enquir|about", txt + " " + urllib.parse.urlsplit(h).path, re.I)
                         and (_domain(h) == dom or _domain(h).endswith("." + dom))]
        tried = {url}
        for href in contact_links[: max_pages - 1]:
            if href in tried:
                continue
            tried.add(href)
            try:
                t = http.get(href)
                if t.status_code < 400:
                    p, e = contacts_from_html(t.text, t.url)
                    for x in p:
                        if x not in phones:
                            phones.append(x)
                    for x in e:
                        if x not in emails:
                            emails.append(x)
            except Exception:  # noqa: BLE001
                continue
        if not contact_links:
            for path in CONTACT_PATHS:
                cand = urllib.parse.urljoin(base, path)
                if cand in tried:
                    continue
                tried.add(cand)
                try:
                    t = http.get(cand)
                except Exception:  # noqa: BLE001
                    continue
                if t.status_code == 200 and len(t.text) > 1500:
                    p, e = contacts_from_html(t.text, t.url)
                    for x in p:
                        if x not in phones:
                            phones.append(x)
                    for x in e:
                        if x not in emails:
                            emails.append(x)
                    if p or e:
                        break
    except Exception as e:  # noqa: BLE001
        note = f"website unreachable ({type(e).__name__})"
    # prefer an e-mail on the school's own domain over a free gmail/yahoo one
    dom = _domain(website)
    emails.sort(key=lambda e: (0 if dom and e.endswith("@" + dom.split("/")[0]) else 1))
    return phones[:5], emails[:5], note


# ---------- merge + persist ----------
def merge(school: dict, web_phones: list[str], web_emails: list[str]) -> dict:
    """Combine CBSE-directory contacts already on the row with what the website gave; CBSE first."""
    cbse_phones = json.loads(school.get("phone") or "[]") if school.get("contact_source") in ("cbse", "both") else []
    cbse_emails = json.loads(school.get("email") or "[]") if school.get("contact_source") in ("cbse", "both") else []
    # when contacts haven't been gathered yet, any phone/email already on the row came from CBSE
    if not school.get("contact_source"):
        cbse_phones = json.loads(school.get("phone") or "[]")
        cbse_emails = json.loads(school.get("email") or "[]")

    def dedup(a: list[str], b: list[str]) -> list[str]:
        out: list[str] = []
        for x in a + b:
            if x and x not in out:
                out.append(x)
        return out

    phones = dedup(cbse_phones, web_phones)
    emails = dedup(cbse_emails, web_emails)
    src = "both" if (cbse_phones or cbse_emails) and (web_phones or web_emails) else \
          "cbse" if (cbse_phones or cbse_emails) else "website" if (web_phones or web_emails) else None
    return {"phone": json.dumps(phones[:6]) if phones else None,
            "email": json.dumps(emails[:6]) if emails else None, "contact_source": src}


def due(school: dict, now: datetime) -> bool:
    at = school.get("contact_read_at")
    if at is None:
        return True
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return now - at >= timedelta(days=RECONTACT_DAYS)


def enrich(city: str, schools: Iterable[dict], http, now: datetime | None = None, *, limit: int | None = None) -> dict:
    """Gather website contacts for the given schools (those due, with a website), merge with CBSE details
    and save. Returns counts. ``limit`` caps how many sites are read in one run (politeness/time)."""
    now = now or datetime.now(UTC)
    S = db.schools
    st = {"checked": 0, "with_phone": 0, "with_email": 0, "from_web": 0}
    done = 0
    for s in schools:
        if limit is not None and done >= limit:
            break
        if not due(s, now):
            continue
        web_phones, web_emails, _note = ([], [], "no website")
        if s.get("website"):
            web_phones, web_emails, _note = from_website(http, s)
            done += 1
            if web_phones or web_emails:
                st["from_web"] += 1
        vals = merge(s, web_phones, web_emails)
        vals["contact_read_at"] = datetime.now(UTC)
        with db.engine.begin() as conn:
            conn.execute(S.update().where(S.c.id == s["id"]).values(**vals))
        s.update(vals)
        st["checked"] += 1
        if vals["phone"]:
            st["with_phone"] += 1
        if vals["email"]:
            st["with_email"] += 1
    return st


def main(argv=None) -> int:
    from .roles import CITIES
    ap = argparse.ArgumentParser(description="Gather school contact details (phone, e-mail)")
    ap.add_argument("--city", required=True, choices=sorted(CITIES))
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    db.init()
    from .schools import Http
    S = db.schools
    with db.engine.connect() as conn:
        schools = [dict(r) for r in conn.execute(
            select(S).where(S.c.city == a.city, S.c.active.is_(True))).mappings()]
    st = enrich(a.city, schools, Http(), limit=a.limit)
    log.info("%s: %s", a.city, json.dumps(st))
    return 0


if __name__ == "__main__":
    sys.exit(main())
