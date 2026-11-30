"""Thin wrapper over Nimble's REST API v2 (https://docs.nimbleway.com/api-reference/introduction).

Three Nimble products do the heavy lifting in this agent:
  search()  -> /v2/search        find public builder conversations across the open web
  extract() -> /v2/extract       read a full page as clean markdown (JS rendering, anti-bot)
  agent()   -> /v2/agents/runs   multi-step cited research with a JSON output schema
"""
import time

from .http import CachedHTTP, env

BASE = "https://sdk.nimbleway.com/v2"


class Nimble:
    def __init__(self, http: CachedHTTP):
        self.http = http
        key = env("NIMBLE_API_KEY")
        self.headers = {"Content-Type": "application/json"}
        if key:
            self.headers["Authorization"] = f"Bearer {key}"

    def search(self, query, *, max_results=10, include_domains=None, exclude_domains=None,
               depth="lite", focus=None, time_range=None, cache_only=False):
        body = {"query": query, "max_results": max_results, "search_depth": depth}
        if include_domains:
            body["include_domains"] = include_domains
        if exclude_domains:
            body["exclude_domains"] = exclude_domains
        if focus:
            body["focus"] = focus
        if time_range:
            body["time_range"] = time_range
        data = self.http.request("nimble", "POST", f"{BASE}/search", json_body=body, headers=self.headers,
                                 cache_only=cache_only)
        return data.get("results", [])

    def extract(self, url, *, render=False, driver=None, cache_only=False):
        body = {"url": url, "formats": ["markdown"], "markdown_backend": "main_content"}
        if render:
            body["render"] = True
        if driver:
            body["driver"] = driver
        data = self.http.request("nimble", "POST", f"{BASE}/extract", json_body=body, headers=self.headers,
                                 retries=1, timeout=60, cache_errors=True, cache_only=cache_only)
        if "_error" in data:
            raise RuntimeError(f"cached failure: {data['_error']}")
        return (data.get("data") or {}).get("markdown", ""), data

    def agent(self, prompt, output_schema, *, effort="low", poll_seconds=10, max_wait=600):
        """Start an Agent run, poll until done, return (structured_output, sources, trust).

        The final result is cached under the start request, so replays and re-runs
        do not spend another Agent run from the monthly allowance.
        """
        body = {"input": prompt, "effort": effort, "output_schema": output_schema}
        store, key = self.http.store, self.http.store.key("nimble-agent-result", f"{BASE}/agents/runs", body)
        hit = store.cache_get(key)
        if hit is not None:
            store.log_call(self.http.run_id, "nimble", f"{BASE}/agents/runs", cached=True, ok=True)
            return hit
        run = self.http.request("nimble", "POST", f"{BASE}/agents/runs", json_body=body,
                                headers=self.headers, cache=False)
        agent_id, run_id = run["web_search_agent_id"], run["id"]
        waited = 0
        while run.get("is_active", True) and waited < max_wait:
            time.sleep(poll_seconds)
            waited += poll_seconds
            # Status polls are free reads; keep them out of the budget and the cache.
            r = self.http.session.get(f"{BASE}/agents/{agent_id}/runs/{run_id}", headers=self.headers, timeout=60)
            run = r.json()
        result = self.http.session.get(f"{BASE}/agents/{agent_id}/runs/{run_id}/result",
                                       headers=self.headers, timeout=60).json()
        out = result.get("output") or {}
        packed = {"content": out.get("content"), "sources": out.get("sources", []),
                  "trust": out.get("trust"), "stats": result.get("stats"), "run_id": run_id}
        store.cache_put(key, "nimble-agent-result", f"{BASE}/agents/runs", body, packed)
        return packed
