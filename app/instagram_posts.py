"""Turn an Instagram job post (its caption plus the text read off its poster) into
Schools Leads postings for the five roles.

Used by instagram/run_instagram.py on the Mac (which reads the posts) and by the
web server's /api/ingest/instagram endpoint (which checks and saves what it is sent).
"""
from __future__ import annotations

import re

from .roles import CITIES, ROLES, in_city, looks_like_school, parse_location, vacancy_roles, _NOT_SCHOOL_RX

# words that show a post is about a school (not a coaching centre, preschool or office job)
_SCHOOL_WORDS = re.compile(r"\b(?:school|vidyalaya|vidyalayam|vidyashram|vidya\s+mandir|gurukul|cbse|icse|igcse|"
                           r"\bib\b|cambridge|k-?12|grade|class(?:es)?\s+\d|primary|secondary|tgt|pgt|prt)\b", re.I)
_PRESCHOOL_ONLY = re.compile(r"\b(?:pre-?school|play\s*school|daycare|day\s*care|kindergarten)\b", re.I)
_SCHOOL_NAME_RX = re.compile(r"\b(?:school|vidyalaya|vidyalayam|vidyashram|vidya\s+mandir|gurukul|academy|"
                             r"vidyapeeth|convent)\b", re.I)
_NAME_NOISE = re.compile(r"^(?:we\s*(?:'re|are)\s+hiring\s*(?:at|for)?|hiring\s+(?:at|for)|join\s+(?:us\s+at|our\s+team\s+at)|"
                         r"vacanc(?:y|ies)\s+(?:at|in)|school\s*name\s*[:\-]|name\s+of\s+the\s+school\s*[:\-]|"
                         r"urgent(?:ly)?\s+(?:required|hiring)\s*(?:at|for)?)\s*", re.I)
_LOCATION_LINE = re.compile(r"(?:📍|\blocation\b|\baddress\b|\bvenue\b|\bbranch\b)\s*[:\-]?\s*(.+)", re.I)


def _lines(*texts: str | None) -> list[str]:
    out = []
    for t in texts:
        for line in (t or "").splitlines():
            line = " ".join(line.split()).strip(" •·*-–|")
            if line:
                out.append(line)
    return out


def find_city(lines: list[str], default: str | None) -> str | None:
    """The tier-1 city a post is for: the first place named in it, else the profile's own city."""
    # school names ("Delhi Public School") say little about where a branch is, so read them last
    ordered = [l for l in lines if not _SCHOOL_NAME_RX.search(l)] + [l for l in lines if _SCHOOL_NAME_RX.search(l)]
    for line in ordered:
        city = parse_location(line)[0]
        if city:
            for key in CITIES:
                if in_city(key, city):
                    return key
            if default is None:
                return None  # names a city we don't track
    return default


def find_school(lines: list[str]) -> str | None:
    for line in lines:
        name = _NAME_NOISE.sub("", line).strip(" :-–,.!")
        if 4 <= len(name) <= 80 and _SCHOOL_NAME_RX.search(name) and looks_like_school(name) \
                and not re.search(r"\b(?:jobs?|vacanc|hiring|teachers?\s+required|apply|connect)\b", name, re.I):
            return name
    return None


def find_location(lines: list[str]) -> str | None:
    for line in lines:
        m = _LOCATION_LINE.search(line)
        if m and 3 <= len(m.group(1)) <= 120:
            return m.group(1).strip()
    return None


def parse_post(caption: str | None, poster_text: str | None, *, default_city: str | None) -> list[dict]:
    """One posting per tracked role the post advertises: {role, title, school, city, location, snippet}.
    Empty when the post isn't a school vacancy for one of the five roles, or isn't in a tracked city."""
    lines = _lines(poster_text, caption)
    whole = "\n".join(lines)
    if not lines or not _SCHOOL_WORDS.search(whole):
        return []
    if _PRESCHOOL_ONLY.search(whole) and not re.search(r"\b(?:cbse|icse|igcse|k-?12|high\s+school|secondary)\b", whole, re.I):
        return []
    found: dict[str, tuple[str, str]] = {}
    for line in lines:
        for role, title in vacancy_roles(line):
            found.setdefault(role, (title, line))
    if not found:
        return []
    city = find_city(lines, default_city)
    if city is None:
        return []
    school = find_school(lines)
    if school and _NOT_SCHOOL_RX.search(school):
        return []
    location = find_location(lines)
    out = []
    for role in ROLES:
        if role in found:
            title, line = found[role]
            out.append({"role": role, "title": title[:140], "school": school, "city": city, "location": location,
                        "snippet": (line if line != title else whole)[:300]})
    return out
