"""Send sessions through the lab gateway so a canary has enough canary and control sessions to be compared.

    uv run python docs/labs/p3/drive_canary.py --feature rules_router --share 0.5 --canary 32 --control 32 \
        --requests 2 --key devx=$DEVX --key acme=$ACME

For every tenant given with --key it picks session ids until it has --canary ids inside the canary slice and --control
ids outside it (the same `canary_slot` function the policy engine and auto-rollback use), then sends --requests
Messages calls per session to the fake provider through the gateway. Output tokens vary a little per request, from a
fixed seed, so the sessions are not all identical. Nothing here calls a real model.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from token_economics_contracts import canary_slot


def pick_sessions(tag: str, feature: str, share: float, n_in: int, n_out: int) -> tuple[list[str], list[str]]:
    """Session ids named `<tag>-<n>`, split by the canary slice, until both sides are full."""
    inside: list[str] = []
    outside: list[str] = []
    i = 0
    while len(inside) < n_in or len(outside) < n_out:
        session = f"{tag}-{i:04d}"
        i += 1
        side = inside if canary_slot(session, feature) < share else outside
        if len(side) < (n_in if side is inside else n_out):
            side.append(session)
    return inside, outside


def send(gateway: str, key: str, session: str, model: str, out_tokens: int, scenario: str) -> int:
    body = {
        "model": model,
        "max_tokens": 1024,
        "messages": [{"role": "user", "content": "hi"}],
        "lab_scenario": scenario,
        "lab_usage": {"output_tokens": out_tokens},
    }
    request = urllib.request.Request(
        f"{gateway}/v1/messages",
        data=json.dumps(body).encode(),
        headers={
            "x-token-economics-key": key,
            "user-agent": "claude-cli/2.1.0 (external, cli)",
            "x-claude-code-session-id": session,
            "content-type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            response.read()
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gateway", default="http://127.0.0.1:8820")
    ap.add_argument("--feature", required=True, help="the policy feature whose canary slice to split sessions by")
    ap.add_argument("--share", type=float, required=True, help="the canary share, as set in policy.json")
    ap.add_argument("--canary", type=int, default=32, help="sessions inside the slice, per tenant")
    ap.add_argument("--control", type=int, default=32, help="sessions outside the slice, per tenant")
    ap.add_argument("--requests", type=int, default=2, help="requests per session")
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--scenario", default="json", help="fake provider scenario: json, stream, error, ...")
    ap.add_argument("--tag", default="drive", help="session id prefix; use a new one for a new batch")
    ap.add_argument("--key", action="append", default=[], metavar="TENANT=KEY", help="repeat for each tenant")
    a = ap.parse_args(argv)
    if not a.key:
        print("give at least one --key TENANT=KEY")
        return 2
    rng = random.Random(7)
    jobs: list[tuple[str, str, str, int]] = []
    for pair in a.key:
        tenant, _, key = pair.partition("=")
        inside, outside = pick_sessions(f"{a.tag}-{tenant}", a.feature, a.share, a.canary, a.control)
        for session in inside + outside:
            for _ in range(a.requests):
                jobs.append((tenant, key, session, rng.randint(200, 600)))
        print(f"{tenant}: {len(inside)} canary sessions, {len(outside)} control sessions, {a.requests} requests each")
    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(
            pool.map(lambda j: send(a.gateway, j[1], j[2], a.model, j[3], a.scenario), jobs),
        )
    ok = sum(1 for c in codes if 200 <= c < 300)
    print(f"sent {len(codes)} requests: {ok} answered 2xx, {len(codes) - ok} did not")
    return 0 if ok == len(codes) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
