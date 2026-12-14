"""Role matching, India location parsing and duplicate keys for job postings."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

# The five roles Cittaa tracks, with the search term used on each job site
# and the title pattern a posting must match to be kept.
ROLES: dict[str, dict] = {
    "Psychologist": {
        # Cittaa places school counsellors and psychologists together, so a school/guidance/
        # wellbeing counsellor counts here too. Admission/career/sales "counsellors" are excluded below.
        # A psychology teacher (PGT/TGT Psychology) counts here too.
        "terms": ["psychologist", "school counsellor", "psychology teacher"],
        "pattern": r"psycholog(?:ist|ists)\b|psycho-?therapists?\b|counsell?ors?\b|counsell?ing\s+psychologists?\b|"
                   r"psychology\s+(?:teachers?|faculty|lecturers?|educators?)\b|\b[pt]gt\W{0,3}psychology\b",
    },
    "Special Educator": {
        # Remedial / learning-support teachers and inclusion / SEN coordinators count here too.
        "terms": ["special educator", "remedial teacher"],
        "pattern": r"special\s*(?:needs\s*)?educat(?:or|ion\s+teacher)|special\s+ed(?:ucation)?\s+teacher|\bsped\b|shadow\s+teacher|"
                   r"remedial\s+(?:teachers?|educators?|instructors?)|learning\s+support\s+(?:teachers?|educators?|facilitators?)|"
                   r"inclusion\s+(?:co-?ordinators?|teachers?|facilitators?|educators?)|"
                   r"special\s+(?:needs\s+)?educat\w*\s+co-?ordinators?|\bsenco\b|\bsen\s+co-?ordinators?",
    },
    "Occupational Therapist": {
        "terms": ["occupational therapist"],
        "pattern": r"occupational\s+therap",
    },
    "Speech Therapist": {
        "terms": ["speech therapist"],
        "pattern": r"speech(?:\s*(?:and|&|-)?\s*language)?\s+(?:therap|patholog)|speech\s*-\s*language|\bslp\b|speech\s+&?\s*hearing\s+therap",
    },
    "Behaviour Therapist": {
        "terms": ["behaviour therapist", "behavior therapist"],
        "pattern": r"behaviou?r(?:al)?\s+(?:therap|analyst|technician|interventionist)|\baba\s+(?:therap|instructor|technician)|\brbt\b|\bbcba\b",
    },
}
ROLE_ORDER = list(ROLES)
_ROLE_RX = [(name, re.compile(cfg["pattern"], re.I)) for name, cfg in ROLES.items()]

# Titles that contain a role keyword but are not that job.
_EXCLUDE_RX = re.compile(
    r"\b(?:sales|marketing|business development|bde|telecaller|tele-?caller|recruiter|"
    r"content writer|data entry|medical representative|front desk|receptionist)\b"
    # a "counsellor" for admissions / careers / sales etc. is not the wellbeing role Cittaa places
    r"|\b(?:admissions?|careers?|academic|course|education(?:al)?|placement|financial|loan|"
    r"sales|pre-?sales|tele|marketing|"
    # counsellors who are not the school-wellbeing role: travel/visa, fitness/beauty, money and property,
    # customer-facing, and medical/clinic counsellors (HIV, IVF, genetic, de-addiction, marriage etc.)
    r"visa|immigration|study\s+abroad|overseas(?:\s+education)?|abroad|travel|tour|holiday|"
    r"fitness|gym|diet|dietary|nutrition(?:al)?|weight\s+loss|beauty|hair|skin|cosmetic|aesthetic|slimming|wellness\s+centre|"
    r"insurance|real\s+estate|property|debt|credit|investment|wealth|tax|legal|franchise|"
    r"customer|client|patient|hospital|medical|clinical\s+trials?|pharmacy|"
    r"enrol?lments?|programs?|programmes?|ivf|fertility|genetic|lactation|hiv|ictc|art|tb|"
    r"de-?addiction|addiction|rehab(?:ilitation)?|marriage|marital|relationship|pre-?marital)[\s-]*counsell?ors?\b",
    re.I,
)


# "Behavioural analyst" in banking, fraud, risk or data work is not the ABA / behaviour therapy role.
_NOT_BEHAVIOUR_THERAPY_RX = re.compile(
    r"\b(?:fraud|risk|credit|cyber|security|bank\w*|aml|kyc|trading|transaction|consumer|customer|marketing|"
    r"business|data|insights?|analytics|threat|financial|finance|loan|collections?|ux|user)\b", re.I)


def classify(title: str | None) -> str | None:
    """Return the role a job title belongs to, or None if it isn't one of the five."""
    if not title:
        return None
    t = " ".join(title.split())
    if _EXCLUDE_RX.search(t):
        return None
    for name, rx in _ROLE_RX:
        if rx.search(t):
            if name == "Behaviour Therapist" and _NOT_BEHAVIOUR_THERAPY_RX.search(t):
                return None
            return name
    return None


# A posting titled like a counsellor whose body is really inside-sales / admissions / telesales
# (EdTech enrolment, course-fee follow-up, B2C targets), not the student-wellbeing role Cittaa places.
# The title alone ("Counsellor") can't tell them apart, so the job description decides.
_SALES_JD_RX = re.compile(
    r"\b(?:tele-?sales|tele-?call\w*|inside\s+sales|field\s+sales|b2[cb]\s+sales|"
    r"business\s+development|lead\s+(?:generation|conversion)|sales\s+targets?|revenue\s+targets?|"
    r"enrol?lments?\s+(?:targets?|process|counsel\w*)|admissions?\s+(?:targets?|sales)|"
    r"course\s+fees?|fee\s+(?:collection|payment)|ed-?tech|edu-?tech|upskilling|"
    r"prospective\s+learners?|convert(?:ing)?\s+(?:leads?|learners?)|"
    r"retail\s*&?\s*b2c|sales\s*&?\s*business\s+development|"
    r"admissions?\s+(?:enquir\w*|inquir\w*|process|desk|office|counsel\w*|team)|"
    r"(?:handl\w*|respond\w*\s+to|attend\w*\s+to)\s+(?:parent\s+|walk-?in\s+)?(?:enquiries|inquiries|walk-?ins)|"
    r"campus\s+(?:tours?|visits?)\s+for\s+parents)\b", re.I)
_COUNSELLOR_TITLE_RX = re.compile(r"\bcounsell?ors?\b|\bcounsell?ing\b", re.I)
# explicit wellbeing / clinical counsellor titles — always the role we want, never dropped as sales
_WELLBEING_TITLE_RX = re.compile(
    r"psycholog|psychotherap|counsell?ing\s+psycholog|school\s+counsell?or|"
    r"(?:student|wellbeing|well-being|guidance|mental\s+health|emotional)\s+counsell?or", re.I)


# What a school counsellor's job description talks about: students' wellbeing, emotions, behaviour.
_SCHOOL_WELLBEING_JD_RX = re.compile(
    r"\b(?:well-?being|socio-?emotional|social[\s-]+emotional|emotional|mental\s+health|psycholog\w*|"
    r"guidance|pastoral|behaviou?r(?:al)?|adolescen\w*|life\s+skills|bullying|pocso|child\s+protection|"
    r"safeguarding|stress|anxiety|peer\s+relationships?|individual\s+(?:and|&)\s+group\s+counsel\w*|"
    r"(?:students?|children|learners?)\W+(?:\w+\W+){0,4}?counsel\w*|counsel\w*\W+(?:\w+\W+){0,4}?(?:students?|children|learners?))\b",
    re.I)


def is_school_counsellor(title: str | None, description: str | None = None, company: str | None = None) -> bool:
    """For a posting whose title only says "Counsellor" (no psychologist / school / wellbeing in it): True when it
    is the school-counsellor role, like a school psychologist's. That needs the employer to be a school or
    university, or the description to be about students' wellbeing, and never sales / admissions work.
    Titles that already say psychologist, school counsellor, wellbeing counsellor etc. are always True."""
    t = " ".join((title or "").split())
    if not _COUNSELLOR_TITLE_RX.search(t) or _WELLBEING_TITLE_RX.search(t):
        return True
    if is_sales_counsellor(t, description):
        return False
    desc = " ".join((description or "").split())
    if desc:
        return bool(_SCHOOL_WELLBEING_JD_RX.search(desc))
    return looks_like_school(company) or looks_like_university(company)


def is_sales_counsellor(title: str | None, description: str | None = None) -> bool:
    """True when a counsellor-titled posting is an inside-sales / admissions / telesales role
    (its description names sales, enrolment or EdTech work), not the wellbeing counsellor.
    An explicit wellbeing or clinical title (school / wellbeing counsellor, psychologist) is never flagged."""
    t = " ".join((title or "").split())
    if not _COUNSELLOR_TITLE_RX.search(t) or _WELLBEING_TITLE_RX.search(t):
        return False
    blob = t + " " + " ".join((description or "").split())
    return bool(_SALES_JD_RX.search(blob))


STATES = [
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa", "Gujarat",
    "Haryana", "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala", "Madhya Pradesh",
    "Maharashtra", "Manipur", "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Punjab",
    "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana", "Tripura", "Uttar Pradesh",
    "Uttarakhand", "West Bengal", "Andaman and Nicobar Islands", "Chandigarh",
    "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Jammu and Kashmir", "Ladakh",
    "Lakshadweep", "Puducherry",
]
_STATE_ALIASES = {
    "orissa": "Odisha", "pondicherry": "Puducherry", "new delhi": "Delhi", "delhi ncr": "Delhi",
    "nct of delhi": "Delhi", "national capital territory of delhi": "Delhi", "j&k": "Jammu and Kashmir",
    "uttaranchal": "Uttarakhand",
    # two-letter codes used by Indeed and others
    "an": "Andaman and Nicobar Islands", "ap": "Andhra Pradesh", "ar": "Arunachal Pradesh", "as": "Assam",
    "br": "Bihar", "ch": "Chandigarh", "ct": "Chhattisgarh", "cg": "Chhattisgarh",
    "dn": "Dadra and Nagar Haveli and Daman and Diu", "dd": "Dadra and Nagar Haveli and Daman and Diu",
    "dl": "Delhi", "ga": "Goa", "gj": "Gujarat", "hr": "Haryana", "hp": "Himachal Pradesh",
    "jk": "Jammu and Kashmir", "jh": "Jharkhand", "ka": "Karnataka", "kl": "Kerala", "la": "Ladakh",
    "ld": "Lakshadweep", "mp": "Madhya Pradesh", "mh": "Maharashtra", "mn": "Manipur", "ml": "Meghalaya",
    "mz": "Mizoram", "nl": "Nagaland", "or": "Odisha", "od": "Odisha", "py": "Puducherry", "pb": "Punjab",
    "rj": "Rajasthan", "sk": "Sikkim", "tn": "Tamil Nadu", "tg": "Telangana", "ts": "Telangana",
    "tr": "Tripura", "up": "Uttar Pradesh", "ut": "Uttarakhand", "uk": "Uttarakhand", "ul": "Uttarakhand",
    "wb": "West Bengal",
}
_STATE_BY_LOWER = {s.lower(): s for s in STATES} | _STATE_ALIASES

# City -> state, for postings that give only a city.
CITY_STATE = {
    "hyderabad": "Telangana", "secunderabad": "Telangana", "warangal": "Telangana",
    "bengaluru": "Karnataka", "bangalore": "Karnataka", "mysuru": "Karnataka", "mysore": "Karnataka",
    "mangaluru": "Karnataka", "mangalore": "Karnataka", "hubli": "Karnataka",
    "mumbai": "Maharashtra", "navi mumbai": "Maharashtra", "thane": "Maharashtra", "pune": "Maharashtra",
    "nagpur": "Maharashtra", "nashik": "Maharashtra", "aurangabad": "Maharashtra",
    "delhi": "Delhi", "new delhi": "Delhi",
    "gurugram": "Haryana", "gurgaon": "Haryana", "faridabad": "Haryana", "panchkula": "Haryana",
    "noida": "Uttar Pradesh", "greater noida": "Uttar Pradesh", "ghaziabad": "Uttar Pradesh",
    "lucknow": "Uttar Pradesh", "kanpur": "Uttar Pradesh", "varanasi": "Uttar Pradesh", "agra": "Uttar Pradesh",
    "chennai": "Tamil Nadu", "coimbatore": "Tamil Nadu", "madurai": "Tamil Nadu", "trichy": "Tamil Nadu",
    "tiruchirappalli": "Tamil Nadu", "vellore": "Tamil Nadu",
    "kolkata": "West Bengal", "howrah": "West Bengal", "siliguri": "West Bengal",
    "ahmedabad": "Gujarat", "surat": "Gujarat", "vadodara": "Gujarat", "rajkot": "Gujarat", "gandhinagar": "Gujarat",
    "kochi": "Kerala", "cochin": "Kerala", "ernakulam": "Kerala", "thiruvananthapuram": "Kerala",
    "trivandrum": "Kerala", "kozhikode": "Kerala", "calicut": "Kerala", "thrissur": "Kerala",
    "jaipur": "Rajasthan", "jodhpur": "Rajasthan", "udaipur": "Rajasthan", "kota": "Rajasthan",
    "chandigarh": "Chandigarh", "mohali": "Punjab", "ludhiana": "Punjab", "amritsar": "Punjab", "jalandhar": "Punjab",
    "bhubaneswar": "Odisha", "cuttack": "Odisha",
    "visakhapatnam": "Andhra Pradesh", "vizag": "Andhra Pradesh", "vijayawada": "Andhra Pradesh",
    "guntur": "Andhra Pradesh", "tirupati": "Andhra Pradesh",
    "indore": "Madhya Pradesh", "bhopal": "Madhya Pradesh", "gwalior": "Madhya Pradesh", "jabalpur": "Madhya Pradesh",
    "patna": "Bihar", "ranchi": "Jharkhand", "jamshedpur": "Jharkhand", "raipur": "Chhattisgarh",
    "guwahati": "Assam", "dehradun": "Uttarakhand", "shimla": "Himachal Pradesh", "panaji": "Goa",
    "srinagar": "Jammu and Kashmir", "jammu": "Jammu and Kashmir", "puducherry": "Puducherry",
    "pondicherry": "Puducherry", "shillong": "Meghalaya", "imphal": "Manipur", "agartala": "Tripura",
    "gangtok": "Sikkim",
}
_CITY_CANON = {"bengaluru": "Bengaluru", "bangalore": "Bengaluru", "gurgaon": "Gurugram", "cochin": "Kochi", "trivandrum": "Thiruvananthapuram",
               "calicut": "Kozhikode", "mysore": "Mysuru", "mangalore": "Mangaluru", "vizag": "Visakhapatnam",
               "new delhi": "Delhi", "delhi": "Delhi", "pondicherry": "Puducherry", "navi mumbai": "Navi Mumbai",
               "greater noida": "Greater Noida", "thiruvananthapuram": "Thiruvananthapuram"}
# Neighbourhoods and suburbs that postings name instead of the city.
AREA_CITY = {
    "hyderabad": ["kukatpally", "kukatpalli", "gachibowli", "madhapur", "hitech city", "hitec city", "kondapur",
                  "banjara hills", "jubilee hills", "begumpet", "ameerpet", "miyapur", "kompally", "uppal",
                  "lb nagar", "l b nagar", "dilsukhnagar", "manikonda", "kokapet", "nizampet", "bachupally",
                  "sanath nagar", "keesara", "medchal", "shamshabad", "kondapur", "attapur", "mehdipatnam",
                  "tolichowki", "habsiguda", "tarnaka", "malkajgiri", "alwal", "narsingi", "financial district",
                  "nanakramguda", "ecil", "a s rao nagar", "sainikpuri", "kapra", "boduppal", "chandanagar",
                  "serilingampally", "rangareddy", "ranga reddy", "medchal-malkajgiri", "hayathnagar"],
    "bengaluru": ["whitefield", "electronic city", "koramangala", "indiranagar", "hsr layout", "jp nagar",
                  "jayanagar", "marathahalli", "yelahanka", "hebbal", "bannerghatta", "btm layout",
                  "sarjapur", "rajajinagar", "malleshwaram", "banashankari", "kr puram", "bellandur"],
    "mumbai": ["andheri", "bandra", "powai", "borivali", "goregaon", "malad", "chembur", "kandivali",
               "dadar", "worli", "lower parel", "ghatkopar", "mulund", "vikhroli", "santacruz", "kurla"],
    "delhi": ["dwarka", "rohini", "saket", "janakpuri", "pitampura", "vasant kunj", "lajpat nagar",
              "karol bagh", "connaught place", "mayur vihar", "civil lines"],
    "chennai": ["anna nagar", "velachery", "adyar", "t nagar", "tambaram", "porur", "omr", "guindy"],
    "pune": ["hinjewadi", "kharadi", "wakad", "baner", "viman nagar", "hadapsar", "kothrud", "pimpri", "chinchwad"],
    "kolkata": ["salt lake", "new town", "rajarhat", "howrah"],
}
_AREA = {a: c for c, areas in AREA_CITY.items() for a in areas}
_CITY_KEYS = sorted(list(CITY_STATE) + list(_AREA), key=len, reverse=True)


def _match_city(text: str) -> str | None:
    """Known city inside a place name: 'Chennai(Perambur)', 'Greater Bengaluru Area', 'Bangalore Urban'."""
    t = text.lower()
    if t in CITY_STATE:
        return t
    if t in _AREA:
        return _AREA[t]
    for c in _CITY_KEYS:
        if re.search(rf"\b{re.escape(c)}\b", t):
            return _AREA.get(c, c)
    return None


def _canon_city(key: str) -> str:
    return _CITY_CANON.get(key, key.title())

_FOREIGN = re.compile(
    r"\b(?:usa|united states|uk|united kingdom|canada|australia|uae|united arab emirates|dubai|abu dhabi|"
    r"saudi|qatar|oman|kuwait|bahrain|singapore|malaysia|nepal|sri lanka|bangladesh|pakistan|"
    r"new zealand|ireland|germany|philippines)\b",
    re.I,
)
_REMOTE = re.compile(r"\b(?:remote|work from home|wfh|anywhere)\b", re.I)


def parse_location(raw: str | None) -> tuple[str, str, bool, bool]:
    """Split a location string into (city, state, is_india, is_remote).

    is_india is False only when the text names a foreign place and no Indian one.
    """
    raw = (raw or "").strip()
    raw = re.sub(r"\s*\([^)]*\)?", "", raw)  # "New Delhi(Civil Lines)" -> "New Delhi"
    low = raw.lower()
    remote = bool(_REMOTE.search(raw))
    parts = [p.strip() for p in re.split(r"[,/|;]", raw) if p.strip()]
    parts = [p for p in parts if p.lower() not in ("india", "in", "ind")]
    city, state = "", ""
    says_india = "india" in low
    for p in parts:
        pl = p.lower()
        key = None if city else _match_city(pl)
        if key:
            city = _canon_city(key)
            state = state or CITY_STATE[key]
        elif not state and pl in _STATE_BY_LOWER and (len(pl) > 3 or says_india):
            state = _STATE_BY_LOWER[pl]
    if not city and parts and not _REMOTE.search(parts[0]) and parts[0].lower() not in _STATE_BY_LOWER \
            and parts[0].lower() not in CITY_STATE:
        c = re.sub(r"^greater\s+|\s+(?:area|district|region|division)$", "", parts[0], flags=re.I).strip()
        city = c.title() if c.isupper() or c.islower() else c
    if not state:  # a known city mentioned anywhere in the text
        for c, s in sorted(CITY_STATE.items(), key=lambda kv: -len(kv[0])):
            if re.search(rf"\b{re.escape(c)}\b", low):
                state = s
                city = city or _canon_city(c)
                break
    foreign = bool(_FOREIGN.search(raw)) and not says_india
    indian = "india" in low or bool(state)
    is_india = indian or not foreign
    return city, state, is_india, remote


_TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "refid", "trackingid",
             "trk", "src", "sid", "from", "vjk", "advn", "ad", "jsa", "tk", "xkcb", "xpse", "xfps"}


def canonical_url(url: str | None) -> str:
    if not url:
        return ""
    try:
        s = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    q = [(k, v) for k, v in parse_qsl(s.query, keep_blank_values=False) if k.lower() not in _TRACKING]
    host = s.netloc.lower().removeprefix("www.")
    host = re.sub(r"^[a-z]{2}\.linkedin\.com$", "linkedin.com", host)
    return urlunsplit(("https", host, s.path.rstrip("/"), urlencode(q), ""))


def _norm(text: str | None) -> str:
    t = (text or "").lower()
    t = re.sub(r"\b(?:pvt|private|ltd|limited|llp|inc|the|co)\b\.?", " ", t)
    return re.sub(r"[^a-z0-9]+", "", t)


def fingerprint(title: str, company: str | None, city: str | None) -> str:
    """Same title + organisation + city = same posting, whichever site it came from."""
    key = f"{_norm(title)}|{_norm(company)}|{_norm(city)}"
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def roles_in_text(text: str | None) -> list[str]:
    """Every tracked role mentioned anywhere in a longer text (a careers page block, an Instagram caption)."""
    if not text:
        return []
    t = " ".join(text.split())
    out = []
    for name, rx in _ROLE_RX:
        for m in rx.finditer(t):
            # a nearby "admission/career/sales counsellor" etc. is not the role we want
            if not _EXCLUDE_RX.search(t[max(0, m.start() - 24):m.end() + 4]):
                out.append(name)
                break
    return out


# On a school's careers page a role only counts when it names the person hired
# ("Occupational Therapist"), not the service ("occupational therapy").
_JOB_RX = [
    ("Psychologist", re.compile(ROLES["Psychologist"]["pattern"], re.I)),
    ("Special Educator", re.compile(ROLES["Special Educator"]["pattern"] + r"|special\s+needs\s+(?:teacher|educator)s?", re.I)),
    ("Occupational Therapist", re.compile(r"occupational\s+therapists?\b", re.I)),
    ("Speech Therapist", re.compile(r"speech(?:\s*(?:and|&|-)?\s*language)?\s+(?:therapists?|pathologists?)\b|\bslp\b|"
                                    r"speech\s*&?\s*hearing\s+therapists?\b", re.I)),
    ("Behaviour Therapist", re.compile(r"behaviou?r(?:al)?\s+(?:therapists?|analysts?|technicians?|interventionists?)\b|"
                                       r"\baba\s+(?:therapists?|instructors?|technicians?)\b|\brbt\b|\bbcba\b", re.I)),
]
_ITEM_SPLIT = re.compile(r"\s*(?:[•·|;*\n]|:\s|\s[–—-]\s|,\s*(?:and\s+)?|\s+and\s+(?![Ll]anguage))\s*")
_NOT_THIS_JOB = re.compile(r"\b(?:with|alongside|by|from|of|to|our|the)\s*$", re.I)
_HIRING_FOR = r"(?:look(?:ing)?\s+(?:out\s+)?for|hiring|recruiting|vacanc(?:y|ies)\s+(?:for|of)|requires?|required|wanted|" \
              r"invites?\s+applications\s+for|openings?\s+for|need)\W+(?:[\w-]+\W+){0,3}?"


def vacancy_roles(text: str | None) -> list[tuple[str, str]]:
    """(role, title) for each tracked job a careers-page block names as a vacancy.
    Takes short title-like items ("Special Educator - RCI qualified", "Positions: Teachers, Special Educators")
    or a sentence that says it is hiring for the role. Skips forms and questions, prose that only
    mentions the role ("work with special educators"), and services ("occupational therapy")."""
    if not text:
        return []
    t = " ".join(text.split())
    if "?" in t:
        return []
    out: dict[str, str] = {}
    for item in _ITEM_SPLIT.split(t):
        item = item.strip(" .:-–")
        if not item or len(item) > 70:
            continue
        for role, rx in _JOB_RX:
            m = rx.search(item)
            if m and role not in out and m.start() <= 30 and not _NOT_THIS_JOB.search(item[:m.start()]) \
                    and not _EXCLUDE_RX.search(item):
                out[role] = item
    for role, rx in _JOB_RX:
        if role not in out and re.search(_HIRING_FOR + "(?:" + rx.pattern + ")", t, re.I):
            out[role] = role
    return list(out.items())


HIRING_RX = re.compile(
    r"\b(?:hiring|we(?:'re| are)\s+hiring|vacanc(?:y|ies)|openings?|job\s+opening|recruit(?:ing|ment)|"
    r"looking\s+for|join\s+(?:our|the)\s+team|walk[- ]?in|apply|applications?\s+(?:are\s+)?invited|"
    r"position|career|resume|cv\b|send\s+your)\b", re.I)

# ---------- schools ----------
CITIES = {  # runner key -> display name, places that count as this city, search location per job site
    "mumbai": {"name": "Mumbai", "places": {"Mumbai", "Navi Mumbai", "Thane"},
               "search": {"indeed": "Mumbai, Maharashtra", "linkedin": "Mumbai, Maharashtra, India", "naukri": "mumbai"}},
    "delhi": {"name": "Delhi NCR", "places": {"Delhi", "Gurugram", "Noida", "Greater Noida", "Faridabad", "Ghaziabad"},
              "search": {"indeed": "Delhi", "linkedin": "Delhi, India", "naukri": "delhi-ncr"}},
    "bengaluru": {"name": "Bengaluru", "places": {"Bengaluru"},
                  "search": {"indeed": "Bengaluru, Karnataka", "linkedin": "Bengaluru, Karnataka, India", "naukri": "bengaluru"}},
    "hyderabad": {"name": "Hyderabad", "places": {"Hyderabad", "Secunderabad"},
                  "search": {"indeed": "Hyderabad, Telangana", "linkedin": "Hyderabad, Telangana, India", "naukri": "hyderabad"}},
    "chennai": {"name": "Chennai", "places": {"Chennai"},
                "search": {"indeed": "Chennai, Tamil Nadu", "linkedin": "Chennai, Tamil Nadu, India", "naukri": "chennai"}},
    "pune": {"name": "Pune", "places": {"Pune", "Pimpri", "Chinchwad"},
             "search": {"indeed": "Pune, Maharashtra", "linkedin": "Pune, Maharashtra, India", "naukri": "pune"}},
    "ahmedabad": {"name": "Ahmedabad", "places": {"Ahmedabad", "Gandhinagar"},
                  "search": {"indeed": "Ahmedabad, Gujarat", "linkedin": "Ahmedabad, Gujarat, India", "naukri": "ahmedabad"}},
}
for _extra in ("pimpri", "chinchwad", "gandhinagar", "greater noida"):
    CITY_STATE.setdefault(_extra, {"pimpri": "Maharashtra", "chinchwad": "Maharashtra",
                                   "gandhinagar": "Gujarat", "greater noida": "Uttar Pradesh"}[_extra])
_CITY_KEYS[:] = sorted(list(CITY_STATE) + list(_AREA), key=len, reverse=True)

_SCHOOL_RX = re.compile(
    # also "schools" ("Vibgyor Group of Schools"), joined names ("EuroSchool") and "... High" ("Greenwood High")
    r"(?:\w*schools?\b|\bhigh\s*$)|\b(?:vidyalaya|vidyalayam|vidyashram|vidya\s+mandir|vidyapeeth|academy|gurukul|convent|"
    r"high\s+school|public\s+school|world\s+school|international\s+school|prashala|shala|"
    r"educational\s+(?:society|trust|institutions?)|education\s+society|k-?12)\b", re.I)
_NOT_SCHOOL_RX = re.compile(
    r"\b(?:pre-?school|play\s*school|playgroup|daycare|day\s*care|kidzee|eurokids|euro\s*kids|little\s+millennium|"
    r"kangaroo\s+kids|firstcry|tutorial|coaching|tuition|clinic|hospital|therapy\s+cent(?:re|er)|rehab|"
    r"consultan(?:cy|ts)|recruit|staffing|placement|manpower|hr\s+services|edtech|byju|vedantu|unacademy|"
    r"driving\s+school|business\s+school|medical\s+college|law\s+school|university|research|"
    r"(?:degree|engineering|arts\s+and\s+science|dental|nursing|pharmacy|physiotherapy)\s+college)\b", re.I)


def school_key(name: str) -> str:
    return _norm(name)


def looks_like_school(company: str | None) -> bool:
    if not company:
        return False
    return bool(_SCHOOL_RX.search(company)) and not _NOT_SCHOOL_RX.search(company)


_UNIV_RX = re.compile(
    r"\b(?:universit(?:y|ies)|vishwavidyalaya|vishwa\s+vidyalaya|mahavidyalaya|vidyapeeth|"
    r"deemed\s+(?:to\s+be\s+)?university|college|institute\s+of\s+(?:technology|management|science|"
    r"engineering|medical\s+sciences)|iit\b|iim\b|nit\b|iiit\b|"
    r"school\s+of\s+(?:business|management|law|engineering|medicine|design|architecture)|"
    r"polytechnic|b-?school|business\s+school|law\s+school|medical\s+college|engineering\s+college|"
    r"dental\s+college|nursing\s+college|pharmacy\s+college)\b", re.I)
# not a university/college: coaching, edtech, recruiters, and plain K-12 schools
_NOT_UNIV_RX = re.compile(
    r"\b(?:coaching|tutorial|tuition|edtech|byju|vedantu|unacademy|recruit\w*|staffing|placement|manpower|"
    r"hr\s+(?:services|solutions)|consultan(?:cy|cies|ts)|pre-?school|play\s*school|playgroup|daycare|"
    r"high\s+school|public\s+school|world\s+school|international\s+school)\b", re.I)


def looks_like_university(company: str | None) -> bool:
    if not company:
        return False
    return bool(_UNIV_RX.search(company)) and not _NOT_UNIV_RX.search(company)


def in_city(city_key: str, city: str | None) -> bool:
    return bool(city) and city in CITIES[city_key]["places"]
