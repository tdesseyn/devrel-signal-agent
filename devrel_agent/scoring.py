"""Rule-based ICP fit scoring. Transparent on purpose: every point has a reason a human can read.

score (0-100) = pain + builder + category + recency + engagement + channel bonus
Events (channel "event") are then re-scored by event_scoring.py when config has `event_scoring`.
Each component is capped at its weight from config, so one noisy keyword cannot dominate.
"""
import datetime as dt
import math
import re


def _term_hits(text, terms):
    hits, total = [], 0
    for term, pts in terms.items():
        t = term.lower()
        # whole-word match (plural 's' allowed) so 'rag' != 'storage' and 'exa' != 'example'
        if re.search(r"(?<![a-z0-9])" + re.escape(t) + r"s?(?![a-z0-9])", text):
            hits.append(term)
            total += pts
    return total, hits


def score_signal(s, cfg, today=None):
    sc = cfg["scoring"]
    w = sc["weights"]
    today = today or dt.date.today()
    text = f"{s.get('title', '')} {s.get('snippet', '')}".lower()
    text = re.sub(r"user[- ]agents?", " ", text)  # an HTTP user-agent is not an AI agent
    reasons = []

    pain_raw, pain_hits = _term_hits(text, sc["pain_terms"])
    builder_raw, builder_hits = _term_hits(text, sc["builder_terms"])
    cat_raw, cat_hits = _term_hits(text, sc["category_terms"])
    pain = min(w["pain"], pain_raw * w["pain"] / 15)
    builder = min(w["builder"], builder_raw * w["builder"] / 10)
    category = min(w["category"], cat_raw * w["category"] / 8)
    if pain_hits:
        reasons.append("pain: " + ", ".join(pain_hits[:4]))
    if builder_hits:
        reasons.append("builder: " + ", ".join(builder_hits[:4]))
    if cat_hits:
        reasons.append("category: " + ", ".join(cat_hits[:4]))

    recency = w["recency"] * 0.4  # unknown date gets partial credit
    if s.get("created_at"):
        try:
            d = dt.date.fromisoformat(s["created_at"][:10])
            age = (today - d).days
            if s["channel"] == "event":  # upcoming events: sooner is better, past is worthless
                recency = 0 if age > 0 else w["recency"] * max(0.2, 1 - (-age) / 100)
            else:
                recency = w["recency"] * max(0.0, 1 - age / 120)
            reasons.append(f"{'in ' + str(-age) if age <= 0 else str(age) + 'd ago'}"
                           + (" days" if age <= 0 else ""))
        except ValueError:
            pass

    eng = s.get("engagement", 0) or 0
    engagement = min(w["engagement"], math.log10(1 + eng) * w["engagement"] / 2.5)
    if eng:
        reasons.append(f"engagement {eng}")

    is_question = any(q in text[:600] for q in sc.get("question_terms", []))
    bonus = sc.get("channel_bonus", {}).get(s["channel"], 0) + (3 if is_question else 0)
    if is_question:
        reasons.append("asks a question")

    total = round(min(100, pain + builder + category + recency + engagement + bonus), 1)
    s["score"] = total
    s["reasons"] = reasons
    s["is_question"] = is_question
    s["components"] = {"pain": round(pain, 1), "builder": round(builder, 1), "category": round(category, 1),
                       "recency": round(recency, 1), "engagement": round(engagement, 1), "bonus": bonus}
    return s


def score_all(signals, cfg, today=None):
    from .event_scoring import score_event
    for s in signals:
        score_signal(s, cfg, today)
        if s["channel"] == "event" and cfg.get("event_scoring"):
            score_event(s, cfg, today)  # events get their own 0-100 score (see event_scoring.py)
    return sorted(signals, key=lambda s: -s["score"])
