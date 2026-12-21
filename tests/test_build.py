import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "builder"))
import build  # noqa: E402


class BuildTest(unittest.TestCase):

    def test_trim_keeps_only_what_the_app_reads(self):
        record = {"id": 1, "name": "Never Alone", "day": 2, "time": "19:00", "edit_url": "x", "venmo": "@me",
                  "author": "admin", "notes": "", "types": []}
        self.assertEqual(build.trim(record), {"id": 1, "name": "Never Alone", "day": 2, "time": "19:00"})

    def test_an_online_list_says_its_meetings_are_online(self):
        zoom = {"name": "The Doctor's Opinion", "location": "The Doctor's Opinion", "conference_url": "https://zoom.us/j/1"}
        self.assertEqual(build.online_only(zoom),
                         {"name": "The Doctor's Opinion", "conference_url": "https://zoom.us/j/1", "attendance_option": "online"})
        hall = {"name": "Big Book", "location": "Hall", "formatted_address": "1 Main St, Salem, OR", "latitude": 44.9}
        self.assertEqual(build.online_only(hall), hall)

    def test_contact_phones_are_dropped(self):
        record = {"name": "Never Alone", "phone": "541-555-0100", "contact_1_phone": "541-555-0199",
                  "contact_1_name": "Pat", "contact_1_email": "pat@example.com"}
        self.assertEqual(build.trim(record), {"name": "Never Alone", "phone": "541-555-0100"})

    def test_youth_meetings_are_never_listed(self):
        alanon = {"fellowship": "ALANON"}
        self.assertIsNone(build.safe({"name": "Waymart Alateen", "types": ["Y"]}, alanon))
        self.assertIsNone(build.safe({"name": "Hope Group", "types": ["Y", "S"]}, alanon))
        self.assertIsNone(build.safe({"name": "Teen Narateen Group", "types": []}, {"fellowship": "OTHER"}))
        self.assertIsNone(build.safe({"name": "Hope for Teens", "types": ["Y"]}, {"fellowship": "NARANON"}))
        # In AA lists "Y" means young people (adults), which stay; only the "with Alateen" tag goes.
        self.assertEqual(build.safe({"name": "Young & Sober", "types": ["Y", "AL", "O"]}, {"fellowship": "AA"}),
                         {"name": "Young & Sober", "types": ["Y", "O"]})

    def test_al_anon_passcodes_stay_on_al_anons_pages(self):
        record = {"name": "Message Of Hope AFG", "types": ["AL", "O", "ONL"],
                  "conference_url": "https://us06web.zoom.us/j/83244266848?pwd=DcML7qmZqSifLW0sj7x4TSgz42fuL0.1",
                  "conference_url_notes": "Meeting ID: 832 4426 6848\nPasscode: courage",
                  "conference_phone": "+16465588656,,83244266848#,,,,*775640#",
                  "notes": "Hybrid. Meeting ID 950 3846 5026 Pass code: afg123 Dial by your location. Alateen meets at the same time."}
        out = build.safe(record, {"fellowship": "ALANON"})
        self.assertEqual(out["conference_url"], "https://us06web.zoom.us/j/83244266848")
        self.assertEqual(out["conference_url_notes"], "Meeting ID: 832 4426 6848")
        self.assertEqual(out["conference_phone"], "+16465588656,,83244266848#")
        self.assertNotIn("afg123", out["notes"])
        self.assertNotIn("Alateen", out["notes"])
        self.assertEqual(out["types"], ["O", "ONL"])
        typed = build.safe({"name": "AFG", "conference_url": "https://us02web.zoom.us/j/85146909981pwd=01BWtjeb.1",
                            "conference_phone": "Phone In: (929) 205-6099 ID#:862 5769 4948 Password: 4021"},
                           {"fellowship": "ALANON"})
        self.assertEqual(typed["conference_url"], "https://us02web.zoom.us/j/85146909981")
        self.assertEqual(typed["conference_phone"], "Phone In: (929) 205-6099 ID#:862 5769 4948")

    def test_a_list_can_leave_out_meetings_another_list_supplies(self):
        brn = {"fellowship": "OTHER", "excludeTypes": ["RD", "RR", "RDO"]}
        self.assertIsNone(build.safe({"name": "RD Spokane", "types": ["RD", "O"]}, brn))
        self.assertIsNotNone(build.safe({"name": "Heart of Recovery", "types": ["HOR", "EN"]}, brn))

    def test_na_meetings_go_into_one_degree_map_squares(self):
        rows = [{"id_bigint": "1", "meeting_name": "Clean Today", "latitude": "44.05", "longitude": "-123.09",
                 "root_server_uri": "https://bmlt.example.org/main_server", "admin_notes": "x", "contact_phone_1": "555"},
                {"id_bigint": "2", "meeting_name": "Online", "latitude": "0", "longitude": "0"},
                {"id_bigint": "3", "meeting_name": "Sydney", "latitude": "-33.87", "longitude": "151.21"}]
        squares = build.na_squares(rows)
        self.assertEqual(sorted(squares), ["-34_151", "44_-124"])
        self.assertEqual(squares["44_-124"], [{"id_bigint": "1", "meeting_name": "Clean Today", "latitude": "44.05",
                                               "longitude": "-123.09",
                                               "root_server_uri": "https://bmlt.example.org/main_server"}])

    def test_copied_meetings_keep_their_own_update_date(self):
        import extra
        self.assertEqual(extra.sheet_date("2018-03-06 3:08:16"), "2018-03-06")
        self.assertEqual(extra.sheet_date("3/6/2018"), "2018-03-06")
        self.assertEqual(extra.sheet_date(""), "")
        self.assertEqual(extra.sheet_date("soon"), "")

    def test_northern_new_jersey_and_montana_directories(self):
        import extra
        nj = ("<tr>  <td class=\"day\"><b>Sunday</b></td>\n  <td class=\"time\"><b> 8:30 AM</b></td>\n"
              "  <td class=\"town\">Skillman</td>\n  <td class=\"location\">The 124 Club, 124 Montgomery Road <b>(HYBRID)</b>"
              " <a href='https://zoom.us/j/79839909472'><img src=\"../images/videochat.gif\"></a>"
              "<img src=\"../images/Wheelchair.gif\"></font></td>  <td class=\"type\"><b><font>Open Speaker Discussion"
              "<td align=\"left\"><input onClick=\"parent.location='directions.php?meetingid=3902'\"></td>\n</tr>")
        row = extra.parse_nnj_county(nj)[0]
        self.assertEqual((row["mid"], row["day"], row["time"], row["town"]), ("3902", 0, "08:30", "Skillman"))
        self.assertEqual((row["place"], row["street"], row["link"]), ("The 124 Club", "124 Montgomery Road", "https://zoom.us/j/79839909472"))
        self.assertEqual(row["types"], ["O", "SP", "D", "X"])
        mt = ("<tr> <td>644 Group(C)</td> <td>Sunday</td> <td>discussion</td> <td>8:00 pm</td> <td>510 Cook Ave</td>"
              " <td class=\"notforsmall\"> <span class=\"pretty\" title=\"Closed Meeting\"> <!-- closed --> <i class=\"check\">!</i></span> </td>"
              " <td class=\"notforsmall\"> <span class=\"pretty\" title=\"Mobility Accessible\"> <i class=\"check\">!</i></span> </td> </tr>")
        m = extra.parse_montana_city(mt, "Billings")[0]
        self.assertEqual((m["name"], m["day"], m["time"], m["street"], m["types"]), ("644 Group", 0, "20:00", "510 Cook Ave", ["C", "X"]))
        self.assertEqual(extra.public_notes("Call 406-555-1212 or a@b.org", "Side door"), "Call or Side door")

    def test_a_list_an_organization_sent_us(self):
        import json
        import tempfile
        import extra
        sent = {"source": "test", "meetings": [
            {"id": "lr-1", "name": "Kaiser Oakland", "day": 2, "time": "12:00", "timezone": "America/Los_Angeles",
             "location": "Room 4", "street": "380 W. MacArthur Blvd", "city": "Oakland", "state": "CA", "zip": "94609",
             "attendance_option": "in_person"},
            {"id": "lr-2", "name": "Lean On Me", "day": 6, "time": "08:00", "timezone": "America/Los_Angeles",
             "attendance_option": "online", "url": "https://meetings.lifering.org/meetings/1058/"},
            {"id": "lr-3", "name": "Nowhere", "day": 1, "time": "09:00", "street": "1 Lost Rd", "city": "X", "state": "CA",
             "attendance_option": "in_person"}]}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sent.json"
            path.write_text(json.dumps(sent), encoding="utf-8")
            cache = {extra.address_key("380 W. MacArthur Blvd", "Oakland", "CA", "94609"): [37.82, -122.26],
                     extra.address_key("1 Lost Rd", "X", "CA", ""): []}  # looked up before, not found
            out = extra.read_file({"file": str(path)}, None, cache, "test")
        self.assertEqual([m["id"] for m in out], ["lr-1", "lr-2"])  # an address with no map point and no link is left out
        self.assertEqual(out[0]["formatted_address"], "380 W. MacArthur Blvd, Oakland, CA 94609")
        self.assertEqual((out[0]["latitude"], out[0]["longitude"]), (37.82, -122.26))
        self.assertNotIn("street", out[0])
        self.assertEqual(out[1]["attendance_option"], "online")

    def test_restricted_lists_need_a_key(self):
        evi = {"id": "aa-eviaa", "kind": "TSML", "url": "https://www.eviaa.org/wp-admin/admin-ajax.php?action=meetings",
               "restricted": True}
        self.assertFalse(build.wanted(evi, {}))
        self.assertTrue(build.wanted(evi, {"aa-eviaa": "abc"}))
        self.assertTrue(build.request_url(evi, {"aa-eviaa": "abc"}).endswith("action=meetings&key=abc"))

    def test_a_watched_page_is_cut_to_its_meeting_list(self):
        page = ("<html><script>var n = 123;</script><p>Menu</p><h1>In Person Meetings</h1>"
                "<p>JESCO &amp; friends &ndash; Wednesdays at 12pm</p><p>Thank You For Visiting</p><p>Users: 425441</p>")
        self.assertEqual(build.watched_text(page, "In Person Meetings", "Thank You"),
                         "In Person Meetings JESCO & friends – Wednesdays at 12pm ")
        self.assertIsNone(build.watched_text(page, "Online Meetings", "Thank You"))

    def test_only_feeds_are_fetched(self):
        self.assertFalse(build.wanted({"id": "na", "kind": "BMLT_NEARBY", "url": "https://x"}, {}))
        self.assertFalse(build.wanted({"id": "link", "kind": "LINK"}, {}))
        self.assertTrue(build.wanted({"id": "refuge", "kind": "TSML", "url": "https://x"}, {}))

    def test_keys_secret_format(self):
        self.assertEqual(build.parse_keys("aa-eviaa=abc; aa-pdx = def ;junk"), {"aa-eviaa": "abc", "aa-pdx": "def"})
        self.assertEqual(build.parse_keys(None), {})

    def test_hand_written_sources_win(self):
        sources = build.load_sources()
        ids = [s["id"] for s in sources]
        self.assertEqual(len(ids), len(set(ids)))
        keys = [build.feed_key(s["url"]) for s in sources if s.get("url") and s["kind"] == "TSML"]
        self.assertEqual(len(keys), len(set(keys)), "the same feed is listed twice")

    def test_a_group_that_asked_not_to_be_listed_is_only_linked(self):
        """Each domain in do_not_list.json keeps a dated link, and nothing else from it is read."""
        blocked = json.loads((Path(build.ROOT) / "sources/do_not_list.json").read_text(encoding="utf-8"))
        manual = json.loads((Path(build.ROOT) / "sources/sources.json").read_text(encoding="utf-8"))
        for d in blocked:
            links = [s for s in manual if d["domain"] in (s.get("website") or "") and s.get("askedNotToList")]
            self.assertTrue(links, f"{d['domain']} needs a link marked askedNotToList")
            self.assertTrue(all(s["kind"] == "LINK" for s in links))
        hosts = {d["domain"] for d in blocked}
        for s in build.web_sources():
            if s["kind"] != "LINK":
                self.assertFalse(any(h in (s.get("url") or "") for h in hosts), s["id"])
        for s in manual:
            if s.get("askedNotToList"):
                self.assertRegex(s["askedNotToList"], r"^\d{4}-\d{2}-\d{2}$")
        # An emptied copy (for older apps) is never also a list that's still read.
        read = {s["id"] for s in build.web_sources() if s["kind"] != "LINK"}
        for d in blocked:
            self.assertFalse(read & set(d.get("emptyFeeds", [])), d["domain"])
        # Nor is its public page still copied (copies are read from the mirror, so the url check above misses them).
        copies = json.loads((Path(build.ROOT) / "sources/copy_sources.json").read_text(encoding="utf-8"))
        for s in copies:
            self.assertFalse(any(h in (s.get("website") or "") + (s.get("page") or "") for h in hosts), s["id"])

    def test_no_keys_in_the_repo(self):
        text = "".join(p.read_text(encoding="utf-8") for p in (Path(build.ROOT) / "sources").glob("*.json"))
        self.assertNotIn("key=", text)


class DueTest(unittest.TestCase):

    def test_weekly_copies_wait_for_their_weekday(self):
        import datetime as dt

        def copied(day, hour=12):  # a copy made on that day of October 2026, at that hour UTC
            return {"status": "ok", "fetchedAt": dt.datetime(2026, 10, day, hour, tzinfo=dt.timezone.utc).isoformat()}

        sunday, monday, tuesday = dt.date(2026, 10, 18), dt.date(2026, 10, 19), dt.date(2026, 10, 20)
        weekly = {"refreshDays": 7, "weekday": 0}  # Mondays
        self.assertTrue(build.due(weekly, copied(12), monday))
        # Last Monday's run started at 8 pm and this one in the morning: still due (it used to wait a week).
        self.assertTrue(build.due(weekly, copied(12, 20), monday))
        self.assertFalse(build.due(weekly, copied(19, 9), monday))  # already read this morning
        self.assertFalse(build.due(weekly, copied(12), sunday))  # waits for its Monday
        self.assertFalse(build.due(weekly, copied(19), tuesday))
        self.assertTrue(build.due(weekly, copied(12), tuesday))  # Monday's run was missed: read the next day
        self.assertTrue(build.due(weekly, copied(14), monday))  # first copied midweek: back on Mondays
        self.assertTrue(build.due(weekly, {}, tuesday))  # never copied yet
        self.assertTrue(build.due(weekly, {"status": "previous", "fetchedAt": copied(19)["fetchedAt"]}, tuesday))
        now = dt.datetime.now(dt.timezone.utc)
        two_days = {"status": "ok", "fetchedAt": (now - dt.timedelta(days=2)).isoformat()}
        self.assertTrue(build.due({"refreshDays": 1}, two_days))
        self.assertFalse(build.due({"refreshDays": 7}, two_days))


class PublicPageTest(unittest.TestCase):

    ROW = ('<tr><td class="time"><span>Monday</span><span>6:30 am</span></td>'
           '<td class="name"><a href="https://x.org/meetings/early-birds/">Early Birds</a> <small>Women</small></td>'
           '<td class="location"><div class="location-name">First Church</div></td>'
           # Newer versions of the plugin break the cell across lines.
           '<td class="address notranslate"\n                    data-sort="{key}">\n    12 Main St    </td>'
           '<td class="region">Salt Lake City</td><td class="types">Open, Discussion</td></tr>')

    def test_state_and_zip_come_from_the_sort_key_in_both_formats(self):
        import extra
        for key in ("12-main-st-salt-lake-city-ut-84101-usa", "12-main-st-salt-lake-city-ut-84101-usa-1-06:30"):
            meetings, addresses = extra.parse_tsml_page(self.ROW.format(key=key), {})
            m = meetings[0]
            self.assertEqual(m["name"], "Early Birds")
            self.assertEqual(m["formatted_address"], "12 Main St, Salt Lake City, UT 84101")
            self.assertEqual(m["_state"], "UT")
            self.assertEqual(m["types"], ["O", "D"])
            self.assertIn("12 main st|salt lake city|ut|84101", addresses)
        self.assertEqual(extra.timezone_for("UT", 40.76, -111.89), "America/Denver")


if __name__ == "__main__":
    unittest.main()


class ReportsTest(unittest.TestCase):
    """A meeting someone found not meeting carries a dated note until its listing changes or it expires."""

    def setUp(self):
        import tempfile
        import reports
        self.reports = reports
        self.dir = Path(tempfile.mkdtemp())
        self.meeting = {"id": "back-to-basics", "name": "Back to Basics", "day": 2, "time": "18:00",
                        "location": "Club", "types": ["O", "B"], "updated": "2026-12-05"}
        self.other = {"id": "other", "name": "Other", "day": 2, "time": "19:00"}
        self.write([self.meeting, self.other])
        self.entry = reports.new_report(self.meeting, "aa-x", "2026-12-08", "On hold for now.", reported="2026-12-09")

    def write(self, data):
        (self.dir / "aa-x.json").write_text(json.dumps(data), encoding="utf-8")

    def read(self):
        return json.loads((self.dir / "aa-x.json").read_text(encoding="utf-8"))

    def test_a_report_is_attached_to_its_meeting_only(self):
        import datetime as dt
        status = self.reports.apply(self.dir, [self.entry], dt.date(2026, 12, 9))
        first, second = self.read()
        self.assertEqual(first["report"], {"date": "2026-12-08", "reported": "2026-12-09", "note": "On hold for now."})
        self.assertNotIn("report", second)
        self.assertEqual(status, {"aa-x:back-to-basics:2026-12-08": "shown"})

    def test_it_comes_off_when_the_listing_changes(self):
        import datetime as dt
        self.write([dict(self.meeting, notes="On hold until February", report={"date": "2026-12-08"}), self.other])
        status = self.reports.apply(self.dir, [self.entry], dt.date(2026, 12, 20))
        self.assertNotIn("report", self.read()[0])
        self.assertEqual(status["aa-x:back-to-basics:2026-12-08"], "listing changed")

    def test_a_new_copy_date_or_type_order_is_not_a_change(self):
        import datetime as dt
        self.write([dict(self.meeting, updated="2026-12-12", types=["B", "O"])])
        self.reports.apply(self.dir, [self.entry], dt.date(2026, 12, 12))
        self.assertIn("report", self.read()[0])

    def test_it_expires_after_four_weeks(self):
        import datetime as dt
        self.assertEqual(self.entry["expires"], "2027-01-05")
        self.write([dict(self.meeting, report={"date": "2026-12-08"})])
        status = self.reports.apply(self.dir, [self.entry], dt.date(2027, 1, 6))
        self.assertNotIn("report", self.read()[0])
        self.assertEqual(status["aa-x:back-to-basics:2026-12-08"], "expired")

    def test_the_reports_file_is_well_formed(self):
        told = json.loads((Path(build.ROOT) / "sources/meeting_reports.json").read_text(encoding="utf-8"))
        ids = [self.reports.report_id(r) for r in told]
        self.assertEqual(len(ids), len(set(ids)))
        for r in told:
            for k in ("source", "meeting", "name", "date", "reported", "expires", "fingerprint"):
                self.assertTrue(r.get(k), f"{k} missing in {r}")
            for k in ("date", "reported", "expires"):
                self.assertRegex(r[k], r"^\d{4}-\d{2}-\d{2}$")
            self.assertLessEqual(r["date"], r["reported"])
            self.assertLessEqual(len(r.get("note", "")), 120, "keep notes short and about the meeting")
