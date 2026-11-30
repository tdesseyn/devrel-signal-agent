"""Offline unit tests for scoring and guardrails. Run: python -m pytest -q  (or python tests/test_core.py)"""
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import datetime as dt  # noqa: E402

from devrel_agent.event_scoring import research_events, score_event  # noqa: E402
from devrel_agent.http import CacheMiss, scrub_emails  # noqa: E402
from devrel_agent.recommend import classify_landscape, playbook, recommend, scrub  # noqa: E402
from devrel_agent.scoring import score_all, score_signal  # noqa: E402

CFG = yaml.safe_load((Path(__file__).resolve().parents[1] / "config" / "icp.yaml").read_text())


def sig(**kw):
    base = {"id": "x", "channel": "hackernews", "source": "test", "title": "", "url": "https://example.com/a",
            "snippet": "", "created_at": "", "engagement": 0, "city": ""}
    base.update(kw)
    return base


def test_pain_question_outranks_generic():
    hot = score_signal(sig(title="Ask HN: my langchain agent keeps getting blocked by captcha, best search api?"), CFG)
    cold = score_signal(sig(title="I like turtles"), CFG)
    assert hot["score"] > 40 > cold["score"]


def test_whole_word_matching():
    s = score_signal(sig(title="storage example for an exact user-agent string"), CFG)
    joined = " ".join(s["reasons"])
    assert "rag" not in joined and "exa" not in joined and "builder: agent" not in joined


def test_scrub_removes_contact_info_but_keeps_dates():
    out = scrub("mail me at jane.doe@corp.io or call 615-555-1234, posted 2026-11-25")
    assert "@" not in out and "555" not in out and "2026-11-25" in out
    assert scrub_emails({"a": ["x@y.com"]}) == {"a": ["[removed]"]}


def test_own_pages_dropped_and_competitors_tagged():
    sigs = [sig(url="https://github.com/Nimbleway/agent-skills"), sig(url="https://github.com/firecrawl/firecrawl")]
    kept = classify_landscape(sigs, CFG)
    assert len(kept) == 1 and kept[0]["competitor"] == "firecrawl"


def test_every_draft_needs_human_approval_and_discloses():
    s = score_signal(sig(title="scraping blocked for my agent?"), CFG)
    s["competitor"] = ""
    recommend([s], CFG)
    assert s["draft"].startswith("[DRAFT, human approval required]")
    assert "i work on devrel at nimble" in s["draft"].lower()


# ---- event score ---------------------------------------------------------------
TODAY = dt.date(2026, 11, 25)


def ev(title, days_out=40, summary="", research="", url="https://example.com/e"):
    s = sig(channel="event", title=title, snippet=summary, url=url,
            created_at=(TODAY + dt.timedelta(days=days_out)).isoformat() if days_out is not None else "")
    if research:
        s["event_research"] = {"text": research, "sources": ["page"]}
    score_signal(s, CFG, TODAY)
    return score_event(s, CFG, TODAY)


AGENT_AGENDA = """## Agenda
## Talk: Building browser agents with LangGraph
## Workshop: MCP servers for live web data
## Panel: Evaluating tool calling in production agents
## Talk: RAG over fresh web pages
## Speakers
Jane Roe, Staff Engineer at Shopify
Sam Poe, Head of AI at Expedia
Lee Zoe, Founder at a Databricks partner
## Call for speakers
Apply to speak: lightning talk and demo slots are open.
Hands-on hackathon for builders and engineers.
"""

EXEC_PAGE = """## Agenda
## Keynote: Digital transformation for the board
## Panel: Leadership in uncertain times
## Session: Building a resilient culture
A summit for executives and C-suite decision makers. CXO roundtables.
"""


def test_event_parts_capped_and_total_in_range():
    s = ev("AI Agents Hackathon", research=AGENT_AGENDA)
    w = CFG["event_scoring"]["weights"]
    for part in ("ai_focus", "industry_fit", "builder_audience", "speaking", "timing", "keyword"):
        assert 0 <= s["components"][part] <= w[part], part
    assert 0 <= s["score"] <= 100


def test_builder_ai_event_beats_executive_summit():
    good = ev("AI Agents Hackathon", research=AGENT_AGENDA)
    bad = ev("Leadership Summit", research=EXEC_PAGE)
    assert good["score"] > bad["score"] + 30
    assert good["components"]["builder_audience"] > bad["components"]["builder_audience"]
    assert any("minus" in r for r in bad["reasons"])


def test_agenda_share_drives_ai_focus():
    ai_heavy = ev("Tech Days", research=AGENT_AGENDA)
    ai_light = ev("Tech Days", research=EXEC_PAGE)
    assert ai_heavy["components"]["ai_focus"] > ai_light["components"]["ai_focus"]
    assert any("4 of 4 agenda items" in r for r in ai_heavy["reasons"])


def test_industry_fit_counts_target_industries():
    s = ev("AI Agents Hackathon", research=AGENT_AGENDA)
    why = next(r for r in s["reasons"] if r.startswith("industry fit"))
    assert s["components"]["industry_fit"] > 10 and "ecommerce retail" in why and "travel" in why


def test_speaking_open_vs_closed():
    open_ = ev("AI Agents Meetup", research="## Call for speakers\nApply to speak at our next meetup.")
    closed = ev("AI Agents Meetup", research="The CFP is closed. Thanks to everyone who applied.")
    assert open_["speaking_open"] and open_["components"]["speaking"] == CFG["event_scoring"]["weights"]["speaking"]
    assert not closed["speaking_open"] and closed["components"]["speaking"] < 2


def test_timing_window_and_past_events():
    past = ev("AI Agents Meetup", days_out=-3)
    soon = ev("AI Agents Meetup", days_out=3)
    ideal = ev("AI Agents Meetup", days_out=40)
    far = ev("AI Agents Meetup", days_out=200)
    assert past["event_past"] and past["components"]["timing"] == 0
    assert ideal["components"]["timing"] > far["components"]["timing"] > soon["components"]["timing"]


def test_event_without_research_degrades_to_agent_fields():
    s = ev("Agentic AI Builders Night", summary="hands-on demos for engineers building AI agents")
    assert s["score"] > 20
    assert any("Agent fields only" in r for r in s["reasons"])
    assert any("no agenda found" in r for r in s["reasons"])


def test_events_to_attend_sorted_by_score():
    a = ev("Leadership Summit London", research=EXEC_PAGE)
    b = ev("AI Agents Hackathon NYC", research=AGENT_AGENDA)
    for s in (a, b):
        s["competitor"] = ""
    a["city_key"], b["city_key"] = "London", "New York"
    recommend([a, b], CFG)
    plan = playbook([a, b], {"London": 99.0, "New York": 1.0})  # London's big city weight must not win
    assert [s["title"] for s in plan["events_to_attend"]] == ["AI Agents Hackathon NYC", "Leadership Summit London"]


class _FakeHTTP:
    def __init__(self, budget=None):
        self.spent, self.budget = {}, budget

    def remaining(self, service):
        return None if self.budget is None else self.budget - self.spent.get(service, 0)


class _FakeNimble:
    """Offline stand-in: 'live' calls just count; cache_only calls miss, like a cold cache."""
    def __init__(self, budget=None, cached=()):
        self.http, self.cached, self.live = _FakeHTTP(budget), set(cached), []

    def _go(self, key, cache_only, payload):
        if key in self.cached:
            return payload
        if cache_only:
            raise CacheMiss(key)
        self.http.spent["nimble"] = self.http.spent.get("nimble", 0) + 1
        self.live.append(key)
        return payload

    def extract(self, url, cache_only=False):
        return self._go(url, cache_only, (AGENT_AGENDA, {}))

    def search(self, query, cache_only=False, **kw):
        return self._go(query, cache_only, [{"title": "x", "url": "https://x.example", "description": "talk"}])


def test_event_research_respects_call_cap_and_uses_cache():
    events = [ev(f"AI Agents Night {i}", url=f"https://luma.com/e{i}") for i in range(6)]
    cfg = dict(CFG, event_scoring=dict(CFG["event_scoring"], research=dict(CFG["event_scoring"]["research"],
                                                                         max_calls=2)))
    fake = _FakeNimble(cached={"https://luma.com/e5"})
    spent = research_events(fake, events, cfg, lambda m: None)
    assert spent == 2 and len(fake.live) == 2
    read = [s for s in events if s["event_research"]["sources"]]
    assert len(read) == 3  # two live reads plus one free cached read


def test_event_research_replay_cold_cache_does_not_crash():
    events = [ev("AI Agents Night", url="https://agentconfs.com/events/x")]
    fake = _FakeNimble(budget=0)
    assert research_events(fake, events, CFG, lambda m: None) == 0
    s = score_all(events, CFG, TODAY)[0]
    assert s["score"] > 0 and any("Agent fields only" in r for r in s["reasons"])


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


def test_replay_as_of_uses_last_live_date(tmp_path):
    """Replay must rerun as of the cached day, since queries carry date windows."""
    import datetime as dt
    import time
    from devrel_agent.store import Store
    s = Store(str(tmp_path / "t.db"))
    assert s.last_live_date() is None
    s.log_call("r1", "github", "/search", cached=False, ok=True)
    s.log_call("r2", "nimble", "/search", cached=True, ok=True)
    assert s.last_live_date() == dt.date.fromtimestamp(time.time())
