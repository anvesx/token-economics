# P2 lab helpers. In every lab terminal, from the repo root:  source docs/labs/p2/lab.sh
# Uses its own state folder and ports, so a real gateway on 8787 and ~/.token-economics are never touched.

export TOKEN_ECONOMICS_STATE_DIR="${LAB_STATE:-$HOME/te-lab-p2/state}"
export GW="http://127.0.0.1:8810"     # lab gateway
export FAKE="http://127.0.0.1:8811"   # fake provider
export ADMIN="http://127.0.0.1:8812"  # lab dashboard

# A Claude Code-shaped Messages call through the gateway. Extra curl arguments go last (usually -d '<json body>').
cc() {
  curl -s "$GW/v1/messages" \
    -H "x-token-economics-key: ${KEY:-}" \
    -H "user-agent: claude-cli/2.1.0 (external, cli)" \
    -H "x-claude-code-session-id: ${SESSION:-lab-session-1}" \
    -H "content-type: application/json" \
    -w '\n[HTTP %{http_code}]\n' "$@"
}

# Same call, but the JSON body comes from a file (make_body.py writes them). Usage: ccf body.json [extra curl args]
ccf() {
  local f="$1"; shift
  cc -d @"$f" "$@"
}

# Gateway counters since it started.
stats() { curl -s "$GW/_te/stats"; echo; }

# Ledger rows, oldest first. Optional argument: the columns to show.
ledger() {
  sqlite3 -header -column "$TOKEN_ECONOMICS_STATE_DIR/ledger.sqlite" \
    "select ${1:-response_id,caller,harness,session_id,model,fresh_input,cache_read,cache_write_5m,cache_write_1h,output,cost_estimate_usd} from ledger order by ts"
}

# The decisions.jsonl lines added since you last ran this (or since resetpolicy), one per line, with the rewrite notes.
# Prints "(no new decisions)" when the gateway logged nothing, which is itself an answer: nothing was rewritten.
decisions() {
  python3 - <<'PY'
import json, os
state = os.environ["TOKEN_ECONOMICS_STATE_DIR"]
seen_path = os.path.join(os.path.dirname(state), ".decisions_seen")
path = os.path.join(state, "decisions.jsonl")
lines = open(path).read().splitlines() if os.path.exists(path) else []
try:
    seen = int(open(seen_path).read())
except (OSError, ValueError):
    seen = 0
for line in lines[seen:]:
    d = json.loads(line)
    keep = {k: d[k] for k in ("feature", "action", "mode", "code", "session_id", "changes") if k in d}
    print(json.dumps(keep))
if len(lines) == seen:
    print("(no new decisions)")
open(seen_path, "w").write(str(len(lines)))
PY
}

# What the fake provider last received: model, max_tokens, the extra top-level fields, selected headers, and sizes.
last() {
  curl -s "$FAKE/_lab/last" | python3 -c '
import json, sys
d = json.load(sys.stdin)
b = d.get("body") or {}
msgs = b.get("messages") or []
tools = b.get("tools") or []
res = [x for m in msgs if isinstance(m.get("content"), list) for x in m["content"] if x.get("type") == "tool_result"]
print("model          ", b.get("model"))
print("max_tokens     ", b.get("max_tokens"))
print("thinking       ", b.get("thinking"))
print("context_mgmt   ", json.dumps(b.get("context_management")))
print("tools          ", len(tools), "total,", sum(1 for t in tools if t.get("defer_loading")), "deferred")
print("tool_results   ", len(res), "total,", sum(1 for r in res if "masked" in json.dumps(r)), "masked,",
      sum(1 for r in res if "removed from this tool result" in json.dumps(r)), "capped")
print("body bytes     ", len(json.dumps(b)))
for k, v in d.get("headers", []):
    if k in ("anthropic-beta", "x-claude-code-session-id"):
        print(k.ljust(15), v)
'
}

# One line per tool_result the fake last received: id, is_error, length, and how the text starts and ends.
results() {
  curl -s "$FAKE/_lab/last" | python3 -c '
import json, sys
b = json.load(sys.stdin).get("body") or {}
for m in b.get("messages", []):
    for x in m["content"] if isinstance(m.get("content"), list) else []:
        if x.get("type") == "tool_result":
            c = x["content"] if isinstance(x["content"], str) else "".join(p.get("text", "") for p in x["content"])
            print(x["tool_use_id"], "is_error=%s" % x.get("is_error", False), "len=%-6d" % len(c),
                  repr(c[:22]), "...", repr(c[-22:]))
            if "removed from this tool result" in c:
                i = c.index("[token-economics")
                print("       cut at:", repr(c[i - 20 : c.index("]", i) + 1 + 20]))
'
}

# Switch every policy feature off (an empty policy). Run it at the start of a lab to forget the last lab.
resetpolicy() {
  echo '{"features": {}}' > "$TOKEN_ECONOMICS_STATE_DIR/policy.json"
  decisions > /dev/null
  echo "policy cleared"
}

# Selected request headers the fake last received. Usage: lasthdr content-encoding content-length
lasthdr() {
  curl -s "$FAKE/_lab/last" | python3 -c '
import json, sys
want = sys.argv[1:]
for k, v in json.load(sys.stdin).get("headers", []):
    if k in want:
        print(k + ":", v)
' "$@"
}

# A short hash of the body the fake last received, to compare two requests byte for byte.
lastbody() {
  curl -s "$FAKE/_lab/last" | python3 -c '
import hashlib, json, sys
print("body sha256:", hashlib.sha256(json.dumps(json.load(sys.stdin)["body"], sort_keys=True).encode()).hexdigest()[:16])
'
}

# The full request as the fake saw it (pretty JSON). Pipe it through less or grep.
lastfull() { curl -s "$FAKE/_lab/last" | python3 -m json.tool; }

export B="$(dirname "$TOKEN_ECONOMICS_STATE_DIR")/bodies"; mkdir -p "$B"   # request bodies written by make_body.py
mb() { uv run python docs/labs/p2/make_body.py "$@"; }

echo "lab ready: state $TOKEN_ECONOMICS_STATE_DIR, gateway $GW, fake provider $FAKE${KEY:+, key set}"
