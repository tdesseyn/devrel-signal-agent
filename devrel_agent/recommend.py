"""Turn scored signals into DevRel actions, with guardrails built in.

Every outreach artifact is a DRAFT. Nothing is ever posted by this agent.
Drafts lead with help, disclose affiliation, and never include a sales ask.
"""
import re

EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.-])?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)")

ACTIONS = {
    "hackernews": "answer_thread",
    "reddit": "answer_thread",
    "devto": "comment_or_respond_with_post",
    "github_issue": "contribute_fix_or_example",
    "github_repo": "contribute_demo_integration",
    "event": "attend_or_speak",
}


def scrub(text):
    """Guardrail: strip anything that looks like personal contact info before storage."""
    return PHONE.sub("[removed]", EMAIL.sub("[removed]", text or ""))


def _draft(s, cfg):
    p = cfg["product"]
    disc = p.get("disclosure", f"full disclosure, i work at {p['name']}")
    a = s["action"]
    pain = next((r.split(": ", 1)[1] for r in s.get("reasons", []) if r.startswith("pain:")), "")
    tips = cfg.get("help_tips", {})
    tip = next((tips[t.strip()] for t in pain.split(",") if t.strip() in tips), tips.get("default", ""))
    if a in ("answer_thread", "comment_or_respond_with_post"):
        return (f"[DRAFT, human approval required] ran into this too ({pain or 'live web data for agents'}). "
                f"one thing that helped: {tip}. "
                f"if you want a managed option, {p['name']} handles search + extraction for agents "
                f"({p['docs_url']}). {disc}.")
    if a == "contribute_fix_or_example":
        return (f"[DRAFT, human approval required] offer a minimal working example for this issue as a gist or PR. "
                f"Lead with the fix ({tip}); mention {p['name']} only as one option. {disc}.")
    if a == "contribute_demo_integration":
        return (f"[DRAFT, human approval required] open an issue first asking maintainers if they would take "
                f"{p['name']} as an optional search/extract provider or example. Only build the PR if they say yes.")
    if a == "competitor_watch":
        return (f"[INTERNAL] competitor-owned page ({s['competitor']}). Note the pain it targets; "
                "write the more honest, more technical version. Do not reply on their turf.")
    if a == "oss_landscape":
        return ("[INTERNAL] open-source tool in our category. Study what developers star it for; "
                "if it has a pluggable provider interface, ask maintainers whether a hosted provider option "
                "is welcome before proposing one.")
    if a == "attend_or_speak":
        if s.get("self_present"):
            return (f"[DRAFT, human approval required] {p['name']} already appears on this event page: check with "
                    "the team who owns it, then join as a builder table or demo helper. No badge scanning.")
        if s.get("speaking_open"):
            return ("[DRAFT, human approval required] speaking looks open: submit a hands-on talk or demo "
                    "(live web data for agents), then attend and run a builder table. No badge scanning.")
        return ("[DRAFT, human approval required] check CFP or ask organizers about a 10-min demo slot; "
                "otherwise attend and run a builder table. No badge scanning.")
    return f"[DRAFT, human approval required] write a short reply or post that helps first. {disc}."


def _owner_or_host(url):
    m = re.match(r"https?://(?:www\.)?github\.com/([^/]+)", url)
    if m:
        return m.group(1).lower()
    m = re.match(r"https?://(?:www\.)?([^/]+)", url)
    return m.group(1).lower() if m else ""


def classify_landscape(signals, cfg):
    """Drop our own pages; tag competitor-owned pages. Matched on URL owner/host only,
    because a developer *mentioning* a competitor is a great signal, not a competitor page."""
    land = cfg.get("landscape", {})
    me = [x.lower() for x in land.get("self", [])]
    comp = [x.lower() for x in land.get("competitors", [])]
    kept = []
    for s in signals:
        who = _owner_or_host(s["url"])
        if any(m in who for m in me):
            continue
        s["competitor"] = next((c for c in comp if c in who), "")
        kept.append(s)
    return kept


def quality_filter(signals, cfg):
    """Drop auto-generated, off-language, and repo-flooding signals before ranking."""
    q = cfg.get("quality", {})
    min_ascii = q.get("min_ascii_ratio", 0.0)
    per_repo = q.get("max_per_repo", 0)
    kept, repo_count = [], {}
    for s in signals:
        title = s.get("title", "")
        if title and sum(c.isascii() for c in title) / len(title) < min_ascii:
            continue
        c = s.get("components", {})
        if q.get("all_require_builder") and s["channel"] != "event" and not c.get("builder"):
            continue
        if s["channel"] == "github_issue":
            if "[bot]" in s.get("_login", "") or s.get("_body_len", 0) > q.get("issue_max_body_chars", 10**9):
                continue
            if q.get("issue_topic_in_head"):
                head = (s["title"] + " " + s.get("snippet", "")[:800]).lower()
                if not any(t in head for t in cfg["scoring"]["category_terms"]) and \
                        not any(t in head for t in ("scrap", "search", "crawl", "fetch", "browse")):
                    continue
            if "builder" in q.get("issue_requires", []) and not c.get("builder"):
                continue
            if "pain_or_category" in q.get("issue_requires", []) and not (c.get("pain") or c.get("category")):
                continue
            repo = "/".join(s["url"].split("/")[3:5])
            if per_repo and repo_count.get(repo, 0) >= per_repo:
                continue
            repo_count[repo] = repo_count.get(repo, 0) + 1
        kept.append(s)
    return kept


def recommend(signals, cfg):
    for s in signals:
        s["action"] = ACTIONS.get(s["channel"], "comment_or_respond_with_post")
        if s.get("competitor"):
            s["action"] = "competitor_watch"
        elif s["channel"] == "github_repo" and any(
                t in s["title"].lower() for t in cfg.get("oss_landscape_terms", [])):
            s["action"] = "oss_landscape"
        s["snippet"] = scrub(s.get("snippet", ""))
        s["draft"] = _draft(s, cfg)
    return signals


def playbook(signals, city_rank, top_n=5, events_n=None):
    """Group the best signals into 'where devrel should show up this week'."""
    def best(kind, n=top_n):
        return [s for s in signals if s["action"] == kind][:n]
    return {
        "threads_to_answer": best("answer_thread") + best("comment_or_respond_with_post", 2),
        "issues_to_help_on": best("contribute_fix_or_example"),
        "repos_to_offer_demo": best("contribute_demo_integration"),
        "competitor_content_gaps": best("competitor_watch", 3) + best("oss_landscape", 3),
        # ranked by event score; city weight only breaks ties
        "events_to_attend": sorted(best("attend_or_speak", 50),
                                   key=lambda s: (-s["score"], -city_rank.get(s.get("city_key", ""), 0)))[:events_n or top_n],
    }
