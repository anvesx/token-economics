# Token Economics: feature catalogue (research, 2026-11-25, branch `feat/p3-working-core`)

**What it is.** A local HTTP gateway between a coding agent (Claude Code, an Anthropic SDK client, the Codex CLI) and
the model provider. It does four things:
- **P0 Measure:** prices every model call into an append-only ledger.
- **P1 Enforce:** applies limits such as budgets and turn caps.
- **P2 Optimise:** rewrites requests to cut cost.
- **P3 Harden:** adds kill switches, canaries, auto-rollback, roles and ops.

A first pass of all four phases is built. **No phase has met its exit gate**, and nothing beyond P0 and a budget
smoke test has seen real traffic.

**Architecture in one paragraph.** A uv monorepo with five package kinds and imports in one direction only:
`modules/contracts` → `modules/*` → `features/*` → `services/*` → `apps/*`. Apps import only `contracts`, and find
every implementation at runtime through entry-point groups (`modules/contracts/.../registry.py`):
- `token_economics.adapters`
- `token_economics.normalisers`
- `token_economics.upstreams`
- `token_economics.features`
- `token_economics.services`

All state lives in one folder, `TOKEN_ECONOMICS_STATE_DIR` (default `~/.token-economics`):

| Kind | Files |
|---|---|
| SQLite stores | `ledger.sqlite`, `pricebook.sqlite`, `tenancy.sqlite`, `budgets.sqlite` |
| Config | `policy.json`, `kill.json`, `rollout.json`, `retention.json` |
| Metadata logs | `decisions.jsonl`, `alerts.jsonl`, `rejects.jsonl`, … |

**Policy model (applies to #13 onwards).** Every feature is off by default. Each has three modes: `off`, `advisory`
(log `would_block` / `would_rewrite` only) and `enforced`. Budgets fail closed; so does any enforced feature that
cannot start (see the drift list at the end). Example `policy.json`:
```json
{"order": ["budgets", "turn_cap", "loop_guard", "rules_router", "max_tokens", "output_cap"],
 "features": {
   "budgets":    {"mode": "enforced", "limits": [{"scope": "caller", "match": "*", "window": "day", "usd": "10"}]},
   "turn_cap":   {"mode": "advisory", "caps": {"claude-opus-5-5": 60}, "default": 80},
   "max_tokens": {"mode": "enforced", "default": 8192, "tenants": {"acme": "off"}},
   "output_cap": {"mode": "enforced", "limit_tokens": 25000, "canary": {"share": 0.05, "tenants": ["devx"]}}}}
```

---

## A. P0: Measure

### 1. Pass-through gateway (observe mode)
- **What:** A Starlette and httpx proxy. It streams the provider's response back byte for byte and keeps a copy
  ("tee", up to 64 MiB). After the last byte has been sent, an `Observer` turns that copy into one priced ledger row.
  Observation fails open, so a broken ledger never affects the response.
- **Where:**
  - `apps/gateway/src/token_economics_app_gateway/app.py`: `proxy` at line 181, tee at 326–345.
  - `observer.py`: `Observer._record` at line 79.
- **Request flow:** adapter match → key resolve (`x-token-economics-key`) → `engine.before` → shadow sample →
  `engine.rewrite` → dispatch (raw headers kept in order) → health record → tee → observe → `engine.after`.
- **Example:**
  ```bash
  uv run token-economics-gateway --port 8787
  ANTHROPIC_BASE_URL=http://127.0.0.1:8787 ANTHROPIC_CUSTOM_HEADERS="x-token-economics-key: vk-..." claude
  curl -s 127.0.0.1:8787/_te/health   # adapters, upstreams, policy modes, policy_problems, backend health
  curl -s 127.0.0.1:8787/_te/stats    # requests, rows, duplicates, blocked, rewritten, unknown_usage_key, unpriced, ...
  ```
- **Limits:**
  - HTTP/1.1 only.
  - Request bodies are buffered.
  - `zstd` responses and responses over 64 MiB pass through but are not observed.
  - Unknown keys are served as tenant `"unknown"`.

### 2. Harness adapters: identify and attribute
- **What:** One file per harness, implementing the `Adapter` port: `route`, `matches`, `identify`, `facts`, `observe`,
  `cap`, `replay`. They are tried in the order `claude_code`, `codex`, `sdk`.
- **Where:** `features/harness-adapters/src/.../providers/{claude_code,sdk,codex}.py`, with shared wire parsing in
  `_anthropic_wire.py`, `_responses_wire.py` and `_sse.py`.

| Adapter | Matches | Session id from |
|---|---|---|
| `claude_code` | POST `/v1/messages` with a `user-agent` starting `claude-cli` | header `x-claude-code-session-id`, else `metadata.user_id` |
| `sdk` | any POST `/v1/messages` (the fallback) | `metadata.user_id` |
| `codex` | POST `…/responses` | header `session_id` or `conversation_id` |

- **Claude Code details:**
  - `auth_mode` is `oauth` for an `sk-ant-oat` bearer token, otherwise `api_key`.
  - `query_source` is `subagent` when an agent or parent-session header is present.
- **Facts used by policy:** `turns` (number of assistant messages), `est_input_tokens = len(body)//3`, and a
  failure signature for the loop guard (sha256 of tool name plus input, with `trailing_repeat_failures`).
- **Example:**
  ```python
  CLAUDE_CODE.route("http://gw:1", "vk") == {
      "ANTHROPIC_BASE_URL": "http://gw:1",
      "ANTHROPIC_CUSTOM_HEADERS": "x-token-economics-key: vk",
  }
  ```
- **Gaps:**
  - The header names are assumptions (the README lists 12 unverified behaviours).
  - `prompt_id`, `agent` and `effort` are never filled.
  - The Codex adapter was built from notes and has never seen a real trace.

### 3. Upstreams
- **What:** Where each provider's requests go, and which headers are forwarded. Hop-by-hop headers and the
  `x-token-economics-key` header are dropped. The gateway itself strips httpx's default headers.
- **Where:** `features/upstream/src/.../providers/{anthropic,openai}.py`, `_http.py`.
- **Example:**
  ```bash
  TOKEN_ECONOMICS_UPSTREAM_ANTHROPIC=http://127.0.0.1:9000 uv run token-economics-gateway
  ```
  This chains an existing proxy behind the gateway.

### 4. Usage normalisation: five exclusive buckets
- **What:** Turns a provider's usage object into `fresh_input`, `cache_read`, `cache_write_5m`, `cache_write_1h`
  and `output`. Reasoning tokens are counted inside `output`.
  - An unknown usage key raises `UnknownUsageKey`. The response is still served; the reject is written to
    `rejects.jsonl` with key names only.
  - Anthropic's `input_tokens` already excludes cache tokens.
  - OpenAI's input includes cached tokens, so the normaliser subtracts them.
- **Where:** `modules/metering/src/token_economics_metering/providers/{anthropic,openai}.py`, `_keys.py`.

### 5. Price book: append-only, with a staleness flag
- **What:** A SQLite store of `PriceRow`s (rates in USD per 1M tokens, context bands, multipliers, provenance).
  - Triggers block every UPDATE and DELETE; a price change is a new row.
  - Lookup uses the exact model id, the highest band at or below the prompt size, and the newest row in force.
  - A row is stale when it is unverified or older than 30 days.
- **Where:** `services/pricebook/.../store.py`, `modules/pricebook-core/.../book.py`, seed rows in
  `modules/pricebook-core/.../providers/anthropic.py`.
- **Seed rows:**
  - 12 Anthropic rows, all `unverified`. Examples: opus-5-5 at $4 / $20 per 1M input / output, sonnet-5-5 at
    $2 / $10, haiku-5-5 in two bands.
  - Every seed row carries a `region:us` ×1.1 multiplier.
  - **There are no OpenAI rows**, so OpenAI calls are unpriced.
- **Example:** `uv run token-economics prices --stale` lists the rows that need verifying.

### 6. Cost calculator
- **What:** Prices a call from its buckets with exact `Decimal` arithmetic, in the order set out in plan/04:
  1. normalise
  2. pick the context band
  3. base cost
  4. multipliers (service tier, speed, region)

  Step 5 (tool and storage fees) and step 6 (plan billing, marginal bands) are not built.
- **Where:** `modules/metering/src/token_economics_metering/cost.py`.
- **Worked example** (`tests/integration/test_replay.py`, model claude-opus-5-5):
  ```text
  buckets: fresh 12, cache_read 50000, write_5m 1000, write_1h 2000, output 420
  rates:   input 4, cache_read 0.2, write_5m 5, write_1h 8, output 20   (USD per 1M)
  cost = (12×4 + 50000×0.2 + 1000×5 + 2000×8 + 420×20) / 1e6 = $0.039448
  ```
  With `inference_geo: "us"`, the ×1.1 multiplier applies to every bucket.

### 7. Ledger: append-only, one row per response id
- **What:** A SQLite table with 31 columns:

  | Group | Columns |
  |---|---|
  | Identity | `provider`, `response_id`, `request_id`, `ts` |
  | Attribution | tenant, team, caller, agent, harness, session, prompt, query_source |
  | Routing | model, service_tier, speed, effort, geo, ttl_class |
  | Tokens | the five buckets |
  | Cost | `cost_estimate_usd` (Decimal stored as text), `cost_source`, `price_row_id`, `auth_mode` |
  | Outcome | `attempt`, `task_id`, `success`, `http_status` |

  - `UNIQUE(provider, response_id)` with `ON CONFLICT DO NOTHING`, plus an in-memory LRU deduper.
  - Triggers block UPDATE and DELETE.
- **Where:** `services/ledger/src/token_economics_svc_ledger/sqlite.py`.
- **Example row (abridged):**
  ```json
  {"provider": "anthropic", "response_id": "msg_fixture_1", "tenant": "devx", "caller": "dhruv",
   "harness": "claude_code", "session_id": "sess-123", "model": "claude-opus-5-5",
   "fresh_input": 12, "cache_read": 50000, "cache_write_5m": 1000, "cache_write_1h": 2000, "output": 420,
   "cost_estimate_usd": "0.039448", "cost_source": "gateway",
   "price_row_id": "anthropic:claude-opus-5-5:standard:0:2026-01-01:seed1", "success": null}
  ```
- **Gap:** nothing ever sets `success`, so cost per successful task cannot be computed from production data.

### 8. Virtual keys and tenancy
- **What:** Each developer gets a key of the form `vk-…`, which maps to tenant, team and caller.
  - Only a SHA-256 hash is stored, in `tenancy.sqlite`.
  - A revocation takes effect within about 1 second (a 0.5 s snapshot refresh) and is refused with 401.
  - A P0 `keys.json` is imported on first open and the plaintext file is scrubbed.
  - Every key event goes to the append-only audit log.
- **Where:** `services/tenancy/src/token_economics_svc_tenancy/{keys,factory,audit}.py`.
- **Example:**
  ```bash
  uv run token-economics init --tenant devx              # issues a key, prints the harness settings
  uv run token-economics key issue --caller alice --tenant acme
  uv run token-economics key list
  uv run token-economics key revoke <key_id>
  ```

### 9. Reports: baseline and transcript replay
- **What:**
  - `report` summarises the ledger: spend per developer, cache hit rate, median and P95.
  - `replay` prices Claude Code transcript files without writing anything to the ledger (`cost_source = client`).
- **Example:**
  ```bash
  uv run token-economics report --days 30 --md out.md
  uv run token-economics replay ~/.claude/projects/<proj>
  ```

### 10. Leak detectors with a 50-row coverage table
- **What:** The vendored hermes-engine detectors, run after the fact over Claude Code transcripts (never on the
  request path).
  - 43 categories are active, in 11 groups such as Cache, History, Agents and Tool output.
  - 7 rows are retired: 2, 3, 11, 14, 15, 19, 31.
  - Rows 17, 18, 26, 29 and 47 are "spend to review", not counted as waste.
  - Each row's status is `fired`, `not_fired`, `unmeasurable` or `retired`.
- **Where:** `services/insight/src/.../detectors.py`, `hermes/` (byte-identical to hermes-engine `43459d9`; checked
  with `services/insight/tools/sync_hermes.py --check`).
- **Example:**
  ```bash
  uv run token-economics detect --days 30
  ```
  Each table line looks like `| 4 | Cache expired after a break | Prompt cache | fired | 1 | $0.12 | … |`, and a
  finding looks like `Finding(row=4, scope="<project>/<session>", cost_estimate_usd=…)`.
- **Caveats:**
  - Detectors use their own Hermes price table, which has a stale Sonnet 5.5 cache-read price.
  - They read transcripts only, not gateway traffic.
  - Findings name no owner and no recommended action.

### 11. Local dashboard (`token-economics-admin`, port 8788)
- **What:** One static page with hash routes, backed by a JSON API.
  - **Views:** Overview, Sessions, Session detail (tasks and leaks), Task detail (spend by type and model, context
    growth, tools, files, call timeline, agents), Categories, Gateway (ledger spend, budgets, decisions, alerts).
  - Sessions and tasks come from transcripts (`services/insight/.../sessions.py`); the Gateway view comes from the
    ledger. The two are **not joined** yet.
  - Task boundaries come from model labels or from an idle-gap rule.
- **Endpoints:** `/api/summary`, `/api/overview`, `/api/sessions/{id}`, `/api/sessions/{id}/tasks/{n}`,
  `/api/budgets`, `/api/decisions`, `/api/alerts`, `/api/rejects`, `/api/keys`, `/api/kills`, `/api/audit`,
  `/api/changes`. Write routes are covered in #35.
- **Caveat:** never checked in a real browser.

### 12. Privacy: no content stored
- **What:** No prompt, tool or response text is ever stored.
  - `modules/redaction` provides `check_metadata_only`, which allows only `LedgerRow` fields.
  - It also provides `scan_for_content`, which searches files byte by byte in UTF-8 and UTF-16 (so it covers SQLite
    files). It is used as a storage-scan test.
  - The P3 security test sends provider keys, OAuth tokens, virtual keys and prompt text through a real gateway with
    rewrites and shadow on, and finds none of them in the state dir.
  - The audit log refuses any value containing `vk-` or `sk-ant`.

---

## B. P1: Enforce

### 13. Policy engine
- **What:** Runs features around each request, in the order given by `order` (default
  `budgets, turn_cap, loop_guard`; any others are appended alphabetically).
  - `policy.json` is re-read when its modification time or size changes, so changes take effect without a deploy.
  - Only switched-on features are loaded, one at a time. A feature that fails to start becomes `_Broken`: enforced
    returns 503 `policy_unavailable`, advisory fails open. Problems are listed in `/_te/health`.
  - `before` (allow or block) runs first, then `rewrite`, then `after` (settle with the ledger row). `after` runs on
    every loaded feature.
  - Every decision is written to `decisions.jsonl`, metadata only.
- **Where:** `services/policy/src/token_economics_svc_policy/engine.py`.
- **Example decision line:**
  ```json
  {"feature": "max_tokens", "mode": "enforced", "action": "rewritten",
   "changes": ["max_tokens 64000->8192"], "session_id": "s1", "canary": true}
  ```
- **Caveat:** stateful features still update their state in advisory mode.
- **CLI:**
  ```bash
  token-economics policy show
  token-economics policy mode <f> off|advisory|enforced
  token-economics policy set <f> <key> <json>
  ```

### 14. Budgets: reserve, then true up
- **What:** Limits by `scope` (key, caller, team or tenant) × `match` (`*` gives each value its own budget) ×
  `window` (day, month or total).
  - `before` reserves the worst-case cost inside a SQLite `BEGIN IMMEDIATE` transaction:
    input estimate × 1.5 × the dearest input rate, plus `max_tokens` × the output rate.
  - `after` replaces the reservation with the real cost.
  - Alerts fire at 75%, 90% and 100% and go to `alerts.jsonl`.
  - When the budget is spent the request is refused with 402 `budget_exhausted`. Unpriced models are blocked by
    default.
  - It is the only feature that fails closed **by design**. An enforced feature whose package fails to load also
    returns 503 (the `_Broken` stand-in), so a typo in a feature name blocks all traffic.
- **Where:** `features/budgets/src/.../{feature,store}.py`.
- **Example:**
  ```bash
  token-economics budget set --scope caller --match '*' --window day --usd 1 --mode enforced
  ```
  After $0.95 has been spent, a request that could cost $0.07 gets 402: *"Budget exhausted for caller:dhruv: $0.95
  spent of $1.00 today (UTC); this request could cost up to $0.07."*
- **Caveats:**
  - The reservation is pessimistic: about $1.60 is held for a Claude Code "hi" that cost $0.05.
  - Budgets count list prices even for subscription logins.
  - A request without a key skips `key`, `caller` and `team` wildcard budgets, but it **does** match a `tenant: *`
    budget, as tenant `unknown`. There is no "require a key" switch yet.

### 15. Turn cap
- **What:** When `facts.turns` is at or above the cap for the model, the request is refused with 429
  `turn_cap_reached`.
  - Config: `caps` (exact model ids) and `default`.
  - `p75_caps()` exists, but nothing feeds it a baseline.
- **Example:** with `{"caps": {"claude-test-1": 10}}`, 9 turns pass and the 10th is refused with 429.

### 16. Loop guard
- **What:** When the same tool call has failed with the same input `repeat_failures` times in a row (default 2), the
  request is refused with 429 `repeated_failure`.
  - "Redirect, then stop" is not built; it only stops.
  - Codex is not covered.

### 17. Backend health and rate-limit tracking
- **What:** An in-memory window of 5 minutes per provider.
  - The state is `rate_limited` while a 429 or 529 `retry-after` is still running; `degraded` at an error rate of
    20% or more over at least 5 requests, or after 3 consecutive failures; otherwise `healthy`.
  - Rate-limit headers are captured.
  - The state is shown under `backends` in `/_te/health`.
- **Where:** `services/health/.../tracker.py`.
- **Not built:** fallback routes and bypassing the gateway when it is down.

---

## C. P2: Optimise. Every rewrite is off by default and fails open.

### 18. The request-rewrite framework (ADR 0003)
- **What:** A feature can return a `Rewrite`: a new body, short notes, and extra headers.
  - Rewrites run after every `before` has allowed the request, in policy order, each on a deepcopy of the body.
  - Advisory rewrites are logged as `would_rewrite` and the original bytes are sent.
  - A rewrite that raises is skipped. Compressed bodies are never rewritten.
  - **Determinism is a contract:** the same history must give the same bytes, and any state that changes the output
    is frozen per session. Otherwise the prompt cache is lost on every turn.
- **Order rules:**
  - `rules_router` goes before `sticky_model`.
  - Never enable `sticky_model` together with `switch_pricer`.
  - `output_cap` goes before `observation_masking`.

### 19. `max_tokens`
- **What:** Lowers the body's `max_tokens` to the cap for the model or the default. It never raises it.
- **Thinking guard:** skipped when the cap would not stay above the thinking budget.
- **Example:** `{"caps": {"claude-test-1": 8192}}` turns `max_tokens: 64000` into `8192` (note
  `max_tokens 64000->8192`).

### 20. `output_cap`
- **What:** Shortens an oversized `tool_result` to its head (70%) and tail, with a marker in between.
  - Default `limit_tokens` is 25000, with 4 characters counted per token.
  - Results from Read, Edit, Write and the notebook tools are never cut, nor are error results, nor text matching a
    protected pattern (tracebacks, `FAILED`, `panic:` and so on).
- **Example:** with `{"limit_tokens": 100, "chars_per_token": 1}`, a 1000-character Bash result becomes
  `H×70 + "[token-economics: 900 characters removed from this tool result]" + T×30`.

### 21. `observation_masking`
- **What:** Replaces old tool results with `[token-economics: tool result masked, N characters]` once there are more
  than `min_events` results (default 10).
  - The last `keep` results (default 5) are kept.
  - The masking boundary moves in `step`s of 10, so the cached prefix stays the same between moves.
- **Example:** with 15 results, the first 10 are masked. With 14, nothing changes.

### 22. `context_clearing`
- **What:** Adds a `context_management` edit to the body, so old tool uses are cleared on the provider's side, plus
  the header `anthropic-beta: context-management-2025-06-27`.
  - Defaults: `trigger` 35000, `keep` 5, `clear_at_least` 4000.
- **Caveat:** the edit type and the beta header name are **unverified guesses**. A subscription login may refuse them.

### 23. `schema_deferral`
- **What:** When a request has more than 20 tools, or tool schemas take more than 10% of the input:
  - non-core custom tools get `defer_loading: true`;
  - the tool-search tool is appended;
  - a beta header is added.

  Once it has fired for a session, it keeps firing for that session.
- **Example:** with 22 tools (2 core, 20 MCP), the 20 MCP tools are deferred, the search tool is added, and the note
  is `deferred 20 of 22 tools`.
- **Caveat:** the beta and tool names are unverified.

### 24. `compaction_guard`
- **What:** Counts compactions per session. A compaction is a prompt that drops below 50% of the previous one, from a
  previous prompt of at least 50k tokens.
  - On the 3rd compaction the request is refused with 429 `compaction_limit` ("start a new session").
  - State is kept in `compaction_guard.json`.
- **Caveat:** heuristic. `/clear` and server-side clearing look the same.

### 25. `cache_planner`
- **What:** For each prompt prefix, learns the gaps between reuses. It then rewrites the TTL on the client's existing
  `cache_control` breakpoints to whichever of 5m and 1h costs less.
  - It acts only after 10 gaps (`min_samples`).
  - The choice is frozen per session.
  - It never adds a breakpoint.
  - State is kept in `cache_planner.json`.
- **Example:** a prefix reused every 1200 s changes 5m to 1h (note `cache ttl 5m->1h (n=10 gaps, p50 1200s)`).
  Gaps of 60 s change 1h to 5m.

### 26. `cache_hit_monitor` (observe only)
- **What:** Tracks the hit rate per caller and model, defined as read / (read + write + fresh).
  - Misses go to `cache_misses.jsonl` with a reason: `model_changed`, `ttl_expired` or `prefix_changed`.
  - An optional daily `cache_hit_rate` alert (set with `alert_below`).
  - A snapshot is written to `cache_monitor.json`. The dashboard does not read it yet.

### 27. `rules_router` (router rung 1)
- **What:** At the start of a conversation, the first matching rule replaces the model, and the route is kept for the
  whole session.
  - A rule can match on `harness`, `tenant`, `team`, `caller`, `query_source`, `model`, and the minimum or maximum
    estimated input tokens.
  - If the user picks a third model with `/model`, routing stops for that conversation.
  - It skips a target that has no price row.
- **Example:** with
  ```json
  {"rules": [{"when": {"query_source": "subagent", "model": "claude-opus-5-5"}, "model": "claude-sonnet-5-5"}]}
  ```
  sub-agents run on Sonnet.
- **Not built:** the classifier, cascade, probe and effort routing (router rungs 2 and 3).

### 28. `sticky_model`
- **What:** Pins the first model of each main or sub-agent conversation, and rewrites any later model change back to
  that pin.
- **Example:** Opus is used at turn 0; Haiku is asked for at turn 1 and rewritten to Opus.
- **Caveat:** it also undoes a user's deliberate `/model` switch.

### 29. `switch_pricer`
- **What:** On a mid-conversation model switch, compares two costs:
  - the cache rewrite cost: `est × (new.write_5m − old.read)`;
  - the saving: `per_turn × remaining_turns`.

  If the switch does not pay back, it is reverted. Every decision goes to `switch_pricer.jsonl`.
- **Example:** Opus → Sonnet with 100k estimated tokens.
  - Over 2 turns the saving is $0.08, against a cache rewrite of $0.325, so the switch is **reverted**.
  - Over 10 turns the saving is $0.40, so it is **allowed**.

### 30. Eval harness (`token-economics eval run|report|selftest`)
- **What:** No optimisation ships without a paired, preregistered win on **cost per successful task (CPS)** while
  holding a success non-inferiority bound.
  - The spec must be committed in git before the run (`--allow-dirty` marks it "not preregistered").
  - Each arm runs on its own gateway, state dir and ledger.
  - Arms are spaced at least 330 s apart per task, to get past the 5-minute cache TTL.
  - Success comes from each task's `verify` command; cost comes from the arm's ledger, matched by session id.
  - Statistics: paired, task-clustered bootstrap; Holm correction across arms.
  - Verdicts: `win`, `no_win`, `fails_success_bound`. Failed rows go in `docs/evals/OFF.md`.
- **Where:** `services/eval/`, `modules/stats/.../core.py`, `evals/{README.md,runs/example-noop.json,tasks/example.json}`.
- **Example:** `uv run token-economics eval selftest` runs two identical synthetic arms and must print
  `no-op self-test: PASSED`. On 80 tasks × 3 seeds the success interval is about ±8 pp.
- **Gap:** there is no real private task set, so no feature has a paired result yet.

### 31. Shadow runs
- **What:** Turned on by `<state>/shadow/shadow.json`:
  ```json
  {"enabled": true, "share": 0.1, "tenants": [], "max_usd_per_day": "5.00"}
  ```
  - The gateway mirrors sampled sessions through `<state>/shadow/policy.json`, writing to a separate ledger, dedupe
    store and rejects log under `shadow/`. The client never sees the shadow response.
  - Mirroring stops for the day at the daily spend cap.
  - `token-economics shadow report` compares cost and errors in pairs.
- **Limit:** it measures one call at a time, not whole tasks, so it gives no success signal.

---

## D. P3: Harden

### 32. Kill switches
- **What:** `kill.json` holds a list of kills, each `{feature, tenant ("*" = all), reason, by, ts}`.
  - Writes take a file lock, replace the file atomically, and are audited.
  - The engine re-reads the file, so a killed feature sends the client's **original bytes** on the next request.
  - A broken `kill.json` is never overwritten and is treated as "no kills".
- **Example:**
  ```bash
  token-economics policy kill output_cap --tenant acme --reason regression
  token-economics policy kills
  token-economics policy unkill output_cap --tenant acme
  ```
  `POST /api/kills` in the admin API does the same and needs the operator role.

### 33. Per-tenant modes and session canaries
- **What:** Inside a feature's section, `"tenants": {"acme": "off"}` overrides the mode for one tenant, and
  `"canary": {"share": 0.05, "tenants": [...]}` limits the feature to a slice of sessions.
  - A session is in the canary when `canary_slot = sha256(feature\0session_id) < share`, so a whole session is in or
    out.
  - Resolution order: killed → the tenant's mode (else the section's) → the canary slice.
- **Example:**
  ```bash
  token-economics policy canary output_cap --share 0.05 --tenants acme,devx
  ```

### 34. Auto-rollback and the worker
- **What:** `token-economics rollout check`, or `token-economics-worker --once` / `--interval 300`, compares canary
  sessions with control sessions on the last `window_hours` of ledger rows. Thresholds are in `rollout.json`.

| Trigger | Fires when |
|---|---|
| cost | the bootstrap interval of (canary − control) mean session cost lies above 0 |
| errors | the canary's non-2xx share exceeds the control's by more than the margin, and the difference is significant |
| success | the canary's success rate drops by more than 5 pp (needs `outcomes.jsonl`) |
| cache_hit | the canary's hit rate drops by more than 0.10 |
| billing | billed differs from estimated by more than 5% (needs `reconciliation.jsonl`); kills **every** canaried feature |

  - A breach kills the feature with `by = rollback:<trigger>`, writes to `rollbacks.jsonl` and raises an alert.
  - The worker also runs retention (#36).
- **Example output:** `| output_cap | 40 / 40 | cost: breach, errors: ok | killed |`
- **Gaps:**
  - Nothing writes `outcomes.jsonl` or `reconciliation.jsonl` yet, because the reconciler is not built.
  - p95 latency is not checked, because the ledger records no latency.
  - The thresholds are placeholders.

### 35. Admin API: roles, second approver, audit
- **Roles:** bearer tokens `adm-…` (hashed), with roles viewer < operator < admin.
- **Write routes:**
  - Kills need operator.
  - `POST /api/changes` (kind `policy` or `price_book`) needs admin, **and a different admin must approve it**.
    Self-approval returns 403; an already-decided change returns 409.
  - Admin token management needs admin.
- **Auth rules:**
  - Once any token exists, every `/api` route needs one, and revoking the last token does not reopen the API.
  - The server refuses to listen anywhere but localhost without `--require-auth`.
- **Example:**
  ```bash
  token-economics-admin --issue-admin-token alice --role admin
  ```
  Then `POST /api/changes {"kind": "policy", "payload": {...}}` → `/approve` by a second admin writes `policy.json`.
- **Not built:** TLS, brute-force limits, a secrets manager.

### 36. Retention
- **What:** `retention.json`, for example `{"default_days": 90, "tenants": {"acme": 30}}`, trims the metadata logs
  (decisions, alerts, cache_misses, rejects, switch_pricer, rollbacks, shadow pairs) for each tenant.
  - It never touches the ledger, the price book or the audit log.
  - Whether the ledger should ever be trimmed is an open decision for the plan owner, because it conflicts with the
    append-only rule.

### 37. `strong_share`
- **What:** A per-tenant ceiling on the share of strong-model use, measured as calls or cost over 24 h.
  - Once the tenant is over `max_share`, a new conversation is either refused with 429 `strong_share_exceeded` or,
    if `downgrade_to` is set, downgraded at turn 0.
  - In downgrade mode, requests in the middle of a conversation are left alone. Without `downgrade_to`, mid-conversation
    strong-model requests are refused with 429 too.
- **Example:** after 62 Opus calls and 38 Sonnet calls with `max_share` 0.5, a new conversation is switched from Opus
  to Sonnet (note `strong share 0.62 > 0.50`).

### 38. `anomaly`
- **What:** A robust z-score on each caller's daily spend: a median + 5×MAD threshold over a 14-day baseline.
  - It raises a daily `spend_anomaly` alert, and an optional per-session alert.
  - With `block: true` and enforced mode, the caller is refused with 429 until midnight UTC.
- **Example:** with about $10 a day of history, $14 today is above the 13.71 threshold and gives one alert.

### 39. `tier_selector`
- **What:** Sets `service_tier` from rules. Allowed values: Anthropic `auto` / `standard_only`; OpenAI `auto` /
  `default` / `flex` / `priority`.
- **Example:** `{"rules": [{"when": {"team": "batch"}, "service_tier": "flex"}]}` puts OpenAI calls from team `batch`
  on flex.

### 40. Ops: alerts, runbooks, load test, backup and DR
- **Alerts and runbooks:**
  - `ops/alerts.json` lists 19 alerts: 4 page, 9 ticket, 6 info. **Every owner is `UNASSIGNED`.**
  - Each alert has a runbook in `docs/runbooks/<kind>.md`.
  - `tools/check_alerts.py` checks that every decision code has an alert entry and a runbook (prints `alerts ok`).
- **Load test:** `tools/loadtest.py --requests 1000 --concurrency 5 --budget-ms 15` measured an added p95 time to
  first byte of 3–6 ms, with exactly one ledger row per request. The 15 ms budget is proposed and waits for the owner.
- **Backup and DR:** `tools/backup.py backup|verify|restore` takes SQLite online snapshots plus a sha256 manifest, and
  restores only into an empty folder. The DR drill is described in `docs/ops/disaster-recovery.md`.

---

## E. Repo engineering

### 41. Layering and packaging checks
- **What:**

  | Tool | Checks |
  |---|---|
  | `tools/check_layering.py` | imports follow `deps` in `plan/model/layout.json`; also writes the import-linter config |
  | `tools/check_surface.py` | each `__init__.py` defines `__all__` exactly |
  | `tools/check_extractable.py` | each package installs and passes its tests alone, in a fresh venv |
  | `tools/new_package.py` | scaffolds a new package |
  | `tools/affected.py` | lists the packages touched by a diff |
  | `tools/check_pr_title.py` | PR titles follow Conventional Commits |

- **Example:**
  ```bash
  uv run python tools/new_package.py feat-foo "Does foo"
  uv run python tools/check_extractable.py feat-foo
  ```

---

## Known doc and code drift (found during research)
- The admin-api README still says "GET only" and "auth not built"; both are built.
- The rollout README describes the old cost trigger and does not mention `error_alpha`.
- The worker README and pyproject mention backups; the worker does not run them.
- The CLI's `[all]` extra leaves out `svc-rollout`, `svc-eval` and `svc-policy`.
- `docs/runbooks/rollback.md` says rollback is "still being built".
- `Decision.retry_after_s` is never sent as a `Retry-After` header.
- A non-standard `service_tier` (priority, batch, flex) finds no price row, so the call is stored unpriced.

## Found while building the labs (2026-11-25, `docs/labs/`)
Each item was reproduced by running it. None is fixed; product code is unchanged.
- **A corrupt `policy.json` silently turns enforcement off.** `read_policy()` returns `{}` on a parse error, so an
  over-budget call that got 402 gets 200, and `/_te/health` reports no problem (P1 lab 08).
- **A corrupt `kill.json` re-enables killed features.** The gateway logs `config_error` but `policy_problems` stays
  empty. The CLI refuses to overwrite the file but prints a raw pydantic traceback (P3 lab 01).
- **An approved admin-API policy change replaces the whole `policy.json`.** The payload is a full policy, not a
  patch; other features' sections and canaries disappear (P3 lab 06).
- **`tools/backup.py` verify can fail while a gateway runs.** It plain-copies the live `shadow/ledger.sqlite-wal`
  and `-shm`, so the sha256 check fails. Intermittent; it passes with the gateway stopped (P3 lab 12).
- **`policy unkill` followed by `rollout check` kills the feature again** while the bad sessions are still inside
  the 24 h window (P3 lab 04).
- **`sticky_model` with `switch_pricer` is worse than documented.**
  - With the pricer second, it never sees the switch.
  - With the pricer first, it logs `allowed` and sticky reverts the switch anyway (P2 lab 12).
- **`sticky_model` reverts the user's own `/model` choice**, even after `rules_router` has stopped routing (P2 lab 11).
- **`schema_deferral` can fire with 20 tools or fewer**, through its share rule, when schemas are over 10% of a
  small prompt (P2 lab 06).
- **`cache_hit_monitor` restarts its in-memory counters on any config change** (P2 lab 09).
- **Refusals carry the code only in a header.** The 402 has no `Retry-After`. A 429 body says `rate_limit_error`; the
  feature code is only in `x-token-economics-blocked` and `decisions.jsonl`.
- **The dashboard shows `NaN%` for a budget `blocked` alert.**
- **`budget list` shows a changed limit only after the gateway's next request.**
- **`docs/runbooks/rollback.md` is stale.** It says rollback is "still being built", and the code compares cost per
  session, not cost per success.

