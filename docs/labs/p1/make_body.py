"""Write a Messages request body for the P1 labs to a file (then: ccf <file>).

    uv run python docs/labs/p1/make_body.py turns 9 /tmp/turns9.json
    uv run python docs/labs/p1/make_body.py loop 2 /tmp/loop2.json
    uv run python docs/labs/p1/make_body.py loop 2 /tmp/loop2-ok.json --last-ok
    uv run python docs/labs/p1/make_body.py loop 2 /tmp/loop2-vary.json --vary

`turns N`: a conversation with N assistant messages (what the turn cap counts).
`loop N`: N rounds of "assistant calls the Bash tool, the tool result is an error" with the SAME tool name and input
(what the loop guard counts as trailing repeated failures). `--last-ok` makes the newest result a success, `--vary`
gives every call a different input; both break the streak.

The bodies carry `lab_scenario: json` so the fake provider answers with a small JSON reply. Only the shape matters to
the gateway; the text is filler and never stored.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def turns_body(model: str, turns: int) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    for i in range(turns):
        messages.append({"role": "user", "content": f"question {i + 1}"})
        messages.append({"role": "assistant", "content": f"answer {i + 1}"})
    messages.append({"role": "user", "content": "one more question"})
    return {"model": model, "max_tokens": 256, "lab_scenario": "json", "messages": messages}


def loop_body(model: str, rounds: int, last_ok: bool, vary: bool) -> dict[str, Any]:
    messages: list[dict[str, Any]] = [{"role": "user", "content": "run the tests"}]
    for i in range(rounds):
        command = f"pytest -x tests/{i}" if vary else "pytest -x tests/"
        messages.append(
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": f"toolu_{i}", "name": "Bash", "input": {"command": command}}],
            }
        )
        failed = not (last_ok and i == rounds - 1)
        result: dict[str, Any] = {"type": "tool_result", "tool_use_id": f"toolu_{i}", "content": "exit status 1"}
        if failed:
            result["is_error"] = True
        messages.append({"role": "user", "content": [result]})
    return {"model": model, "max_tokens": 256, "lab_scenario": "json", "messages": messages}


def main() -> None:
    ap = argparse.ArgumentParser(description="write a request body for the P1 labs")
    ap.add_argument("kind", choices=["turns", "loop"])
    ap.add_argument("n", type=int)
    ap.add_argument("out", type=Path)
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--last-ok", action="store_true", help="loop: the newest tool result succeeded")
    ap.add_argument("--vary", action="store_true", help="loop: every call has a different input")
    a = ap.parse_args()
    body = turns_body(a.model, a.n) if a.kind == "turns" else loop_body(a.model, a.n, a.last_ok, a.vary)
    a.out.write_text(json.dumps(body))
    print(f"wrote {a.out} ({a.kind} {a.n}, {a.out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
