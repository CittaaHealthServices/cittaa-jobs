"""CBSE directory import, round-robin buckets, Bing search, Apify Instagram and the school-account batch."""
import json
import os
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import inspect, select, text

os.environ.pop("DATABASE_URL", None)
os.environ.setdefault("SQLITE_PATH", os.path.join(tempfile.mkdtemp(), "t.db"))

from app import apify_ig, cbse, db, schools  # noqa: E402

UTC = timezone.utc


class Resp:
    def __init__(self, status=200, text="", url="", js=None):
        self.status_code, self.text, self.url, self._js = status, text, url, js

    def json(self):
        if self._js is None:
            raise ValueError("no json")
        return self._js


def row(aff, name, district, website="http://", head="MRS A KUMAR", level="Senior Secondary Level",
        state="TELANGANA", address="PLOT 1, SOME ROAD"):
    return (f"<tr><td>1</td><td>Aff. No. :{aff} Sch. Code:{aff[-5:]}</td>"
            f"<td>State : {state} <br/>District : {district}</td><td>{level}</td>"
            f"<td>Name : {name}<br/> Head/Principal Name: {head}</td>"
            f"<td>Address : {address} <br/>Website : {website}</td><td><a href='#'>View</a></td></tr>")


def table(*rows):
    return ('<table id="myTable"><thead><tr><th>S No</th><th>Aff</th></tr></thead><tbody>'
            + "".join(rows) + "</tbody></table>")


FORM = """<html><form action="/SARAS/AffiliatedList/ListOfSchdirReport" method="post">
<input name="__RequestVerificationToken" type="hidden" value="tok123"/>
<input type="radio" name="MainRadioValue" value="State_wise"/>
<select name="State"><option value="36">TELANGANA</option></select>
<select name="District"></select><input name="InstName_orAddress"/><input name="RegiAffNo"/>
<select name="Region"></select><select name="SchoolStatusWise"></select><input type="submit" value="Search"/>
</form><script>
$('#State').change(function () { $.ajax({ url: '/SARAS/AffiliatedList/GetDistrict', type: 'POST',
  data: { StateId: $(this).val() }, success: function (d) {} }); });
</script></html>"""


class FakeSaras:
    """The directory form: a district list per state, and a result table per (state, district)."""

    def __init__(self, districts, results, ajax=True):
        self.districts, self.results, self.ajax = districts, results, ajax
        self.posts = []

    def get(self, url, **kw):
        return Resp(text=FORM if self.ajax else FORM.split("<script>")[0], url=url)

    def post(self, url, data=None, **kw):
        if url.endswith("GetDistrict"):
            st = (data or {}).get("StateId")
            return Resp(js=[{"Value": c, "Text": n} for c, n in self.districts.get(st, [])], url=url)
        assert data["__RequestVerificationToken"] == "tok123" and data["MainRadioValue"] == "State_wise"
        assert "InstName_orAddress" in data and "RegiAffNo" in data
        self.posts.append((data["State"], data["District"]))
        key = (data["State"], data["District"])
        if key not in self.results:
            return Resp(text="<html>no such district</html>", url=url)
        return Resp(text=table(*self.results[key]), url=url)


@pytest.fixture
def fresh(monkeypatch, tmp_path):
    db.meta.drop_all(db.engine)
    with db.engine.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS schools"))
    db.init()
    csv = tmp_path / "s.csv"
    csv.write_text("city,name,area,type,website\n"
                   "hyderabad,Delhi Public School Nacharam,Nacharam,K-12,\n"
                   "hyderabad,Meridian School,Banjara Hills,K-12,https://www.meridianschool.in/\n"
                   "hyderabad,Chirec International School,Kondapur,International,chirec.ac.in\n")
    monkeypatch.setattr(schools, "DATA", csv)
    for k in ("BUCKET_SIZE", "BUCKETS_PER_RUN", "APIFY_TOKEN", "INSTAGRAM"):
        monkeypatch.delenv(k, raising=False)
    return csv


# ---------- database ----------
def test_init_adds_new_columns_to_an_old_schools_table():
    db.meta.drop_all(db.engine)
    with db.engine.begin() as c:
        c.execute(text("CREATE TABLE schools (id VARCHAR(16) PRIMARY KEY, city VARCHAR(20) NOT NULL, name TEXT NOT NULL,"
                       " area TEXT, type VARCHAR(20), website TEXT, careers_urls TEXT, instagram TEXT,"
                       " discovered_at TIMESTAMP, discover_note TEXT, active BOOLEAN)"))
        c.execute(text("INSERT INTO schools (id, city, name, active) VALUES ('a', 'pune', 'Old School', 1)"))
    db.init()
    db.init()   # idempotent
    cols = {c["name"] for c in inspect(db.engine).get_columns("schools")}
    assert {"source", "aff_no", "head", "address", "level", "district", "bucket", "careers_read_at"} <= cols
    with db.engine.connect() as c:
        assert c.execute(select(db.schools.c.name, db.schools.c.aff_no)).all() == [("Old School", None)]


# ---------- parsing ----------
def test_rows_are_parsed_and_websites_checked():
    html = table(row("3630001", "DELHI PUBLIC SCHOOL", "HYDERABAD", "www.dpsnacharam.in", "MR S RAO"),
                 row("3630002", "ST. MARY'S HIGH SCHOOL", "RANGAREDDY", "http://"),
                 row("3630003", "Sri Chaitanya Techno School", "HYDERABAD", "NA"))
    got = cbse.parse_rows(html)
    assert [g["aff_no"] for g in got] == ["3630001", "3630002", "3630003"]
    a = got[0]
    assert a["name"] == "Delhi Public School" and a["head"] == "Mr S Rao" and a["district"] == "HYDERABAD"
    assert a["school_code"] == "30001" and a["level"] == "Senior Secondary Level"
    assert a["address"] == "PLOT 1, SOME ROAD" and a["website"] == "https://www.dpsnacharam.in"
    assert got[1]["name"] == "St. Mary's High School" and got[1]["website"] is None
    assert got[2]["website"] is None
    for bad in ("http://", "https://", "NA", "nil", "abc@gmail.com", "www.gmail.com", "-", "", None, "http://www",
                "not available", "www.com"):
        assert cbse.clean_website(bad) is None, bad
    assert cbse.clean_website("HTTP://WWW.ABC.EDU.IN/") == "https://www.abc.edu.in"
    assert cbse.clean_website("abcschool.org/home") == "https://abcschool.org/home"
    assert cbse.parse_rows("<html>nothing</html>") == []


# ---------- import ----------
def hyd_saras():
    return FakeSaras(
        {"36": [("10", "HYDERABAD"), ("08", "RANGAREDDY"), ("33", "WARANGAL")]},
        {("36", "10"): [row("3630001", "DELHI PUBLIC SCHOOL", "HYDERABAD", "dpsx.in", address="NACHARAM, HYDERABAD"),
                        row("3630002", "MERIDIAN SCHOOL", "HYDERABAD", "http://", address="BANJARA HILLS"),
                        row("3630003", "OAKWOOD INTERNATIONAL SCHOOL", "HYDERABAD", "oakwood.edu.in")],
         ("36", "08"): [row("3630004", "CHIREC PUBLIC SCHOOL GACHIBOWLI", "RANGAREDDY", "https://chirec.ac.in"),
                        row("3630005", "GREEN VALLEY SCHOOL", "RANGAREDDY", "")],
         ("36", "33"): [row("3630006", "WARANGAL MODEL SCHOOL", "WARANGAL")]})


def test_import_whole_state_dedupes_against_the_list_and_deactivates_removed(fresh):
    schools.sync_list("hyderabad")
    fake = hyd_saras()
    st = cbse.refresh("hyderabad", session=fake, pause=lambda _: None)
    assert st["errors"] == [] and st["listed"] == 6 and st["matched_csv"] == 3 and st["added"] == 3
    assert st["districts"] == {"HYDERABAD": 3, "RANGAREDDY": 2, "WARANGAL": 1}
    assert sorted(fake.posts) == [("36", "08"), ("36", "10"), ("36", "33")]   # every district of Telangana
    with db.engine.connect() as c:
        rows = {r["name"]: dict(r) for r in c.execute(select(db.schools)).mappings()}
        assert db.get_setting(c, "cbse_at:hyderabad")
    dps = rows["Delhi Public School Nacharam"]           # name + address matched the list's branch
    assert dps["aff_no"] == "3630001" and dps["source"] == "csv" and dps["head"] == "Mrs A Kumar"
    assert rows["Meridian School"]["aff_no"] == "3630002"                       # same name
    assert rows["Chirec International School"]["aff_no"] == "3630004"           # same website
    assert "Delhi Public School" not in rows and "Chirec Public School Gachibowli" not in rows
    oak = rows["Oakwood International School"]
    assert oak["source"] == "cbse" and oak["type"] == "International" and oak["id"] == cbse.cbse_id("3630003")
    assert oak["area"] == "Hyderabad" and oak["district"] == "HYDERABAD" and oak["website"] == "https://oakwood.edu.in"
    assert rows["Green Valley School"]["type"] == "K-12" and rows["Green Valley School"]["website"] is None
    assert rows["Warangal Model School"]["area"] == "Warangal"

    # the list no longer has Meridian: the list's rows go, CBSE rows are never touched by the list
    fresh.write_text("city,name,area,type,website\nhyderabad,Delhi Public School Nacharam,Nacharam,K-12,\n")
    schools.sync_list("hyderabad")
    # next month Green Valley is gone from the directory, Oakwood renamed (same affiliation number)
    fake.results[("36", "08")] = fake.results[("36", "08")][:1]
    fake.results[("36", "10")][2] = row("3630003", "OAKWOOD GLOBAL SCHOOL", "HYDERABAD", "oakwood.edu.in")
    st = cbse.refresh("hyderabad", session=fake, pause=lambda _: None)
    assert st["deactivated"] == 1 and st["added"] == 0
    with db.engine.connect() as c:
        act = {r["name"]: r["active"] for r in c.execute(select(db.schools)).mappings()}
    assert act["Green Valley School"] is False and act["Oakwood Global School"] is True
    assert act["Warangal Model School"] is True and act["Meridian School"] is False


def test_a_failed_district_keeps_schools_and_is_retried(fresh):
    fake = hyd_saras()
    cbse.refresh("hyderabad", session=fake, pause=lambda _: None)
    with db.engine.begin() as c:
        c.execute(db.settings.delete())
    del fake.results[("36", "33")]   # Warangal answers without a table now
    st = cbse.refresh("hyderabad", session=fake, pause=lambda _: None)
    assert st["errors"] and "WARANGAL" in st["errors"][0]
    with db.engine.connect() as c:
        assert c.execute(select(db.schools.c.active).where(db.schools.c.name == "Warangal Model School")).scalar() is True
        assert db.get_setting(c, "cbse_at:hyderabad") is None   # not recorded: tried again next night
    assert cbse.due("hyderabad")


def test_maharashtra_is_split_between_mumbai_and_pune_without_the_district_list(fresh):
    results = {("11", "16"): [row("1130001", "MUMBAI SCHOOL ONE", "MUMBAI", state="MAHARASHTRA")],
               ("11", "30"): [row("1130002", "THANE SCHOOL", "THANE", state="MAHARASHTRA")],
               ("11", "23"): [row("1130003", "PUNE SCHOOL", "PUNE", state="MAHARASHTRA")],
               ("11", "37"): [], ("11", "41"): [row("1130004", "NAGPUR SCHOOL", "NAGPUR", state="MAHARASHTRA")]}
    for city, want in (("mumbai", {"Mumbai School One", "Thane School"}), ("pune", {"Pune School", "Nagpur School"})):
        fake = FakeSaras({}, results, ajax=False)   # no district endpoint: every code is tried
        st = cbse.refresh(city, session=fake, pause=lambda _: None)
        assert st["errors"] == [], st
        assert len(fake.posts) == cbse.GUESS_UP_TO
        with db.engine.connect() as c:
            got = {r[0] for r in c.execute(select(db.schools.c.name).where(db.schools.c.city == city))}
        assert got == want


def test_delhi_takes_up_ncr_districts_only(fresh):
    fake = FakeSaras({"27": [("01", "CENTRAL DELHI")], "5": [("05", "GURUGRAM")],
                      "21": [("30", "GAUTAM BUDDHA NAGAR"), ("31", "GHAZIABAD"), ("44", "LUCKNOW"), ("50", "MEERUT")]},
                     {("27", "01"): [row("2730001", "A DELHI SCHOOL", "CENTRAL DELHI")],
                      ("5", "05"): [row("530001", "GURUGRAM SCHOOL", "GURUGRAM")],
                      ("21", "30"): [row("2130001", "NOIDA SCHOOL", "GAUTAM BUDDHA NAGAR")],
                      ("21", "31"): [], ("21", "50"): [row("2130002", "MEERUT SCHOOL", "MEERUT")]})
    st = cbse.refresh("delhi", session=fake, pause=lambda _: None)
    assert ("21", "44") not in fake.posts and st["errors"] == []
    assert st["districts"] == {"CENTRAL DELHI": 1, "GAUTAM BUDDHA NAGAR": 1, "GURUGRAM": 1, "MEERUT": 1}


def test_runner_refreshes_when_due_and_survives_a_failure(fresh, monkeypatch):
    calls = []
    s = schools.run("hyderabad", http=FakeWeb(), board=lambda *a: [], pause=lambda _: None,
                    cbse_refresh=lambda city: calls.append(city) or (_ for _ in ()).throw(RuntimeError("site down")))
    assert calls == ["hyderabad"] and s["cbse"]["errors"] == ["RuntimeError: site down"]
    assert s["status"] != "failed"
    # default path: due because never imported; the offline session makes it fail, logged not raised
    s = schools.run("hyderabad", http=FakeWeb(), board=lambda *a: [], pause=lambda _: None)
    assert "no network" in s["cbse"]["errors"][0]
    with db.engine.begin() as c:
        db.put_setting(c, "cbse_at:hyderabad", datetime.now(UTC).isoformat())
    s = schools.run("hyderabad", http=FakeWeb(), board=lambda *a: [], pause=lambda _: None)
    assert "cbse" not in s
    monkeypatch.setenv("CBSE_REFRESH_DAYS", "0")
    assert cbse.due("hyderabad")


# ---------- round-robin ----------
class FakeWeb:
    """School sites x<n>.test with a careers page; everything else 404."""

    def __init__(self):
        self.calls = []

    def get(self, url, params=None, headers=None, **kw):
        self.calls.append((url, params))
        if url.endswith(".test"):
            return Resp(text='<a href="/careers">Careers</a>', url=url + "/")
        if url.endswith(".test/careers"):
            return Resp(text="<h3>Special Educator</h3>", url=url)
        return Resp(status=404, url=url)


def add_cbse_schools(n, city="pune", districts=("PUNE", "NAGPUR", "AKOLA")):
    with db.engine.begin() as c:
        for i in range(n):
            c.execute(db.schools.insert().values(
                id=cbse.cbse_id(f"9{i:05d}"), city=city, name=f"School {i}", area="x", type="K-12",
                website=f"https://s{i}.test", active=True, source="cbse", aff_no=f"9{i:05d}",
                district=districts[i % len(districts)]))


def test_buckets_rotate_four_then_five_and_cycle(fresh, monkeypatch, tmp_path):
    monkeypatch.setattr(schools, "DATA", tmp_path / "empty.csv")
    (tmp_path / "empty.csv").write_text("city,name,area,type,website\n")
    add_cbse_schools(25)
    monkeypatch.setenv("BUCKET_SIZE", "3")          # 9 buckets
    monkeypatch.setenv("BUCKETS_PER_RUN", "4,5")
    seen, rrs = [], []
    for night in range(3):
        web = FakeWeb()
        s = schools.run("pune", http=web, board=lambda *a: [], pause=lambda _: None, cbse_refresh=False)
        rrs.append(s["rr"])
        seen.append({u for u, _ in web.calls if u.endswith(".test")})
    assert [r["buckets"] for r in rrs] == [[0, 1, 2, 3], [4, 5, 6, 7, 8], [0, 1, 2, 3]]
    assert [r["cycle"] for r in rrs] == [1, 1, 2] and all(r["n"] == 9 for r in rrs)
    assert len(seen[0] | seen[1]) == 25 and not seen[0] & seen[1]   # one cycle covers every school once
    assert rrs[0]["schools"] == len(seen[0])
    with db.engine.connect() as c:
        rows = [dict(r) for r in c.execute(select(db.schools)).mappings()]
        assert db.get_setting(c, "rr:pune") == {"next": 4, "cycle": 2, "n": 9, "runs": 3}
    # buckets are cut in district order: a bucket's schools share a district where they can
    order = sorted(rows, key=lambda r: (r["bucket"], r["district"]))
    assert [r["district"] for r in order] == sorted(r["district"] for r in rows)


def test_bucket_count_change_keeps_the_place(fresh, monkeypatch, tmp_path):
    monkeypatch.setattr(schools, "DATA", tmp_path / "empty.csv")
    (tmp_path / "empty.csv").write_text("city,name,area,type,website\n")
    add_cbse_schools(20)
    monkeypatch.setenv("BUCKET_SIZE", "2")           # 10 buckets
    monkeypatch.setenv("BUCKETS_PER_RUN", "5")
    schools.run("pune", http=FakeWeb(), board=lambda *a: [], pause=lambda _: None, cbse_refresh=False)
    monkeypatch.setenv("BUCKET_SIZE", "4")           # 5 buckets: half way stays half way
    s = schools.run("pune", http=FakeWeb(), board=lambda *a: [], pause=lambda _: None, cbse_refresh=False)
    assert s["rr"]["n"] == 5 and s["rr"]["buckets"][0] == 2


def test_hot_schools_are_read_every_night(fresh, monkeypatch, tmp_path):
    monkeypatch.setattr(schools, "DATA", tmp_path / "empty.csv")
    (tmp_path / "empty.csv").write_text("city,name,area,type,website\n")
    add_cbse_schools(12)
    monkeypatch.setenv("BUCKET_SIZE", "3")           # 4 buckets
    monkeypatch.setenv("BUCKETS_PER_RUN", "1")
    s1 = schools.run("pune", http=FakeWeb(), board=lambda *a: [], pause=lambda _: None, cbse_refresh=False)
    assert s1["careers"]["kept"] == 3 and s1["rr"]["hot"] == 0     # the bucket's schools have openings now
    web = FakeWeb()
    s2 = schools.run("pune", http=web, board=lambda *a: [], pause=lambda _: None, cbse_refresh=False)
    assert s2["rr"]["buckets"] == [1] and s2["rr"]["hot"] == 3
    careers_read = {u for u, _ in web.calls if u.endswith("/careers")}
    homes = {u for u, _ in web.calls if u.endswith(".test")}
    assert len(careers_read) == 6 and len(homes) == 3   # hot ones: careers pages only, no rediscovery
    with db.engine.connect() as c:
        posts = list(c.execute(select(db.school_posts)).mappings())
        read_at = {r.id: r.careers_read_at for r in c.execute(select(db.schools.c.id, db.schools.c.careers_read_at))}
    assert len(posts) == 6 and sum(1 for v in read_at.values() if v) == 6


def test_api_shows_cbse_details_and_still_listed_by_school(fresh, monkeypatch):
    from fastapi.testclient import TestClient
    from app import web
    fake = hyd_saras()
    schools.sync_list("hyderabad")
    cbse.refresh("hyderabad", session=fake, pause=lambda _: None)
    now = datetime.now(UTC)
    oak = cbse.cbse_id("3630003")
    with db.engine.begin() as c:
        c.execute(db.schools.update().where(db.schools.c.id == oak).values(careers_read_at=now - timedelta(days=5)))
        for pid, seen in (("p1", now - timedelta(days=5)), ("p2", now - timedelta(days=9))):
            c.execute(db.school_posts.insert().values(
                id=pid, city="hyderabad", school_id=oak, school_name="Oakwood", role="Psychologist", title="t",
                url="https://x", source="careers", sources="[]", first_seen=now - timedelta(days=20), last_seen=seen))
    web._cache["schools"] = None
    with TestClient(web.app) as client:
        body = client.get("/api/schools").json()
        directory = client.get("/api/schools/directory", params={"city": "hyderabad"}).json()
    assert "schools" not in body   # the school list is paged separately now
    sch = {s["name"]: s for s in directory["schools"]}
    assert sch["Oakwood International School"]["aff_no"] == "3630003"
    assert sch["Oakwood International School"]["source"] == "cbse"
    assert sch["Oakwood International School"]["district"] == "HYDERABAD"
    assert sch["Meridian School"]["head"] == "Mrs A Kumar" and sch["Meridian School"]["source"] == "csv"
    still = {p["id"]: p["still"] for p in body["posts"]}
    assert still == {"p1": True, "p2": False}


# ---------- search ----------
BING = ('<ol id="b_results"><li class="b_algo" data-x="1"><h2><a href="https://www.justdial.com/x" h="ID=1">JD</a></h2></li>'
        '<li class="b_algo"><div class="b_title"><h2 class=""><a target="_blank" '
        'href="https://www.bing.com/ck/a?!&amp;&amp;p=abc&amp;u=a1aHR0cHM6Ly9ncmVlbnZhbGxleS5lZHUuaW4v&amp;ntb=1">GV</a></h2></div></li>'
        '<li class="b_ad"><h2><a href="https://ad.example/">ad</a></h2></li></ol>')


def test_bing_first_then_duckduckgo_with_per_engine_give_up():
    class H:
        def __init__(self, bing_status):
            self.bing_status, self.calls = bing_status, []

        def get(self, url, params=None, **kw):
            self.calls.append(url)
            if "bing.com" in url:
                assert params["setlang"] == "en-IN"
                return Resp(self.bing_status, BING if self.bing_status == 200 else "")
            return Resp(text='<a class="result__a" href="https://ddg-hit.in/">x</a>')

    h = H(200)
    assert schools.search_links(h, "q") == ["https://www.justdial.com/x", "https://greenvalley.edu.in/"]
    assert not any("duckduckgo" in u for u in h.calls)
    h = H(429)
    for _ in range(4):
        assert schools.search_links(h, "q") == ["https://ddg-hit.in/"]
    assert sum("bing.com" in u for u in h.calls) == schools.SEARCH_GIVE_UP   # bing dropped for the run
    assert h.search_fails_bing == 3 and h.search_fails_duckduckgo == 0


def test_cbse_school_with_a_website_needs_no_search(fresh):
    web = FakeWeb()
    out = schools.discover(web, {"id": "x", "city": "pune", "name": "S", "area": "", "website": "https://s1.test",
                                 "source": "cbse"})
    assert out["careers_urls"] == json.dumps(["https://s1.test/careers"])
    assert not any("bing" in u or "duckduckgo" in u or "wikipedia" in u for u, _ in web.calls)


# ---------- Apify ----------
def apify_items(handle, code="DAbc12345", days=2, caption="We are hiring! Special Educator and Speech Therapist. Send CV."):
    ts = (datetime.now(UTC) - timedelta(days=days)).isoformat().replace("+00:00", "Z")
    return {"ownerUsername": handle, "caption": caption, "url": f"https://www.instagram.com/p/{code}/",
            "shortCode": code, "timestamp": ts, "type": "Image", "displayUrl": "https://cdn/x.jpg"}


def test_apify_reads_bucket_profiles_within_budget(fresh, monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(schools, "DATA", tmp_path / "empty.csv")
    (tmp_path / "empty.csv").write_text("city,name,area,type,website\n")
    add_cbse_schools(4)
    with db.engine.begin() as c:
        for i in range(4):
            c.execute(db.schools.update().where(db.schools.c.aff_no == f"9{i:05d}").values(instagram=f"school_{i}"))
    monkeypatch.setenv("APIFY_TOKEN", "sekret-token-123")
    monkeypatch.setenv("INSTAGRAM", "on")                     # ignored: Apify takes over
    monkeypatch.setenv("APIFY_PROFILES_PER_RUN", "3")
    monkeypatch.setenv("APIFY_MONTHLY_RESULTS", "20")
    monkeypatch.setenv("APIFY_POSTS_PER_PROFILE", "6")
    sent = []

    def poster(url, body, timeout):
        sent.append((url, body, timeout))
        handles = [u.rstrip("/").rsplit("/", 1)[1] for u in body["directUrls"]]
        return [apify_items(handles[0], "DAbc12345"), apify_items(handles[1], "DOld000001", days=60),
                apify_items(handles[1], "DNot000001", caption="Annual day photos")]

    web = FakeWeb()
    s = schools.run("pune", http=web, board=lambda *a: [], pause=lambda _: None, cbse_refresh=False, apify_poster=poster)
    assert not any("instagram.com/api" in u for u, _ in web.calls)
    url, body, timeout = sent[0]
    assert url.endswith("?token=sekret-token-123") and timeout == 300 and len(body["directUrls"]) == 3
    assert body["resultsType"] == "posts" and body["resultsLimit"] == 6 and body["addParentData"] is False
    assert body["onlyPostsNewerThan"] == (date.today() - timedelta(days=21)).isoformat()
    ig = s["instagram"]
    assert ig["via"] == "apify" and ig["profiles"] == 3 and ig["items"] == 3 and ig["kept"] == 2
    assert ig["budget_left"] == 17
    with db.engine.connect() as c:
        posts = [p for p in c.execute(select(db.school_posts)).mappings() if p["source"] == "instagram"]
        assert db.get_setting(c, f"apify:{date.today():%Y-%m}") == 3
    assert {p["role"] for p in posts} == {"Special Educator", "Speech Therapist"}
    assert posts[0]["id"] == schools._pid("ig", "DAbc12345", posts[0]["role"]) and posts[0]["school_id"]
    # budget: 17 left = 2 profiles of 6 posts; then nothing
    s = schools.run("pune", http=FakeWeb(), board=lambda *a: [], pause=lambda _: None, cbse_refresh=False, apify_poster=poster)
    assert s["instagram"]["profiles"] == 2
    with db.engine.begin() as c:
        db.put_setting(c, f"apify:{date.today():%Y-%m}", 20)
    n = len(sent)
    s = schools.run("pune", http=FakeWeb(), board=lambda *a: [], pause=lambda _: None, cbse_refresh=False, apify_poster=poster)
    assert len(sent) == n and s["instagram"]["budget_left"] == 0 and s["instagram"]["skipped"]

    # a failed call is logged without the token and doesn't fail the run
    with db.engine.begin() as c:
        db.put_setting(c, f"apify:{date.today():%Y-%m}", 0)

    def broken(url, body, timeout):
        raise RuntimeError(f"ConnectionError for {url}")
    caplog.set_level("WARNING")
    s = schools.run("pune", http=FakeWeb(), board=lambda *a: [], pause=lambda _: None, cbse_refresh=False, apify_poster=broken)
    assert s["status"] != "failed" and s["instagram"]["errors"]
    assert "sekret-token-123" not in caplog.text + json.dumps(s, default=str)
    assert apify_ig.redact("x?token=abc&y=1") == "x?token=***&y=1"


# ---------- Instagram batch for the Mac ----------
def test_state_gives_a_daily_round_robin_batch_of_school_accounts(fresh, monkeypatch):
    from fastapi.testclient import TestClient
    from app import web
    add_cbse_schools(5, city="pune")
    with db.engine.begin() as c:
        for i in range(5):
            c.execute(db.schools.update().where(db.schools.c.aff_no == f"9{i:05d}").values(instagram=f"school_{i}"))
        c.execute(db.schools.update().where(db.schools.c.aff_no == "900004").values(instagram="eduvacancy"))  # already an account
    monkeypatch.setenv("INGEST_KEY", "k" * 20)
    monkeypatch.setenv("IG_SCHOOLS_PER_DAY", "3")
    h = {"X-Ingest-Key": "k" * 20}
    with TestClient(web.app) as client:
        a = client.get("/api/ingest/instagram/state", headers=h).json()["schools"]
        again = client.get("/api/ingest/instagram/state", headers=h).json()["schools"]
        assert a == again and len(a) == 3                       # same batch all day
        assert set(a[0]) == {"handle", "city", "school_id", "school"} and a[0]["city"] == "pune"
        with db.engine.begin() as c:
            cur = db.get_setting(c, "ig_rr")
            db.put_setting(c, "ig_rr", {**cur, "date": "2000-01-01"})
        b = client.get("/api/ingest/instagram/state", headers=h).json()["schools"]
    handles = [x["handle"] for x in a + b]
    assert "eduvacancy" not in handles and len(set(handles)) == 4   # 4 schools: tomorrow wraps round


def test_mac_script_reads_school_accounts_and_stops_at_a_block(monkeypatch):
    sys.path.insert(0, "instagram")
    import instaloader
    import run_instagram as ri

    def read_profile(L, handle, city, since, cache, school=None):
        if handle == "blocked_one":
            raise instaloader.exceptions.TooManyRequestsException("429 Too Many Requests")
        if handle == "gone":
            raise instaloader.exceptions.ProfileNotExistsException("no profile")
        return [{"role": "Special Educator", "title": "Special Educator", "school": school, "city": city,
                 "shortcode": "C" + handle, "handle": handle, "posted": "2026-12-01"}], 1

    monkeypatch.setattr(ri, "read_profile", read_profile)
    monkeypatch.setattr(ri, "CACHE", type("C", (), {"write_text": staticmethod(lambda s: None)})())
    waits = []
    batch = [{"handle": "one", "city": "pune", "school": "School One"}, {"handle": "gone", "city": "pune", "school": "G"},
             {"handle": "blocked_one", "city": "pune", "school": "B"}, {"handle": "never", "city": "pune", "school": "N"}]
    found, problems, blocked = ri.read_schools(None, batch, datetime.now(UTC), {}, sleep=waits.append)
    assert [f["school"] for f in found] == ["School One"] and problems == ["gone"] and blocked == "blocked_one"
    assert len(waits) == 2 and all(8 <= w <= 20 for w in waits)


def test_district_comes_only_from_state_cell():
    from app.cbse import parse_rows
    html = ('<table id="myTable"><tr><td>1</td><td>Aff. No. :130001 Sch. Code:1</td>'
            '<td>State : TELANGANA District : NIZAMABAD</td><td>Secondary Level</td>'
            '<td>Name : KV BODHAN Head/Principal Name: A B</td>'
            '<td>Address : BODHAN District : NIZAMABAD, TELANGANA - 503180 Website : https://bodhantown.kvs.ac.in</td>'
            '<td>View</td></tr></table>')
    (row,) = parse_rows(html)
    assert row["district"] == "NIZAMABAD"
    assert row["website"].startswith("https://bodhantown.kvs.ac.in")


def test_apify_never_sends_a_shared_handle_twice(fresh, monkeypatch, tmp_path):
    # Mumbai, 4 Dec: two branches shared one account and Apify rejected the whole call (duplicate directUrls)
    monkeypatch.setattr(schools, "DATA", tmp_path / "empty.csv")
    (tmp_path / "empty.csv").write_text("city,name,area,type,website\n")
    add_cbse_schools(4)
    handles = ["narayana_schools", "@Narayana_Schools/", "https://www.instagram.com/narayana_schools/", "school_3"]
    with db.engine.begin() as c:
        for i, h in enumerate(handles):
            c.execute(db.schools.update().where(db.schools.c.aff_no == f"9{i:05d}").values(instagram=h))
    monkeypatch.setenv("APIFY_TOKEN", "sekret-token-123")
    monkeypatch.setenv("APIFY_PROFILES_PER_RUN", "15")
    sent = []

    def poster(url, body, timeout):
        sent.append(body)
        return [apify_items("narayana_schools", "DAbc12345")]

    s = schools.run("pune", http=FakeWeb(), board=lambda *a: [], pause=lambda _: None, cbse_refresh=False, apify_poster=poster)
    urls = sent[0]["directUrls"]
    assert len(urls) == len(set(urls)) == 2
    assert set(urls) == {"https://www.instagram.com/narayana_schools/", "https://www.instagram.com/school_3/"}
    assert "errors" not in s["instagram"] and s["instagram"]["kept"] == 2
