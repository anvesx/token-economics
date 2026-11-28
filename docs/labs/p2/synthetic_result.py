"""Write a result folder from the self-test's synthetic attempts, so `eval report` has something to read.

    uv run python docs/labs/p2/synthetic_result.py OUT_DIR [--seed N]

The attempts are random numbers, not a model run. Nothing here calls a model or a gateway.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from token_economics_svc_eval.analysis import synthetic_noop


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    spec = {
        "name": "selftest-noop",
        "tasks": "-",
        "baseline": "baseline",
        "arms": {"baseline": {}, "candidate": {}},
        "bound": {"success_pp": 5},
        "n_boot": 2000,
    }
    attempts = synthetic_noop(args.seed)
    (args.out / "spec.json").write_text(json.dumps(spec))
    (args.out / "attempts.jsonl").write_text("".join(a.model_dump_json() + "\n" for a in attempts))
    print(f"wrote {len(attempts)} synthetic attempts to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
