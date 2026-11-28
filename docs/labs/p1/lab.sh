# P1 lab helpers. In every lab terminal, from the repo root:  source docs/labs/p1/lab.sh
# Uses its own state folder and ports, so a real gateway on 8787 and ~/.token-economics are never touched.

export TOKEN_ECONOMICS_STATE_DIR="${LAB_STATE:-$HOME/te-lab-p1/state}"
export LABDIR="$(dirname "$TOKEN_ECONOMICS_STATE_DIR")"   # request bodies you generate go here, next to the state folder
export GW="http://127.0.0.1:8800"     # lab gateway
export FAKE="http://127.0.0.1:8801"   # fake provider
export ADMIN="http://127.0.0.1:8802"  # lab dashboard

# A Claude Code-shaped Messages call through the gateway. Extra curl arguments go last (usually -d '<json body>').
# -i prints the response headers too when you add it: cc -i -d '...'
cc() {
  curl -s "$GW/v1/messages" \
    -H "x-token-economics-key: ${KEY:-}" \
    -H "user-agent: claude-cli/2.1.0 (external, cli)" \
    -H "x-claude-code-session-id: ${SESSION:-lab-session-1}" \
    -H "content-type: application/json" \
    -w '\n[HTTP %{http_code}]\n' "$@"
}

# Like cc, but the body comes from a file (made by docs/labs/p1/make_body.py): ccf body.json [extra curl arguments]
ccf() { local f="$1"; shift; cc --data-binary "@$f" "$@"; }

# Gateway counters since it started, and what it reports about itself.
stats() { curl -s "$GW/_te/stats"; echo; }
health() { curl -s "$GW/_te/health" | python3 -m json.tool; }

# What the policy engine has loaded (feature: mode, in run order) and which features failed to start.
loaded() {
  curl -s "$GW/_te/health" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print("loaded  :", d["policy"] or "nothing (every feature off)")
print("problems:", d["policy_problems"] or "none")'
}

# Provider health from /_te/health: state, request counts, error rate, retry-until.
backends() {
  curl -s "$GW/_te/health" | python3 -c '
import json, sys
for name, b in json.load(sys.stdin)["backends"].items():
    print(name, {k: b[k] for k in ("state", "requests", "ok_2xx", "rate_limited_429", "errors_5xx", "error_rate",
                                   "consecutive_failures", "retry_until")})'
}

# Ledger rows, oldest first. Optional argument: the columns to show.
ledger() {
  sqlite3 -header -column "$TOKEN_ECONOMICS_STATE_DIR/ledger.sqlite" \
    "select ${1:-response_id,caller,model,fresh_input,cache_read,cache_write_5m,cache_write_1h,output,cost_estimate_usd} from ledger order by ts"
}

# The last N lines (default 10) of decisions.jsonl, one short line each: time, feature, mode, action, code, status.
decisions() {
  tail -n "${1:-10}" "$TOKEN_ECONOMICS_STATE_DIR/decisions.jsonl" 2>/dev/null | python3 -c '
import json, sys
for line in sys.stdin:
    d = json.loads(line)
    print(d["ts"][11:19], (d.get("feature") or "-").ljust(10), (d.get("mode") or "-").ljust(9),
          d.get("action", "").ljust(12), (d.get("code") or "-").ljust(18), d.get("status", ""),
          d.get("caller", ""), d.get("detail", ""))'
}

# The last N lines (default 10) of alerts.jsonl, as stored.
alerts() { tail -n "${1:-10}" "$TOKEN_ECONOMICS_STATE_DIR/alerts.jsonl" 2>/dev/null; }

# The last request the fake provider received (headers and body), exactly as it arrived.
last() { curl -s "$FAKE/_lab/last" | python3 -m json.tool; }

echo "lab ready: state $TOKEN_ECONOMICS_STATE_DIR, gateway $GW, fake provider $FAKE${KEY:+, key set}"
