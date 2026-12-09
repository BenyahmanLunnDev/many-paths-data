"""
Meetings someone went to and found not meeting, as told to Many Paths (sources/meeting_reports.json).

Each report is attached to its meeting in the published list as "report" ({"date", "reported",
"note"}), so the apps and the website can say "Reported not meeting" with the date and ask people
to check before going. A report never hides or removes a meeting, because one visit can be a
one-off (a holiday, a room mix-up). It comes off by itself when:

  - the list's owner changes the listing (its name, day, time, place, notes or types), which
    usually means they have heard and updated it, or the meeting leaves the list;
  - it expires, four weeks after the date by default.

Reports are added with tools/report_meeting.py, which records what the listing said that day.
"""
import datetime as dt
import hashlib
import json
from pathlib import Path

# What a listing says that matters to someone going: a change to any of these ends a report.
FIELDS = ("name", "day", "time", "end_time", "location", "formatted_address", "notes",
          "location_notes", "attendance_option", "types")
DEFAULT_DAYS = 28


def fingerprint(record):
    """A short hash of what the listing says, so a report can tell when the listing changed."""
    pick = {k: record.get(k) for k in FIELDS}
    if isinstance(pick["types"], list):
        pick["types"] = sorted(str(t) for t in pick["types"])
    return hashlib.sha1(json.dumps(pick, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]


def report_id(r):
    return f"{r['source']}:{r['meeting']}:{r['date']}"


def matches(record, meeting):
    return isinstance(record, dict) and meeting in (str(record.get("id")), str(record.get("slug")))


def apply(feeds_dir, reports, today=None):
    """Takes yesterday's reports off every list, then attaches today's.

    Returns {report id: "shown" | "listing changed" | "not in the list" | "expired" | "no list"}.
    """
    today = (today or dt.date.today()).isoformat()
    feeds_dir = Path(feeds_dir)
    status, live = {}, {}
    for r in reports:
        if r["expires"] < today:
            status[report_id(r)] = "expired"
        else:
            live.setdefault(r["source"], []).append(r)
            status[report_id(r)] = "no list"
    for path in sorted(feeds_dir.glob("*.json")):
        text = path.read_text(encoding="utf-8")
        mine = live.get(path.stem, [])
        if not mine and '"report"' not in text:
            continue
        data = json.loads(text)
        if not isinstance(data, list):
            continue
        for record in data:
            if isinstance(record, dict):
                record.pop("report", None)
        for r in mine:
            found = [rec for rec in data if matches(rec, r["meeting"])]
            same = [rec for rec in found if fingerprint(rec) == r["fingerprint"]]
            for rec in same:
                rec["report"] = {k: r[k] for k in ("date", "reported", "note") if r.get(k)}
            status[report_id(r)] = "shown" if same else "listing changed" if found else "not in the list"
        path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return status


def new_report(record, source, date, note=None, reported=None, days=DEFAULT_DAYS):
    """The entry tools/report_meeting.py adds to sources/meeting_reports.json."""
    when = dt.date.fromisoformat(date)
    entry = {
        "source": source,
        "meeting": str(record.get("id") or record.get("slug")),
        "name": record.get("name"),
        "date": date,
        "reported": reported or dt.date.today().isoformat(),
        "expires": (when + dt.timedelta(days=days)).isoformat(),
        "fingerprint": fingerprint(record),
    }
    if note:
        entry["note"] = note
    return entry
