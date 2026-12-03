"""NIRF rankings import: parsing a ranking table, mapping an institution to one of our cities, and the
city refresh (filter to the city, de-dup across category pages, merge with the hand-curated seed list)."""
import os
import tempfile

import pytest
from sqlalchemy import delete, select

os.environ.pop("DATABASE_URL", None)
os.environ.setdefault("SQLITE_PATH", os.path.join(tempfile.mkdtemp(), "nirf.db"))
os.environ["LEAD_ALERTS"] = "0"

from app import db, institutions, nirf  # noqa: E402

# a NIRF ranking page: a header row (<th>, no data cells), then rows laid out [id, name, city, state, score,
# rank]; one row with too few cells, to show junk rows fall out.
FIXTURE = """
<html><body>
<table>
  <tr><th>Institute ID</th><th>Name</th><th>City</th><th>State</th><th>Score</th><th>Rank</th></tr>
  <tr><td>IR-O-U-0001</td><td>University of Hyderabad</td><td>Hyderabad</td><td>Telangana</td><td>70.12</td><td>1</td></tr>
  <tr><td>IR-O-U-0002</td><td>Indian Institute of Technology Bombay</td><td>Mumbai</td><td>Maharashtra</td><td>69.80</td><td>2</td></tr>
  <tr><td>IR-O-U-0003</td><td>Savitribai Phule Pune University</td><td>Pune</td><td>Maharashtra</td><td>60.40</td><td>3</td></tr>
  <tr><td>IR-O-C-0004</td><td>St. Xavier's College</td><td>Ahmedabad</td><td>Gujarat</td><td>55.10</td><td>4</td></tr>
  <tr><td>IR-O-U-0005</td><td>Amity University</td><td>Noida</td><td>Uttar Pradesh</td><td>54.00</td><td>5</td></tr>
  <tr><td>IR-O-U-0006</td><td>Lucknow Institute</td><td>Lucknow</td><td>Uttar Pradesh</td><td>50.00</td><td>6</td></tr>
  <tr><td>a footer note spanning the table</td></tr>
</table>
</body></html>
"""


@pytest.fixture(autouse=True)
def fresh():
    db.init()
    with db.engine.begin() as c:
        c.execute(delete(db.schools))
        c.execute(delete(db.settings))
    yield


def _uni_rows(city):
    with db.engine.connect() as c:
        return [dict(r) for r in c.execute(
            select(db.schools).where(db.schools.c.city == city, db.schools.c.segment == "university")).mappings()]


# ---------- parsing ----------
def test_parse_extracts_name_city_state_and_id():
    rows = nirf.parse_rows(FIXTURE, "University")
    assert len(rows) == 6                       # six data rows; the header and the short footer row drop out
    uoh = next(r for r in rows if r["name"] == "University of Hyderabad")
    assert uoh["city"] == "Hyderabad" and uoh["state"] == "Telangana"
    assert uoh["iid"] and uoh["iid"].upper().startswith("IR")


def test_parse_dedups_within_a_page():
    doubled = FIXTURE + FIXTURE
    names = [r["name"] for r in nirf.parse_rows(doubled, "University")]
    assert names.count("University of Hyderabad") == 1


# ---------- institution type ----------
def test_inst_type_from_name_and_category():
    assert nirf.inst_type("University", "St. Xavier's College") == "College"
    assert nirf.inst_type("College", "Delhi Technological University") == "University"
    assert nirf.inst_type("University", "Indian Institute of Technology Bombay") == "University"


# ---------- city ownership ----------
def test_owning_city_whole_state():
    assert nirf.owning_city("Hyderabad", "Telangana") == "hyderabad"
    assert nirf.owning_city("Bangalore", "Karnataka") == "bengaluru"     # alias
    assert nirf.owning_city("Gurugram", "Haryana") == "delhi"            # whole Haryana -> Delhi runner


def test_owning_city_maharashtra_split_and_ncr():
    assert nirf.owning_city("Mumbai", "Maharashtra") == "mumbai"
    assert nirf.owning_city("Pune", "Maharashtra") == "pune"
    assert nirf.owning_city("Nagpur", "Maharashtra") == "pune"           # non-Mumbai Maharashtra -> Pune
    assert nirf.owning_city("Noida", "Uttar Pradesh") == "delhi"         # NCR
    assert nirf.owning_city("Lucknow", "Uttar Pradesh") is None          # rest of UP out of scope
    assert nirf.owning_city("Kochi", "Kerala") is None


# ---------- refresh / save ----------
def test_refresh_filters_to_city_and_inserts():
    st = nirf.refresh("hyderabad", fetch_page=lambda url: FIXTURE)
    rows = _uni_rows("hyderabad")
    assert [r["name"] for r in rows] == ["University of Hyderabad"]      # only the Telangana institution
    assert rows[0]["segment"] == "university" and rows[0]["source"] == "nirf"
    assert rows[0]["area"] == "Hyderabad"
    assert st["added"] == 1
    assert nirf.due("hyderabad") is False                                # the window is now set


def test_refresh_maps_ncr_and_college_type():
    nirf.refresh("delhi", fetch_page=lambda url: FIXTURE)
    rows = _uni_rows("delhi")
    assert [r["name"] for r in rows] == ["Amity University"]             # Noida -> Delhi
    nirf.refresh("ahmedabad", fetch_page=lambda url: FIXTURE)
    xav = _uni_rows("ahmedabad")[0]
    assert xav["name"] == "St. Xavier's College" and xav["type"] == "College"


def test_refresh_merges_with_seed_row():
    # a hand-curated seed entry for the same institution must be updated, not duplicated
    sid = institutions._uid("hyderabad", "University of Hyderabad")
    with db.engine.begin() as c:
        c.execute(db.schools.insert().values(
            id=sid, city="hyderabad", name="University of Hyderabad", segment="university",
            type="University", active=True, source="list"))
    st = nirf.refresh("hyderabad", fetch_page=lambda url: FIXTURE)
    rows = _uni_rows("hyderabad")
    assert len(rows) == 1 and st["added"] == 0 and st["matched"] == 1


def test_refresh_without_pages_is_safe():
    # no rankings reached (every page empty): nothing added, and the window is NOT marked done so it retries
    st = nirf.refresh("pune", fetch_page=lambda url: None)
    assert st["added"] == 0 and _uni_rows("pune") == []
    assert nirf.due("pune") is True
