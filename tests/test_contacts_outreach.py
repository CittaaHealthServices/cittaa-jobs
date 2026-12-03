"""Contact collection (phone/e-mail parsing, website scrape, CBSE rows) and outreach drafts."""
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

os.environ.pop("DATABASE_URL", None)
os.environ.setdefault("SQLITE_PATH", os.path.join(tempfile.mkdtemp(), "contacts.db"))
os.environ["LEAD_ALERTS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import cbse, contacts, db, outreach, web  # noqa: E402

UTC = timezone.utc


# ---------- phone normalisation ----------
@pytest.mark.parametrize("raw,expected", [
    ("+91 98765 43210", "+91 98765 43210"),
    ("9876543210", "+91 98765 43210"),
    ("098765-43210", "+91 98765 43210"),
    ("+91-9876543210", "+91 98765 43210"),
    ("040 2765 0135", "04027650135"),          # Hyderabad landline with STD
    ("0124-4567890", "01244567890"),            # Gurugram landline
])
def test_normalise_phone_valid(raw, expected):
    assert contacts.normalise_phone(raw) == expected


@pytest.mark.parametrize("raw", [
    "500032",            # a pincode
    "0000000000",        # junk run
    "12345",             # too short
    "1234567890123456",  # too long
    "",
])
def test_normalise_phone_rejects_non_numbers(raw):
    assert contacts.normalise_phone(raw) is None


def test_phones_from_text_anchored_vs_loose():
    # a bare 11-digit id is not a phone when we aren't reading a 'Phone:' field
    assert contacts.phones_from_text("UDISE 36150700104 code") == []
    # a labelled mobile is picked up
    assert contacts._labelled("Mobile: 9876543210", "phone|mobile") == ["+91 98765 43210"]


def test_emails_from_text_filters_junk():
    txt = "Write to principal@dps-hyd.edu.in or info@dps-hyd.edu.in. logo@2x.png sprite@example.com"
    out = contacts.emails_from_text(txt)
    assert "principal@dps-hyd.edu.in" in out and "info@dps-hyd.edu.in" in out
    assert not any("png" in e or "example" in e for e in out)


# ---------- website scrape ----------
def test_contacts_from_html_reads_tel_and_mailto_first():
    html = """<html><body>
      <a href="tel:+91 98765 43210">Call us</a>
      <a href="mailto:office@greenwood.edu.in">Email</a>
      <p>Reception: 040-27650135, admissions@greenwood.edu.in</p>
    </body></html>"""
    phones, emails = contacts.contacts_from_html(html, "https://greenwood.edu.in")
    assert "+91 98765 43210" in phones and "04027650135" in phones
    assert "office@greenwood.edu.in" in emails and "admissions@greenwood.edu.in" in emails


def test_from_website_prefers_own_domain_email():
    class FakeResp:
        status_code = 200
        url = "https://greenwood.edu.in/"
        text = '<a href="mailto:greenwood.hyd@gmail.com">x</a> office@greenwood.edu.in'

    class FakeHttp:
        def get(self, url, **kw):
            return FakeResp()

    phones, emails, note = contacts.from_website(FakeHttp(), {"website": "greenwood.edu.in"})
    assert emails[0] == "office@greenwood.edu.in"   # own domain before the gmail one


# ---------- merge ----------
def test_merge_keeps_cbse_and_adds_website():
    school = {"phone": json.dumps(["+91 98765 43210"]), "email": None, "contact_source": "cbse"}
    # merge() receives phones already normalised by from_website
    vals = contacts.merge(school, ["04027650135"], ["office@x.edu.in"])
    assert json.loads(vals["phone"]) == ["+91 98765 43210", "04027650135"]
    assert vals["contact_source"] == "both"


# ---------- CBSE directory row ----------
def test_cbse_row_captures_phone_and_email():
    html = """<table id="myTable"><tr>
      <td>Aff. No. : 3630001 Sch. Code : 45001</td>
      <td>State : TELANGANA District : HYDERABAD</td>
      <td>Name : GREENWOOD HIGH SCHOOL Head/Principal Name : ANITA RAO</td>
      <td>Address : Road No 2, Banjara Hills Website : greenwood.edu.in</td>
      <td>Phone No : 040-27650135 Mobile : 9876543210 E-Mail : principal@greenwood.edu.in</td>
    </tr></table>"""
    rows = cbse.parse_rows(html)
    assert len(rows) == 1
    r = rows[0]
    assert json.loads(r["email"]) == ["principal@greenwood.edu.in"]
    assert "+91 98765 43210" in json.loads(r["phone"])


# ---------- outreach drafts ----------
def test_intro_is_personalised_and_mentions_openings():
    school = {"name": "Greenwood High School", "head": "Dr. Anita Rao", "area": "Hyderabad"}
    msg = outreach.intro(school, ["Psychologist", "Special Educator"])
    assert "Anita" in msg["text"]                       # first name, title stripped
    assert "special educators" in msg["text"]
    assert "Greenwood High School" in msg["subject"]
    assert "Team Cittaa" in msg["text"]
    assert "unsubscribe" in msg["html"].lower()         # compliance line


def test_call_script_has_structure():
    s = outreach.call_script({"name": "Greenwood High School", "head": "Dr. Anita Rao"}, ["Psychologist"])
    assert "Greenwood High School" in s and "Anita Rao" in s
    assert "Opening:" in s and "Close:" in s


def test_openings_for_orders_by_role_and_dedups():
    posts = [{"role": "Special Educator"}, {"role": "Psychologist"}, {"role": "Psychologist"}]
    assert outreach.openings_for(posts) == ["Psychologist", "Special Educator"]


# ---------- endpoints ----------
@pytest.fixture
def client(monkeypatch):
    for v in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "AUTH_REQUIRED", "RAILWAY_ENVIRONMENT", "ALLOWED_EMAILS"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("LEAD_ALERTS", "0")
    db.meta.drop_all(db.engine)
    with db.engine.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS schools"))
    db.init()
    web._cache["schools"] = None
    now = datetime.now(UTC)
    with db.engine.begin() as c:
        c.execute(db.schools.insert().values(
            id="s1", city="hyderabad", name="Greenwood High", area="Hyderabad", district="HYDERABAD",
            type="K-12", active=True, source="cbse", aff_no="3630001", head="Dr. Anita Rao",
            website="https://greenwood.edu.in", phone=json.dumps(["+91 98765 43210"]),
            email=json.dumps(["principal@greenwood.edu.in"]), contact_source="cbse"))
        c.execute(db.schools.insert().values(
            id="s2", city="hyderabad", name="No Contact School", area="Hyderabad", district="RANGAREDDY",
            type="K-12", active=True, source="cbse", aff_no="3630002"))
        c.execute(db.school_posts.insert().values(
            id="p1", city="hyderabad", school_id="s1", school_name="Greenwood High", role="Psychologist",
            title="Counsellor", url="https://jobs/p1", source="job_board",
            sources=json.dumps([{"site": "naukri", "url": "https://jobs/p1"}]),
            first_seen=now - timedelta(days=2), last_seen=now))
    with TestClient(web.app, base_url="https://leads.test") as c:
        yield c


def test_api_contacts_lists_reachable_first_with_openings(client):
    body = client.get("/api/contacts?city=hyderabad").json()
    assert body["total"] == 2 and body["reachable"] == 1
    first = body["schools"][0]
    assert first["name"] == "Greenwood High"
    assert first["phone"] == ["+91 98765 43210"] and first["open_roles"] == ["Psychologist"]
    assert any(d["name"] == "RANGAREDDY" for d in body["districts"])


def test_api_contacts_have_phone_filter_and_csv(client):
    body = client.get("/api/contacts?have=phone").json()
    assert body["total"] == 1 and body["schools"][0]["id"] == "s1"
    r = client.get("/api/contacts?have=phone&csv=true")
    assert r.status_code == 200 and "text/csv" in r.headers["content-type"]
    assert "Greenwood High" in r.text and "+91 98765 43210" in r.text


def test_api_outreach_returns_drafts_and_sends_nothing(client):
    body = client.get("/api/outreach?school_id=s1").json()
    assert body["school"]["name"] == "Greenwood High"
    assert "Anita" in body["intro"]["text"]
    assert body["intro"]["subject"] and body["call_script"]
    assert "nothing is sent" in body["note"].lower()


def test_api_outreach_unknown_school_is_404(client):
    assert client.get("/api/outreach?school_id=nope").status_code == 404
    assert client.get("/api/outreach").status_code == 400
