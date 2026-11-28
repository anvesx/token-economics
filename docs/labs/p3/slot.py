"""Show where session ids fall for a feature's canary: the same function the gateway and auto-rollback use.

    uv run python docs/labs/p3/slot.py max_tokens 0.5 lab-a lab-b lab-c

A canary at share S covers the sessions whose slot is below S. The slot depends on the feature name and the session id
only, so a session is in or out for its whole life, and each feature draws its own slice.
"""

from __future__ import annotations

import sys

from token_economics_contracts import canary_slot


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print("usage: slot.py <feature> <share> <session-id> [<session-id> ...]")
        return 2
    feature, share = argv[0], float(argv[1])
    print(f"{'session':<14} {'slot':>8}  canary at share {share}")
    for session in argv[2:]:
        slot = canary_slot(session, feature)
        print(f"{session:<14} {slot:8.4f}  {'IN' if slot < share else 'out'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
