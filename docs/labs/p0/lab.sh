# P0 lab helpers. In every lab terminal, from the repo root:  source docs/labs/p0/lab.sh
# Uses its own state folder and ports, so a real gateway on 8787 and ~/.token-economics are never touched.

export TOKEN_ECONOMICS_STATE_DIR="${LAB_STATE:-$HOME/te-lab/state}"
export GW="http://127.0.0.1:8790"     # lab gateway
export FAKE="http://127.0.0.1:8791"   # fake provider
export ADMIN="http://127.0.0.1:8792"  # lab dashboard

# A Claude Code-shaped Messages call through the gateway. Extra curl arguments go last (usually -d '<json body>').
cc() {
  curl -s "$GW/v1/messages" \
    -H "x-token-economics-key: ${KEY:-}" \
    -H "user-agent: claude-cli/2.1.0 (external, cli)" \
    -H "x-claude-code-session-id: ${SESSION:-lab-session-1}" \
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

echo "lab ready: state $TOKEN_ECONOMICS_STATE_DIR, gateway $GW, fake provider $FAKE${KEY:+, key set}"
