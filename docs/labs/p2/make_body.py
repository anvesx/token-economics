"""Write a Claude Code-shaped Messages body to a file, so the P2 labs do not need a 40 KB curl command.

    uv run python docs/labs/p2/make_body.py OUT.json --tool-results 20 --result-chars 120000 --tools 22

Shape (what the harness adapter reads, features/harness-adapters/.../_anthropic_wire.py):
  * turns = the number of assistant messages. Every tool result sits in a user message after an assistant
    message holding the matching tool_use block, so the adapter can tell which tool made each result.
  * the first user message is plain text; `--turns` larger than `--tool-results` adds text-only turns after
    the tool turns.
  * the fake provider ignores `lab_*` fields; a real provider would reject them.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

CORE_TOOLS = ["Bash", "Read", "Edit", "Write", "Grep", "Glob"]
TRACEBACK = (
    'Traceback (most recent call last):\n  File "app.py", line 12, in <module>\n    main()\nValueError: bad input\n'
)


def tool_list(count: int) -> list[dict[str, Any]]:
    names = (CORE_TOOLS + [f"mcp__srv__t{i}" for i in range(count)])[:count]
    return [
        {"name": n, "description": f"tool {n}", "input_schema": {"type": "object", "properties": {}}} for n in names
    ]


def result_text(index: int, chars: int, traceback: bool) -> str:
    """Numbered lines, so a lab can see which end survived a cut: 'line 0000' is the head."""
    if traceback:
        lines = [f"line {i:04d} ok" for i in range(max(chars // 14, 1))]
        return "\n".join(lines[: len(lines) // 2] + [TRACEBACK.rstrip()] + lines[len(lines) // 2 :])
    lines = [f"line {i:04d} of result {index:02d} xxxxxxxx" for i in range(chars // 32 + 1)]
    return "\n".join(lines)[:chars]


def build(a: argparse.Namespace) -> dict[str, Any]:
    cache = {"type": "ephemeral", **({"ttl": a.cache_ttl} if a.cache_ttl == "1h" else {})}
    messages: list[dict[str, Any]] = [{"role": "user", "content": "start the task"}]
    for i in range(a.tool_results):
        name = a.tool_name if i == a.protected_at else "Bash"
        messages.append(
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": f"tu{i:02d}", "name": name, "input": {"n": i}}],
            }
        )
        block: dict[str, Any] = {
            "type": "tool_result",
            "tool_use_id": f"tu{i:02d}",
            "content": result_text(i, a.result_chars, a.traceback_result and i == a.tool_results - 1),
        }
        if a.error_result and i == a.tool_results - 1:
            block["is_error"] = True
        messages.append({"role": "user", "content": [block]})
    for i in range(max(a.turns - a.tool_results, 0)):
        messages.append({"role": "assistant", "content": f"thinking out loud {i}"})
        messages.append({"role": "user", "content": f"carry on {i}"})
    if a.cache_ttl != "none":
        last = messages[-1]
        text = last["content"]
        last["content"] = (
            [{"type": "text", "text": text, "cache_control": cache}]
            if isinstance(text, str)
            else [*text[:-1], {**text[-1], "cache_control": cache}]
        )
    body: dict[str, Any] = {
        "model": a.model,
        "max_tokens": a.max_tokens,
        "stream": a.stream,
        "messages": messages,
        "lab_scenario": "stream" if a.stream else "json",
    }
    if a.tools:
        body["tools"] = tool_list(a.tools)
    if a.cache_ttl != "none":
        body["system"] = [{"type": "text", "text": "You are a lab assistant.", "cache_control": cache}]
    if a.thinking_budget:
        body["thinking"] = {"type": "enabled", "budget_tokens": a.thinking_budget}
    if a.session:
        body["metadata"] = {"user_id": f"user_x_account__session_{a.session}"}
    if a.prompt_tokens:  # report exactly this many prompt tokens, all of them fresh input (no cache read or write)
        body["lab_usage"] = {
            "input_tokens": a.prompt_tokens,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0},
        }
    if a.usage:
        body["lab_usage"] = json.loads(a.usage)
    if a.message_id:
        body["lab_message_id"] = a.message_id
    return body


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", help="file to write (use - for stdout)")
    ap.add_argument("--model", default="claude-opus-5-5")
    ap.add_argument("--max-tokens", type=int, default=64000)
    ap.add_argument("--thinking-budget", type=int, default=0, help="adds thinking {enabled, budget_tokens}")
    ap.add_argument(
        "--tools", type=int, default=0, help="number of tools (Bash, Read, Edit, Write, Grep, Glob, then mcp__srv__tN)"
    )
    ap.add_argument("--tool-results", type=int, default=0, help="tool_use + tool_result pairs")
    ap.add_argument("--result-chars", type=int, default=200, help="characters in each tool result")
    ap.add_argument("--tool-name", default="Read", help="tool used by the pair chosen with --protected-at")
    ap.add_argument(
        "--protected-at", type=int, default=-1, help="index of the result made by --tool-name (default none)"
    )
    ap.add_argument("--error-result", action="store_true", help="mark the last result is_error")
    ap.add_argument("--traceback-result", action="store_true", help="put a Python traceback in the last result")
    ap.add_argument("--turns", type=int, default=0, help="assistant messages in all (at least --tool-results)")
    ap.add_argument(
        "--cache-ttl", choices=["none", "5m", "1h"], default="none", help="cache_control on system and the last message"
    )
    ap.add_argument("--session", default="", help="hex session id put in metadata.user_id (a header wins in the lab)")
    ap.add_argument("--stream", action="store_true", help="ask for a streamed reply (default: a plain JSON reply)")
    ap.add_argument(
        "--usage", default="", help='lab_usage JSON, e.g. \'{"input_tokens":120000,"cache_read_input_tokens":0}\''
    )
    ap.add_argument(
        "--prompt-tokens", type=int, default=0, help="lab_usage with this many fresh input tokens, no cache"
    )
    ap.add_argument("--message-id", default="", help="lab_message_id")
    args = ap.parse_args()
    text = json.dumps(build(args))
    if args.out == "-":
        sys.stdout.write(text + "\n")
    else:
        Path(args.out).write_text(text)
        print(f"wrote {args.out}: {len(text):,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
