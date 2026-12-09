"""
Records that someone went to a meeting and found it not meeting (sources/meeting_reports.json).

Reads the meeting from today's published list, so the report remembers what the listing said
then: when the list's owner changes the listing, the note comes off by itself (builder/reports.py).

    python tools/report_meeting.py aa-eviaa-public jesco-back-to-basics --date 2026-12-08 \
        --note "People there said it's on hold for now."
    python tools/report_meeting.py aa-eviaa-public jesco-back-to-basics --find   # show matches only

Keep notes short and about the meeting, never about a person (no names, no health).
"""
import argparse
import datetime as dt
import json
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "builder"))
import build  # noqa: E402
import reports  # noqa: E402

FILE = ROOT / "sources/meeting_reports.json"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", help="list id, as in v1/feeds/<id>.json")
    ap.add_argument("meeting", help="the meeting's id or slug in that list (or words from its name, with --find)")
    ap.add_argument("--date", help="the day it didn't meet, YYYY-MM-DD")
    ap.add_argument("--note", help="what people there said, about the meeting only")
    ap.add_argument("--days", type=int, default=reports.DEFAULT_DAYS, help="how long the note stays at most")
    ap.add_argument("--find", action="store_true", help="only list meetings whose id or name matches")
    args = ap.parse_args()

    data = build.get_json(build.PAGES + f"v1/feeds/{urllib.parse.quote(args.source)}.json")
    if args.find:
        words = args.meeting.lower()
        for rec in data:
            if words in f"{rec.get('id')} {rec.get('slug')} {rec.get('name')}".lower():
                print(rec.get("id"), "|", rec.get("name"), "|", rec.get("day"), rec.get("time"), "|", rec.get("location"))
        return
    found = [rec for rec in data if reports.matches(rec, args.meeting)]
    if len(found) != 1:
        sys.exit(f"{len(found)} meetings have the id {args.meeting!r} in {args.source}; try --find")
    if not args.date:
        sys.exit("--date is required")
    dt.date.fromisoformat(args.date)
    told = json.loads(FILE.read_text(encoding="utf-8"))
    entry = reports.new_report(found[0], args.source, args.date, args.note, days=args.days)
    if any(reports.report_id(r) == reports.report_id(entry) for r in told):
        sys.exit("already reported")
    told.append(entry)
    FILE.write_text(json.dumps(told, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(entry, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
