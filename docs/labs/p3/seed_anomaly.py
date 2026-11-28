"""Write a few days of made-up spend history into anomaly.json, so the `anomaly` feature has a baseline to compare with.

    uv run python docs/labs/p3/seed_anomaly.py dhruv 0.30 0.28 0.32 0.30

Each amount is one earlier day's spend in USD for that caller, newest first (yesterday, the day before, ...). This is
SEEDED history, not measured: a real baseline needs `min_days` days of real traffic (7 by default), and a lab cannot
wait a week. Run it BEFORE the feature is switched on: the feature reads the file when it starts, and it rewrites the
file itself afterwards, so run it once per caller before switching the feature on. It adds to whatever is already there.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: seed_anomaly.py <caller> <usd yesterday> [<usd the day before> ...]")
        return 2
    caller, amounts = argv[0], argv[1:]
    path = Path(os.environ.get("TOKEN_ECONOMICS_STATE_DIR", "~/.token-economics")).expanduser() / "anomaly.json"
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {"version": 1, "callers": {}, "sessions": {"day": "", "spend": {}}, "alerted": [], "blocked": {}}
    today = datetime.now(UTC).date()
    days = state["callers"].setdefault(caller, {})
    for back, usd in enumerate(amounts, start=1):
        days[(today - timedelta(days=back)).isoformat()] = usd
    path.write_text(json.dumps(state, separators=(",", ":")))
    print(f"seeded {len(amounts)} earlier days for {caller}: {days}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
