"""
Daily build of the Many Paths meeting data.

Reads every open meeting list named in sources/, trims each to the fields the app uses,
and writes a static site that GitHub Pages serves:

    v1/feeds/<source id>.json   one list, trimmed
    v1/manifest.json            what was fetched, when, and what failed
    v1/curated_meetings.json    hand-entered groups (Restored Connections, ...)
                                (a meeting someone found not meeting carries a dated "report"; see reports.py)
    v1/helplines.json, v1/aa_helplines.json
    v1/sources.json, v1/places.json  what the web version reads to pick lists and find towns
    v1/events.json              holiday events from list owners' public calendars (see events.py)
    v1/na/index.json, v1/na/<lat>_<lng>.json  NA meetings in one-degree map squares, from the
                                BMLT aggregator's daily export (the apps load the squares near them)
    index.html                  a readable status page

Restricted lists are never fetched unless the group gave this project a sharing key,
supplied through the SOURCE_KEYS secret ("id=key;id2=key2"). A list that fails today
falls back to the copy published yesterday, so a site being down never empties the app.

    python builder/build.py --out site --status status/latest.json
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import gzip
import hashlib
import math
import html
import json
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import events
import extra
import places
import reports

ROOT = Path(__file__).resolve().parent.parent
PAGES = os.environ.get("PAGES_BASE", "https://benyahmanlunndev.github.io/many-paths-data/")
# Says who's asking and where to read about it. (Some hosts refuse anything containing "compatible;".)
UA = "Mozilla/5.0 ManyPaths/1.0 (daily meeting-list copy; +https://manypathsmeetings.com/for-list-owners/)"

# Fields the app reads from a Meeting Guide (12 Step Meeting List) record. Everything
# else (edit links, authors, payment handles, feedback emails, and the "contact" names, emails
# and phones, which are often a member's own) is dropped. feedback_url is the list owner's own
# correction form, so people can report a change straight to them.
KEEP = {
    "id", "slug", "name", "day", "time", "end_time", "types", "attendance_option", "approximate",
    "latitude", "longitude", "formatted_address", "location", "location_notes", "notes", "timezone",
    "conference_url", "conference_url_notes", "conference_phone", "phone", "url",
    "updated", "fellowship", "skip", "until", "feedback_url",
}

# Meetings for young people from family programs (Alateen and the like) are never listed.
YOUTH_NAME = re.compile(r"\b(?:ala-?teen|nara-?teen|coda-?teen|gam-?a-?teen)s?\b", re.I)
# Al-Anon asks that online meeting passcodes not be passed around: they stay on Al-Anon's own pages.
# Family groups (Al-Anon, Nar-Anon) mark their teen meetings "Y" and get the same care.
FAMILY = {"ALANON", "NARANON"}
PASSCODE = re.compile(r"\b(?:pass\s*-?\s*code|pass\s*word|pwd)\b\s*(?:is\b)?\s*[:=#-]?\s*[^\s,;|]+", re.I)

BMLT_FIELDS = (
    "id_bigint,meeting_name,weekday_tinyint,start_time,duration_time,time_zone,formats,venue_type,"
    "location_text,location_info,location_street,location_municipality,location_province,"
    "location_postal_code_1,latitude,longitude,comments,virtual_meeting_link,"
    "virtual_meeting_additional_info,phone_meeting_number,lang_enum"
)


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def get_json(url, timeout=90):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json, */*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def get_bytes(url, timeout=120):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_text(url, timeout=90):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,text/csv,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def age_days(iso):
    try:
        return (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(iso)).total_seconds() / 86400
    except (TypeError, ValueError):
        return 1e9


FORCE = False  # --force: re-read pages and sheets even if the last copy is recent


def due(source, old, today=None):
    """Whether a page or sheet copied before should be read again today."""
    if old.get("status") != "ok":
        return True
    weekday = source.get("weekday")
    if weekday is None:
        return age_days(old.get("fetchedAt")) >= source.get("refreshDays", 1) - 0.1
    # Weekly copies each have their own weekday, so no single morning reads them all. A copy is due
    # when it was last made before the latest such weekday: on the day itself, whatever hour last
    # week's run happened to start, or the next morning if that day's run was missed. (Counting
    # hours instead skipped a copy for a whole extra week when this week's run started earlier.)
    try:
        fetched = dt.datetime.fromisoformat(old["fetchedAt"]).astimezone(dt.timezone.utc).date()
    except (KeyError, TypeError, ValueError):
        return True
    today = today or dt.datetime.now(dt.timezone.utc).date()
    return fetched < today - dt.timedelta(days=(today.weekday() - weekday) % 7)


def build_extra(source, cache):
    """A public meeting page, sheet or calendar, re-read when its copy is due (see due())."""
    sid = source["id"]
    old = previous_manifest.get("sources", {}).get(sid, {})
    if not FORCE and not due(source, old):
        try:
            return get_json(PAGES + f"v1/feeds/{sid}.json", timeout=60), dict(old)
        except Exception:  # noqa: BLE001 - fall through and rebuild
            pass
    reader = {"tsml_page": extra.read_tsml_page, "sheet": extra.read_sheet, "ical": extra.read_calendar,
              "nnj": extra.read_nnj, "montana": extra.read_montana, "file": extra.read_file}[source["type"]]
    try:
        data = [r for r in (safe(m, source) for m in reader(source, get_text, cache, UA)) if r]
        if not data:
            raise ValueError("no meetings found")
        if old.get("count") and len(data) < old["count"] / 2:
            # A sudden halving is far more likely a failed lookup than half the meetings closing.
            raise ValueError(f"only {len(data)} meetings, down from {old['count']}")
        return data, {"status": "ok", "count": len(data), "fetchedAt": now()}
    except Exception as e:  # noqa: BLE001
        error = str(e)[:120] or type(e).__name__
        try:
            previous = get_json(PAGES + f"v1/feeds/{sid}.json", timeout=60)
            return previous, {"status": "previous", "count": len(previous), "fetchedAt": old.get("fetchedAt"), "error": error}
        except Exception:  # noqa: BLE001
            return None, {"status": "failed", "error": error}


def feed_key(url):
    return urllib.parse.urlsplit(url)._replace(scheme="", query="", fragment="").geturl().lstrip("/").removeprefix("www.").lower()


def listable(source):
    """False for a list whose owner asked not to be listed (sources/do_not_list.json); a plain link stays."""
    if source.get("kind") == "LINK":
        return True
    blocked = {d["domain"] for d in json.loads((ROOT / "sources/do_not_list.json").read_text(encoding="utf-8"))}
    host = urllib.parse.urlsplit(source.get("url") or "").netloc.lower().removeprefix("www.")
    return not any(host == d or host.endswith("." + d) for d in blocked)


def load_sources():
    """Hand-maintained sources win over generated ones for the same feed, as in the app."""
    manual = json.loads((ROOT / "sources/sources.json").read_text(encoding="utf-8"))
    generated = json.loads((ROOT / "sources/aa_sources.json").read_text(encoding="utf-8"))
    seen = {feed_key(s["url"]) for s in manual if s.get("url")}
    return [s for s in manual + [s for s in generated if feed_key(s["url"]) not in seen] if listable(s)]


def web_sources():
    """Every list, merged the way the Android app merges its copies: hand-maintained entries win."""
    manual = json.loads((ROOT / "sources/sources.json").read_text(encoding="utf-8"))
    seen = {feed_key(s["url"]) for s in manual if s.get("url")}
    rest = [s for name in ("aa_sources.json", "sheet_sources.json", "copy_sources.json") if (ROOT / "sources" / name).exists()
            for s in json.loads((ROOT / "sources" / name).read_text(encoding="utf-8"))]
    return [s for s in manual + [s for s in rest if not s.get("url") or feed_key(s["url"]) not in seen] if listable(s)]


def parse_keys(text):
    keys = {}
    for pair in (text or "").split(";"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            if k.strip() and v.strip():
                keys[k.strip()] = v.strip()
    return keys


def trim(record):
    return {k: v for k, v in record.items() if k in KEEP and v not in (None, "", [])}


def without_passcodes(record):
    """An Al-Anon meeting's join details with any passcode taken out (people get it from Al-Anon)."""
    out = dict(record)
    url = out.get("conference_url")
    if isinstance(url, str) and "pwd=" in url.lower():
        parts = urllib.parse.urlsplit(url)
        query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k.lower() != "pwd"]
        url = parts._replace(query=urllib.parse.urlencode(query)).geturl()
        # Typed by hand, a link can lose its "?" ("/j/851...pwd=..."): cut what's left.
        out["conference_url"] = re.sub(r"[?&]?pwd=[^&#\s]*", "", url, flags=re.I).rstrip("?&")
    phone = out.get("conference_phone")
    if isinstance(phone, str):
        if "," in phone:
            # "number,,meeting ID#,,,,*passcode#": keep the number and the meeting ID.
            head, *rest = phone.split(",")
            rest = [r for r in rest if r.strip()]
            phone = head + (",," + rest[0] if rest else "")
        out["conference_phone"] = PASSCODE.sub("", phone).strip()
    for field in ("conference_url_notes", "notes", "location_notes"):
        text = out.get(field)
        if isinstance(text, str):
            text = PASSCODE.sub("", text)
            # Lines about Alateen meeting at the same time say where young people gather.
            text = re.sub(r"[^.\n]*\balateen\b[^.\n]*\.?", "", text, flags=re.I)
            out[field] = re.sub(r"[ \t]+\n", "\n", text).strip()
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def safe(record, source):
    """A meeting as it may be listed, or None. Never lists youth meetings from family programs,
    drops the "with Alateen" tag, honours a source's excludeTypes (lists that repeat meetings another
    list already supplies) and keeps Al-Anon passcodes out."""
    types = record.get("types") if isinstance(record.get("types"), list) else []
    if YOUTH_NAME.search(str(record.get("name") or "")):
        return None
    family = source.get("fellowship") in FAMILY
    if family and "Y" in types:  # Al-Anon's code for Alateen, Nar-Anon's for Narateen
        return None
    if set(types) & set(source.get("excludeTypes", [])):
        return None
    if "AL" in types:
        record = {**record, "types": [t for t in types if t != "AL"]}
    return without_passcodes(record) if family else record


def online_only(record):
    """A meeting from a list of online meetings (AA's Online Intergroup). Its "location" only repeats
    the meeting's name, which the apps would take for a place and call it "in person + online".
    Meetings that do give an address are left as they are."""
    if record.get("formatted_address") or record.get("latitude") is not None:
        return record
    out = {k: v for k, v in record.items() if k not in ("location", "location_notes")}
    out["attendance_option"] = "online"
    return out


def request_url(source, keys):
    if source["kind"] == "BMLT_ONLINE":
        base = source["url"].rstrip("/") + "/"
        return (base + "client_interface/json/?switcher=GetSearchResults&venue_types=2&data_field_key="
                + urllib.parse.quote(BMLT_FIELDS, safe=""))
    url = source["url"]
    key = keys.get(source["id"])
    if key:
        url += ("&" if "?" in url else "?") + "key=" + urllib.parse.quote(key)
    return url


def wanted(source, keys):
    if source.get("kind") not in ("TSML", "BMLT_ONLINE"):
        return False
    if source.get("url", "").startswith(PAGES):
        return False  # published by this job itself (sheets, public pages)
    return not source.get("restricted") or source["id"] in keys


def fetch_one(source, keys):
    sid = source["id"]
    try:
        data = get_json(request_url(source, keys))
        if not isinstance(data, list):
            raise ValueError("not a meeting list")
        if source["kind"] == "TSML":
            data = [r for r in (safe(trim(m), source) for m in data if isinstance(m, dict)) if r]
            if source.get("allOnline"):
                data = [online_only(m) for m in data]
        if not data:
            raise ValueError("empty list")
        return sid, data, {"status": "ok", "count": len(data), "fetchedAt": now()}
    except Exception as e:  # noqa: BLE001 - one broken site must not stop the build
        error = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else (str(e)[:120] or type(e).__name__)
        try:
            previous = get_json(PAGES + f"v1/feeds/{sid}.json", timeout=60)
            old = previous_manifest.get("sources", {}).get(sid, {})
            return sid, previous, {"status": "previous", "count": len(previous),
                                   "fetchedAt": old.get("fetchedAt"), "error": error}
        except Exception:  # noqa: BLE001
            return sid, None, {"status": "failed", "error": error}


def watched_text(page, start, end):
    """The part of a group's page that lists its meetings, as plain text."""
    text = extra.page_text(re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S))
    i = text.find(start)
    j = text.find(end, i + 1) if i >= 0 else -1
    return text[i:j] if i >= 0 and j >= 0 else None


def watch_pages(today=None):
    """Pages that hand-entered meetings were typed from (sources/watched_pages.json), read once a
    week. Returns each page's state and the pages that changed since last week: their part
    listing meetings no longer matches what was typed in, so the hand-entered copy needs a look."""
    watched = json.loads((ROOT / "sources/watched_pages.json").read_text(encoding="utf-8"))
    before = previous_manifest.get("watched", {})
    states, news = {}, []
    for w in watched:
        old = before.get(w["id"], {})
        if not FORCE and old.get("hash") and not due({"refreshDays": 7, "weekday": w.get("weekday")},
                                                      {"status": "ok", "fetchedAt": old.get("checkedAt")}, today):
            states[w["id"]] = old
            continue
        try:
            text = watched_text(get_text(w["url"]), w["start"], w["end"])
        except Exception as e:  # noqa: BLE001 - try again next week
            states[w["id"]] = {**old, "error": f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else str(e)[:120]}
            continue
        # A page whose meeting part can't be found has changed too (a redesign, a move).
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] if text is not None else "not-found"
        states[w["id"]] = {"hash": digest, "checkedAt": now(), "changed": digest != w["typedFrom"]}
        if digest != w["typedFrom"] and digest != old.get("hash"):
            news.append(w)
    return states, news


def changed_note(pages):
    """The GitHub issue's text when hand-entered groups' pages changed."""
    return ("These pages were used to type meetings in by hand, and their meeting lists changed this week:\n\n"
            + "".join(f"- [{w['name']}]({w['url']}): {w['covers']}\n" for w in pages)
            + "\nCompare each page with sources/curated_meetings.json and update the meetings. Then put the page's "
              "new hash (status/latest.json, under \"watched\") in sources/watched_pages.json as typedFrom.\n")


previous_manifest = {}

# The BMLT aggregator's terms ask apps that aren't run by NA to take meetings from its daily
# export (a static file on a CDN), not from its live search: https://cdn.aws.bmlt.app/aggregator/tos.html
NA_EXPORT = "https://cdn.aws.bmlt.app/aggregator/"
NA_FIELDS = BMLT_FIELDS.split(",") + ["root_server_uri"]  # the server makes each meeting's key unique


def na_square(m):
    """The one-degree map square a meeting is in, as "lat_lng" (south-west corner), or None."""
    try:
        lat, lng = float(m.get("latitude")), float(m.get("longitude"))
    except (TypeError, ValueError):
        return None
    if not (lat or lng) or abs(lat) > 90 or abs(lng) > 180:
        return None
    return f"{math.floor(lat)}_{math.floor(lng)}"


def na_squares(rows):
    """Every NA meeting with a place, trimmed to what the apps read, grouped by map square."""
    squares = {}
    for m in rows:
        key = na_square(m)
        if key:
            squares.setdefault(key, []).append({k: m[k] for k in NA_FIELDS if m.get(k) not in (None, "")})
    return squares


def build_na(out):
    """NA meetings everywhere, from the aggregator's daily export, written as map squares the apps
    load near them (same fields as the live search, so the apps read them unchanged). If the
    export can't be read today, yesterday's squares are published again."""
    old = previous_manifest.get("sources", {}).get("na", {})
    try:
        export = get_json(NA_EXPORT + "manifest.json")
        rows = [json.loads(line) for line in gzip.decompress(get_bytes(NA_EXPORT + "meetings.ndjson.gz")).splitlines()
                if line.strip()]
        if len(rows) < export.get("meetings", 0) * 0.9:
            raise ValueError(f"only {len(rows)} of {export.get('meetings')} meetings in the export")
        squares = na_squares(rows)
        count = sum(len(v) for v in squares.values())
        if old.get("count") and count < old["count"] / 2:
            raise ValueError(f"only {count} meetings, down from {old['count']}")
        status = {"status": "ok", "count": count, "fetchedAt": now(), "exportGeneratedAt": export.get("generated_at")}
    except Exception as e:  # noqa: BLE001 - keep yesterday's squares
        error = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else (str(e)[:120] or type(e).__name__)
        try:
            index = get_json(PAGES + "v1/na/index.json", timeout=60)
            with cf.ThreadPoolExecutor(6) as pool:
                got = pool.map(lambda k: (k, get_json(PAGES + f"v1/na/{k}.json", timeout=60)), index["squares"])
                squares = dict(got)
            status = {"status": "previous", "count": sum(len(v) for v in squares.values()),
                      "fetchedAt": old.get("fetchedAt"), "exportGeneratedAt": index.get("export"), "error": error}
        except Exception:  # noqa: BLE001
            return {"status": "failed", "error": error}
    (out / "v1/na").mkdir(parents=True, exist_ok=True)
    for key, meetings in squares.items():
        (out / f"v1/na/{key}.json").write_text(json.dumps(meetings, ensure_ascii=False, separators=(",", ":")),
                                               encoding="utf-8")
    index = {"generatedAt": status.get("fetchedAt"), "export": status.get("exportGeneratedAt"), "size": 1,
             "source": "BMLT aggregator daily export, " + NA_EXPORT,
             "squares": {k: len(v) for k, v in sorted(squares.items())}}
    (out / "v1/na/index.json").write_text(json.dumps(index, separators=(",", ":")), encoding="utf-8")
    return status


def write_index(path, manifest, sources):
    rows = []
    names = {s["id"]: s for s in sources}
    order = {"failed": 0, "previous": 1, "ok": 2}
    for sid, st in sorted(manifest["sources"].items(), key=lambda kv: (order.get(kv[1]["status"], 3), kv[0])):
        s = names.get(sid, {})
        rows.append(
            f"<tr class='{st['status']}'><td>{html.escape(s.get('name', sid))}</td>"
            f"<td>{html.escape(s.get('area') or '')}</td><td>{st['status']}</td>"
            f"<td>{st.get('count', '')}</td><td>{html.escape(st.get('error', ''))}</td></tr>"
        )
    counts = manifest["counts"]
    path.write_text(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Many Paths data</title>
<style>
:root{{--bg:#eff4f3;--fg:#172b31;--muted:#4a5759;--card:#fff;--line:#c3cdcc;--bad:#8e1f25;--warn:#8a5100}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0e1415;--fg:#dde4e4;--muted:#bec8c8;--card:#172021;--line:#3f4949;--bad:#ffb4b4;--warn:#ffb866}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}}
main{{max-width:960px;margin:auto;padding:16px}}h1{{font-size:24px}}p{{color:var(--muted)}}
table{{width:100%;border-collapse:collapse;background:var(--card)}}td,th{{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}}
tr.failed td:nth-child(3){{color:var(--bad);font-weight:600}}tr.previous td:nth-child(3){{color:var(--warn)}}
.wrap{{overflow-x:auto}}
</style></head><body><main>
<h1>Many Paths meeting data</h1>
<p>Built {manifest['generatedAt']}. {counts['ok']} lists fresh today, {counts['previous']} kept from an earlier day,
{counts['failed']} unavailable, {counts['meetings']} meetings in all. Every list belongs to the group that publishes it;
this copy is refreshed daily for the <a href="https://github.com/BenyahmanLunnDev/many-paths-data">Many Paths</a> app.
Restricted lists are not copied without the group's permission.
<a href="https://manypathsmeetings.com/for-list-owners/">For meeting-list owners: what Many Paths does with your list, and how to
share a key, send corrections or be removed.</a></p>
<div class="wrap"><table><tr><th>List</th><th>Area</th><th>Today</th><th>Meetings</th><th>Problem</th></tr>
{''.join(rows)}</table></div></main></body></html>
""", encoding="utf-8")


def main():
    global previous_manifest
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="site")
    ap.add_argument("--status", help="also write a small status summary here (committed daily)")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--only", help="comma-separated source ids, for testing")
    ap.add_argument("--force", action="store_true", help="re-read pages and sheets now")
    args = ap.parse_args()
    global FORCE
    FORCE = args.force

    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    (out / "v1/feeds").mkdir(parents=True)

    keys = parse_keys(os.environ.get("SOURCE_KEYS"))
    sources = load_sources()
    todo = [s for s in sources if wanted(s, keys)]
    if args.only:
        only = set(args.only.split(","))
        todo = [s for s in todo if s["id"] in only]
    try:
        previous_manifest = get_json(PAGES + "v1/manifest.json", timeout=60)
    except Exception:  # noqa: BLE001 - first run, or Pages not up yet
        previous_manifest = {}

    statuses = {}
    with cf.ThreadPoolExecutor(args.workers) as pool:
        for sid, data, st in pool.map(lambda s: fetch_one(s, keys), todo):
            statuses[sid] = st
            if data is not None:
                (out / f"v1/feeds/{sid}.json").write_text(
                    json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # Public meeting pages and sheets, with addresses looked up (and remembered between runs).
    # Known addresses ship with the repo (sources/geocode_cache.json, refreshed from a home
    # connection); the published cache adds any looked up by earlier runs.
    cache = json.loads((ROOT / "sources/geocode_cache.json").read_text(encoding="utf-8"))
    try:
        for k, v in get_json(PAGES + "v1/geocode-cache.json", timeout=60).items():
            if v is not None:
                cache.setdefault(k, v)
    except Exception:  # noqa: BLE001 - first run
        pass
    extras = [s for name in ("extra_sources.json", "copy_sources.json") if (ROOT / "sources" / name).exists()
              for s in json.loads((ROOT / "sources" / name).read_text(encoding="utf-8")) if s.get("enabled", True)]
    if args.only:
        extras = [s for s in extras if s["id"] in only]
    # Different websites in parallel; each site is still read one page at a time.
    with cf.ThreadPoolExecutor(args.workers) as pool:
        for source, (data, st) in zip(extras, pool.map(lambda s: build_extra(s, cache), extras)):
            statuses[source["id"]] = st
            if data is not None:
                (out / f"v1/feeds/{source['id']}.json").write_text(
                    json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    # Holiday events (alkathons, potlucks, parties) from the same websites' public event calendars.
    event_status = None
    if not args.only or "events" in only:
        blocked = {d["domain"] for d in json.loads((ROOT / "sources/do_not_list.json").read_text(encoding="utf-8"))}
        curated_events = json.loads((ROOT / "sources/curated_events.json").read_text(encoding="utf-8"))
        everything = sources + [s for name in ("extra_sources.json", "copy_sources.json")
                                for s in json.loads((ROOT / "sources" / name).read_text(encoding="utf-8"))
                                if s.get("enabled", True)]
        more_calendars = json.loads((ROOT / "sources/event_calendars.json").read_text(encoding="utf-8"))
        try:
            last_events = get_json(PAGES + "v1/events.json", timeout=60).get("events", [])
        except Exception:  # noqa: BLE001 - nothing published yet, or Pages is down
            last_events = []
        # Read earlier from a website that then stopped answering before its events were published again;
        # used only while that website stays silent.
        have = {e["id"] for e in last_events}
        last_events += [e for e in json.loads((ROOT / "sources/events_backup.json").read_text(encoding="utf-8"))
                        if e["id"] not in have]
        doc, event_status = events.build(everything, blocked, curated_events, cache, UA, get_json,
                                         more=more_calendars, previous=last_events,
                                         workers=args.workers)
        doc["generatedAt"] = now()
        (out / "v1/events.json").write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")),
                                            encoding="utf-8")
    (out / "v1/geocode-cache.json").write_text(json.dumps(cache, separators=(",", ":")), encoding="utf-8")
    sources = sources + extras  # so the status page names them

    # App versions from before a group asked not to be listed still have its list built in, and
    # read its copy here. An empty copy means they show none of its meetings until they update
    # (a missing one would leave them showing their last saved copy).
    for d in json.loads((ROOT / "sources/do_not_list.json").read_text(encoding="utf-8")):
        for sid in d.get("emptyFeeds", []):
            (out / f"v1/feeds/{sid}.json").write_text("[]", encoding="utf-8")

    if not args.only or "na" in only:
        statuses["na"] = build_na(out)

    # Hand-maintained files ride along so they can be updated without an app release.
    curated = json.loads((ROOT / "sources/curated_meetings.json").read_text(encoding="utf-8"))
    (out / "v1/feeds/local.json").write_text(json.dumps(curated, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    statuses["local"] = {"status": "ok", "count": len(curated), "fetchedAt": now()}
    for name in ("curated_meetings.json", "helplines.json", "aa_helplines.json"):
        shutil.copy(ROOT / "sources" / name, out / "v1" / name)

    # Meetings someone found not meeting: a dated note on the meeting until its list changes or it expires.
    told = json.loads((ROOT / "sources/meeting_reports.json").read_text(encoding="utf-8"))
    report_status = reports.apply(out / "v1/feeds", told)

    # For the web version: every list it can show, and the towns and ZIP codes it can
    # search without sending what someone typed to a lookup service.
    (out / "v1/sources.json").write_text(
        json.dumps(web_sources(), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out / "v1/places.json").write_text(
        json.dumps(places.build(out / "v1/feeds"), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # A changed page gets an issue on GitHub (see the workflow), so its hand-entered meetings are rechecked.
    watched, news = watch_pages()
    if news:
        (ROOT / "changed_pages.md").write_text(changed_note(news), encoding="utf-8")

    counts = {k: sum(1 for s in statuses.values() if s["status"] == k) for k in ("ok", "previous", "failed")}
    counts["meetings"] = sum(s.get("count", 0) for s in statuses.values())
    manifest = {"version": 1, "generatedAt": now(), "counts": counts, "sources": statuses, "watched": watched,
                "reports": report_status}
    if event_status:
        manifest["events"] = event_status
    (out / "v1/manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    write_index(out / "index.html", manifest, sources)
    # Static pages, like the app's privacy policy, are served at the site root.
    for page in (ROOT / "pages").glob("*.html"):
        shutil.copy(page, out / page.name)
    (out / ".nojekyll").write_text("", encoding="utf-8")

    if args.status:
        p = Path(args.status)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(counts))


if __name__ == "__main__":
    main()
