"""CLI: python -m devrel_agent [--config config/icp.yaml] [--budget 60] [--replay]"""
import argparse
import datetime as dt
import os
import sys

from .agent import run


def main():
    p = argparse.ArgumentParser(description="DevRel Signal Agent: find where your ICP builders need you.")
    p.add_argument("--config", default="config/icp.yaml")
    p.add_argument("--out", default="outputs")
    p.add_argument("--db", default="data/devrel.db")
    p.add_argument("--budget", type=int, default=60, help="max live Nimble calls this run")
    p.add_argument("--replay", action="store_true", help="run entirely from cache, no network (demo-safe)")
    p.add_argument("--skip-agent", action="store_true", help="skip the Nimble Agent events run")
    p.add_argument("--as-of", default=None, help="run as if today were YYYY-MM-DD (replay defaults to the cached run's date)")
    p.add_argument("-q", "--quiet", action="store_true")
    a = p.parse_args()
    if not a.replay and not os.environ.get("NIMBLE_API_KEY"):
        sys.exit("Set NIMBLE_API_KEY (see .env.example) or use --replay with a populated cache.")
    run(a.config, a.out, a.db, budget_nimble=a.budget, replay=a.replay, skip_agent=a.skip_agent,
        verbose=not a.quiet, as_of=dt.date.fromisoformat(a.as_of) if a.as_of else None)


if __name__ == "__main__":
    main()
