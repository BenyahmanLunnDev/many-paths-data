import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "builder"))
import events  # noqa: E402

SOURCE = {"id": "aa-example-org", "name": "Example Intergroup", "fellowship": "AA", "area": "Example, CA",
          "centerLat": 38.5, "centerLng": -121.5, "url": "https://www.example.org/wp-admin/admin-ajax.php?action=meetings"}


def tribe(title, **kw):
    e = {"id": 7, "title": title, "status": "publish", "start_date": "2026-12-24 18:00:00",
         "end_date": "2026-12-25 18:00:00", "utc_start_date": "2026-12-25 02:00:00",
         "utc_end_date": "2026-12-26 02:00:00", "timezone": "America/Los_Angeles",
         "url": "https://www.example.org/event/x/", "description": "",
         "venue": {"venue": "Alano Club", "address": "1 Main St", "city": "Example", "stateprovince": "CA",
                   "zip": "95814"},
         "organizer": [{"organizer": "Pat", "phone": "916-555-0100", "email": "pat@example.org"}]}
    e.update(kw)
    return e


class EventsTest(unittest.TestCase):

    def test_holiday_gatherings_are_kept(self):
        for title in ("Christmas Alkathon", "New Year's Eve Dance", "Holiday Alcathon – Kennett Square",
                      "2026 Holiday Share-a-thon", "CIAYPAA NEW YEARS EVE ALCHOTHON", "Christmas Alcothon", "NYE Party"):
            self.assertTrue(events.is_holiday_event(title, (12, 20)), title)

    def test_a_potluck_or_party_counts_only_on_the_holidays(self):
        self.assertTrue(events.is_holiday_event("Came To Believe Potluck Dinner", (12, 31)))
        self.assertTrue(events.is_holiday_event("Short & Sweet Breakfast", (12, 25)))
        self.assertFalse(events.is_holiday_event("Short & Sweet Breakfast", (12, 26)))
        self.assertFalse(events.is_holiday_event("Portage Open AA Speaker Meeting & Potluck Dinner", (12, 26)))

    def test_closings_and_service_business_are_not_events(self):
        for title in ("Christmas Eve Closings", "OFFICE CLOSED FOR XMAS", "Sunset Room Holiday Hours",
                      "Central Office Open", "Monthly Accessibilities Standing Committee Meeting",
                      "Fox Hall Group Weekly Speaker Meeting", "Dist. #6 G.S.R. Meeting"):
            self.assertFalse(events.is_holiday_event(title), title)

    def test_an_event_keeps_no_contacts(self):
        e = events.from_tribe(tribe("Christmas Alkathon",
                                    description="<p>Christmas Alkathon</p><p>Call Pat at (916) 555-0100 or "
                                                "pat@example.org. Meetings every hour.</p>"), "example.org", SOURCE)
        self.assertNotIn("organizer", e)
        self.assertNotIn("555", e["about"])
        self.assertNotIn("@", e["about"])
        self.assertIn("Meetings every hour", e["about"])
        z = events.from_tribe(tribe("Christmas Alkathon", description="Zoom https://zoom.us/j/123?pwd=abc Passcode: 9876 "
                                    "Loading... Taking too long? Reload document | Open in new tab Download"),
                              "example.org", SOURCE)
        self.assertNotIn("9876", z["about"])
        self.assertNotIn("abc", z["about"])
        self.assertNotIn("Loading", z["about"])
        self.assertIn("zoom.us/j/123", z["about"])
        card = events.plain("Christmas Eve Breakfast Poster December 24 @ 7:00 am Organizer Pat Smith Phone: Website: "
                            "Email: Venue Glenmore Inn 1000 Glenmore Ct + Google Map")
        self.assertNotIn("Pat", card)
        self.assertIn("Venue Glenmore Inn", card)
        named = events.from_tribe(tribe("Christmas Alkathon", description="<img alt=''>EYFChristmasAlcathonDec2026"),
                                  "example.org", SOURCE)
        self.assertIsNone(named["about"])
        self.assertEqual(e["address"], "1 Main St, Example, CA 95814")
        self.assertEqual(e["start"], "2026-12-24T18:00")
        self.assertEqual(e["endUtc"], "2026-12-26T02:00:00Z")
        self.assertEqual(e["sourceId"], "aa-example-org")

    def test_hidden_or_ordinary_events_are_skipped(self):
        self.assertIsNone(events.from_tribe(tribe("Christmas Alkathon", hide_from_listings=True), "example.org", SOURCE))
        self.assertIsNone(events.from_tribe(tribe("Weekly Big Book Study"), "example.org", SOURCE))

    def test_the_holiday_window(self):
        self.assertEqual(events.window(dt.date(2026, 12, 21)), (dt.date(2026, 12, 20), dt.date(2027, 1, 2)))
        self.assertEqual(events.window(dt.date(2027, 1, 1)), (dt.date(2026, 12, 20), dt.date(2027, 1, 2)))
        self.assertEqual(events.window(dt.date(2026, 12, 12)), (dt.date(2026, 12, 20), dt.date(2027, 1, 2)))
        self.assertIsNone(events.window(dt.date(2027, 1, 3)))
        self.assertIsNone(events.window(dt.date(2026, 11, 30)))

    def test_outside_the_window_nothing_is_read(self):
        def fail(*a, **k):
            raise AssertionError("no calendar should be read")
        doc, status = events.build([SOURCE], set(), [], {}, "ua", fail, today=dt.date(2026, 3, 1))
        self.assertEqual(doc["events"], [])
        self.assertIsNone(doc["window"])

    def test_a_list_that_asked_not_to_be_listed_is_not_read(self):
        self.assertEqual(events.calendar_hosts([SOURCE], {"example.org"}), [])
        self.assertEqual(len(events.calendar_hosts([SOURCE, dict(SOURCE, id="b")], set())), 1)

    def test_build_reads_places_and_dedupes(self):
        pages = {"events": [tribe("Christmas Alkathon"), tribe("Christmas  Alkathon", id=8),
                            tribe("Office closed"), tribe("New Year's Eve Party", venue={})],
                 "total_pages": 1}
        cache = {"1 main st|example|ca|95814": [38.58, -121.49]}
        doc, status = events.build([SOURCE], set(), [], cache, "ua", lambda url, timeout: pages,
                                   today=dt.date(2026, 12, 21),
                                   now_utc=dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc), workers=1)
        titles = [e["title"] for e in doc["events"]]
        self.assertEqual(titles, ["Christmas Alkathon", "New Year's Eve Party"])
        first, second = doc["events"]
        self.assertEqual((first["latitude"], first["longitude"]), (38.58, -121.49))
        self.assertTrue(second["approximate"])  # no address: shown by the list's area
        self.assertEqual(second["area"], "Example, CA")
        self.assertNotIn("_geo", second)
        self.assertEqual(status["calendars"], 1)
        self.assertEqual(len(doc["reminders"]), 2)

    def test_a_hand_entered_event_gets_its_utc_times(self):
        e = events.hand_entered({"id": "eugene-1", "title": "Christmas Alkathon", "start": "2026-12-24T18:00",
                                 "end": "2026-12-25T18:00", "timezone": "America/Los_Angeles"})
        self.assertEqual(e["startUtc"], "2026-12-25T02:00:00Z")
        self.assertEqual(e["endUtc"], "2026-12-26T02:00:00Z")
        doc, _ = events.build([], set(), [e], {}, "ua", lambda *a, **k: {}, today=dt.date(2026, 12, 21),
                              now_utc=dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc), workers=1)
        self.assertEqual([x["id"] for x in doc["events"]], ["eugene-1"])

    def test_a_website_clock_set_to_plain_utc_gets_the_places_own_zone(self):
        """Lane County NA and Wyoming AA run on "UTC+0": 6 PM on the page came out as 10 AM."""
        utc = dict(timezone="UTC+0", utc_start_date="2026-12-24 18:00:00", utc_end_date="2026-12-25 18:00:00")
        e = events.from_tribe(tribe("Christmas Alkathon", **utc), "example.org", SOURCE)
        self.assertEqual((e["timezone"], e["startUtc"]), ("America/Los_Angeles", "2026-12-25T02:00:00Z"))
        self.assertEqual(e["start"], "2026-12-24T18:00")
        by_name = events.from_tribe(tribe("Christmas Alkathon", venue={"stateprovince": "Oklahoma"},
                                          **dict(utc, timezone="UTC-5")), "example.org", SOURCE)
        self.assertEqual((by_name["timezone"], by_name["startUtc"]), ("America/Chicago", "2026-12-25T00:00:00Z"))
        by_area = events.from_tribe(tribe("Christmas Alkathon", venue={}, **utc), "example.org",
                                    dict(SOURCE, area="Tulsa, OK"))
        self.assertEqual(by_area["timezone"], "America/Chicago")
        fine = events.from_tribe(tribe("Christmas Alkathon"), "example.org", SOURCE)
        self.assertEqual((fine["timezone"], fine["startUtc"]), ("America/Los_Angeles", "2026-12-25T02:00:00Z"))

    def test_alberta_shows_the_right_hour_on_an_older_phone(self):
        e = events.from_tribe(tribe("Christmas Alkathon", timezone="America/Edmonton", start_date="2026-12-24 07:00:00",
                                    utc_start_date="2026-12-24 13:00:00"), "example.org", SOURCE)
        self.assertEqual((e["timezone"], e["startUtc"]), ("America/Regina", "2026-12-24T13:00:00Z"))

    def test_a_named_contact_is_left_out(self):
        for text, gone, kept in (
                ("Potluck at noon. Contact Hippie Pat with questions or to volunteer: .", "Pat", "Potluck at noon"),
                ("Where: Trinity Church Bring: A snack Contact: Pat M., Events", "Pat", "A snack"),
                ("We need side dishes! Contact Pat – UU Church, 152 Pearl St", "Pat", "152 Pearl St")):
            about = events.plain(text)
            self.assertNotIn(gone, about)
            self.assertIn(kept, about)
        self.assertNotIn("Pat", events.plain("Potluck Dinner: 6 PM Questions Pat Flyer"))
        self.assertIn("call the club", events.plain("Please call the club first"))

    def test_a_flyers_file_name_is_not_a_description(self):
        for about in ("Flyer", "flyer 2026f", "@ Screenshot", "Services Overview", "Dec 2026", "|", "@",
                      "Example Christmas Alkathon", "WBAC New Years Eve 2027 pdf", "Smokin Sobriety Thanksgiving Alcathon"):
            e = events.from_tribe(tribe("WBAC Example Christmas Alkathon", description=about), "example.org", SOURCE)
            self.assertIsNone(e["about"], about)
        for about in ("Food and meetings all day", "12/24/2026 12pm – 10:30pm Potluck", "begins at 7:30 AM ends at 7 PM"):
            e = events.from_tribe(tribe("Christmas Alkathon", description=about), "example.org", SOURCE)
            self.assertEqual(e["about"], about)

    def test_one_gathering_on_two_websites_is_listed_once(self):
        def at(host, n, title, start="2026-12-31T18:00", end="2027-01-01T12:00", lat=39.24, **kw):
            return dict({"id": f"{host}/{n}", "title": title, "start": start, "end": end, "latitude": lat,
                         "longitude": -94.44, "about": None}, **kw)
        a = at("a.org", 1, "Liberty Group 2026 New Year’s Eve Alcathon")
        b = at("b.org", 1, "The Liberty Group 2026 NYE Alcathon", about="Bring a dish.")
        self.assertEqual(events.merge([a, b]), [b])
        same_site = at("a.org", 2, "Liberty Group presents a New Year's Eve Alkathon")
        self.assertEqual(events.merge([a, same_site]), [a])
        self.assertEqual(len(events.merge([
            at("a.org", 4, "District 4 hosts 4th Annual Alkathon December 24th to 25th"),
            at("a.org", 5, "District 4 presents their 4th Annual Christmas Alkathon")])), 1)
        self.assertEqual(len(events.merge([a, at("a.org", 3, "Sunrise Yoga")])), 2)       # another event, same room
        self.assertEqual(len(events.merge([a, at("b.org", 2, b["title"], lat=39.4)])), 2)  # another place
        whole = at("c.org", 1, "Marathon Dec 31", start="2026-12-31T00:00", end="2026-12-31T23:59", about="Long text here")
        self.assertEqual(events.merge([whole, a]), [a])
        vague = [dict(a, approximate=True), dict(b, approximate=True)]
        self.assertEqual(len(events.merge(vague)), 2)  # only the area is known, so they can't be compared

    def test_places(self):
        base = {"online": None, "about": None, "place": None, "address": None, "_area": (53.5, -113.9, "Alberta", 300)}
        ca = ("4440 Gateway Blvd", "Edmonton", "Alberta", "T6H 5C2")
        self.assertTrue(events.in_canada(ca))
        self.assertFalse(events.in_canada(("1 Main St", "Example", "CA", "95814")))
        cache = {events.spot_key(ca): [53.48, -113.49], "9 nowhere rd|example|ct|": []}
        found, unknown, online = events.place([
            dict(base, title="Breakfast", _geo=ca),
            dict(base, title="Alkathon", place="Fire House", address="9 Nowhere Rd, Example, CT", about="Food.",
                 _geo=("9 Nowhere Rd", "Example", "CT", "")),
            dict(base, title="New Year's Eve Online Alkathon", _geo=None)], cache, "ua")
        self.assertEqual((found["latitude"], found.get("approximate")), (53.48, None))
        self.assertTrue(unknown["approximate"])
        self.assertEqual(unknown["about"], "Fire House, 9 Nowhere Rd, Example, CT. Food.")
        self.assertNotIn("latitude", online)  # no place to go to, so it isn't put on anyone's map

    def test_a_hand_entered_event_replaces_the_calendars_own(self):
        pages = {"events": [tribe("No Addict Alone"), tribe("Christmas Alkathon", id=8, url="https://www.example.org/event/y/")],
                 "total_pages": 1}
        mine = {"id": "mine", "title": "No Addict Alone: Christmas Eve", "start": "2026-12-24T18:00", "end": "2026-12-24T22:00",
                "url": "https://www.example.org/event/x/", "latitude": 1, "longitude": 1}
        asked = []
        def get(url, timeout):
            asked.append(url)
            return pages
        doc, _ = events.build([], {"asked-not-to.org"}, [mine], {"1 main st|example|ca|95814": [2, 2]}, "ua", get,
                              today=dt.date(2026, 12, 21), now_utc=dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc),
                              workers=1, more=[dict(SOURCE, host="www.example.org"), {"host": "www.asked-not-to.org"}])
        self.assertEqual(sorted(e["id"] for e in doc["events"]), ["example.org/8", "mine"])
        self.assertEqual(len(asked), 1)

    def test_a_website_that_does_not_answer_keeps_its_last_events(self):
        """On Dec 22, 2026 Vermont's site missed one run and its 12 events were gone for the day."""
        def down(url, timeout):
            raise OSError("timed out")
        last = [{"id": "example.org/1", "title": "Christmas Alkathon", "start": "2026-12-24T18:00", "startUtc": "2026-12-25T02:00:00Z",
                 "endUtc": "2026-12-26T02:00:00Z", "url": "https://www.example.org/event/x/"},
                {"id": "example.org/2", "title": "Over already", "startUtc": "2026-12-20T02:00:00Z", "endUtc": "2026-12-20T05:00:00Z"},
                {"id": "asked-not-to.org/1", "title": "Christmas Alkathon", "startUtc": "2026-12-25T02:00:00Z"},
                {"id": "mine", "title": "Entered by hand, since removed", "startUtc": "2026-12-25T02:00:00Z", "handEntered": True}]
        def run(get, **kw):
            return events.build([SOURCE], {"asked-not-to.org"}, [], {"1 main st|example|ca|95814": [2, 2]}, "ua", get,
                                today=dt.date(2026, 12, 22), now_utc=dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc),
                                workers=1, previous=last, **kw)
        doc, status = run(down)
        self.assertEqual([e["id"] for e in doc["events"]], ["example.org/1"])
        self.assertEqual(status["kept"], 2)
        doc, status = run(lambda url, timeout: {"events": [], "total_pages": 1})  # it answered: that one was taken down
        self.assertEqual(doc["events"], [])

    def test_the_backup_events_are_only_from_lists_still_shown(self):
        import json
        root = Path(__file__).resolve().parent.parent / "sources"
        blocked = {d["domain"] for d in json.loads((root / "do_not_list.json").read_text(encoding="utf-8"))}
        for e in json.loads((root / "events_backup.json").read_text(encoding="utf-8")):
            self.assertNotIn(e["id"].split("/")[0], blocked)
            self.assertTrue(e["startUtc"] and e["latitude"] and e["longitude"], e["id"])

    def test_the_hand_entered_events_are_complete(self):
        import json
        root = Path(__file__).resolve().parent.parent
        for e in json.loads((root / "sources/curated_events.json").read_text(encoding="utf-8")):
            for field in ("id", "title", "start", "timezone", "address", "latitude", "longitude", "url", "source"):
                self.assertTrue(e.get(field), f"{e.get('id')}: {field}")
            self.assertNotRegex(e.get("about") or "", r"\d{3}[-. ]\d{4}")  # no phone numbers

    def test_ended_events_are_dropped(self):
        pages = {"events": [tribe("Christmas Alkathon")], "total_pages": 1}
        doc, _ = events.build([SOURCE], set(), [], {"1 main st|example|ca|95814": [1, 2]}, "ua",
                              lambda url, timeout: pages, today=dt.date(2026, 12, 27),
                              now_utc=dt.datetime(2026, 12, 27, tzinfo=dt.timezone.utc), workers=1)
        self.assertEqual(doc["events"], [])


if __name__ == "__main__":
    unittest.main()
