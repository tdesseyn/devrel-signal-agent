"""Normalize free-text public locations to cities and geocode them (OpenStreetMap Nominatim).

Nominatim usage policy: max 1 request/second, identify the app, cache results. We do all three.
Country-only or joke locations ('Earth', 'localhost') are dropped from the city map.
"""
import re
import time

NOMINATIM = "https://nominatim.openstreetmap.org/search"

ALIASES = {
    "sf": "San Francisco, CA", "san francisco": "San Francisco, CA", "bay area": "San Francisco, CA",
    "sf bay area": "San Francisco, CA", "silicon valley": "San Jose, CA", "nyc": "New York, NY",
    "new york": "New York, NY", "new york city": "New York, NY", "brooklyn": "New York, NY",
    "la": "Los Angeles, CA", "bengaluru": "Bangalore, India", "bangalore": "Bangalore, India",
    "london": "London, UK", "berlin": "Berlin, Germany", "paris": "Paris, France",
}
# City-states and capitals Nominatim returns at state/region level; pinned so they are not dropped.
CITY_STATES = {
    "singapore": ("Singapore", 1.2903, 103.852), "新加坡": ("Singapore", 1.2903, 103.852),
    "hong kong": ("Hong Kong", 22.3193, 114.1694), "moscow": ("Moscow, Russia", 55.7558, 37.6173),
    "beijing": ("Beijing, China", 39.9042, 116.4074), "shanghai": ("Shanghai, China", 31.2304, 121.4737),
}
JUNK = {"earth", "world", "internet", "remote", "localhost", "everywhere", "planet earth",
        "global", "worldwide", "the internet", "home", "virtual", "online", "cloud", "127.0.0.1"}


def normalize(raw):
    if not raw:
        return ""
    s = re.sub(r"[^\w\s,.'-]", " ", raw).strip()
    s = re.sub(r"\s+", " ", s)
    low = s.lower()
    if low in JUNK or len(low) < 2:
        return ""
    for k, v in ALIASES.items():
        if low == k or low.startswith(k + ","):
            return v
    # drop trailing noise like 'Remote' in 'Austin, TX / Remote'
    return s.split("/")[0].split("|")[0].strip()


class Geocoder:
    def __init__(self, http, store, log):
        self.http, self.store, self.log = http, store, log
        self.last = 0.0

    def geocode(self, raw):
        norm = normalize(raw)
        if not norm:
            return None
        cs = CITY_STATES.get(norm.lower().split(",")[0].strip())
        if cs:
            return {"city": cs[0], "lat": cs[1], "lon": cs[2]}
        hit = self.store.geo_get(norm)
        if hit is not None:
            return hit if hit["city"] else None
        wait = 1.1 - (time.time() - self.last)
        if wait > 0 and not self.http.replay:
            time.sleep(wait)
        self.last = time.time()
        try:
            res = self.http.request("nominatim", "GET", NOMINATIM, params={
                "q": norm, "format": "json", "limit": 1, "addressdetails": 1, "accept-language": "en"})
        except Exception as e:
            self.log(f"  geocode failed '{norm}': {e}")
            return None
        if not res:
            self.store.geo_put(norm, "", 0, 0)
            return None
        r = res[0]
        addr = r.get("address", {})
        city = addr.get("city") or addr.get("town") or addr.get("municipality") or addr.get("village")
        if not city and r.get("addresstype") in ("city", "town"):
            city = r.get("name")
        if not city:  # country-level or state-level only: too coarse for a city map
            self.store.geo_put(norm, "", 0, 0)
            return None
        for junk in ("Greater ", "City of ", " Municipality"):
            city = city.replace(junk, "").strip()
        cc = (addr.get("country_code") or "").upper()
        label = f"{city}, {addr.get('state') if cc == 'US' and addr.get('state') else addr.get('country', '')}".strip(", ")
        out = {"city": label, "lat": float(r["lat"]), "lon": float(r["lon"])}
        self.store.geo_put(norm, out["city"], out["lat"], out["lon"])
        return out
