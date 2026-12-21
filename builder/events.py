"""
Holiday events (alkathons, potlucks, dinners, dances) from meeting-list owners' own public calendars.

Many intergroup websites that run the 12 Step Meeting List also run The Events Calendar plugin, which
publishes its upcoming events at /wp-json/tribe/events/v1/events for anyone to read. Around the
holidays this job reads that once a day from every such site Many Paths already reads meetings from,
keeps the events that look like holiday gatherings (not office closings or committee meetings), and
writes v1/events.json. Events entered by hand (sources/curated_events.json) are added to them.

Each event keeps its title, start and end (local time, with the time zone), place and address, map
spot, a short plain-text description with phone numbers and email addresses taken out, and links
back to the event's own page and to the list it came from. Organizer names and contacts are dropped.

Outside the holiday window nothing is read and events.json is empty.
"""
import concurrent.futures as cf
import datetime as dt
import html
import json
import re
import urllib.parse
import urllib.request

import extra

# Christmas Eve through New Year's Day, with a few days either side.
WINDOW = ((12, 20), (1, 2))
LEAD_DAYS = 10  # start reading calendars this many days before the window opens
PAGES_PER_SITE = 4  # 50 events a page

# A holiday gathering, by its title (descriptions mention holidays in passing, so they aren't used).
HOLIDAY = re.compile(
    r"christmas|xmas|x-mas|holiday|new\s*year|\bnye\b|al[ck][aeo]?-?thon|alc[ao]?hothon|marathon|share-?a-?thon"
    r"|sober-?thon|recovery-?thon|\b24[- ]?h(ou)?rs?\b|round[- ]the[- ]clock|festivus|hanukk?ah|chanukah|kwanzaa", re.I)
# A gathering that is only a holiday one on the days themselves (a weekly breakfast isn't).
GATHERING = re.compile(
    r"pot-?luck|party|dance|dinner|feast|gala|bash|\bball\b|breakfast|brunch|celebration|open house", re.I)
HOLIDAYS = {(12, 24), (12, 25), (12, 31), (1, 1)}
# Not something to go to: office hours and closings, service business, and the like.
NOT_AN_EVENT = re.compile(
    r"office|\bclosed\b|closings?\b|closure|\bhours\b|business meeting|committee|\bgsr\b|steering|assembly"
    r"|board meeting|deadline|registration|\bweekly\b", re.I)
# Leftovers from embedded documents and buttons, not the event's own words.
JUNK = re.compile(r"Loading\.\.\.|Taking too long\?|Reload document|Open in new tab|\bDownload\b"
                  r"|Add to (Google )?Calendar|iCalendar|Export \.ics|@ Google Calendar|Google Calendar|Outlook 365"
                  r"|Outlook Live|\+ Google Map|Google Map|\bView…|\bPoster\b|\b(Phone|Website|Email):", re.I)
# A copied event card's organizer block names a person: "Organizer Pat Smith Phone: ... Venue ...".
ORGANIZER = re.compile(r"\bOrgani[sz]ers?\b.*?(?=\bVenue\b|$)", re.I | re.S)
PASSCODE = re.compile(r"\b(pass\s*code|password|pwd|pw)\b\s*[:=#]?\s*\S+", re.I)

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}")


def window(today):
    """(first day, last day) of the holiday window that today falls in or comes just before, else None."""
    (m1, d1), (m2, d2) = WINDOW
    year = today.year if today.month >= m1 or today.month > m2 else today.year - 1
    start, end = dt.date(year, m1, d1), dt.date(year + 1, m2, d2)
    if start - dt.timedelta(days=LEAD_DAYS) <= today <= end:
        return start, end
    return None


def reminders(win):
    """Short notes the website and apps show on the days themselves."""
    if not win:
        return []
    start, end = win
    xmas = dt.date(start.year, 12, 24)
    ny = dt.date(start.year, 12, 31)
    return [
        {"from": xmas.isoformat(), "to": (xmas + dt.timedelta(days=1)).isoformat(),
         "text": "Many meetings change or close for Christmas. Check with the group before you go."},
        {"from": ny.isoformat(), "to": (ny + dt.timedelta(days=1)).isoformat(),
         "text": "Many meetings change or close for New Year's. Check with the group before you go."},
    ]


def is_holiday_event(title, day=None):
    """day: the event's (month, day). Potlucks, dinners and parties count only on the holidays themselves."""
    if NOT_AN_EVENT.search(title):
        return False
    return bool(HOLIDAY.search(title)) or bool(day in HOLIDAYS and GATHERING.search(title))


def plain(text, limit=240):
    """HTML to a short line of text, without phone numbers or email addresses."""
    text = re.sub(r"<(br|/p|/li|/div)[^>]*>", " ", text or "", flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = JUNK.sub(" ", EMAIL.sub("", PHONE.sub("", PASSCODE.sub("", ORGANIZER.sub(" ", text)))))
    # Zoom links keep the meeting, not its passcode.
    text = re.sub(r"([?&])pwd=[^&\s]*&?", r"\1", text).replace("? ", " ")
    text = re.sub(r"\s+", " ", text).strip(" -–:,;")
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
    return text


def calendar_hosts(sources, blocked):
    """Websites Many Paths reads meetings from that run WordPress (the 12 Step Meeting List), once each."""
    hosts = {}
    for s in sources:
        u = s.get("page") or s.get("url") or ""
        if "admin-ajax" not in u and "tsml" not in u:
            continue
        host = urllib.parse.urlsplit(u).netloc.lower()
        bare = host.removeprefix("www.")
        if not bare or any(bare == d or bare.endswith("." + d) for d in blocked):
            continue
        hosts.setdefault(bare, (host, s))
    return list(hosts.values())


def utc_iso(text):
    """'2026-12-24 18:00:00' (UTC) -> '2026-12-24T18:00:00Z'."""
    return text.replace(" ", "T")[:19] + "Z" if text else None


def local_iso(text):
    return text.replace(" ", "T")[:16] if text else None


def from_tribe(e, host, source):
    """One The Events Calendar record to a Many Paths event, or None if it isn't a holiday gathering."""
    title = plain(e.get("title"), 140)
    if not title or e.get("hide_from_listings") or e.get("status", "publish") != "publish":
        return None
    start = e.get("start_date") or ""
    day = (int(start[5:7]), int(start[8:10])) if len(start) >= 10 else None
    if not is_holiday_event(title, day):
        return None
    v = e.get("venue") if isinstance(e.get("venue"), dict) else {}
    street, city = (v.get("address") or "").strip(), (v.get("city") or "").strip()
    state = (v.get("stateprovince") or v.get("state") or "").strip()
    zip_code = (v.get("zip") or "").strip()
    address = ", ".join(x for x in (street, city, " ".join(y for y in (state, zip_code) if y)) if x)
    about = plain(e.get("description"))
    if about.lower().startswith(title.lower()):
        about = about[len(title):].strip(" -–:,;")
    if " " not in about and len(about) > 12:
        about = ""  # a file name ("EYFChristmasAlcathonDec2026"), not words
    event = {
        "id": f"{host}/{e.get('id')}",
        "title": title,
        "start": local_iso(e.get("start_date")),
        "end": local_iso(e.get("end_date")),
        "startUtc": utc_iso(e.get("utc_start_date")),
        "endUtc": utc_iso(e.get("utc_end_date")),
        "allDay": bool(e.get("all_day")),
        "timezone": e.get("timezone") or None,
        "place": plain(v.get("venue"), 80) or None,
        "address": address or None,
        "online": re.sub(r"[?&]pwd=[^&#]*", "", e["virtual_url"]) if e.get("is_virtual") and e.get("virtual_url") else None,
        "about": about or None,
        "url": e.get("url"),
        "source": source.get("name"),
        "sourceId": source.get("copyOf") or source.get("id"),
        "fellowship": source.get("fellowship") or "AA",
    }
    lat, lng = v.get("geo_lat"), v.get("geo_lng")
    try:
        if lat not in (None, "") and lng not in (None, ""):
            event["latitude"], event["longitude"] = round(float(lat), 6), round(float(lng), 6)
    except (TypeError, ValueError):
        pass
    event["_geo"] = (street, city, state, zip_code) if street else None
    event["_area"] = (source.get("centerLat"), source.get("centerLng"), source.get("area"), source.get("radiusMiles"))
    return event


def read_site(host, source, first, last, get_json):
    out = []
    for page in range(1, PAGES_PER_SITE + 1):
        q = urllib.parse.urlencode({"start_date": first.isoformat(), "end_date": last.isoformat(),
                                    "per_page": 50, "page": page})
        d = get_json(f"https://{host}/wp-json/tribe/events/v1/events?{q}", timeout=25)
        for e in d.get("events", []):
            ev = from_tribe(e, host.removeprefix("www."), source)
            if ev:
                out.append(ev)
        if page >= int(d.get("total_pages") or 1):
            break
    return out


def place(events, cache, ua):
    """Map spots: the calendar's own, else the address looked up (cached), else roughly the list's area."""
    addresses = {extra.address_key(*e["_geo"]): e["_geo"] for e in events if "latitude" not in e and e["_geo"]}
    if addresses:
        try:
            extra.geocode_with_fallback(addresses, cache, ua, max_lookups=60)
        except Exception as ex:  # noqa: BLE001
            print(f"event addresses not looked up: {str(ex)[:100]}", flush=True)
    for e in events:
        geo, (alat, alng, aname, amiles) = e.pop("_geo"), e.pop("_area")
        if "latitude" not in e and geo:
            point = cache.get(extra.address_key(*geo))
            if point:
                e["latitude"], e["longitude"] = point
        if "latitude" not in e and not e.get("online") and alat is not None:
            # Somewhere in the list's area: shown by area, without a distance.
            e["latitude"], e["longitude"], e["approximate"] = alat, alng, True
            e["area"], e["areaMiles"] = aname, amiles
    return events


def hand_entered(c):
    """An event from sources/curated_events.json, with its UTC times worked out from its local ones:
    {"id", "title", "start": "2026-12-24T18:00", "end", "timezone", "place", "address", "latitude", "longitude",
     "about", "url", "source", "fellowship"}."""
    from zoneinfo import ZoneInfo
    e = {k: v for k, v in c.items() if not k.startswith("_")}
    zone = ZoneInfo(e.get("timezone") or "America/Los_Angeles")
    for local, utc in (("start", "startUtc"), ("end", "endUtc")):
        if e.get(local) and not e.get(utc):
            at = dt.datetime.fromisoformat(e[local]).replace(tzinfo=zone).astimezone(dt.timezone.utc)
            e[utc] = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    e.setdefault("handEntered", True)
    return e


def dedupe(events):
    seen, out = set(), []
    for e in events:
        key = (re.sub(r"\W+", "", e["title"].lower()), e.get("start"), (e.get("address") or "").lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def build(sources, blocked, curated, cache, ua, get_json, today=None, now_utc=None, workers=6):
    """Returns (events.json content, status)."""
    today = today or dt.date.today()
    now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    win = window(today)
    doc = {"window": None, "reminders": reminders(win), "events": []}
    if not win:
        return doc, {"status": "ok", "count": 0, "note": "outside the holiday window"}
    start, end = win
    doc["window"] = {"start": start.isoformat(), "end": end.isoformat()}
    first = max(today, start)
    hosts = calendar_hosts(sources, blocked)

    def one(item):
        host, source = item
        try:
            return host, read_site(host, source, first, end, get_json)
        except Exception:  # noqa: BLE001 - no calendar, or the site is down today
            return host, None

    events, calendars = [], 0
    with cf.ThreadPoolExecutor(workers) as pool:
        for host, found in pool.map(one, hosts):
            if found is not None:
                calendars += 1
                events.extend(found)
    events = place(dedupe(events), cache, ua)
    for c in curated:
        if (c.get("end") or c.get("start") or "") >= first.isoformat():
            events.append(hand_entered(c))
    now_text = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    events = [e for e in events if (e.get("endUtc") or e.get("startUtc") or "9") >= now_text]
    events.sort(key=lambda e: (e.get("startUtc") or "", e["title"]))
    doc["events"] = events
    return doc, {"status": "ok", "count": len(events), "calendars": calendars, "sites": len(hosts)}
