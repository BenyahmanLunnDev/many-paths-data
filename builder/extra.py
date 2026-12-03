"""
Lists that aren't served as a Meeting Guide feed, turned into one:

  tsml_page  the public meeting page of a 12 Step Meeting List site whose feed isn't shared
             (read like a visitor reads it; the restricted feed itself is never touched)
  sheet      a public Google Sheet in (roughly) the Meeting Guide column layout
  ical       a public calendar feed of weekly meetings (a group's Google Calendar)
  nnj        Northern New Jersey AA's public directory (county lists plus each meeting's page)
  montana    Montana AA's public directory (one page per town)
  file       meetings an organization sent us as a spreadsheet, kept in sources/ (LifeRing)

Addresses get coordinates from the US Census Bureau geocoder, cached between runs.
"""
import csv
import datetime as dt
import html
import io
import json
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import ical

DAYS = {d: i for i, d in enumerate(["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"])}
DAYS.update({d[:3]: i for d, i in list(DAYS.items())})
DAYS.update({str(i): i for i in range(7)})  # Meeting Guide's numbers: 0 = Sunday

# Words the 12 Step Meeting List shows on public pages, back to Meeting Guide type codes.
TYPE_CODES = {
    "open": "O", "closed": "C", "wheelchair access": "X", "wheelchair accessible": "X", "online meeting": "ONL",
    "online": "ONL", "big book": "B", "literature": "LIT", "12 steps & 12 traditions": "12x12", "women": "W",
    "men": "M", "spanish": "S", "wheelchair-accessible bathroom": "XB", "discussion": "D", "young people": "Y",
    "lgbtq": "LGBTQ", "speaker": "SP", "babysitting available": "BA", "people of color": "POC", "meditation": "MED",
    "candlelight": "CAN", "english": "EN", "fragrance free": "FF", "outdoor": "OUT", "child-friendly": "CF",
    "tradition study": "TR", "indigenous": "NDG", "dual diagnosis": "DD", "step study": "ST", "newcomer": "BE",
    "location temporarily closed": "TC", "temporary closure": "TC", "secular": "A", "native american": "N",
    "as bill sees it": "ABSI", "daily reflections": "DR", "grapevine": "GR", "living sober": "LS",
    "transgender": "T", "gay": "G", "lesbian": "L", "seniors": "SEN", "professionals": "P", "11th step meditation": "11",
}


def type_codes(words):
    out = []
    for w in words:
        w = w.strip()
        if w:
            out.append(TYPE_CODES.get(w.lower(), w))
    return out


def clock(text):
    """'7:00 am', '19:00', '7 PM', 'Noon' -> '07:00' / '19:00' / '12:00'; None if unreadable."""
    word = (text or "").strip().lower()
    if word in ("noon", "12 noon", "12:00 noon"):
        return "12:00"
    if word == "midnight":
        return "00:00"
    m = re.match(r"\s*(\d{1,2})(?::(\d{2}))?\s*([ap])?\.?\s*m?\.?", (text or "").lower())
    if not m:
        return None
    h, mins, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "p" and h < 12:
        h += 12
    if ap == "a" and h == 12:
        h = 0
    return f"{h:02d}:{mins:02d}" if h < 24 and mins < 60 else None


# ---------------------------------------------------------------- geocoding

CENSUS_BATCH = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"


def geocode(addresses, cache, ua):
    """addresses: {key: (street, city, state, zip)}. Fills cache[key] = [lat, lng] or None."""
    todo = {k: v for k, v in addresses.items() if k not in cache and v[0]}
    if not todo:
        return
    keys = list(todo)
    for start in range(0, len(keys), 5000):
        chunk = keys[start:start + 5000]
        ids = {str(i): k for i, k in enumerate(chunk)}
        rows = io.StringIO()
        w = csv.writer(rows)
        for i, k in ids.items():
            w.writerow([i, *todo[k]])
        boundary = uuid.uuid4().hex
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"benchmark\"\r\n\r\nPublic_AR_Current\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"addressFile\"; filename=\"a.csv\"\r\n"
            f"Content-Type: text/csv\r\n\r\n{rows.getvalue()}\r\n--{boundary}--\r\n"
        ).encode("utf-8")
        req = urllib.request.Request(CENSUS_BATCH, data=body, headers={
            "User-Agent": ua, "Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=600) as r:
            result = r.read().decode("utf-8", "replace")
        answered = [row for row in csv.reader(io.StringIO(result)) if row and row[0] in ids]
        if not answered:
            # An error page or empty reply: don't record every address as "not found".
            raise RuntimeError("address lookup gave no answers: " + re.sub(r"\s+", " ", result[:120]))
        for row in answered:
            if len(row) >= 6 and row[0] in ids:
                key = ids[row[0]]
                if row[2] == "Match" and "," in row[5]:
                    lng, lat = (float(x) for x in row[5].split(","))
                    cache[key] = [round(lat, 6), round(lng, 6)]
                else:
                    cache[key] = None


NOMINATIM = "https://nominatim.openstreetmap.org/search"


NOMINATIM_LOCK = threading.Lock()


def geocode_with_fallback(addresses, cache, ua, max_lookups=150):
    """Census batch first; whatever it can't answer (it refuses some cloud servers) goes to
    OpenStreetMap's Nominatim one address a second, as its usage policy asks. Results are
    cached, so each address is looked up once."""
    try:
        geocode(addresses, cache, ua)
    except Exception as e:  # noqa: BLE001
        print(f"census geocoder unavailable ({str(e)[:100]}); using OpenStreetMap", flush=True)
    lookups = 0
    for key, (street, city, state, zip_code) in addresses.items():
        if cache.get(key) is not None or not street:
            continue
        if lookups >= max_lookups:
            break  # one a second adds up; the rest wait for tomorrow's run
        lookups += 1
        query = urllib.parse.urlencode({
            "street": street, "city": city, "state": state, "postalcode": zip_code,
            "country": "us", "format": "jsonv2", "limit": 1,
        })
        with NOMINATIM_LOCK:  # one request a second across every thread
            try:
                req = urllib.request.Request(f"{NOMINATIM}?{query}", headers={"User-Agent": ua})
                with urllib.request.urlopen(req, timeout=60) as r:
                    found = json.loads(r.read().decode("utf-8"))
                # [] marks "looked up, not found", so it isn't asked again every morning.
                cache[key] = [round(float(found[0]["lat"]), 6), round(float(found[0]["lon"]), 6)] if found else []
            except Exception:  # noqa: BLE001 - leave it for the next run
                pass
            time.sleep(1.1)


def address_key(street, city, state, zip_code):
    return "|".join(x.strip().lower() for x in (street, city, state, zip_code))


# ---------------------------------------------------------------- 12 Step Meeting List public page

def read_tsml_page(source, fetch_text, cache, ua):
    meetings, addresses = parse_tsml_page(fetch_text(source["page"]), source)
    # Each meeting's own page has its join link and notes. Big lists only open the pages of
    # meetings with an online part, so a weekly copy stays a few hundred requests at most.
    wanted = meetings if source.get("details", "all") == "all" else [m for m in meetings if m["attendance_option"] != "in_person"]
    add_details(wanted, fetch_text)
    out = finish(meetings, addresses, cache, ua)
    for m in out:
        state = m.pop("_state", source.get("state"))
        if not m.get("timezone"):
            m["timezone"] = timezone_for(state, m.get("latitude"), m.get("longitude"))
    return out


def parse_tsml_page(page, source):
    """Meetings and their addresses from a 12 Step Meeting List page, as a visitor sees it."""
    today = dt.date.today().isoformat()
    meetings, addresses = [], {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        cells = dict(re.findall(r'<td class="([a-z]+)[^"]*"[^>]*>(.*?)</td>', row, re.S))
        if "name" not in cells or "time" not in cells:
            continue
        text = lambda c: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", cells.get(c, "")))).strip()
        spans = [html.unescape(s).strip() for s in re.findall(r"<span>(.*?)</span>", cells["time"], re.S)]
        day = DAYS.get(spans[0].lower()) if spans else None
        start = clock(spans[1]) if len(spans) > 1 else None
        link = re.search(r'href="([^"]+)"', cells["name"])
        attendance = re.search(r'attendance-([a-z_]+)', cells.get("location", ""))
        attendance = attendance.group(1) if attendance else "in_person"
        if day is None or start is None or attendance == "inactive":
            continue
        location = re.search(r'location-name[^>]*>(.*?)</div>', cells.get("location", ""), re.S)
        # The state and ZIP code only appear in the address cell's sort key: "1166-oak-st-eugene-or-97401-usa",
        # or in newer versions "salt-lake-city-ut-usa-1-06:30".
        sort_key = re.search(r'<td class="address[^"]*"\s+data-sort="([^"]*)"', row)
        place = re.search(r"-([a-z]{2})(?:-(\d{5}))?-usa(?:-|$)", sort_key.group(1)) if sort_key else None
        state = place.group(1).upper() if place else source.get("state", "")
        zip_code = (place.group(2) or "") if place else ""
        street, city = text("address"), text("region")
        url = link.group(1).split("?")[0] if link else source.get("website")
        m = {
            "id": url.rstrip("/").rsplit("/", 1)[-1] if url else f"{day}-{start}",
            # Just the link text: the cell also carries small tags like "Women".
            "name": re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", link_text.group(1)))).strip()
            if (link_text := re.search(r"<a[^>]*>(.*?)</a>", cells["name"], re.S)) else text("name"),
            "day": day, "time": start, "timezone": source.get("timezone"),
            "attendance_option": attendance, "types": type_codes(text("types").split(",")),
            "location": html.unescape(re.sub(r"\s+", " ", location.group(1))).strip() if location else "",
            "url": url, "updated": today, "_state": state,
        }
        if street and attendance != "online":
            m["formatted_address"] = f"{street}, {city}, {state} {zip_code}".strip()
            key = address_key(street, city, state, zip_code)
            addresses[key] = (street, city, state, zip_code)
            m["_geo"] = key
        meetings.append({k: v for k, v in m.items() if v is not None})
    return meetings, addresses


# Most states keep one clock; these are split, by rough longitude or latitude.
STATE_ZONES = {
    "AL": "America/Chicago", "AK": "America/Anchorage", "AZ": "America/Phoenix", "AR": "America/Chicago",
    "CA": "America/Los_Angeles", "CO": "America/Denver", "CT": "America/New_York", "DE": "America/New_York",
    "DC": "America/New_York", "FL": "America/New_York", "GA": "America/New_York", "HI": "Pacific/Honolulu",
    "ID": "America/Boise", "IL": "America/Chicago", "IN": "America/Indiana/Indianapolis", "IA": "America/Chicago",
    "KS": "America/Chicago", "KY": "America/New_York", "LA": "America/Chicago", "ME": "America/New_York",
    "MD": "America/New_York", "MA": "America/New_York", "MI": "America/Detroit", "MN": "America/Chicago",
    "MS": "America/Chicago", "MO": "America/Chicago", "MT": "America/Denver", "NE": "America/Chicago",
    "NV": "America/Los_Angeles", "NH": "America/New_York", "NJ": "America/New_York", "NM": "America/Denver",
    "NY": "America/New_York", "NC": "America/New_York", "ND": "America/Chicago", "OH": "America/New_York",
    "OK": "America/Chicago", "OR": "America/Los_Angeles", "PA": "America/New_York", "RI": "America/New_York",
    "SC": "America/New_York", "SD": "America/Chicago", "TN": "America/Chicago", "TX": "America/Chicago",
    "UT": "America/Denver", "VT": "America/New_York", "VA": "America/New_York", "WA": "America/Los_Angeles",
    "WV": "America/New_York", "WI": "America/Chicago", "WY": "America/Denver", "PR": "America/Puerto_Rico",
}


def timezone_for(state, lat=None, lng=None):
    zone = STATE_ZONES.get((state or "").upper(), "America/New_York")
    if lat is None or lng is None:
        return zone
    if state == "ID" and lat > 45.6:
        return "America/Los_Angeles"   # the panhandle
    if state == "OR" and lng > -117.7:
        return "America/Boise"          # Malheur County
    if state == "FL" and lng < -85.0:
        return "America/Chicago"        # the western panhandle
    if state == "TX" and lng < -104.9:
        return "America/Denver"         # El Paso
    if state in ("KS", "NE", "SD", "ND") and lng < {"KS": -101.5, "NE": -101.0, "SD": -100.5, "ND": -101.0}[state]:
        return "America/Denver"
    if state == "TN" and lng > -85.3:
        return "America/New_York"       # East Tennessee
    if state == "KY" and lng < -85.8:
        return "America/Chicago"        # western Kentucky
    if state == "IN" and lng < -86.9 and (lat > 41.0 or lat < 38.6):
        return "America/Chicago"        # the Chicago and Evansville corners
    if state == "MI" and lng < -87.5:
        return "America/Menominee"
    return zone


JOIN = re.compile(r'href="(https?://[^"]*(?:zoom\.us|meet\.google|teams\.microsoft|teams\.live|webex|gotomeet)[^"]*)"')


def page_text(fragment):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def add_details(meetings, fetch_text, pause=0.5):
    """Each meeting's own page has the join link and notes like which door to use.
    Read them one at a time with a short pause, as a person clicking through would."""
    seen = {}
    for m in meetings:
        url = m.get("url")
        if not url or "/meetings/" not in url:
            continue
        if url not in seen:
            try:
                page = fetch_text(url)
                main = page[page.find("<main"):] if "<main" in page else page
                details = {}
                join = JOIN.search(main)
                if join:
                    details["conference_url"] = html.unescape(join.group(1))
                for cls, field in (("location-notes", "location_notes"), ("meeting-notes", "notes")):
                    block = re.search(rf'class="[^"]*\b{cls}\b[^"]*"[^>]*>(.*?)</(?:div|section|p|li)>', main, re.S)
                    if block and page_text(block.group(1)):
                        details[field] = page_text(block.group(1))[:600]
                seen[url] = details
            except Exception:  # noqa: BLE001 - the list entry is still useful without its details
                seen[url] = {}
            time.sleep(pause)
        for k, v in seen[url].items():
            m.setdefault(k, v)


# ---------------------------------------------------------------- Google Sheets

HEADERS = {
    "day": ["day"], "time": ["time", "time (pt)", "start time", "start"], "end_time": ["end time", "end"],
    "name": ["name", "meeting name"], "location": ["location", "location name"], "address": ["address", "street"],
    "formatted_address": ["formatted address"], "city": ["city"], "state": ["state"],
    "zip": ["postal code", "zip", "zip code"], "types": ["types", "type"], "notes": ["notes"],
    "conference_url": ["conference url", "meeting link", "zoom link"], "conference_url_notes": ["conference url notes"],
    "conference_phone": ["conference phone"], "id": ["id", "slug"], "timezone": ["timezone"], "url": ["url"],
    "latitude": ["latitude", "lat"], "longitude": ["longitude", "lng", "lon"], "updated": ["updated", "last updated"],
}


def sheet_date(value):
    """A sheet's own "Updated" date as YYYY-MM-DD ("2018-03-06 3:08:16", "3/6/2018"), or "" when it has none.
    Copied meetings never get today's date as their update: that would look like the group confirmed them today."""
    m = re.match(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})", value) or re.match(r"\s*(\d{1,2})/(\d{1,2})/(\d{4})", value)
    if not m:
        return ""
    y, mo, d = (m.group(1), m.group(2), m.group(3)) if len(m.group(1)) == 4 else (m.group(3), m.group(1), m.group(2))
    try:
        return dt.date(int(y), int(mo), int(d)).isoformat()
    except ValueError:
        return ""


def type_list(value):
    """"O, D, BE", "Open; Discussion", or Meeting Guide's space-separated codes "D BE O"."""
    value = value.strip()
    if re.fullmatch(r"[A-Za-z0-9-]{1,5}(\s+[A-Za-z0-9-]{1,5})+", value):
        return value.split()
    return re.split(r"[,;]", value)


def coordinate_pair(lat, lng):
    try:
        lat, lng = float(lat), float(lng)
    except ValueError:
        return None
    return (round(lat, 6), round(lng, 6)) if -90 <= lat <= 90 and -180 <= lng <= 180 and (lat, lng) != (0, 0) else None


def read_sheet(source, fetch_text, cache, ua):
    rows = list(csv.reader(io.StringIO(fetch_text(source["sheet"]))))
    header_at = next(i for i, r in enumerate(rows[:10]) if sum(1 for c in r if c.strip()) >= 4)
    header = [re.sub(r"\s+", " ", h).strip().lower() for h in rows[header_at]]
    col = {}
    for field, names in HEADERS.items():
        for n in names:
            if n in header:
                col[field] = header.index(n)
                break
    get = lambda r, f: r[col[f]].strip() if f in col and col[f] < len(r) else ""
    meetings, addresses = [], {}
    for n, r in enumerate(rows[header_at + 1:]):
        name, start = get(r, "name"), clock(get(r, "time"))
        days = [DAYS[d.strip().lower()] for d in re.split(r"[,/&]| and ", get(r, "day")) if d.strip().lower() in DAYS]
        if not name or not start or not days:
            continue
        link = get(r, "conference_url")
        state = get(r, "state")
        state = state if re.fullmatch(r"[A-Z]{2}", state) else source["state"]  # some rows say "USA"
        street, city, zip_code = get(r, "address"), get(r, "city"), get(r, "zip")
        if not street and get(r, "formatted_address"):
            # "2590 1st St, Napa, CA 94558, USA" -> street, city, state, ZIP. A bare "Napa, CA, USA" has no street.
            parts = [p.strip() for p in get(r, "formatted_address").split(",")]
            if len(parts) >= 3 and re.match(r"\d", parts[0]):
                street, city = parts[0], parts[1]
                sz = re.match(r"([A-Z]{2})\s*(\d{5})?", parts[2])
                if sz:
                    state, zip_code = sz.group(1), sz.group(2) or ""
        for day in days:
            m = {
                "id": get(r, "id") or f"row{n}", "name": name, "day": day, "time": start,
                "end_time": clock(get(r, "end_time")), "timezone": get(r, "timezone") or source["timezone"],
                "types": type_codes(type_list(get(r, "types"))), "location": get(r, "location"),
                "notes": get(r, "notes"), "conference_url": link if link.startswith("http") else "",
                "conference_url_notes": get(r, "conference_url_notes"), "conference_phone": get(r, "conference_phone"),
                "url": get(r, "url") or source.get("website"), "updated": sheet_date(get(r, "updated")),
            }
            point = coordinate_pair(get(r, "latitude"), get(r, "longitude"))
            if street:
                m["formatted_address"] = ", ".join(x for x in (street, city, f"{state} {zip_code}".strip()) if x)
                if point:  # the sheet already places it on the map
                    m["latitude"], m["longitude"] = point
                else:
                    key = address_key(street, city, state, zip_code)
                    addresses[key] = (street, city, state, zip_code)
                    m["_geo"] = key
                m["attendance_option"] = "hybrid" if m["conference_url"] else "in_person"
            elif m["conference_url"] or m["conference_phone"]:
                m["attendance_option"] = "online"
            else:
                continue
            meetings.append({k: v for k, v in m.items() if v not in (None, "", [])})
    return finish(meetings, addresses, cache, ua)


def read_calendar(source, fetch_text, cache, ua):
    """Weekly meetings from a public calendar feed (see ical.py)."""
    meetings, addresses = ical.meetings(fetch_text(source["calendar"]), source)
    return finish(meetings, addresses, cache, ua)


def finish(meetings, addresses, cache, ua):
    geocode_with_fallback(addresses, cache, ua)
    out = []
    for m in meetings:
        key = m.pop("_geo", None)
        point = cache.get(key) if key else None
        if point:
            m["latitude"], m["longitude"] = point
        elif m.get("attendance_option") == "in_person" and "latitude" not in m:
            continue  # can't place it on the map, and it has no online part
        out.append(m)
    return out


# ---------------------------------------------------------------- custom AA directories (not 12 Step Meeting List)

PHONE_OR_EMAIL = re.compile(r"\(?\b\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def public_notes(*parts):
    """Free-text notes from a directory, without phone numbers or email addresses (they may be a member's own)."""
    text = " ".join(p for p in parts if p)
    text = PHONE_OR_EMAIL.sub("", text)
    return re.sub(r"\s{2,}", " ", text).strip(" ;,")


def cell_text(fragment):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment or ""))).strip()


NNJ_BASE = "https://www.nnjaa.org/intergroup/cgi-bin/"
NNJ_TYPES = {"open": "O", "closed": "C", "speaker": "SP", "discussion": "D", "step": "ST", "beginner": "BE",
             "big book": "B", "literature": "LIT", "traditions": "TR"}


def parse_nnj_county(page):
    """Rows of a Northern NJ county list: day, time, town, place and street, formats, meeting id, online link."""
    rows = []
    for row in re.findall(r'<tr>\s*<td class="day">.*?</tr>', page, re.S):
        cells = dict(re.findall(r'<td class="([a-z]+)">(.*?)(?=<td|</tr>)', row, re.S))
        mid = re.search(r"meetingid=(\d+)", row)
        day = DAYS.get(cell_text(cells.get("day")).lower())
        start = clock(cell_text(cells.get("time")))
        if not mid or day is None or not start:
            continue
        loc = cells.get("location", "")
        bold = [cell_text(b) for b in re.findall(r"<b>(.*?)</b>", loc, re.S)]
        link = re.search(r"href='(https?://[^']+)'", loc) or re.search(r'href="(https?://[^"]+)"', loc)
        place_street = cell_text(re.sub(r"<b>.*?</b>|<a[^>]*>.*?</a>", " ", loc, flags=re.S)).strip(" ,")
        parts = [p.strip() for p in place_street.split(",") if p.strip()]
        if parts and re.match(r"\d", parts[0]):
            place, street = "", ", ".join(parts)
        else:
            place, street = (parts[0] if parts else ""), ", ".join(parts[1:])
        words = cell_text(cells.get("type")).lower()
        types = [code for word, code in NNJ_TYPES.items() if re.search(r"\b" + word + r"\b", words)]
        if "wheelchair" in loc.lower():
            types.append("X")
        rows.append({"mid": mid.group(1), "day": day, "time": start, "town": cell_text(cells.get("town")),
                     "place": place, "street": street, "types": types, "link": link.group(1) if link else "",
                     "notes": "; ".join(b.strip("()") for b in bold if b)})
    return rows


def nnj_detail(page):
    """Group name, coordinates, ZIP and special information from a Northern NJ meeting's own page."""
    page = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S)
    text = "\n".join(l.strip() for l in html.unescape(re.sub(r"<[^>]+>", "\n", page)).splitlines() if l.strip())
    group = re.search(r"Group:\s*\n?([^\n]+)", text)
    lat = re.search(r"Latitude:\s*\n?(-?[\d.]+)\D{0,3}([NS])", text)
    lng = re.search(r"Longitude:\s*\n?(-?[\d.]+)\D{0,3}([EW])", text)
    zip_code = re.search(r",\s*NJ,?\s*(\d{5})", text)
    special = re.search(r"Special Information:\s*\n?(.*?)\n(?:Map:|This map)", text, re.S)
    out = {"group": group.group(1).strip() if group else None}
    if lat and lng:
        out["lat"] = round(float(lat.group(1)) * (-1 if lat.group(2) == "S" else 1), 6)
        out["lng"] = round(float(lng.group(1)) * (-1 if lng.group(2) == "W" else 1), 6)
    if zip_code:
        out["zip"] = zip_code.group(1)
    if special:
        out["special"] = re.sub(r"\s+", " ", special.group(1)).strip()[:600]
    return out


def read_nnj(source, fetch_text, cache, ua, pause=2.0):
    """Northern New Jersey AA's public directory (nnjaa.org), read county by county. Group names and map points
    are on each meeting's own page: those come from sources/<details_seed> (read once, slowly) and only new
    meetings' pages are opened, a few per run."""
    seed_path = Path(__file__).resolve().parent.parent / "sources" / source["details_seed"]
    details = json.loads(seed_path.read_text(encoding="utf-8")) if seed_path.exists() else {}
    today = dt.date.today().isoformat()
    rows, seen = [], set()
    for county in source["counties"]:
        page = fetch_text(NNJ_BASE + "list_by_county.php?" + urllib.parse.urlencode({"county": county, "url": "", "sortby": "Day"}))
        for r in parse_nnj_county(page):
            if r["mid"] not in seen:
                seen.add(r["mid"])
                rows.append(r)
        time.sleep(pause)
    budget = source.get("new_details_per_run", 80)
    for r in rows:
        d = details.get(r["mid"])
        if (not d or "error" in d) and budget > 0:
            budget -= 1
            try:
                details[r["mid"]] = nnj_detail(fetch_text(NNJ_BASE + f"directions.php?meetingid={r['mid']}"))
            except Exception:  # noqa: BLE001 - next week
                pass
            time.sleep(pause)
    meetings, addresses = [], {}
    for r in rows:
        d = details.get(r["mid"]) or {}
        name = d.get("group") or r["place"] or "AA meeting"
        m = {"id": f"nnj-{r['mid']}", "name": name, "day": r["day"], "time": r["time"], "timezone": "America/New_York",
             "types": r["types"], "location": r["place"], "conference_url": r["link"],
             "notes": public_notes(r["notes"], d.get("special")),
             "url": NNJ_BASE + f"directions.php?meetingid={r['mid']}", "updated": today}
        if r["street"]:
            m["formatted_address"] = ", ".join(x for x in (r["street"], r["town"], f"NJ {d.get('zip', '')}".strip()) if x)
            m["attendance_option"] = "hybrid" if r["link"] else "in_person"
            if d.get("lat") is not None:
                m["latitude"], m["longitude"] = d["lat"], d["lng"]
            else:
                key = address_key(r["street"], r["town"], "NJ", d.get("zip", ""))
                addresses[key] = (r["street"], r["town"], "NJ", d.get("zip", ""))
                m["_geo"] = key
        elif r["link"]:
            m["attendance_option"] = "online"
        else:
            continue
        meetings.append({k: v for k, v in m.items() if v not in (None, "", [])})
    return finish(meetings, addresses, cache, ua)


MONTANA_BASE = "https://www.aa-montana.org/"
MONTANA_FLAGS = {"Closed Meeting": "C", "Open Meeting": "O", "Mobility Accessible": "X", "Babysitting Available": "BA",
                 "Women's Meeting": "W", "Men's Meeting": "M"}


def parse_montana_city(page, city):
    rows = []
    for row in re.findall(r"<tr>\s*<td>.*?</tr>", page, re.S):
        row = re.sub(r"<!--.*?-->", "", row, flags=re.S)
        tds = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(tds) < 5:
            continue
        name, day, notes, when, street = (cell_text(t) for t in tds[:5])
        day, start = DAYS.get(day.lower()), clock(when)
        if day is None or not start or not name:
            continue
        flags = re.findall(r'title="([^"]+)">\s*<i class="check"', row)
        rows.append({"name": re.sub(r"\s*\((?:C|O|O/C|C/O)\)\s*$", "", name), "day": day, "time": start,
                     "notes": notes, "street": street, "city": city,
                     "types": [MONTANA_FLAGS[f] for f in flags if f in MONTANA_FLAGS]})
    return rows


def read_montana(source, fetch_text, cache, ua, pause=2.0):
    """Montana AA's public directory (aa-montana.org), one page per town. Addresses get map points from the
    Census geocoder (cached between runs)."""
    towns = [html.unescape(t) for t in re.findall(r"meetings\.php\?city=([^\"'&]+)", fetch_text(MONTANA_BASE + "meetings.php"))]
    today = dt.date.today().isoformat()
    meetings, addresses = [], {}
    for town in dict.fromkeys(towns):
        time.sleep(pause)
        url = MONTANA_BASE + "index.php?" + urllib.parse.urlencode({"city": town})
        for n, r in enumerate(parse_montana_city(fetch_text(url), town)):
            # A Zoom meeting ID is a join link in another form (zoom.us/j/<id>); the passcode stays in the notes.
            zoom = re.search(r"zoom\s*(?:meeting\s*)?id\s*[:#]?\s*(\d[\d ]{8,13}\d)", r["notes"], re.I)
            link = "https://zoom.us/j/" + re.sub(r"\D", "", zoom.group(1)) if zoom else ""
            m = {"id": f"mt-{re.sub(r'[^a-z0-9]+', '-', town.lower())}-{n}", "name": r["name"], "day": r["day"],
                 "time": r["time"], "timezone": "America/Denver", "types": r["types"], "notes": public_notes(r["notes"]),
                 "conference_url": link, "url": url, "updated": today}
            if r["street"] and not re.search(r"online|zoom|virtual", r["street"], re.I):
                m["formatted_address"] = f"{r['street']}, {town}, MT"
                m["attendance_option"] = "hybrid" if link else "in_person"
                street = re.sub(r",?\s*(?:#|suite\b|ste\.?\s|apt\.?\s|unit\b|room\b|rm\.?\s)\s*\S+$", "", r["street"], flags=re.I)
                key = address_key(street, town, "MT", "")
                addresses[key] = (street, town, "MT", "")
                m["_geo"] = key
            elif link:
                m["attendance_option"] = "online"
            else:
                continue  # no address and no way to join: nothing to show
            meetings.append({k: v for k, v in m.items() if v not in (None, "", [])})
    return finish(meetings, addresses, cache, ua)


# ---------------------------------------------------------------- lists an organization sent us

SOURCES_DIR = Path(__file__).resolve().parent.parent / "sources"


def read_file(source, fetch_text, cache, ua):
    """Meetings an organization sent as a spreadsheet, cleaned and kept in sources/<file> (its "source" line
    says who sent it and when). Nothing is fetched except map points for in-person addresses (cached)."""
    path = Path(source["file"])
    data = json.loads((path if path.is_absolute() else SOURCES_DIR / path).read_text(encoding="utf-8"))
    meetings, addresses = [], {}
    for raw in data["meetings"]:
        m = {k: v for k, v in raw.items() if k not in ("street", "city", "state", "zip")}
        street = raw.get("street")
        if street:
            city, state, zip_code = raw.get("city", ""), raw.get("state", ""), raw.get("zip", "")
            m["formatted_address"] = ", ".join(x for x in (street, city, f"{state} {zip_code}".strip()) if x)
            if "latitude" not in m:
                key = address_key(street, city, state, zip_code)
                addresses[key] = (street, city, state, zip_code)
                m["_geo"] = key
        meetings.append(m)
    return finish(meetings, addresses, cache, ua)
