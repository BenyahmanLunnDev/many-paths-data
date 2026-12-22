"""
Holiday events (alkathons, potlucks, dinners, dances) from meeting-list owners' own public calendars.

Many intergroup websites that run the 12 Step Meeting List also run The Events Calendar plugin, which
publishes its upcoming events at /wp-json/tribe/events/v1/events for anyone to read. Around the
holidays this job reads that once a day from every such site Many Paths already reads meetings from,
keeps the events that look like holiday gatherings (not office closings or committee meetings), and
writes v1/events.json. Events entered by hand (sources/curated_events.json) are added to them, in place
of a calendar's own entry for the same page. sources/event_calendars.json names a few more calendars:
groups whose meetings come from somewhere other than the website their calendar is on.

Each event keeps its title, start and end (local time, with the time zone), place and address, map
spot, a short plain-text description with phone numbers and email addresses taken out, and links
back to the event's own page and to the list it came from. Organizer names and contacts are dropped.

Outside the holiday window nothing is read and events.json is empty.
"""
import concurrent.futures as cf
import datetime as dt
import html
import json
import math
import re
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import extra

# Christmas Eve through New Year's Day, with a few days either side.
WINDOW = ((12, 20), (1, 2))
LEAD_DAYS = 10  # start reading calendars this many days before the window opens
PAGES_PER_SITE = 4  # 50 events a page

# A holiday gathering, by its title (descriptions mention holidays in passing, so they aren't used).
HOLIDAY = re.compile(
    r"christmas|xmas|x-mas|holiday|new\s*year|\bnye\b|al[ck][aeo]?-?thon|alc[ao]?hothon|marathon|share-?a-?thon"
    r"|no addict alone|sober-?thon|recovery-?thon|\b24[- ]?h(ou)?rs?\b|round[- ]the[- ]clock|festivus|hanukk?ah|chanukah|kwanzaa", re.I)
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
# "Contact: Pat S.", "Contact Hippie Pat with questions or to volunteer": a person's name. The word
# can be in either case; the name's own words start with capitals.
CONTACT = re.compile(r"\b(?:[Cc]ontact|CONTACT|[Cc]all|CALL|[Tt]ext|TEXT|[Ee]mail|EMAIL|[Qq]uestions)\b\s*[?:]*\s*"
                     r"(?:[A-Z][\w'’]*\.?(?:\s+|(?=[,.;:!?…–-])|$)){1,3}"
                     r"(?:(?:at|with|for|or|to)\b[^.!?–…]*)?[\s:.,]*")
# An event's "description" that is only its flyer's file name or a heading: "Flyer", "Dec 2026".
FILLER = set("the a an and of for to at in on flyer flyers poster pdf jpg jpeg png image screenshot schedule services "
             "overview details info copy final new years year eve day nye christmas xmas holiday alkathon dec december "
             "jan january".split())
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
    text = EMAIL.sub("", PHONE.sub("", PASSCODE.sub("", ORGANIZER.sub(" ", text))))
    text = JUNK.sub(" ", CONTACT.sub(" ", text))
    # Zoom links keep the meeting, not its passcode.
    text = re.sub(r"([?&])pwd=[^&\s]*&?", r"\1", text).replace("? ", " ")
    text = re.sub(r"\s+", " ", text).strip(" -–:,;|@\\")
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
    return text


SMALL_WORDS = set("the and their our for with hosts hosted presents presented december january".split())


def words(title):
    """A title's words for comparing: "NYE Alcathon" and "New Year's Eve Alkathon" come out the same."""
    text = re.sub(r"\bnye\b", "new years eve", title.lower().replace("’", "'").replace("'", ""))
    text = re.sub(r"\bxmas\b|\bx-mas\b", "christmas", text)
    text = re.sub(r"\bal[ck][aeo]?-?t?hon\b|\balc[ao]?hothon\b", "alkathon", text)
    return {w for w in re.findall(r"[^\W\d_]+", text) if len(w) > 2} - SMALL_WORDS


def says_something(about, title):
    """False for a flyer's file name or a heading that only repeats the title, or last month's flyer."""
    if len(about) < 60 and re.search(r"thanksgiving", about, re.I) and not re.search(r"thanksgiving", title, re.I):
        return False
    if re.search(r"\d:\d\d|\d\s*[ap]m\b|\d{3}|\$", re.sub(r"\b20\d\d", "", about), re.I):
        return True  # a time, a street number or a price
    return bool(words(about) - words(title) - FILLER)


US_STATES = {n.replace("_", " ").lower(): a for a, n in (x.split(":") for x in (
    "AL:Alabama AK:Alaska AZ:Arizona AR:Arkansas CA:California CO:Colorado CT:Connecticut DE:Delaware FL:Florida "
    "GA:Georgia HI:Hawaii ID:Idaho IL:Illinois IN:Indiana IA:Iowa KS:Kansas KY:Kentucky LA:Louisiana ME:Maine "
    "MD:Maryland MA:Massachusetts MI:Michigan MN:Minnesota MS:Mississippi MO:Missouri MT:Montana NE:Nebraska "
    "NV:Nevada NH:New_Hampshire NJ:New_Jersey NM:New_Mexico NY:New_York NC:North_Carolina ND:North_Dakota OH:Ohio "
    "OK:Oklahoma OR:Oregon PA:Pennsylvania RI:Rhode_Island SC:South_Carolina SD:South_Dakota TN:Tennessee TX:Texas "
    "UT:Utah VT:Vermont VA:Virginia WA:Washington WV:West_Virginia WI:Wisconsin WY:Wyoming").split(" "))}
PROVINCES = {"AB": "Alberta", "BC": "British Columbia", "MB": "Manitoba", "NB": "New Brunswick",
             "NL": "Newfoundland and Labrador", "NS": "Nova Scotia", "NT": "Northwest Territories", "NU": "Nunavut",
             "ON": "Ontario", "PE": "Prince Edward Island", "QC": "Quebec", "SK": "Saskatchewan", "YT": "Yukon"}
CANADIAN_POSTCODE = re.compile(r"^[A-Z]\d[A-Z]\s*\d[A-Z]\d$", re.I)
# Alberta and British Columbia stopped changing their clocks in 2026. A phone or browser that hasn't
# had that update would show their events an hour early, so they carry a zone that has kept the same
# time all along. {(the calendar's zone, its hours from UTC): the zone to use}
STEADY_ZONES = {("America/Edmonton", -6): "America/Regina", ("America/Vancouver", -7): "America/Phoenix"}


def state_code(state, source):
    """Two letters, from the venue's state ("Oregon", "OR"), else from the list's area ("Tulsa, OK")."""
    for text in (state, source.get("state"), (source.get("area") or "").rsplit(",", 1)[-1],
                 (source.get("name") or "").rsplit(":", 1)[-1]):
        text = (text or "").strip()
        code = US_STATES.get(text.lower()) or (text.upper() if text.upper() in extra.STATE_ZONES else None)
        if code:
            return code
    return None


def set_times(event, state, source):
    """A website whose clock is set to plain "UTC+0" or "UTC-5" publishes its events' real local times with
    the wrong zone (and no phone or browser knows a zone by that name). The place's own zone goes in instead."""
    zone = event["timezone"] or ""
    real = None
    if zone.upper().startswith("UTC") or zone in ("", "GMT", "Etc/UTC"):
        code = state_code(state, source)
        real = extra.timezone_for(code, event.get("latitude"), event.get("longitude")) if code else None
    elif event["start"] and event["startUtc"]:
        ahead = dt.datetime.fromisoformat(event["start"]) - dt.datetime.fromisoformat(event["startUtc"][:16])
        real = STEADY_ZONES.get((zone, ahead.total_seconds() / 3600))
    if not real:
        return
    event["timezone"] = real
    for local, utc in (("start", "startUtc"), ("end", "endUtc")):
        if event[local]:
            event[utc] = to_utc(event[local], real)


def to_utc(local, zone):
    at = dt.datetime.fromisoformat(local).replace(tzinfo=ZoneInfo(zone)).astimezone(dt.timezone.utc)
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def more_calendars(calendars, sources, blocked):
    """sources/event_calendars.json: {"host", "list": a list's id} or {"host", "name", "fellowship", "area", ...}."""
    by_id = {s.get("id"): s for s in sources}
    out = []
    for c in calendars:
        bare = c["host"].removeprefix("www.")
        if not any(bare == d or bare.endswith("." + d) for d in blocked):
            out.append((c["host"], by_id.get(c.get("list")) or c))
    return out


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
    if (" " not in about and len(about) > 12) or not says_something(about, title):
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
    set_times(event, state, source)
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


def in_canada(geo):
    _, _, state, zip_code = geo
    return bool(CANADIAN_POSTCODE.match(zip_code)) or state.upper() in PROVINCES or state.title() in PROVINCES.values()


def spot_key(geo):
    return extra.address_key(*geo) + ("|ca" if in_canada(geo) else "")


def look_up_canada(addresses, cache, ua, max_lookups=40):
    """The address lookups for meetings only know the U.S.; Canadian streets go to Nominatim, one a second."""
    for key, (street, city, state, zip_code) in list(addresses.items())[:max_lookups]:
        if key in cache:
            continue
        q = urllib.parse.urlencode({"street": street, "city": city, "state": PROVINCES.get(state.upper(), state),
                                    "country": "ca", "format": "jsonv2", "limit": 1})
        with extra.NOMINATIM_LOCK:
            try:
                req = urllib.request.Request(f"{extra.NOMINATIM}?{q}", headers={"User-Agent": ua})
                with urllib.request.urlopen(req, timeout=60) as r:
                    found = json.loads(r.read().decode("utf-8"))
                cache[key] = [round(float(found[0]["lat"]), 6), round(float(found[0]["lon"]), 6)] if found else []
            except Exception:  # noqa: BLE001 - leave it for the next run
                pass
            time.sleep(1.1)


def place(events, cache, ua):
    """Map spots: the calendar's own, else the address looked up (cached), else roughly the list's area."""
    wanted = {spot_key(e["_geo"]): e["_geo"] for e in events if "latitude" not in e and e["_geo"]}
    addresses = {k: g for k, g in wanted.items() if not in_canada(g)}
    look_up_canada({k: g for k, g in wanted.items() if in_canada(g)}, cache, ua)
    if addresses:
        try:
            extra.geocode_with_fallback(addresses, cache, ua, max_lookups=60)
        except Exception as ex:  # noqa: BLE001
            print(f"event addresses not looked up: {str(ex)[:100]}", flush=True)
    for e in events:
        geo, (alat, alng, aname, amiles) = e.pop("_geo"), e.pop("_area")
        if "latitude" not in e and geo:
            point = cache.get(spot_key(geo))
            if point:
                e["latitude"], e["longitude"] = point
        online_only = e.get("online") or (not geo and re.search(r"\bonline\b|\bzoom\b|\bvirtual\b", e["title"], re.I))
        if "latitude" not in e and not online_only and alat is not None:
            # Somewhere in the list's area: shown by area, without a distance.
            e["latitude"], e["longitude"], e["approximate"] = alat, alng, True
            e["area"], e["areaMiles"] = aname, amiles
            where = ", ".join(x for x in (e["place"], e["address"]) if x)
            if geo and geo[0] not in (e["about"] or ""):
                e["about"] = f"{where}. {e['about'] or ''}".strip()  # the address is known, just not its map spot
    return events


def miles(a, b):
    p, q = math.radians(a["latitude"]), math.radians(b["latitude"])
    h = (math.sin((q - p) / 2) ** 2
         + math.cos(p) * math.cos(q) * math.sin(math.radians(b["longitude"] - a["longitude"]) / 2) ** 2)
    return 3959 * 2 * math.asin(math.sqrt(h))


def same_event(a, b):
    """The same gathering listed twice: at one spot and one time, on two websites or under two similar names;
    or on another website as the whole day, midnight to midnight."""
    if any(e.get("approximate") or "latitude" not in e for e in (a, b)) or miles(a, b) > 0.15:
        return False
    elsewhere = a["id"].split("/")[0] != b["id"].split("/")[0]
    if a["start"] == b["start"]:
        x, y = words(a["title"]), words(b["title"])
        return elsewhere or len(x & y) >= 0.6 * max(1, min(len(x), len(y)))
    return elsewhere and a["start"][:10] == b["start"][:10] and whole_day(a) != whole_day(b)


def whole_day(e):
    return bool(e.get("allDay")) or (e["start"].endswith("T00:00") and (e.get("end") or "").endswith("T23:59"))


def merge(events):
    """One entry for each gathering, keeping the one that says the most."""
    out = []
    for e in events:
        twin = next((i for i, o in enumerate(out) if same_event(o, e)), None)
        if twin is None:
            out.append(e)
        elif (not whole_day(e), len(e.get("about") or "")) > (not whole_day(out[twin]), len(out[twin].get("about") or "")):
            out[twin] = e
    return out


def hand_entered(c):
    """An event from sources/curated_events.json, with its UTC times worked out from its local ones:
    {"id", "title", "start": "2026-12-24T18:00", "end", "timezone", "place", "address", "latitude", "longitude",
     "about", "url", "source", "fellowship"}."""
    e = {k: v for k, v in c.items() if not k.startswith("_")}
    zone = e.get("timezone") or "America/Los_Angeles"
    for local, utc in (("start", "startUtc"), ("end", "endUtc")):
        if e.get(local) and not e.get(utc):
            e[utc] = to_utc(e[local], zone)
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


def build(sources, blocked, curated, cache, ua, get_json, today=None, now_utc=None, workers=6,
          more=(), previous=()):
    """Returns (events.json content, status). previous: the events published last time; a website that
    doesn't answer today keeps its own from there, as meeting lists do."""
    today = today or dt.date.today()
    now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    win = window(today)
    doc = {"window": None, "reminders": reminders(win), "events": []}
    if not win:
        return doc, {"status": "ok", "count": 0, "note": "outside the holiday window"}
    start, end = win
    doc["window"] = {"start": start.isoformat(), "end": end.isoformat()}
    first = max(today, start)
    hosts = calendar_hosts(sources, blocked) + more_calendars(more, sources, blocked)

    def one(item):
        host, source = item
        try:
            return host, read_site(host, source, first, end, get_json)
        except Exception:  # noqa: BLE001 - no calendar, or the site is down today
            return host, None

    events, calendars, silent = [], 0, set()
    with cf.ThreadPoolExecutor(workers) as pool:
        for host, found in pool.map(one, hosts):
            if found is not None:
                calendars += 1
                events.extend(found)
            else:
                silent.add(host.removeprefix("www."))
    kept = [dict(e) for e in previous if not e.get("handEntered") and e["id"].split("/")[0] in silent]
    by_hand = {c.get("url") for c in curated if c.get("url")}
    fresh = place(dedupe([e for e in events if e["url"] not in by_hand]), cache, ua)
    events = merge(fresh + [e for e in kept if e.get("url") not in by_hand])
    for c in curated:
        if (c.get("end") or c.get("start") or "") >= first.isoformat():
            events.append(hand_entered(c))
    now_text = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    events = [e for e in events if (e.get("endUtc") or e.get("startUtc") or "9") >= now_text]
    events.sort(key=lambda e: (e.get("startUtc") or "", e["title"]))
    doc["events"] = events
    return doc, {"status": "ok", "count": len(events), "calendars": calendars, "sites": len(hosts),
                 "kept": len(kept)}
