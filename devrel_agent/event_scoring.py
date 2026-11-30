"""Event score: is this event worth a DevRel trip or a talk? Rule-based and explainable.

score (0-100) = ai_focus + industry_fit + builder_audience + speaking + timing + keyword
Every part is capped at its weight from config `event_scoring.weights`, and every part
writes one readable reason, the same way post scores do.

Inputs, cheapest first:
  1. the Nimble Agent's event fields (name, date, city, audience summary), always available
  2. the event page read with Nimble Extract
  3. one Nimble Search for "<event> speakers agenda" when the page has no agenda or speakers
Research calls go through the shared cached, budgeted client, so --replay needs no network.
"""
import datetime as dt
import re

from .http import BudgetExceeded, CacheMiss

AGENDA_HEAD = re.compile(r"\b(agenda|schedule|program|programme|sessions?|talks?|lineup|line-up|tracks?|workshops?)\b")
SPEAKER_HEAD = re.compile(r"\b(speakers?|sponsors?|partners?|hosts?|organi[sz]ers?|lineup|line-up|judges|mentors)\b")
SESSION_MARK = re.compile(r"\b(talk|keynote|panel|workshop|session|fireside|lightning|tutorial|presentation|demo)\b")
ROLE_MARK = re.compile(r"\b(engineer|founder|co-founder|ceo|cto|cpo|head of|vp|director|manager|lead|scientist|"
                       r"developer|advocate|architect|researcher|sponsor|partner|speaker)\b")
TIME_ONLY = re.compile(r"^[\d:\s.apm\-to]+$")
# logistics, CFP formats and sponsorship packages are not talks or speakers
NOT_CONTENT = re.compile(r"\b(speakers?|sponsors?hip|minutes|submission|submit|including questions|register|"
                         r"registration|tickets?|banners?|booth|package|venue|parking|get more info|deadline|apply|call for)\b")


# ---- text helpers -----------------------------------------------------------
def _clean_md(text):
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text or "")       # images
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)           # links keep their text
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[*_`>|]", " ", text)
    text = re.sub(r"[^\x00-\x7f]", " ", text)                      # emojis, zero-width marks
    return text


def _has(text, term):
    return re.search(r"(?<![a-z0-9])" + re.escape(term.lower()) + r"s?(?![a-z0-9])", text) is not None


def _hits(text, terms):
    return [t for t in terms if _has(text, t)]


def _lines(text):
    """Split cleaned text into (line, is_heading) pairs."""
    out = []
    for raw in _clean_md(text).splitlines():
        is_head = raw.lstrip().startswith("#")
        line = re.sub(r"\s+", " ", raw.replace("#", " ")).strip()
        if line:
            out.append((line, is_head))
    return out


def _sections(text):
    """Group lines under their nearest heading so 'Agenda' and 'Speakers' blocks can be found."""
    secs, head, body = [], "", []
    for line, is_head in _lines(text):
        if is_head:
            if body or head:
                secs.append((head, body))
            head, body = line.lower(), []
        else:
            body.append(line)
    secs.append((head, body))
    return secs


def agenda_items(text):
    """Talk-like lines: lines inside an agenda-style section, or lines that name a session format."""
    items = []
    for head, body in _sections(text):
        in_agenda = bool(AGENDA_HEAD.search(head))
        if (in_agenda or SESSION_MARK.search(head)) and 3 <= len(head.split()) <= 25 \
                and not AGENDA_HEAD.fullmatch(head.strip()) and not NOT_CONTENT.search(head):
            items.append(head)  # many pages put each talk title in its own heading
        for line in body:
            n = len(line.split())
            if n < 3 or n > 40 or TIME_ONLY.match(line.lower()) or NOT_CONTENT.search(line.lower()):
                continue
            if in_agenda or SESSION_MARK.search(line.lower()):
                items.append(line)
    return list(dict.fromkeys(items))


def speaker_lines(text):
    """Lines that name a speaker, sponsor or partner (with a role or under a speakers/sponsors heading)."""
    out = []
    for head, body in _sections(text):
        in_sp = bool(SPEAKER_HEAD.search(head))
        for line in body:
            n = len(line.split())
            low = line.lower()
            if n < 2 or n > 20 or re.search(r"\b(sponsorship|package|banners?|booth|tickets?|get more info)\b", low):
                continue
            if (in_sp and n <= 12) or ROLE_MARK.search(low):
                out.append(low)
    return list(dict.fromkeys(out))


def _is_ai_item(line, ec):
    low = line.lower()
    if _hits(low, ec["ai_terms"]["agent"]):
        return 1.0
    if _hits(low, ec["ai_terms"]["general"]):
        return 0.75
    return 0.0


# ---- research (Nimble Extract + Search, cached and budgeted) ------------------
def _excluded(s, ec):
    return any(p in s.get("url", "") for p in ec.get("exclude_url_patterns", []))


def _domain(url):
    m = re.match(r"https?://(?:www\.)?([^/]+)", url or "")
    return m.group(1).lower() if m else ""


def has_agenda(text):
    return len(agenda_items(text)) >= 3 or len(speaker_lines(text)) >= 2


GENERIC = {"the", "and", "for", "with", "conference", "summit", "event", "events", "meetup", "edition",
           "2026", "2027", "2028", "speakers", "agenda", "global", "international"}


def _official_match(s, r, aggs, exclude):
    """A search hit counts as the event's own site only if it shares 2+ distinctive name words."""
    url = r.get("url") or ""
    if not url or _domain(url) in aggs or any(d in url for d in exclude):
        return False
    name = {w for w in re.findall(r"[a-z0-9]+", s.get("title", "").lower()) if len(w) > 2 and w not in GENERIC}
    hay = set(re.findall(r"[a-z0-9]+", (r.get("title", "") + " " + url).lower()))
    return bool(name) and len(name & hay) >= min(2, len(name))


def research_events(nimble, events, cfg, log):
    """Read each event's page (and search for its agenda when the page has none).

    Spends live calls in priority order (highest first-pass score first) and stops going live at
    `research.max_calls` or when the run's Nimble budget is spent. After that, and in --replay,
    it still uses anything already cached, so the result degrades to "cached text + Agent fields".
    Returns the number of live calls spent.
    """
    ec = cfg["event_scoring"]
    rc = ec.get("research", {})
    max_calls = rc.get("max_calls", 20)
    aggs = rc.get("aggregator_domains", [])
    exclude = cfg.get("guardrails", {}).get("exclude_domains", [])
    http = nimble.http
    start = http.spent.get("nimble", 0)

    def live_ok():
        rem = http.remaining("nimble")
        return (http.spent.get("nimble", 0) - start) < max_calls and (rem is None or rem > 0)

    def call(fn, *a, **kw):
        try:
            return fn(*a, cache_only=not live_ok(), **kw)
        except (CacheMiss, BudgetExceeded):
            return None
        except Exception as e:  # a failed page should never sink the run
            log(f"  event research failed ({str(e)[:80]})")
            return None

    def add(s, text, src):
        if not text:
            return
        r = s.setdefault("event_research", {"text": "", "sources": []})
        r["text"] = (r["text"] + "\n" + text).strip()[: rc.get("max_chars", 12000)]
        r["sources"].append(src)

    def do_extract(s, url):
        res = call(nimble.extract, url)
        if res and res[0]:
            add(s, res[0], "page" if url == s["url"] else "official site")
            return True
        return False

    def do_search(s):
        q = rc.get("search_query", "{name} speakers agenda").format(name=s["title"])
        res = call(nimble.search, q, max_results=rc.get("search_results", 8), exclude_domains=exclude)
        if res is None:
            return None
        text = "\n".join(f"## {r.get('title', '')}\n{r.get('description') or ''}\n{(r.get('content') or '')[:1500]}"
                         for r in res)
        add(s, text, "search")
        return res

    lead = ec.get("timing", {}).get("min_lead_days", 0)

    def too_soon(s):  # no point paying to read about an event we cannot plan for
        try:
            return (dt.date.fromisoformat(s["created_at"][:10]) - dt.date.today()).days < lead
        except (KeyError, ValueError):
            return False

    todo = [s for s in events if not _excluded(s, ec) and not s.get("event_past") and not too_soon(s)]
    # dated events first (real events beat group pages and calendars), then by first-pass score
    todo.sort(key=lambda s: (not s.get("created_at"), -s.get("score", 0)))
    def first_read(s):
        s.setdefault("event_research", {"text": "", "sources": []})
        if _domain(s["url"]) in aggs:
            search_hits[s["id"]] = do_search(s) or []
        else:
            do_extract(s, s["url"])

    def second_read(s):
        if has_agenda(s["event_research"]["text"]):
            return
        if _domain(s["url"]) in aggs:
            official = next((r.get("url") for r in search_hits.get(s["id"], [])
                             if _official_match(s, r, aggs, exclude)), None)
            if official:
                do_extract(s, official)
        elif "search" not in s["event_research"]["sources"]:
            do_search(s)

    search_hits = {}
    dated = [s for s in todo if s.get("created_at")]
    undated = [s for s in todo if not s.get("created_at")]
    for s in dated:      # pass 1: one read per dated event, so coverage comes before depth
        first_read(s)
    for s in dated:      # pass 2: a second read only where the first found no agenda or speakers
        second_read(s)
    for s in undated:    # pass 3: group pages and calendars with no date, if budget is left
        first_read(s)
    spent = http.spent.get("nimble", 0) - start
    read = sum(1 for s in todo if s["event_research"]["sources"])
    log(f"  event research: {read} of {len(todo)} events have page/search text, {spent} live Nimble calls")
    return spent


# ---- scoring ------------------------------------------------------------------
def _timing(s, ec, today):
    tc = ec["timing"]
    if not s.get("created_at"):
        return tc.get("no_date_credit", 0.15), "no date found", False
    try:
        d = dt.date.fromisoformat(s["created_at"][:10])
    except ValueError:
        return tc.get("no_date_credit", 0.15), "date unreadable", False
    days = (d - today).days
    if days < 0:
        return 0.0, f"past ({-days} days ago)", True
    lo, a, b, hi = tc["min_lead_days"], tc["ideal_from_days"], tc["ideal_to_days"], tc["horizon_days"]
    if days < lo:
        return 0.25, f"in {days} days, too soon to plan a talk", False
    if days < a:
        return 0.25 + 0.75 * (days - lo) / max(1, a - lo), f"in {days} days, tight but doable", False
    if days <= b:
        return 1.0, f"in {days} days, good planning window", False
    if days <= hi:
        return 1.0 - 0.6 * (days - b) / max(1, hi - b), f"in {days} days", False
    return 0.3, f"in {days} days, far out", False


def score_event(s, cfg, today=None):
    """Overwrite a scored event signal's score, reasons and components with the event score."""
    ec = cfg["event_scoring"]
    w = ec["weights"]
    today = today or dt.date.today()
    research = (s.get("event_research") or {}).get("text", "")
    head = f"{s.get('title', '')}\n{s.get('snippet', '')}"
    full = f"{head}\n{research}"
    low_full = _clean_md(full).lower()
    low_head = _clean_md(head).lower()
    reasons = []

    # 1. AI focus: by name/summary, then by share of agenda items
    name_agent = bool(_hits(low_head, ec["ai_terms"]["agent"]))
    name_ai = name_agent or bool(_hits(low_head, ec["ai_terms"]["general"]))
    name_score = 1.0 if name_agent else 0.75 if name_ai else 0.0
    items = agenda_items(research)
    vals = [_is_ai_item(x, ec) for x in items]
    # Smoothed share: a few agenda lines only nudge the name-based prior, a full agenda decides it.
    prior, k = 0.7 * name_score, ec.get("agenda_prior_weight", 3)
    share = (sum(vals) + k * prior) / (len(vals) + k)
    ai = w["ai_focus"] * (0.4 * name_score + 0.6 * share)
    if items:
        why = f"{sum(1 for v in vals if v)} of {len(items)} agenda items AI/agent"
    else:
        why = "no agenda found, judged on name and summary"
    kind = "agent event" if name_agent else "AI event" if name_ai else "not AI by name"
    reasons.append(f"AI focus {ai:.0f}/{w['ai_focus']}: {kind}; {why}")

    # 2. Speaker / sponsor industry fit
    inds = ec["industries"]
    sp = speaker_lines(research)
    found = {k: _hits(low_full, v) for k, v in inds.items()}
    found = {k: v for k, v in found.items() if v}
    breadth = min(1.0, len(found) / 3)
    if len(sp) >= 2:
        matched = sum(1 for line in sp if any(_hits(line, v) for v in inds.values()))
        share = matched / len(sp)
        fit = w["industry_fit"] * min(1.0, 0.6 * min(1.0, share * 2) + 0.4 * breadth)
        why = f"{matched} of {len(sp)} speaker/sponsor lines from target industries"
    else:
        fit = w["industry_fit"] * 0.5 * breadth  # no speaker list: half credit on what is mentioned
        why = "no speaker or sponsor list found"
    if found:
        why += " (" + "; ".join(f"{k.replace('_', ' ')}: {', '.join(v[:2])}" for k, v in list(found.items())[:3]) + ")"
    reasons.append(f"industry fit {fit:.0f}/{w['industry_fit']}: {why}")

    # 3. Builder audience vs executives
    b_hits = _hits(low_full, ec["builder_terms"])
    x_hits = _hits(low_full, ec["executive_terms"])
    b_raw = sum(ec["builder_terms"][t] for t in b_hits)
    x_raw = sum(ec["executive_terms"][t] for t in x_hits)
    builder = w["builder_audience"] * max(0.0, min(1.0, 0.3 + b_raw / 10 - x_raw / 8))
    why = ", ".join(b_hits[:4]) if b_hits else "no builder signals"
    if x_hits:
        why += "; minus " + ", ".join(x_hits[:3])
    reasons.append(f"builders {builder:.0f}/{w['builder_audience']}: {why}")

    # 4. Speaking opportunity
    spc = ec["speaking"]
    closed = _hits(low_full, spc["closed"])
    open_ = _hits(low_full, spc["open"])
    demo = _hits(low_full, spc["demo_format"])
    if open_ and not closed:
        speak, why = 1.0, "open: " + ", ".join(open_[:2])
    elif closed:
        speak, why = 0.1, "CFP closed"
    elif demo:
        speak, why = 0.5, "demo format (" + ", ".join(demo[:2]) + "), ask organizers for a slot"
    else:
        speak, why = 0.0, "no open CFP or demo slot found"
    speaking = w["speaking"] * speak
    s["speaking_open"] = bool(open_ and not closed)
    reasons.append(f"speaking {speaking:.0f}/{w['speaking']}: {why}")

    # 5. Timing (past events are flagged and dropped by the agent loop)
    t, why, past = _timing(s, ec, today)
    timing = w["timing"] * t
    s["event_past"] = past
    reasons.append(f"timing {timing:.0f}/{w['timing']}: {why}")

    # 6. Small weight for the post-style keyword signal
    c = s.get("components", {})
    kw_raw = c.get("pain", 0) + c.get("builder", 0) + c.get("category", 0)
    keyword = w["keyword"] * min(1.0, kw_raw / ec.get("keyword_norm", 40))
    kw_reasons = [r for r in s.get("reasons", []) if r.split(":")[0] in ("pain", "builder", "category")]
    reasons.append(f"keywords {keyword:.0f}/{w['keyword']}: " + ("; ".join(kw_reasons[:2]) or "none"))

    srcs = (s.get("event_research") or {}).get("sources") or []
    reasons.append("read: " + (", ".join(dict.fromkeys(srcs)) if srcs else "Agent fields only (not researched)"))
    self_terms = [x.lower() for x in cfg.get("landscape", {}).get("self", [])] + [cfg["product"]["name"].lower()]
    s["self_present"] = bool(research) and any(_has(_clean_md(research).lower(), t) for t in self_terms)
    if s["self_present"]:
        reasons.append(f"note: {cfg['product']['name']} already appears on this page")

    total = round(min(100.0, ai + fit + builder + speaking + timing + keyword), 1)
    s["score"] = total
    s["reasons"] = reasons
    s["components"] = {"ai_focus": round(ai, 1), "industry_fit": round(fit, 1), "builder_audience": round(builder, 1),
                       "speaking": round(speaking, 1), "timing": round(timing, 1), "keyword": round(keyword, 1),
                       "recency": round(timing, 1)}
    return s
