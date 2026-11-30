"""Write the run outputs: ranked CSV, a markdown briefing, and a JSON run log."""
import csv
import json


def _plain(text):
    """House style: no em or en dashes in anything we publish, even when a source title has one."""
    return str(text).replace("\u2014", "-").replace("\u2013", "-")


def _row(s):
    return {"score": s["score"], "channel": s["channel"], "action": s["action"], "title": s["title"][:140],
            "url": s["url"], "date": s.get("created_at", ""), "city": s.get("city", ""),
            "engagement": s.get("engagement", 0), "found_by": s["source"],
            "read_in_full": "yes" if s.get("extracted") else "", "why": "; ".join(s.get("reasons", [])),
            "draft": s.get("draft", "")}


def _md_table(rows, cols):
    head = "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n"
    body = ""
    for r in rows:
        vals = [str(r.get(c, "")).replace("|", "/").replace("\n", " ") for c in cols]
        body += "| " + " | ".join(vals) + " |\n"
    return head + body


def write(out, cfg, signals, plan, cities, meta, logs, agent_meta):
    rows = [{k: _plain(v) if isinstance(v, str) else v for k, v in _row(s).items()} for s in signals]
    with open(out / "signals.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["score"])
        w.writeheader()
        w.writerows(rows)

    def link(s):
        return f"[{s['title'][:80]}]({s['url']})"

    md = [f"# DevRel briefing: {cfg['product']['name']}",
          f"ICP: {cfg['icp']['description']}  ",
          f"Run {meta['run_id']} on {meta['date']}: {meta['signals']} public signals, "
          f"{meta['extract_pages']} pages read in full, {meta['nimble_live_calls']} live Nimble calls, "
          f"{meta['seconds']}s." + (f" Replayed from cache; this cache was built with "
                                  f"{meta['nimble_live_calls_lifetime']} live Nimble calls." if meta.get("replay") else ""), "",
          "All outreach below is a draft. A human reviews and posts it, or it does not happen.", "",
          "## Top 15 signals", "",
          "Posts, issues and repos. Events use their own event score and are ranked under Events to attend.", ""]
    top = [{"#": i + 1, "score": s["score"], "channel": s["channel"], "signal": link(s),
            "why": "; ".join(s.get("reasons", [])[:3]), "action": s["action"]}
           for i, s in enumerate([x for x in signals if x["channel"] != "event"][:15])]
    md.append(_md_table(top, ["#", "score", "channel", "signal", "why", "action"]))

    md += ["## Where to show up this week", ""]
    labels = {"threads_to_answer": "Threads to answer", "issues_to_help_on": "GitHub issues to help on",
              "repos_to_offer_demo": "Repos to offer a demo integration",
              "events_to_attend": "Events to attend (ranked by event score)",
              "competitor_content_gaps": "Competitor and OSS landscape to learn from (internal)"}
    for k, label in labels.items():
        md.append(f"### {label}")
        items = plan.get(k, [])
        if not items:
            md.append("- none found this run")
        for i, s in enumerate(items):
            if k == "events_to_attend":
                when = ", ".join(x for x in (s.get("created_at", "") or "no date", s.get("city", "")) if x)
                md.append(f"{i + 1}. **{s['score']}** {link(s)} ({when})  ")
                md.append("   Why: " + "; ".join(s.get("reasons", [])) + "  ")
                md.append(f"   {s['draft']}")
                continue
            md.append(f"- **{s['score']}** {link(s)}  \n  {s['draft']}")
        md.append("")

    md += ["## City heat map (top 12)", "", "Open `heatmap.html` for the interactive map.", ""]
    md.append(_md_table(cities[:12], ["city", "builders", "events", "weight"]))

    if agent_meta and agent_meta.get("sources"):
        md += ["## Nimble Agent cited sources (events research)", ""]
        for src in agent_meta["sources"][:12]:
            md.append(f"- [{src.get('title', src.get('url'))}]({src.get('url')})")
        md.append("")

    md += ["## API usage this run", "", _md_table(meta["calls"], ["service", "endpoint", "cached", "n"]),
           "## Guardrails applied", "",
           "- Public sources only (open web, GitHub public API, HN public API).",
           "- No emails, phone numbers, or social handles stored. Contact-like strings are scrubbed.",
           "- GitHub profile data limited to the public `location` field, used only as a city count.",
           "- Every outreach item is a draft labeled for human approval and discloses affiliation.", ""]
    (out / "report.md").write_text(_plain("\n".join(md)))
    (out / "run.json").write_text(json.dumps({"meta": meta, "log": logs}, indent=2, default=str))
