"""The DevRel Signal Agent: plan > discover > score > deepen > locate > recommend > report.

The loop is deterministic and auditable on purpose. The "agentic" decisions are explicit:
  - which pages are worth a paid Extract call (only ones that already scored well),
  - which accounts are worth a location lookup (owners of the highest-scoring signals),
  - which action each signal gets (answer, contribute, attend), and in which city to show up.
"""
import datetime as dt
import json
import time
import uuid
from pathlib import Path

import yaml

from . import event_scoring, heatmap, recommend, report, scoring
from .collectors import github, hackernews, web
from .geo import Geocoder
from .http import CachedHTTP
from .nimble import Nimble
from .store import Store


def run(config_path, out_dir, db_path, budget_nimble=60, replay=False, skip_agent=False, verbose=True, as_of=None):
    t0 = time.time()
    cfg = yaml.safe_load(Path(config_path).read_text())
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    today = as_of or dt.date.today()
    logs = []

    def log(msg):
        logs.append(msg)
        if verbose:
            print(msg, flush=True)

    store = Store(db_path)
    if replay and as_of is None:
        # Queries include date windows (last 90 days, pushed in the last 45 days), so a replay must
        # rerun "as of" the day the cache was filled, or every cached query misses.
        today = store.last_live_date() or today
    http = CachedHTTP(store, run_id, {"nimble": budget_nimble, "github": 120, "hn": 40, "nominatim": 120},
                      replay=replay)
    nimble = Nimble(http)

    log(f"[plan] ICP: {cfg['icp']['description']} | product: {cfg['product']['name']} | "
        f"nimble budget {budget_nimble} live calls{' | REPLAY (cache only), as of ' + today.isoformat() if replay else ''}")

    # ---- discover ----------------------------------------------------------
    log("[discover] Nimble Search across the open web")
    signals = web.search_signals(nimble, cfg, log)
    log("[discover] GitHub REST: open issues + active repos")
    gh_signals, logins = github.collect(http, cfg, log, today)
    signals += gh_signals
    log("[discover] Hacker News (Algolia)")
    signals += hackernews.collect(http, cfg, log, today)
    agent_meta = {}
    if not skip_agent:
        log("[discover] Nimble Agent: researching upcoming ICP events (structured + cited)")
        try:
            ev, agent_meta = web.agent_events(nimble, cfg, log, today)
            signals += ev
        except Exception as e:
            log(f"  nimble agent failed: {e}")

    # de-dupe by URL, keep the richer record
    by_url = {}
    for s in signals:
        k = s["url"].split("#")[0].rstrip("/")
        if k not in by_url or len(s.get("snippet", "")) > len(by_url[k].get("snippet", "")):
            by_url[k] = s
    signals = recommend.classify_landscape(list(by_url.values()), cfg)
    log(f"[discover] {len(signals)} unique public signals")

    # ---- score, deepen, re-score -------------------------------------------
    signals = scoring.score_all(signals, cfg, today)
    n_event_calls = 0
    if cfg.get("event_scoring"):
        ec = cfg["event_scoring"]
        signals = [s for s in signals if not (s["channel"] == "event" and
                                              any(p in s["url"] for p in ec.get("exclude_url_patterns", [])))]
        events = [s for s in signals if s["channel"] == "event"]  # already sorted by first-pass event score
        log(f"[research] Nimble Extract (and Search when needed) on {len(events)} event pages for agenda and speakers")
        n_event_calls = event_scoring.research_events(nimble, events, cfg, log)
    log("[deepen] Nimble Extract on the most promising pages")
    n_extract = web.deepen(nimble, signals, cfg, log)
    signals = scoring.score_all(signals, cfg, today)
    signals = recommend.quality_filter(signals, cfg)  # input is sorted, so the best issue per repo survives
    # drop past events
    signals = [s for s in signals if not (s["channel"] == "event" and (
        s.get("event_past") or (s["components"].get("recency") == 0 and s.get("created_at"))))]

    # ---- locate -------------------------------------------------------------
    log("[locate] public GitHub locations for top signals + event cities")
    ranked_logins = [s["_login"] for s in signals if s.get("_login")]
    sample_logins = github.heatmap_sample(http, cfg, log, today)
    locs = github.lookup_locations(http, ranked_logins + sample_logins,
                                   cfg["github"].get("max_location_lookups", 40), log)
    geo = Geocoder(http, store, log)
    points = []
    for s in signals:
        raw = locs.get(s.get("_login", "")) if s.get("_login") else None
        if s["channel"] == "event":
            raw = s.get("city") or web.guess_event_city(s)
        if not raw or raw == "Virtual":
            continue
        g = geo.geocode(raw)
        if not g:
            continue
        s["city"] = g["city"]
        s["city_key"] = g["city"]
        points.append({"city": g["city"], "lat": g["lat"], "lon": g["lon"],
                       "kind": "event" if s["channel"] == "event" else "builder",
                       "weight": 1.5 if s["channel"] == "event" else 1 + s["score"] / 50,
                       "label": f"{s.get('created_at', '')} {s['title'][:60]}"})
    signal_logins = set(ranked_logins)
    for login in dict.fromkeys(sample_logins):
        if login in signal_logins or login not in locs:
            continue
        g = geo.geocode(locs[login])
        if g:
            points.append({"city": g["city"], "lat": g["lat"], "lon": g["lon"], "kind": "builder",
                           "weight": 1.0, "label": ""})
    city_rank_list = heatmap.build(points, str(out / "heatmap.html"),
                                   f"Where '{cfg['icp']['description']}' builders are")
    city_rank = {c["city"]: c["weight"] for c in city_rank_list}
    log(f"[locate] {len(points)} located signals across {len(city_rank_list)} cities")

    # ---- recommend ----------------------------------------------------------
    signals = recommend.recommend(signals, cfg)
    plan = recommend.playbook(signals, city_rank,
                              events_n=(cfg.get("event_scoring") or {}).get("report_top_n"))
    for s in signals:
        s.pop("_login", None)
        s.pop("_body_len", None)  # never persist account handles beyond the run
        s.pop("event_research", None)  # page text stays in the HTTP cache, not in outputs

    # ---- report -------------------------------------------------------------
    store.save_signals(run_id, signals)
    calls = store.call_summary(run_id)
    live_nimble = sum(c["n"] for c in calls if c["service"] == "nimble" and not c["cached"])
    meta = {
        "run_id": run_id, "date": today.isoformat(), "seconds": round(time.time() - t0, 1),
        "signals": len(signals), "extract_pages": n_extract, "event_research_live_calls": n_event_calls, "nimble_live_calls": live_nimble,
        "nimble_live_calls_lifetime": store.lifetime_live("nimble"), "replay": replay,
        "calls": calls, "agent_sources": len((agent_meta or {}).get("sources") or []),
        "agent_stats": (agent_meta or {}).get("stats"),
    }
    report.write(out, cfg, signals, plan, city_rank_list, meta, logs, agent_meta)
    log(f"[done] {len(signals)} signals, {live_nimble} live Nimble calls, "
        f"{meta['seconds']}s. Outputs in {out}/")
    return meta
