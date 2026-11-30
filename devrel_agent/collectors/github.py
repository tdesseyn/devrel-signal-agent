"""GitHub REST collector: open issues and active repos where builders need web data.

Only public data. For the heat map we read the public `location` field of repo owners
and issue authors, keep it only as a city string, and never store emails, names, or
any other profile field.
"""
import datetime as dt
import hashlib

from ..http import env

API = "https://api.github.com"


def _headers():
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    tok = env("GITHUB_TOKEN")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _id(url):
    return hashlib.sha1(("gh|" + url).encode()).hexdigest()[:16]


def collect(http, cfg, log, today=None):
    gc = cfg["github"]
    today = today or dt.date.today()
    since = (today - dt.timedelta(days=cfg["icp"].get("lookback_days", 90))).isoformat()
    out, logins = [], []
    for q in gc.get("issue_queries", []):
        query = f"{q} created:>{since}"
        try:
            data = http.request("github", "GET", f"{API}/search/issues",
                                params={"q": query, "per_page": gc.get("per_query", 10), "sort": "created"},
                                headers=_headers())
        except Exception as e:
            log(f"  github issue search failed '{q}': {e}")
            continue
        items = data.get("items", [])
        log(f"  github issues '{q}' -> {len(items)}")
        for it in items:
            if it.get("pull_request"):
                continue
            login = (it.get("user") or {}).get("login", "")
            out.append({
                "id": _id(it["html_url"]),
                "channel": "github_issue",
                "source": "github_api",
                "title": it.get("title", ""),
                "url": it["html_url"],
                "snippet": (it.get("body") or "")[:4000],
                "created_at": (it.get("created_at") or "")[:10],
                "engagement": int(it.get("comments", 0)) + int((it.get("reactions") or {}).get("total_count", 0)),
                "city": "",
                "_login": login,
                "_body_len": len(it.get("body") or ""),
            })
            logins.append(login)
    pushed = (today - dt.timedelta(days=45)).isoformat()
    for q in gc.get("repo_queries", []):
        query = f"{q} pushed:>{pushed}"
        try:
            data = http.request("github", "GET", f"{API}/search/repositories",
                                params={"q": query, "per_page": gc.get("per_query", 10), "sort": "updated"},
                                headers=_headers())
        except Exception as e:
            log(f"  github repo search failed '{q}': {e}")
            continue
        items = data.get("items", [])
        log(f"  github repos '{q}' -> {len(items)}")
        for it in items:
            login = (it.get("owner") or {}).get("login", "")
            out.append({
                "id": _id(it["html_url"]),
                "channel": "github_repo",
                "source": "github_api",
                "title": f"{it['full_name']}: {it.get('description') or ''}"[:200],
                "url": it["html_url"],
                "snippet": " ".join([it.get("description") or "", " ".join(it.get("topics") or [])]),
                "created_at": (it.get("pushed_at") or "")[:10],
                "engagement": int(it.get("stargazers_count", 0)),
                "city": "",
                "_login": login,
            })
            logins.append(login)
    return out, logins


def lookup_locations(http, logins, limit, log):
    """Public profile location for up to `limit` distinct accounts. Returns {login: location}."""
    locs, done = {}, 0
    for login in dict.fromkeys(l for l in logins if l):
        if done >= limit:
            break
        try:
            # Keep ONLY the public location field; the rest of the profile is discarded before caching.
            u = http.request("github", "GET", f"{API}/users/{login}", headers=_headers(),
                             transform=lambda d: {"location": d.get("location")},
                             log_as=f"{API}/users/{{login}}")
        except Exception as e:
            log(f"  github user lookup failed, stopping lookups (set GITHUB_TOKEN for higher limits): {e}")
            break
        done += 1
        loc = (u.get("location") or "").strip()
        if loc:
            locs[login] = loc  # the ONLY profile field we keep
    log(f"  github locations: {len(locs)} of {done} accounts list a public location")
    return locs


def heatmap_sample(http, cfg, log, today=None):
    """Owners of recently active ICP repos, as a population sample for city counts only."""
    gc = cfg["github"]
    today = today or dt.date.today()
    pushed = (today - dt.timedelta(days=30)).isoformat()
    logins = []
    for q in gc.get("heatmap_repo_queries", []):
        try:
            data = http.request("github", "GET", f"{API}/search/repositories",
                                params={"q": f"{q} pushed:>{pushed}", "per_page": gc.get("heatmap_per_query", 30),
                                        "sort": "updated"}, headers=_headers())
        except Exception as e:
            log(f"  github heatmap sample failed '{q}': {e}")
            continue
        items = data.get("items", [])
        logins += [(it.get("owner") or {}).get("login", "") for it in items]
        log(f"  github heatmap sample '{q}' -> {len(items)} repos")
    return logins
