# donovan_lookup.py

import difflib
import os
import re
from html import unescape  # turns &amp; from page source back into &
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from dotenv import load_dotenv

load_dotenv()

PLACES_URL = "https://places.googleapis.com/v1/places:searchText"
# Google Guide says smaller is better, so make small Brandeis
PLACES_FIELDS = ",".join([
    "places.displayName", "places.formattedAddress", "places.websiteUri",
    "places.nationalPhoneNumber", "places.reservable", "places.googleMapsUri",
    "places.businessStatus", "places.regularOpeningHours.weekdayDescriptions",
])
USER_AGENT = "BrandeisReservationBot/1.0 (student class project; reads public homepages only)"

# Need to speed up booking platform knowhow, this is how
PLATFORMS = [
    ("OpenTable", re.compile(r"https?://(?:www\.)?opentable\.[a-z.]+/[^\s\"'<>]+", re.I)),
    ("Resy", re.compile(r"https?://(?:www\.)?resy\.com/[^\s\"'<>]+", re.I)),
    ("Tock", re.compile(r"https?://(?:www\.)?exploretock\.com/[^\s\"'<>]+", re.I)),
    ("SevenRooms", re.compile(r"https?://(?:www\.)?sevenrooms\.com/[^\s\"'<>]+", re.I)),
]


# =-=-=-=-=-=-=- Google Places -=-=-=-=-=-=
def similar(a, b):
    """How alike two restaurant names are, 0 to 1 (ignores case and apostrophe style)."""
    clean = lambda s: re.sub(r"[^a-z0-9 ]", "", s.lower().replace("’", "'").replace("the ", ""))
    a, b = clean(a), clean(b)
    if a and b and (a in b or b in a):
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def places_lookup(name, area):
    """Search Google Places for one restaurant. Returns a dict of details, or None if not found."""
    key = os.getenv("GOOGLE_PLACES_API_KEY")
    if not key:
        raise RuntimeError("GOOGLE_PLACES_API_KEY is missing from .env")
    response = requests.post(
        PLACES_URL,
        headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": PLACES_FIELDS},
        json={"textQuery": f"{name}, {area}".strip(", "), "maxResultCount": 3},
        timeout=15,
    )
    response.raise_for_status()
    for place in response.json().get("places", []):
        found_name = place.get("displayName", {}).get("text", "")
        if similar(name, found_name) >= 0.6:
            hours = place.get("regularOpeningHours", {}).get("weekdayDescriptions", [])
            return {
                "google_name": found_name,
                "address": place.get("formattedAddress", ""),
                "website": place.get("websiteUri", ""),
                "phone": place.get("nationalPhoneNumber", ""),
                "reservable": place.get("reservable"),
                "google_maps_url": place.get("googleMapsUri", ""),
                "status": place.get("businessStatus", ""),
                "hours": "; ".join(hours),
            }
    return None


# ---------- ETHICS by don't be a scalper ----------
def allowed_by_robots(url):
    """Respect the site's robots.txt: skip pages it asks bots not to read."""
    parts = urlparse(url)
    robots = RobotFileParser()
    robots.set_url(f"{parts.scheme}://{parts.netloc}/robots.txt")
    try:
        robots.read()
        return robots.can_fetch(USER_AGENT, url)
    except Exception:
        return True  # basically, had to use a blog to not trigger safety things when using a bot to read a website.
                    # So far this works and I uh hope it stays that way. 11/29


def get_page(url):
    if not allowed_by_robots(url):
        return ""
    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=10)
    return response.text if response.ok else ""


def booking_link_from_html(html):
    """The first booking-platform link on a page, as (platform, url)."""
    for platform, pattern in PLATFORMS:
        match = pattern.search(html)
        if match:
            return platform, unescape(match.group(0)).rstrip(".,);")
    return None, ""


def find_booking_link(website):
    """Look at the homepage, then (if needed) its 'Reservations' page, for a booking link."""
    if not website:
        return None, ""
    try:
        html = get_page(website)
        platform, url = booking_link_from_html(html)
        if platform:
            return platform, url
        match = re.search(r"href=[\"']([^\"']*reserv[^\"']*)[\"']", html, re.I)
        if match:
            page = urljoin(website, unescape(match.group(1)))
            platform, url = booking_link_from_html(page)
            if platform:
                return platform, url
            if urlparse(page).netloc == urlparse(website).netloc:
                return booking_link_from_html(get_page(page))
    except Exception:
        pass
    return None, ""


# -=-=-=-= Restaurant Table Adv. =-=-=-=-=-
def booking_type(platform, phone, reservable):
    """One label for how this restaurant is booked."""
    if platform == "OpenTable":
        return "OpenTable (pre-fill link)"
    if platform:
        return f"{platform} (link)"
    if reservable and phone:
        return "Takes reservations: call or check Google Maps"
    if phone:
        return "Call"
    return "Unknown"


def screen_one(row, area_hint=""):
    """Everything we can learn about one restaurant. Never raises: problems go in 'note'."""
    name = row["name"]
    area = row.get("address") or row.get("neighborhood") or area_hint
    result = {"name": name}
    try:
        place = places_lookup(name, area)
    except Exception as error:
        return {**result, "found": False, "note": f"Places lookup failed: {error}"}
    if place is None:
        return {**result, "found": False, "note": "Not found on Google Maps"}

    platform, url = find_booking_link(place["website"])
    return {**result, **place, "found": True, "platform": platform or "", "booking_url": url,
            "booking_type": booking_type(platform, place["phone"] or row.get("phone"), place["reservable"])}


def screen_all(rows, area_hint="", workers=6):
    """Screen many restaurants at once (a few at a time, so it's quick but polite)."""
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda row: screen_one(row, area_hint), rows))
