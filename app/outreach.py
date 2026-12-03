"""Outreach drafts for the schools the platform surfaces: a professional introduction e-mail, a
follow-up, and a phone call script, each personalised per school.

Nothing here sends anything. It only renders drafts the team reviews and sends themselves (or that an
approved, explicitly-triggered send step would use). Keeping the wording in one place means every rep
opens with the same professional, compliant message.

Cittaa Health Services places and supports school psychologists, special educators, and occupational,
speech and behaviour therapists, and runs student mental-health and wellbeing programmes. The outreach
introduces that to schools and offers a short call.
"""
from __future__ import annotations

import html as _html
import json
import re

SENDER_NAME = "Team Cittaa"
SENDER_ORG = "Cittaa Health Services"
PURPLE = "#5d468e"
# roles Cittaa can place, keyed by the canonical role label (app/roles.py ROLES), in the words a school uses
ROLE_WORDS = {
    "Psychologist": "school counsellors and psychologists",
    "Special Educator": "special educators",
    "Occupational Therapist": "occupational therapists",
    "Speech Therapist": "speech therapists",
    "Behaviour Therapist": "behaviour therapists",
}


def _first_name(head: str | None) -> str:
    """'Dr. Anita Rao' -> 'Dr. Rao' feels formal; a warm-but-professional 'Anita' reads better in a cold
    intro. Fall back to a neutral greeting when no name is on file."""
    if not head:
        return ""
    name = re.sub(r"\b(?:mr|mrs|ms|dr|prof|smt|shri|sri|mr\.|mrs\.|ms\.|dr\.)\b\.?", "", head, flags=re.I).strip()
    name = re.sub(r"\s+", " ", name)
    return name.split(" ")[0].title() if name else ""


def _greeting(school: dict) -> str:
    fn = _first_name(school.get("head"))
    return f"Dear {fn}," if fn else "Dear Principal,"


def _roles_phrase(openings: list[str] | None) -> str:
    roles = [ROLE_WORDS[r] for r in (openings or []) if r in ROLE_WORDS]
    if not roles:
        return "school counsellors, psychologists, special educators and allied therapists"
    if len(roles) == 1:
        return roles[0]
    return ", ".join(roles[:-1]) + " and " + roles[-1]


def intro(school: dict, openings: list[str] | None = None, site_url: str = "https://cittaahealth.com") -> dict:
    """A first-contact e-mail. Returns {subject, text, html}."""
    name = school.get("name") or "your school"
    city = (school.get("area") or school.get("city") or "").title()
    greet = _greeting(school)
    roles_phrase = _roles_phrase(openings)
    opening_line = (
        f"We noticed {name} may be looking for {roles_phrase}, and I wanted to introduce how we can help."
        if openings else
        f"I'm reaching out to introduce {SENDER_ORG} and how we support schools like {name}."
    )
    subject = (f"Qualified {roles_phrase} for {name}" if openings
               else f"{SENDER_ORG}: counsellors and special educators for {name}")
    lines = [
        greet,
        "",
        opening_line,
        "",
        f"{SENDER_ORG} places and supports school counsellors and psychologists, special educators, and "
        "occupational, speech and behaviour therapists, and runs student mental-health and wellbeing "
        "programmes. We work with schools across India to put the right professional in front of students "
        "quickly, with ongoing clinical supervision so quality stays high.",
        "",
        "If it helps, I'd be glad to share a few profiles that fit your needs, or set up a short call at a "
        "time that suits you. Would this week or next work?",
        "",
        "Warm regards,",
        SENDER_NAME,
        SENDER_ORG,
        site_url,
    ]
    text = "\n".join(lines)
    return {"subject": subject, "text": text, "html": _wrap_html(lines, site_url),
            "to_name": school.get("head") or "", "school": name, "city": city}


def follow_up(school: dict, site_url: str = "https://cittaahealth.com") -> dict:
    name = school.get("name") or "your school"
    lines = [
        _greeting(school),
        "",
        f"Just following up on my note about {SENDER_ORG}. I know school inboxes are busy this time of year.",
        "",
        "If placing a counsellor, special educator or therapist is something you're considering, even a "
        "ten-minute call would let me understand what you need and whether we're a fit. If now isn't the "
        "right time, just let me know and I'll check back later in the term.",
        "",
        "Warm regards,",
        SENDER_NAME,
        SENDER_ORG,
        site_url,
    ]
    return {"subject": f"Re: {SENDER_ORG} — {name}", "text": "\n".join(lines),
            "html": _wrap_html(lines, site_url), "school": name}


def call_script(school: dict, openings: list[str] | None = None) -> str:
    """Talking points for a phone call — a guide for the rep, not a word-for-word script."""
    name = school.get("name") or "the school"
    head = school.get("head")
    ask_for = f"Could I speak with {head}" if head else "Could I speak with the Principal or the admin office"
    roles_phrase = _roles_phrase(openings)
    seen = ("I saw you may be hiring for " + roles_phrase + ". ") if openings else ""
    return "\n".join([
        f"School: {name}" + (f"  ·  Principal: {head}" if head else ""),
        "",
        "Opening:",
        f"  \"Good morning, this is {{your name}} from {SENDER_ORG}. {ask_for}, please?\"",
        "",
        "Introduce:",
        f"  \"We place and support school counsellors, psychologists, special educators and therapists. "
        f"{seen}I wanted to see how you currently manage student counselling and special-education support.\"",
        "",
        "Listen for:",
        "  - Do they have a counsellor / special educator on staff now? Full-time or visiting?",
        "  - Any current or upcoming vacancies for these roles?",
        "  - Who makes this decision, and when does their hiring/budget cycle fall?",
        "",
        "Offer:",
        "  - Share 2-3 matching professional profiles.",
        "  - A short follow-up call or a visit to understand their needs.",
        "",
        "Close:",
        "  \"May I send a brief email with a few profiles and set up a ten-minute call this week?\"",
        "  - Confirm the best email and a good time to call back.",
        "",
        "Notes: ______________________________________________",
    ])


def _wrap_html(lines: list[str], site_url: str) -> str:
    body = []
    for ln in lines:
        if ln == "":
            continue
        if ln == site_url:
            body.append(f'<p style="margin:0 0 12px"><a href="{_html.escape(site_url)}" '
                        f'style="color:{PURPLE}">{_html.escape(site_url)}</a></p>')
        else:
            body.append(f'<p style="margin:0 0 12px">{_html.escape(ln)}</p>')
    inner = "\n".join(body)
    return (
        f'<div style="font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;font-size:15px;'
        f'line-height:1.55;color:#1f2430;max-width:560px">\n{inner}\n'
        f'<hr style="border:none;border-top:1px solid #e7e3f0;margin:20px 0 10px">\n'
        f'<p style="margin:0;font-size:12px;color:#8a8597">You are receiving this because '
        f'{SENDER_ORG} works with schools on student wellbeing. Reply "unsubscribe" and we won\'t '
        f'contact you again.</p>\n</div>'
    )


def openings_for(posts: list[dict]) -> list[str]:
    """Distinct roles a school has open, in a stable order, from its lead rows."""
    order = list(ROLE_WORDS)
    have = {p["role"] for p in posts if p.get("role") in ROLE_WORDS}
    return [r for r in order if r in have]


def as_json_phones(value) -> list[str]:
    if not value:
        return []
    try:
        v = json.loads(value)
        return v if isinstance(v, list) else [str(v)]
    except (ValueError, TypeError):
        return [str(value)]
