"""SQLite storage: an HTTP response cache plus the agent's working tables.

The cache makes runs repeatable and cheap: the same request is never paid for twice,
and `--replay` runs the whole pipeline from cache with zero network calls (safe live demos).
"""
import hashlib
import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    key TEXT PRIMARY KEY, service TEXT, endpoint TEXT, request TEXT,
    response TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS api_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, service TEXT, endpoint TEXT,
    cached INTEGER, ok INTEGER, created_at REAL
);
CREATE TABLE IF NOT EXISTS signals (
    id TEXT PRIMARY KEY, run_id TEXT, channel TEXT, source TEXT, title TEXT, url TEXT,
    snippet TEXT, created_at TEXT, engagement INTEGER, city TEXT,
    score REAL, reasons TEXT, action TEXT, draft TEXT, extracted INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS geocache (
    raw TEXT PRIMARY KEY, city TEXT, lat REAL, lon REAL
);
"""


class Store:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # ---- http cache -------------------------------------------------------
    @staticmethod
    def key(service: str, endpoint: str, payload) -> str:
        blob = json.dumps([service, endpoint, payload], sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    def cache_get(self, key: str):
        row = self.db.execute("SELECT response FROM http_cache WHERE key=?", (key,)).fetchone()
        return json.loads(row["response"]) if row else None

    def cache_put(self, key, service, endpoint, payload, response):
        self.db.execute(
            "INSERT OR REPLACE INTO http_cache VALUES (?,?,?,?,?,?)",
            (key, service, endpoint, json.dumps(payload), json.dumps(response), time.time()),
        )
        self.db.commit()

    def log_call(self, run_id, service, endpoint, cached, ok):
        self.db.execute(
            "INSERT INTO api_calls (run_id, service, endpoint, cached, ok, created_at) VALUES (?,?,?,?,?,?)",
            (run_id, service, endpoint, int(cached), int(ok), time.time()),
        )
        self.db.commit()

    def call_summary(self, run_id):
        rows = self.db.execute(
            "SELECT service, endpoint, cached, COUNT(*) n FROM api_calls WHERE run_id=? "
            "GROUP BY service, endpoint, cached ORDER BY service", (run_id,)).fetchall()
        return [dict(r) for r in rows]

    def last_live_date(self):
        """Date of the most recent live (uncached) GitHub or HN call, so replay can rerun 'as of' that day."""
        row = self.db.execute(
            "SELECT MAX(created_at) t FROM api_calls WHERE cached=0 AND service IN ('github','hn')").fetchone()
        if not row or row["t"] is None:
            return None
        import datetime as _dt
        return _dt.datetime.fromtimestamp(row["t"], _dt.timezone.utc).date()

    def lifetime_live(self, service):
        row = self.db.execute("SELECT COUNT(*) n FROM api_calls WHERE service=? AND cached=0", (service,)).fetchone()
        return row["n"]

    # ---- signals ----------------------------------------------------------
    def save_signals(self, run_id, signals):
        self.db.execute("DELETE FROM signals WHERE run_id=?", (run_id,))
        for s in signals:
            self.db.execute(
                "INSERT OR REPLACE INTO signals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (s["id"], run_id, s["channel"], s["source"], s["title"], s["url"],
                 s.get("snippet", "")[:1000], s.get("created_at", ""), s.get("engagement", 0),
                 s.get("city", ""), s.get("score", 0), json.dumps(s.get("reasons", [])),
                 s.get("action", ""), s.get("draft", ""), int(s.get("extracted", False))),
            )
        self.db.commit()

    # ---- geocache ---------------------------------------------------------
    def geo_get(self, raw):
        row = self.db.execute("SELECT city, lat, lon FROM geocache WHERE raw=?", (raw,)).fetchone()
        return dict(row) if row else None

    def geo_put(self, raw, city, lat, lon):
        self.db.execute("INSERT OR REPLACE INTO geocache VALUES (?,?,?,?)", (raw, city, lat, lon))
        self.db.commit()
