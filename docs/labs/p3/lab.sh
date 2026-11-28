# P3 lab helpers. In every lab terminal, from the repo root:  source docs/labs/p3/lab.sh
# Uses its own state folder and ports, so a real gateway on 8787 and ~/.token-economics are never touched.

export TOKEN_ECONOMICS_STATE_DIR="${LAB_STATE:-$HOME/te-lab-p3/state}"
export GW="http://127.0.0.1:8820"     # lab gateway
export FAKE="http://127.0.0.1:8821"   # fake provider
export ADMIN="http://127.0.0.1:8822"  # lab dashboard and admin API

# A Claude Code-shaped Messages call through the gateway. Extra curl arguments go last (usually -d '<json body>').
cc() {
  curl -s "$GW/v1/messages" \
    -H "x-token-economics-key: ${KEY:-}" \
    -H "user-agent: claude-cli/2.1.0 (external, cli)" \
    -H "x-claude-code-session-id: ${SESSION:-lab-session-1}" \
    -H "content-type: application/json" \
    -w '\n[HTTP %{http_code}]\n' "$@"
}

# Same call, but the key and the session id are arguments:  cck <key> <session-id> [curl arguments]
# The canary labs need it: a canary is decided per session id, and two tenants need two keys.
cck() {
  local key="$1" session="$2"
  shift 2
  curl -s "$GW/v1/messages" \
    -H "x-token-economics-key: $key" \
    -H "user-agent: claude-cli/2.1.0 (external, cli)" \
    -H "x-claude-code-session-id: $session" \
    -H "content-type: application/json" \
    -w '\n[HTTP %{http_code}]\n' "$@"
}

# Gateway counters since it started.
stats() { curl -s "$GW/_te/stats"; echo; }

# Ledger rows, oldest first. Optional argument: the columns to show.
ledger() {
  sqlite3 -header -column "$TOKEN_ECONOMICS_STATE_DIR/ledger.sqlite" \
    "select ${1:-response_id,caller,harness,session_id,model,fresh_input,cache_read,cache_write_5m,cache_write_1h,output,cost_estimate_usd} from ledger order by ts"
}

# The last lines of decisions.jsonl (what the policy engine did), or alerts.jsonl. Optional argument: how many lines.
decisions() { tail -n "${1:-5}" "$TOKEN_ECONOMICS_STATE_DIR/decisions.jsonl"; }
alerts() { tail -n "${1:-5}" "$TOKEN_ECONOMICS_STATE_DIR/alerts.jsonl"; }

# The last request the fake provider received, exactly as the gateway sent it (headers and body).
last() { curl -s "$FAKE/_lab/last" | python3 -m json.tool; }

# The kill switches on disk.
kills() { cat "$TOKEN_ECONOMICS_STATE_DIR/kill.json"; }

echo "lab ready: state $TOKEN_ECONOMICS_STATE_DIR, gateway $GW, fake provider $FAKE, dashboard $ADMIN${KEY:+, key set}"
