"""One cached, budgeted HTTP client shared by every collector.

- Every request is keyed and cached in SQLite.
- Every request (cached or live) is logged, so the run report shows exactly what was spent.
- A hard budget per service stops a runaway loop from burning a free-tier quota.
- In replay mode a cache miss raises instead of touching the network.
"""
import os
import re
import time

import requests

from .store import Store


EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[a-zA-Z][\w.-]*")


def scrub_emails(obj):
    """Guardrail: remove email addresses from every string in a response before it is cached."""
    if isinstance(obj, str):
        return EMAIL.sub("[removed]", obj)
    if isinstance(obj, list):
        return [scrub_emails(x) for x in obj]
    if isinstance(obj, dict):
        return {k: scrub_emails(v) for k, v in obj.items()}
    return obj


class BudgetExceeded(RuntimeError):
    pass


class CacheMiss(RuntimeError):
    pass


class CachedHTTP:
    def __init__(self, store: Store, run_id: str, budgets: dict, replay: bool = False):
        self.store = store
        self.run_id = run_id
        self.budgets = budgets          # e.g. {"nimble": 60, "github": 80}
        self.spent = {}                 # live (billable) calls per service this run
        self.replay = replay
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "devrel-signal-agent/0.1 (+https://github.com/)"

    def remaining(self, service):
        cap = self.budgets.get(service)
        return None if cap is None else cap - self.spent.get(service, 0)

    def _charge(self, service):
        used = self.spent.get(service, 0)
        cap = self.budgets.get(service)
        if cap is not None and used >= cap:
            raise BudgetExceeded(f"{service} budget of {cap} live calls reached")
        self.spent[service] = used + 1

    def request(self, service, method, url, *, json_body=None, params=None, headers=None,
                cache=True, timeout=90, retries=2, cache_errors=False,
                transform=None, log_as=None, cache_only=False):
        payload = {"method": method, "url": url, "json": json_body, "params": params}
        log_url = log_as or url  # e.g. '/users/{login}' so account handles never land in the call log
        key = self.store.key(service, url, payload)
        if cache:
            hit = self.store.cache_get(key)
            if hit is not None:
                self.store.log_call(self.run_id, service, log_url, cached=True, ok=True)
                return hit
        if self.replay or cache_only:  # cache_only: a caller-side budget is spent, so never go live
            raise CacheMiss(f"{'replay mode' if self.replay else 'cache only'}: no cached response for {service} {url}")
        self._charge(service)
        last = None
        for attempt in range(retries + 1):
            try:
                r = self.session.request(method, url, json=json_body, params=params,
                                         headers=headers, timeout=timeout)
                if r.status_code == 429 or r.status_code >= 500:
                    last = f"HTTP {r.status_code}"
                    time.sleep(2 * (attempt + 1))
                    continue
                r.raise_for_status()
                data = r.json()
                if transform:  # minimize before anything touches disk
                    data = transform(data)
                data = scrub_emails(data)
                if cache:
                    self.store.cache_put(key, service, url, payload, data)
                self.store.log_call(self.run_id, service, log_url, cached=False, ok=True)
                return data
            except requests.RequestException as e:
                last = str(e)
                time.sleep(1 + attempt)
        self.store.log_call(self.run_id, service, log_url, cached=False, ok=False)
        if cache and cache_errors:  # remember hard failures so re-runs do not pay for them again
            self.store.cache_put(key, service, url, payload, {"_error": last})
        raise RuntimeError(f"{service} request failed: {last}")


def env(name, default=None):
    return os.environ.get(name, default)
