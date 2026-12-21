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

    def test_ended_events_are_dropped(self):
        pages = {"events": [tribe("Christmas Alkathon")], "total_pages": 1}
        doc, _ = events.build([SOURCE], set(), [], {"1 main st|example|ca|95814": [1, 2]}, "ua",
                              lambda url, timeout: pages, today=dt.date(2026, 12, 27),
                              now_utc=dt.datetime(2026, 12, 27, tzinfo=dt.timezone.utc), workers=1)
        self.assertEqual(doc["events"], [])


if __name__ == "__main__":
    unittest.main()
