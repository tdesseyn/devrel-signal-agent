# DevRel Signal Agent

**Find the developers who need your product today, decide where to show up, and draft help a human approves.**

Developer relations runs on a question nobody can answer from a dashboard: *where are the builders who are stuck on the exact problem we solve, right now?* The answer lives on the live web: a Hacker News comment from this morning, a Reddit thread about getting blocked, a GitHub issue opened last week, a meetup announced for next month. It goes stale in days.

This agent answers that question for one ICP (default: *developers building AI agents that need live, structured web data*). It uses [Nimble](https://docs.nimbleway.com) Search, Extract, and Agent to read the open web, combines that with GitHub and Hacker News, scores every signal for ICP fit with reasons you can read, recommends an action (answer this thread, help on this issue, attend this event), and maps where those builders are by city.

It never posts anything. Every outreach item is a draft for a human to approve.

---

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # add NIMBLE_API_KEY, optionally GITHUB_TOKEN
export $(grep -v '^#' .env | xargs)

python -m devrel_agent                    # full run, live
python -m devrel_agent --budget 25        # cap live Nimble calls for this run
python -m devrel_agent --replay           # re-run from cache, zero network (demo-safe)
python -m devrel_agent --as-of 2026-11-25 # run as if it were that day (replay does this for you)
python -m devrel_agent --skip-agent       # skip the Nimble Agent events research
python tests/test_core.py                 # offline unit tests (also works with pytest)
```

Outputs land in `outputs/`:

| File | What it is |
|---|---|
| `report.md` | The briefing: top 15 signals, where to show up this week, top cities, cited event sources, API usage, guardrails applied |
| `signals.csv` | Every signal, ranked, with score, reasons, action, and the human-approval draft |
| `heatmap.html` | Interactive city heat map (Leaflet via folium). Open it in a browser |
| `run.json` | Run metadata and the full step log |

The `outputs/` folder in this repo holds a real run from Nov 25, 2026.

## Make it yours (fork for any product)

Everything product-specific lives in [`config/icp.yaml`](config/icp.yaml):

- `product`: name, docs link, and the disclosure line every draft carries
- `landscape`: your own org (dropped from results) and competitors (tagged for internal watch, never targeted)
- `nimble_search.queries`: where to look and what pain sounds like, per channel
- `github` / `hackernews`: issue, repo, and keyword queries
- `scoring`: pain, builder, and category terms with weights; channel bonuses
- `event_scoring`: the event score (see below): part weights, AI and agent terms, target industries with company names, builder and executive terms, CFP phrases, timing window, and how many live Nimble calls event research may spend per run
- `quality`: noise filters (auto-generated issues, one issue per repo, language)
- `help_tips`: product-neutral advice used to make drafts useful even if nobody clicks your link

Swap the terms for, say, a vector database or an observability tool and the same pipeline works.

## Architecture

```mermaid
flowchart LR
    CFG[config/icp.yaml<br/>ICP, queries, weights, guardrails] --> PLAN

    subgraph DISCOVER
        NS[Nimble Search<br/>Reddit, HN, dev.to, GitHub,<br/>luma and meetup pages]
        GH[GitHub REST API<br/>open issues, active repos]
        HN[HN Algolia API<br/>stories and comments, 90 days]
        NA[Nimble Agent<br/>upcoming ICP events<br/>JSON schema plus citations]
    end

    PLAN[plan] --> NS & GH & HN & NA
    NS & GH & HN & NA --> SCORE[score v1<br/>rule-based, explainable]
    SCORE --> RESEARCH[event research<br/>Nimble Extract on event pages,<br/>Search for agenda if missing]
    RESEARCH --> DEEPEN[deepen<br/>Nimble Extract reads the<br/>top pages in full]
    DEEPEN --> RESCORE[score v2 + quality filter]
    RESCORE --> LOCATE[locate<br/>GitHub public location field<br/>+ event cities, geocoded via OSM Nominatim]
    LOCATE --> REC[recommend<br/>answer / contribute / attend<br/>drafts need human approval]
    REC --> OUT[report.md, signals.csv,<br/>heatmap.html]

    CACHE[(SQLite<br/>response cache, call log,<br/>signals, geocache)] -.- NS & GH & HN & NA & RESEARCH & DEEPEN & LOCATE
```

**The loop.** `plan > discover > score > event research > deepen > re-score > locate > recommend > report`. The agentic decisions are explicit and auditable:

1. **Spend Extract calls only where they pay off.** After a first scoring pass on snippets, the agent reads in full only pages that already scored above a threshold, preferring sources no other API covers (blogs, forums, HN threads) over GitHub, which has its own API.
2. **Look up locations only for accounts that matter**: owners of high-scoring signals plus a sample of active ICP repos.
3. **Pick an action per signal** from its channel and landscape: answer a thread, offer an example on an issue, ask a maintainer before proposing an integration, attend an event in a top city, or study a competitor page internally.

**Code map**

| Module | Job |
|---|---|
| `devrel_agent/nimble.py` | Nimble REST v2 wrapper: `search`, `extract`, `agent` (start, poll, result) |
| `devrel_agent/http.py` | One cached, budgeted HTTP client. Hard per-service budgets, retries, replay mode, email scrubbing before anything hits disk |
| `devrel_agent/collectors/web.py` | Nimble-powered discovery, the Extract "deepen" step, and the Agent events run |
| `devrel_agent/collectors/github.py` | Issues and repos via GitHub REST; public `location` only |
| `devrel_agent/collectors/hackernews.py` | HN via Algolia |
| `devrel_agent/scoring.py` | Explainable 0 to 100 ICP score |
| `devrel_agent/event_scoring.py` | Event research (Extract and Search, cached and capped) and the 0 to 100 event score |
| `devrel_agent/recommend.py` | Landscape classification, quality filter, actions, drafts, guardrail scrubbing |
| `devrel_agent/geo.py` | Location normalization and OSM Nominatim geocoding (1 req/s, cached) |
| `devrel_agent/heatmap.py` | folium heat map, aggregated by city |
| `devrel_agent/report.py` | CSV, markdown briefing, JSON log |
| `devrel_agent/store.py` | SQLite schema and helpers |

**Technologies:** Nimble Search API, Nimble Extract API, Nimble Agent API, GitHub REST API, Hacker News Algolia API, OpenStreetMap Nominatim, SQLite, folium/Leaflet, Python.

## Event score

Events are not posts, so they get their own 0 to 100 score instead of the keyword score. It answers one question: is this event worth a trip or a talk for us? Six parts, each capped at its weight in `config/icp.yaml` under `event_scoring.weights`:

| Part | Weight | How it is judged |
|---|---|---|
| AI focus | 25 | Is it an AI or agents event by name, plus the share of its agenda items that mention AI or agent terms. With few agenda lines the share leans on the name; a full agenda decides it |
| Industry fit | 20 | Share of speaker and sponsor lines from industries that run on live web data (e-commerce and retail, travel, marketplaces, fintech and market data, adtech, AI and data infrastructure, agent builders), plus how many of those industries show up |
| Builder audience | 20 | Hackathon, workshop, hands-on, builder, engineer, developer, live demo add points; for executives, CXO, C-suite, decision makers, GTM, sales, paper proceedings subtract |
| Speaking | 10 | Open call for speakers, CFP, apply to speak, demo or lightning slots score full; a demo format scores half; a closed CFP scores near zero |
| Timing | 15 | Full credit 21 to 75 days out; partial when too soon to plan (under 10 days) or far out; past events are dropped; undated group pages get a little |
| Keywords | 10 | The post-style pain, builder, and category signal, kept small |

Where the text comes from: the Nimble Agent's event fields, then Nimble Extract on the event page. Directory listings (like agentconfs.com) are thin, so for those the agent runs one Nimble Search for `<event> speakers agenda` and, if the event's own site shows up in the results, reads that with Extract. Pages that still have no agenda or speakers get one Search. Dated events are read first, one read each, then a second read where needed, then undated group pages. Every call goes through the same cache and budget (`event_scoring.research.max_calls`, default 20 live calls per run), and `--replay` uses only what is cached. An event that was never read is scored from the Agent's fields and says so in its reasons (`read: Agent fields only`).

Every event lists its reasons in `report.md` and `signals.csv`, for example `builders 20/20: workshop, hands-on, builder, developer`. "Events to attend" is ranked by this score; city weight only breaks ties. The Top 15 table now lists posts, issues, and repos only, because event scores are on a different scale.

## Why Nimble is in the loop (and not just another search box)

| Job in this agent | Without Nimble | With Nimble |
|---|---|---|
| Find builder conversations across Reddit, dev.to, Medium, forums, event pages | No free API for most of these; Reddit's API is gated | One `search` call per query with domain filters, structured results |
| Read the full thread or article behind a snippet | Write and maintain a fetcher per site, fight JS rendering and bot walls | One `extract` call returns clean markdown |
| Research upcoming events across dozens of sites and return clean rows | Hours of manual browsing, or a brittle crawler per events site | One `agent` run with an `output_schema`: 23 dated events in 20 cities with 10 cited sources in about a minute |

Honest note from testing: Reddit served a bot challenge to Extract even with rendered drivers, so this agent keeps Reddit at the search-snippet level instead of fighting it. That is the right call for developer trust anyway.

## Guardrails (developer trust is the product)

- **Public data only.** Open web pages, GitHub's public API, HN's public API. No logins, no private communities.
- **No personal contact data.** Emails are scrubbed from every API response before it is cached; phone-like strings are scrubbed from snippets. No social handles are stored.
- **Minimal profile reads.** From GitHub profiles the agent keeps one field, the public `location`, and drops the rest before caching. Account handles are not written to the signals table or the call log. Locations are only used as city counts on the map.
- **Drafts, never posts.** Every outreach item starts with `[DRAFT, human approval required]`, leads with product-neutral help, and discloses affiliation. Repo integrations start with asking the maintainer, not opening a PR.
- **Competitors are for learning, not for poaching.** Competitor-owned pages are tagged `competitor_watch` (internal), never targeted with replies.
- **Budgeted and cached.** Hard per-run budget on live Nimble calls (default 60), every response cached, `--replay` for zero-network demos. Replay reruns as of the day the cache was filled, because queries carry date windows (last 90 days, pushed in the last 45 days) and would otherwise miss.

## Sample run (Nov 25, 2026)

Real output is in `outputs/`. From that run:

- 145 ranked public signals after de-duplication and quality filtering: Hacker News 70, events 33, GitHub repos 25, Reddit 7, dev.to/blogs 7, GitHub issues 3 (see `signals.csv`)
- 5 pages read in full with Nimble Extract; 23 events from one Nimble Agent run with 10 cited sources
- 101 located signals across 62 cities. Top: London, New York, San Francisco, Singapore, Toronto
- Event score added the same day: 21 more live Nimble calls (Extract and Search on event pages, no Agent runs), all cached, so `--replay` rebuilds the ranked event list with zero network
- About 30 billable Nimble calls in total to build and run this (9 searches, 20 extract attempts, 1 Agent run), well inside the free tier of 5,000 calls and 30 Agent runs a month

## Known limits (v1)

- Scoring is keyword rules, not a model. It is transparent and cheap, but it misses sarcasm and context. An optional LLM re-rank of the top 30 is the obvious next step.
- Nimble Search results for Reddit do not carry dates, so Reddit signals get partial recency credit and older threads can surface.
- GitHub issue search is noisy (auto-generated issues); the quality filter drops most of it but not all.
- Event score: speaker and sponsor company data is sparse on most event pages and search snippets, so industry fit is often 0 for lack of evidence, not because the audience is wrong. Search snippets can describe a sibling edition of the same series (for example another city), and the Agent's event date can disagree with the official site; check before booking travel. Rules match words, so an academic "call for papers" counts as a speaking opportunity the same way a meetup demo slot does.
- The heat map is a sample: GitHub public locations are self-reported and about half of accounts list one.
- Without `GITHUB_TOKEN`, GitHub allows 60 calls an hour, which caps location lookups.
