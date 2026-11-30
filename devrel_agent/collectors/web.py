"""Open-web collector powered by Nimble Search, Extract, and Agent."""
import datetime as dt
import hashlib
import re


def _id(*parts):
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def _channel_for(url, default):
    if "reddit.com" in url:
        return "reddit"
    if "news.ycombinator.com" in url:
        return "hackernews"
    if "github.com" in url:
        return "github_issue" if "/issues/" in url or "/discussions/" in url else "github_repo"
    if any(d in url for d in ("luma.com", "lu.ma", "meetup.com")):
        return "event"
    return default


def search_signals(nimble, cfg, log):
    """Run every configured Nimble Search query and normalize results into signals."""
    sc = cfg["nimble_search"]
    exclude = cfg["guardrails"].get("exclude_domains", [])
    out, seen = [], set()
    for q in sc["queries"]:
        try:
            results = nimble.search(q["query"], max_results=sc.get("max_results", 10),
                                    include_domains=q.get("include_domains"),
                                    exclude_domains=None if q.get("include_domains") else exclude)
        except Exception as e:  # keep going: one failed query should not sink the run
            log(f"  nimble search failed for '{q['query'][:40]}': {e}")
            continue
        log(f"  nimble search [{q['channel']}] '{q['query'][:50]}' -> {len(results)} results")
        for r in results:
            url = r.get("url", "")
            if not url or url in seen or any(d in url for d in exclude):
                continue
            seen.add(url)
            out.append({
                "id": _id("web", url),
                "channel": _channel_for(url, q["channel"]),
                "source": "nimble_search",
                "title": r.get("title", "").strip(),
                "url": url,
                "snippet": (r.get("description") or "") + " " + (r.get("content") or ""),
                "created_at": "",
                "engagement": 0,
                "city": "",
            })
    return out


BLOCK_MARKERS = ("complete the challenge", "verify you are human", "are you a robot",
                 "document.addEventListener(\"DOMContentLoaded\"", "access denied")


def deepen(nimble, signals, cfg, log):
    """Agentic step: read the most promising pages in full with Nimble Extract.

    The agent only spends Extract calls on signals that already scored well from
    their snippet, and skips Reddit (it serves a bot challenge even to rendered drivers
    in our tests, so we keep Reddit at snippet level rather than fight it).
    Returns the number of pages read.
    """
    ec = cfg["nimble_extract"]
    picks = [s for s in signals
             if s["score"] >= ec.get("min_score_to_extract", 30)
             and s["channel"] not in ("reddit", "event", "github_repo")
             and not s.get("extracted")]
    # Prefer pages no other API covers well (blogs, forums, HN threads) over GitHub issues.
    pref = {"devto": 0, "hackernews": 1, "github_issue": 2}
    picks = sorted(picks, key=lambda s: (pref.get(s["channel"], 0), -s["score"]))[: ec.get("max_pages", 8)]
    n = 0
    for s in picks:
        try:
            md, raw = nimble.extract(s["url"])
        except Exception as e:
            log(f"  nimble extract failed {s['url'][:60]}: {e}")
            continue
        n += 1
        if not md or any(m.lower() in md.lower()[:2000] for m in BLOCK_MARKERS):
            log(f"  nimble extract {s['url'][:60]} -> blocked/empty, keeping snippet")
            continue
        s["snippet"] = (s.get("snippet", "") + "\n" + md[:3000]).strip()
        s["extracted"] = True
        date = _find_date(md)
        if date and not s.get("created_at"):
            s["created_at"] = date
        log(f"  nimble extract {s['url'][:60]} -> {len(md)} chars")
    return n


def _find_date(text):
    m = re.search(r"\b(20\d\d)-(\d\d)-(\d\d)\b", text)
    if m:
        return m.group(0)
    m = re.search(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* (\d{1,2}),? (20\d\d)\b", text)
    if m:
        try:
            return dt.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%b %d %Y").date().isoformat()
        except ValueError:
            return ""
    return ""


EVENT_SCHEMA = {
    "type": "object",
    "properties": {"events": {"type": "array", "items": {"type": "object", "properties": {
        "name": {"type": "string"}, "city": {"type": "string"}, "country": {"type": "string"},
        "date": {"type": "string", "description": "YYYY-MM-DD"}, "url": {"type": "string"},
        "audience_summary": {"type": "string"}},
        "required": ["name", "city", "date", "url"]}}},
    "required": ["events"],
}


def agent_events(nimble, cfg, log, today=None):
    """One Nimble Agent run that researches upcoming ICP events and returns structured JSON."""
    ac = cfg.get("nimble_agent", {})
    if not ac.get("enabled", True):
        return [], {}
    today = today or dt.date.today()
    start = (today + dt.timedelta(days=1)).isoformat()
    end = (today + dt.timedelta(days=95)).isoformat()
    prompt = " ".join(ac["prompt"].format(start=start, end=end).split())
    res = nimble.agent(prompt, EVENT_SCHEMA, effort=ac.get("effort", "low"))
    events = ((res.get("content") or {}).get("events")) or []
    log(f"  nimble agent -> {len(events)} events, {len(res.get('sources') or [])} cited sources")
    out = []
    for e in events:
        city = ", ".join(x for x in (e.get("city"), e.get("country")) if x)
        out.append({
            "id": _id("event", e.get("url", ""), e.get("name", "")),
            "channel": "event",
            "source": "nimble_agent",
            "title": e.get("name", ""),
            "url": e.get("url", ""),
            "snippet": e.get("audience_summary", ""),
            "created_at": e.get("date", ""),
            "engagement": 0,
            "city": city,
        })
    meta = {"sources": res.get("sources"), "trust": res.get("trust"), "stats": res.get("stats")}
    return out, meta


def guess_event_city(signal):
    """Pull a city from an event page snippet (e.g. 'Location Foundations ..., Seattle, WA')."""
    m = re.search(r"([A-Z][a-zA-Z .'-]+),\s*([A-Z]{2})\s+\d{5}", signal.get("snippet", ""))
    if m:
        return f"{m.group(1).split(',')[-1].strip()}, {m.group(2)}"
    for city in ("San Francisco", "New York", "Seattle", "Boston", "Austin", "London", "Berlin",
                 "Toronto", "Chicago", "Los Angeles", "Nashville", "Houston", "Denver", "Paris",
                 "Bangalore", "Bengaluru", "Singapore", "Tel Aviv", "Wellington", "Sydney", "Atlanta",
                 "Miami", "Washington", "Amsterdam", "Dublin", "Madrid", "Lisbon", "Warsaw", "Tokyo"):
        if city.lower() in (signal.get("title", "") + " " + signal.get("snippet", "")).lower():
            return city
    if "virtual" in (signal.get("title", "") + signal.get("snippet", "")).lower():
        return "Virtual"
    return ""
