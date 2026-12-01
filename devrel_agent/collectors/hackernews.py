"""Hacker News collector via the public Algolia HN Search API (https://hn.algolia.com/api)."""
import datetime as dt
import hashlib
import html
import re

API = "https://hn.algolia.com/api/v1/search_by_date"


def _clean(s):
    return re.sub(r"<[^>]+>", " ", html.unescape(s or "")).strip()


def collect(http, cfg, log, today=None):
    hc = cfg["hackernews"]
    today = today or dt.date.today()
    since = int(dt.datetime.combine(today - dt.timedelta(days=cfg["icp"].get("lookback_days", 90)),
                                    dt.time(), tzinfo=dt.timezone.utc).timestamp())
    out, seen = [], set()
    for q in hc.get("queries", []):
        for tag in ("story", "comment"):
            try:
                data = http.request("hn", "GET", API, params={
                    "query": q, "tags": tag, "hitsPerPage": hc.get("per_query", 15),
                    "numericFilters": f"created_at_i>{since}"})
            except Exception as e:
                log(f"  hn search failed '{q}': {e}")
                continue
            hits = data.get("hits", [])
            kept = 0
            for h in hits:
                oid = h.get("objectID")
                if oid in seen:
                    continue
                points = h.get("points") or 0
                if tag == "story" and points < hc.get("min_points", 2):
                    continue
                seen.add(oid)
                kept += 1
                title = h.get("title") or f"Comment on: {h.get('story_title') or ''}"
                body = _clean(h.get("story_text") or h.get("comment_text") or "")
                created = dt.datetime.utcfromtimestamp(h.get("created_at_i", 0)).date().isoformat()
                out.append({
                    "id": hashlib.sha1(f"hn|{oid}".encode()).hexdigest()[:16],
                    "channel": "hackernews",
                    "source": "hn_algolia",
                    "title": title,
                    "url": f"https://news.ycombinator.com/item?id={oid}",
                    "snippet": body[:4000],
                    "created_at": created,
                    "engagement": int(points) + int(h.get("num_comments") or 0),
                    "city": "",
                })
            log(f"  hn '{q}' [{tag}] -> {kept}")
    return out
