"""Put five made-up OLD lines at the top of decisions.jsonl, so the retention lab has something to drop.

    uv run python docs/labs/p3/old_decisions.py

The lines are hand-written metadata (no prompt text), dated 30, 10, 3, 3 and 2 days ago, for tenants devx and acme.
Real lines this old would take a month of traffic. They are marked `"feature": "lab_old"` so you can find them again.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

OLD = (("devx", 30), ("devx", 10), ("devx", 3), ("acme", 3), ("acme", 2))


def main() -> int:
    path = Path(os.environ.get("TOKEN_ECONOMICS_STATE_DIR", "~/.token-economics")).expanduser() / "decisions.jsonl"
    now = datetime.now(UTC)
    lines = [
        {
            "ts": (now - timedelta(days=days)).isoformat(),
            "feature": "lab_old",
            "action": "rewritten",
            "tenant": tenant,
            "session_id": f"old-{n}",
        }
        for n, (tenant, days) in enumerate(OLD)
    ]
    current = path.read_text() if path.exists() else ""
    path.write_text("".join(json.dumps(x) + "\n" for x in lines) + current)
    print(f"wrote {len(lines)} old lines to the top of {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
