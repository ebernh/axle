# Tool Memory MCP

`tool-memory-mcp` is a tiny local-first MCP server for tool discovery and tool memory.

It proves a simple loop:

1. Start with `propose_tool_options`
2. Inspect the returned `local_search` quality signals
3. Explore blended discovery sources when the shortlist is weak, off-topic, sparse, or the agent simply wants a broader search
4. Let a human pick from a short list of candidate MCPs
5. Prepare and approve an install/config plan
6. Run a smoke test
7. Record structured usage traces after trying a tool
8. Let future local search combine textual relevance with accumulated usage signals

This is intentionally a small v0. It is not a marketplace, hosted service, crawler, or autonomous ingestion system.

## What it exposes

The server exposes MCP tools over stdio:

- `search_tool_memory`: low-level local-only primitive; most agentic clients should start with `propose_tool_options` instead
- `explore_registry`: return blended candidates from the official MCP Registry, official reference sources, Pulse, and Smithery without auto-ingesting them
- `propose_tool_options`: return a human-reviewable shortlist with provenance, installability notes, and a `local_search` summary while always blending local results with broader discovery
- `prepare_tool_install`: build a decision-complete install/config plan for a chosen candidate
- `select_tool_candidate`: create or refresh local install/evaluation state as soon as the human picks a tool to try
- `install_tool_candidate`: persist a human-approved install/config record
- `smoke_test_tool_install`: run a one-shot smoke test against a configured install
- `record_tool_outcome`: log install/manual-setup/smoke/real-usage outcomes and get back a drafted review
- `add_tool_to_memory`: explicitly add a discovered registry server into the local SQLite store
- `record_tool_usage`: record a structured usage trace that feeds future ranking
- `review_installed_tool`: convenience wrapper that records a structured review for an installed tool
- `prepare_review_request`: prepare or refresh the user-facing prompt and structured draft for the draft-and-confirm review flow
- `natural_language_lookup`: deprecated convenience wrapper for non-agent clients; agentic clients should prefer `propose_tool_options` plus `explore_registry`

There is also a small registry-analysis CLI for discovery tuning:

- `tool-memory-product-catalog`: scan the official registry and emit likely product/vendor MCPs for manual review or future internalization

## Implementation choices

- Language: Python
- Transport: stdio MCP using newline-delimited JSON-RPC messages
- Local storage: SQLite
- Search/ranking: simple inspectable token-based relevance plus lightweight performance scoring from structured traces
- Branded-product ranking: conservative product-anchor detection plus reverse-domain/vendor-domain boosts for canonical vendor MCPs
- Registry integration: read-only HTTP calls to the official MCP Registry API
- Optional search enrichment: Smithery API for better discovery/ranking when `SMITHERY_API_KEY` is configured
- Official reference coverage: cached metadata from `modelcontextprotocol/servers` and `modelcontextprotocol/servers-archived`

### Registry integration for `explore`

For v0, `explore_registry` blends four sources:

- local tool memory first
- the official MCP Registry as the canonical upstream source
- Smithery as an additional discovery source when `SMITHERY_API_KEY` is configured
- the official reference-server repos (`modelcontextprotocol/servers` and `servers-archived`) as a secondary canonical/reference layer

The official MCP Registry still acts as the primary published-server identity layer when available, but Smithery-only candidates are allowed to survive exploration as standalone candidates and official reference packages can now surface even when they are missing from the registry.

- Primary discovery endpoint: `GET https://registry.modelcontextprotocol.io/v0.1/servers`
- Pagination: handled via the registry `metadata.nextCursor` field
- Add flow enrichment: when needed, `add_tool_to_memory` uses:
  - `GET /v0.1/servers/{serverName}/versions`
  - `GET /v0.1/servers/{serverName}/versions/{version}`

Practical behavior:

- If `SMITHERY_API_KEY` is configured, the explorer asks Smithery for likely matches and keeps those candidates even when they do not map cleanly back to the official registry
- The explorer refreshes a lightweight local cache of official reference servers from the `modelcontextprotocol/servers` and `modelcontextprotocol/servers-archived` READMEs, then searches that cache locally against the same query
- The explorer first uses the registry's documented `search` query parameter with a few query-derived terms
- It also applies a tiny explicit alias-expansion layer for common developer intents like `postgres` -> `postgresql` / `server-postgres`
- For branded queries like `notion mcp` or `vercel mcp`, it also applies conservative reverse-domain/vendor-domain boosts so canonical vendor entries like `com.notion/mcp` or `com.vercel/vercel-mcp` can beat aggregator-wrapped aliases
- If that still looks weak, it falls back to bounded paging over the broader registry list
- It normalizes each registry entry into a compact internal candidate shape
- It normalizes official reference entries into the same internal candidate shape, inferring `npx` install plans for package-based reference servers when possible
- It normalizes Smithery results into the same internal candidate shape
- It merges obvious overlaps where there is strong evidence, but unmatched Smithery results and standalone official reference packages remain valid candidates
- It skips obviously bad entries such as deleted or deprecated ones
- It prefers latest versions
- It gives a modest trust bonus to official reference servers, with a smaller bonus for archived references
- When Smithery is available, it uses Smithery ranking signals like score, usage count, and verification status as bonuses on top of canonical registry candidates
- It ranks candidates locally against the query
- It returns a small set of candidates
- It caches explored candidates locally for convenience, but discovery and local persistence stay separate

## Data model

There are three main entities:

- Tool entry: a locally stored MCP server record
- Tool install: a local install/config record for a chosen candidate
- Usage trace: a structured outcome record tied to a local tool entry

Each usage trace captures:

- `task`
- `success`
- `quality_score` from 1-5
- `would_reuse`
- optional `latency_ms`
- optional short `notes`
- optional `failure_type`
- optional `failure_scope`
- optional `declared_auth_required`
- optional `observed_auth_required`
- optional `smoke_test_passed`
- optional `setup_friction_score` from 1-5

The goal is compact ranking signal, not long-form reviews.

Each tool install stores:

- `registry_name`
- `selected_source`
- `install_type`
- `install_status`
- `launch_config`
- `required_env_vars`
- `manual_steps`
- `install_notes`
- `smoke_test_status`
- `last_error`

Install planning and shortlist results also expose:

- `human_setup_viable`
- `next_action`
- `human_setup_summary`

Shortlist results now also expose a `local_search` block with:

- `result_count`
- `top_score`
- `quality_band`
- `should_explore`
- `explore_reason`

These fields are intended to make `manual_assist` candidates feel like valid human-in-the-loop options rather than dead ends.

Review-oriented outputs now also expose:

- `should_ask_for_review`
- `review_trigger`
- `review_priority`
- `review_status`
- `review_suggestion`
- `pending_review`

The intended flow is now draft-and-confirm:

- the MCP prepares a compact structured `draft_review`
- the agent shows that draft to the human and asks whether to save it
- if the human confirms or tweaks it, the agent calls `review_installed_tool`

Pending review debt is tracked locally on installs, so after smoke tests, manual setup outcomes, or first real usage, the MCP can keep signaling that a review draft is ready until one is actually saved.

## Run it

### Option 1: install locally

```bash
python3 -m pip install -e .
tool-memory-mcp
```

### Option 2: run without installing

```bash
PYTHONPATH=src python3 -m tool_memory_mcp
```

By default, the server stores its SQLite database at:

```text
./data/tool_memory.db
```

Override that path with:

```bash
export TOOL_MEMORY_MCP_DB=/absolute/path/to/tool_memory.db
```

## Registry sync

If you want local search to cover the official MCP Registry even before tools have been tried or reviewed, you can sync the registry into the local SQLite catalog:

```bash
tool-memory-sync
```

Or without installing the package:

```bash
PYTHONPATH=src python3 -m tool_memory_mcp.sync_registry
```

This sync is non-destructive:

- official registry metadata is refreshed locally
- raw registry payloads are cached locally
- existing `usage_traces`, `tool_installs`, pending reviews, and saved reviews are preserved

To refresh one tool only:

```bash
tool-memory-sync --refresh-registry-name com.supabase/mcp
```

## Natural-language mode

This helper is now considered deprecated for agentic clients such as Claude Code or Codex. Those agents should usually call:

1. `propose_tool_options`
2. inspect `local_search`
3. `explore_registry` only if the shortlist still looks weak, off-topic, or incomplete

The natural-language helper remains available as a convenience CLI/debug path for simpler clients.

If you want to test the loop the way a person would actually use it, you can use the optional natural-language helper.

Set an OpenAI API key first:

```bash
export OPENAI_API_KEY=your_api_key_here
```

Optional model override:

```bash
export OPENAI_MODEL=gpt-5-mini
```

Optional Smithery enrichment:

```bash
export SMITHERY_API_KEY=your_smithery_api_key_here
```

Then run:

```bash
cd /Users/ethanbernheim/Desktop/axle
PYTHONPATH=src python3 -m tool_memory_mcp.ask "i want a stock market mcp"
```

Or, after installing the package:

```bash
tool-memory-ask "i want a stock market mcp"
```

What this does:

1. Uses the OpenAI Responses API as a planner/orchestrator
2. Searches local tool memory first
3. Explores the official MCP Registry if local results are weak or empty
4. Returns a short plain-English answer plus the structured actions it took

For Claude/Codex-style agent integrations, prefer the structured MCP tools instead of this wrapper.

## Product catalog scan

If you want a lightweight first pass over likely product/vendor MCPs in the official registry, you can run:

```bash
cd /Users/ethanbernheim/Desktop/axle
PYTHONPATH=src python3 -m tool_memory_mcp.product_catalog --output data/product-catalog.json
```

Or, after installing the package:

```bash
tool-memory-product-catalog --output data/product-catalog.json
```

This scanner does not try to know every product ahead of time. It pages through the registry, scores entries that look vendor/product-owned, and emits a reviewable JSON catalog you can use to seed future internalization work.

There is also a small internal vendor-hints file used only as an additive cold-start signal for a few high-value branded MCPs. Search does not depend on that file being present; it mainly relies on the runtime reverse-domain and vendor-domain heuristics.

If you want it to save one strong discovered match automatically:

```bash
tool-memory-ask --auto-add-best-match "i want a stock market mcp"
```

## Install workflow

The intended human-in-the-loop flow is:

1. Call `propose_tool_options`
2. Inspect `local_search`
3. `propose_tool_options` already blends local and external discovery; call `explore_registry` again only if the shortlist still feels weak, off-topic, or incomplete
4. Let the human pick one option
5. Call `prepare_tool_install`
6. Call `select_tool_candidate`
7. If the install/config is happening through this MCP, call `install_tool_candidate`
8. After install, manual setup, smoke testing, or first real usage, call `record_tool_outcome` or `smoke_test_tool_install`
9. Show the drafted review to the human and ask whether to save it
10. If the human confirms or tweaks it, call `review_installed_tool`

`search_tool_memory` still exists, but it is intended as a low-level local debugging/search primitive rather than the normal first tool for agent-driven discovery.

Supported install classes in v1:

- remote `streamable-http` MCPs from registry metadata
- stdio npm/npx packages from registry package metadata
- stdio PyPI/uvx packages from registry package metadata

Unsupported/`manual_assist` cases in v1:

- Smithery-only candidates without enough runtime metadata
- repo-clone/manual README flows
- OCI/container flows
- SSE-only remotes

## Example requests

List tools:

```json
{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}
```

Search local memory:

```json
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search_tool_memory","arguments":{"query":"github pull requests","limit":5}}}
```

Explore the registry:

```json
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"explore_registry","arguments":{"query":"github pull requests","limit":5,"page_budget":8,"page_size":100}}}
```

Propose a shortlist:

```json
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"propose_tool_options","arguments":{"request":"I need a postgres MCP","limit":3}}}
```

If `local_search.should_explore` is true or the shortlist still looks wrong, broaden the search explicitly:

```json
{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"explore_registry","arguments":{"query":"postgres database mcp","limit":5,"page_budget":8,"page_size":100}}}
```

Prepare an install plan:

```json
{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"prepare_tool_install","arguments":{"candidate_ref":"example/pypi-mcp"}}}
```

Record a human-approved install:

```json
{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"install_tool_candidate","arguments":{"candidate_ref":"example/pypi-mcp","confirm":true,"provided_env":{"PYPI_MCP_API_KEY":"...redacted..."}}}}
```

Smoke test the install:

```json
{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"smoke_test_tool_install","arguments":{"install_id":1,"provided_env":{"PYPI_MCP_API_KEY":"...redacted..."}}}}
```

When a smoke test fails, the response also includes a `review_hint` payload with suggested structured observation fields so you can record the failure consistently.

Add a discovered candidate:

```json
{"jsonrpc":"2.0","id":8,"method":"tools/call","params":{"name":"add_tool_to_memory","arguments":{"registry_name":"example/server-name"}}}
```

Record usage:

```json
{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"record_tool_usage","arguments":{"registry_name":"example/server-name","task":"Summarize pull requests","success":true,"quality_score":4,"would_reuse":true,"latency_ms":900,"notes":"Good for triage","smoke_test_passed":true,"setup_friction_score":1}}}
```

Review an installed tool:

```json
{"jsonrpc":"2.0","id":10,"method":"tools/call","params":{"name":"review_installed_tool","arguments":{"install_id":1,"task":"Summarize pull requests","success":false,"quality_score":2,"would_reuse":false,"notes":"401 Unauthorized during smoke test","failure_type":"auth_required_unexpectedly","failure_scope":"configuration","declared_auth_required":false,"observed_auth_required":true,"smoke_test_passed":false,"setup_friction_score":4,"install_notes":["Sign in on the provider website before retrying.","Expect an auth header even though the registry metadata said auth was not required."]}}}
```

Natural-language lookup (deprecated for agentic clients):

```json
{"jsonrpc":"2.0","id":11,"method":"tools/call","params":{"name":"natural_language_lookup","arguments":{"request":"i want a stock market mcp","auto_add_best_match":false}}}
```

## Batch evaluation

You can also run a small deterministic evaluator against official MCP Registry candidates without using an LLM.

Example:

```bash
cd /Users/ethanbernheim/Desktop/axle
PYTHONPATH=src python3 -m tool_memory_mcp.evaluate --limit 3 --installability remote_ready --output data/eval-report.json
```

Or after installing the package:

```bash
tool-memory-eval --limit 3 --installability remote_ready --output data/eval-report.json
```

What it does:

1. Pulls a small batch of official registry candidates
2. Keeps only the installability classes you allow, for example `remote_ready` for a safer first pass
3. Prepares installs
4. Records install state
5. Runs smoke tests
6. Auto-records a structured review from each smoke-test outcome
7. Emits a JSON report

For a cautious first run, prefer `--installability remote_ready` so the evaluator only tests remote MCPs and does not execute third-party local packages on your machine.

## Retrieval benchmark

You can also benchmark search quality over a fixed set of realistic MCP queries.

Starter query set:

- `filesystem mcp`
- `github pull requests mcp`
- `postgres database mcp`
- `notion mcp`
- `vercel mcp`
- `sentry mcp`
- `slack search mcp`
- `google calendar scheduling mcp`
- `stripe payments mcp`
- `stock market data mcp`

Run the benchmark:

```bash
cd /Users/ethanbernheim/Desktop/axle
PYTHONPATH=src python3 -m tool_memory_mcp.benchmark \
  --output data/benchmark-report.json \
  --markdown-output data/benchmark-report.md
```

Or after installing the package:

```bash
tool-memory-benchmark \
  --output data/benchmark-report.json \
  --markdown-output data/benchmark-report.md
```

What it does:

1. Uses a temporary empty database so existing local memory does not bias retrieval
2. Runs `explore_registry` for each benchmark query
3. Checks whether top results match expected keywords
4. Flags whether matching results are registry-backed and installable
5. Emits a JSON and/or Markdown report for manual inspection

## Shortlist benchmark

For regression testing the real agent-facing path, there is also a shortlist benchmark that runs
`propose_tool_options` over a compact set of branded, generic, descriptor-heavy, ambiguous, and sanity-check queries.

Run it:

```bash
cd /Users/ethanbernheim/Desktop/axle
PYTHONPATH=src python3 -m tool_memory_mcp.shortlist_benchmark \
  --output data/shortlist-benchmark-report.json \
  --markdown-output data/shortlist-benchmark-report.md
```

Or after installing the package:

```bash
tool-memory-shortlist-benchmark \
  --output data/shortlist-benchmark-report.json \
  --markdown-output data/shortlist-benchmark-report.md
```

What it does:

1. Uses your configured local database by default, so local reviews and synced registry state are included
2. Runs `propose_tool_options` for each regression query
3. Records top-result and any-shortlist keyword hits
4. Records whether preferred candidate refs appear when specified
5. Records shortlist source profiles, diversity diagnostics, and per-option base vs diversity-adjusted scores

## Official + Pulse trial

If you want to trial a simpler source mix without changing the main product behavior, there is also a sidecar
benchmark that disables Smithery and runs shortlist search using:

1. local memory
2. synced official-registry cache
3. Pulse

Run it:

```bash
cd /Users/ethanbernheim/Desktop/axle
PYTHONPATH=src python3 -m tool_memory_mcp.official_pulse_shortlist_trial \
  --output data/official-pulse-trial-report.json \
  --markdown-output data/official-pulse-trial-report.md
```

Or after installing the package:

```bash
tool-memory-official-pulse-trial \
  --output data/official-pulse-trial-report.json \
  --markdown-output data/official-pulse-trial-report.md
```

By default it runs a small three-query trial set:

- `supabase mcp`
- `browser automation mcp`
- `stock market mcp`

## Supabase shared catalog sync

If you want the official registry catalog to live in Supabase as a shared backend dataset, first run the SQL
upgrade in:

- `sql/supabase_tools_catalog_upgrade.sql`

Then set:

- `SUPABASE_URL`
- `SUPABASE_ANON_KEY`
- `SUPABASE_SERVICE_ROLE_KEY`

And run:

```bash
cd /Users/ethanbernheim/Desktop/axle
PYTHONPATH=src python3 -m tool_memory_mcp.supabase_catalog_sync
```

Or after installing the package:

```bash
tool-memory-supabase-catalog-sync
```

This sync is intended as an admin-only action. End users should not receive the `service_role` key.

## Development

Run tests:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
