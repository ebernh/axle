# Project Status

Last updated: March 30, 2026

## Overview

This project is now a working local-first MCP server for tool discovery, tool memory, and early human-in-the-loop install/review workflows.

The core product loop is implemented:

1. Search local known tools first
2. Explore for new candidates when local confidence is weak
3. Blend discovery from the official MCP Registry and Smithery
4. Keep discovered candidates separate from local memory until explicitly added or selected
5. Prepare a human-reviewable install/config plan
6. Record install state locally
7. Run a basic smoke test
8. Record structured post-use feedback so future local ranking improves

This is still intentionally a practical v0/v1-style system, not a hosted marketplace, not a crawler, and not a full autonomous tool execution platform.

## What Exists Today

### 1. Local MCP server

The server runs locally over stdio and exposes MCP tools for discovery, memory, install planning, smoke testing, and review capture.

Current MCP tools:

- `search_tool_memory`
- `explore_registry`
- `propose_tool_options`
- `prepare_tool_install`
- `install_tool_candidate`
- `smoke_test_tool_install`
- `add_tool_to_memory`
- `record_tool_usage`
- `review_installed_tool`
- `natural_language_lookup`

### 2. Local storage

The project uses SQLite for local-first persistence.

Current main tables:

- `tools`
- `usage_traces`
- `registry_cache`
- `tool_installs`

This means the system now remembers:

- known local tool entries
- structured usage outcomes
- cached explored candidates
- install/config state for chosen tools

### 3. Local search

Local search works today.

It accepts a plain-English or keyword-style query and ranks local tools using:

- lightweight token/text matching
- simple usage/performance signals from past traces

This is intentionally simple and inspectable rather than embedding-heavy.

### 4. Blended explore

Explore is implemented and now genuinely blends three worlds:

- local memory first
- official MCP Registry
- Smithery

Important behavior:

- local search still happens first
- if local confidence is weak, explore queries upstream sources
- registry-backed candidates are treated as canonical when available
- unmatched Smithery results are allowed to survive as standalone candidates
- obvious overlaps are merged when there is strong evidence
- provenance is preserved in results

Each explored candidate can now clearly show whether it is:

- local
- registry-backed
- Smithery-only
- merged Smithery + registry

### 5. Human-in-the-loop shortlist

There is now a dedicated human decision point before install.

`propose_tool_options` returns a shortlist with:

- candidate reference
- description
- provenance/trust notes
- installability classification
- why it matched
- recommended option

This is the intended handoff point where a human can pick the tool they actually want.

### 6. Install planning and install state

The project now has install planning, not just discovery.

`prepare_tool_install` produces a concrete install/config plan without mutating machine state.

It includes:

- installability
- launch mode
- launch config
- required env vars
- manual steps when needed
- approval expectations

`install_tool_candidate` then stores the selected install/config state locally.

### 7. Smoke testing

Basic smoke testing is implemented.

Right now smoke test means:

- start or connect to the MCP
- send `initialize`
- send `tools/list`

Supported smoke-test classes:

- remote HTTP MCPs using streamable HTTP
- local stdio MCPs launched with `npx`
- local stdio MCPs launched with `uvx`

This is useful because it verifies that the MCP is alive and speaking the protocol, even if it does not yet prove the tool solved a real end-user task.

### 8. Review / usage capture

The system now supports structured review capture after a tool is tried.

`review_installed_tool` and `record_tool_usage` store compact feedback signals such as:

- task attempted
- success
- quality score
- would reuse
- optional latency
- optional short notes

These reviews are not essays. They are structured ranking signals for future local search.

### 9. Natural-language entrypoint

There is also an optional natural-language orchestration layer using the OpenAI API.

This allows requests like:

- "i want a stock market mcp"
- "i need a postgres database mcp"

That layer can trigger the search/explore workflow more like a real user would expect.

## What Has Been Verified

### Unit/integration-style test coverage

The current automated test suite passes.

Covered areas include:

- local search -> explore -> add -> trace loop
- official registry search parameter usage
- blended Smithery + registry ranking
- survival of unmatched Smithery candidates
- shortlist generation
- remote install planning
- npm install planning
- PyPI install planning
- manual-assist install persistence
- smoke test status updates for success/failure
- installed-tool review writing
- graceful degradation when Smithery fails
- MCP server tool registration
- natural-language orchestration path

### Live testing completed

We have already done several real upstream checks against the official registry and Smithery.

Key live learnings:

- the official MCP Registry does support `search`
- registry metadata is real but fairly thin
- Smithery significantly improves discovery quality
- blended explore now actually benefits from Smithery instead of discarding unmatched Smithery hits

We also ran a live shortlist query after fixing the Python SSL issue:

- query: `postgres database mcp`

Live shortlist returned strong results such as:

- `ai.waystation/postgres`
- `io.github.neverinfamous/postgres-mcp-server`
- `io.github.neverinfamous/postgres-mcp`

This confirms that live discovery is working again from this machine.

## What Is Working Well

- Local-first memory model is working
- Explore is real, not fake or hardcoded
- Official MCP Registry is used as an upstream discovery source
- Smithery meaningfully improves search quality
- Unmatched Smithery results are preserved instead of being dropped
- Provenance is explicit and inspectable
- Human shortlist step exists before install
- Install plans are concrete and structured
- Install state persists locally
- Smoke tests run for supported classes
- Reviews/usage traces feed future ranking
- The system degrades gracefully if an upstream source fails

## Current Limitations

### 1. Smoke test is not full task execution

The project can now discover, shortlist, plan, install/configure, and smoke test an MCP.

It does not yet provide a full generic runtime where this project itself can:

- mount any installed MCP
- select one of its tools
- execute a real arbitrary task end to end
- automatically convert that real task outcome into a review

Right now, "use" means either:

- smoke test through this system
- or manually use the installed MCP in another MCP client and then record a review here

### 2. Install support is intentionally narrow

Supported v1 install classes are:

- remote streamable-HTTP MCPs
- npm/npx stdio MCPs
- PyPI/uvx stdio MCPs

Not yet supported as first-class automatic installs:

- repo clone / README-driven setups
- Docker/OCI/container flows
- SSE-only remotes
- Smithery-only entries without enough runtime metadata

These currently fall back to `manual_assist`.

### 3. Search/ranking is still pragmatic, not deeply semantic

Search quality is much better than at the start, but the ranking is still based on:

- keyword-ish matching
- field weighting
- simple performance signals
- source trust/provenance bonuses

This is good enough for v0/v1, but it is not a sophisticated semantic retrieval system yet.

### 4. Registry metadata quality varies

Some MCPs have strong metadata and clear runtime packaging.
Some have thin metadata and require manual interpretation.

This means installability classification is sometimes best-effort rather than perfect.

## Important Issues We Found and Fixed

### 1. Smithery results were being dropped

Originally, Smithery was only useful when it could be matched cleanly back to an official registry entry.

This has been fixed.

Now:

- registry-backed candidates can still get canonical/trust benefits
- unmatched Smithery results remain valid candidates
- merged and standalone provenance are both preserved

### 2. Python 3.8 compatibility

The local environment is using Python 3.8.

There was a compatibility issue with `dataclass(slots=True)`, which is not supported in Python 3.8.

That was fixed by removing `slots=True` from the dataclasses used in the project.

### 3. Upstream failure handling

Originally, if Smithery failed during exploration, the whole explore flow could error out.

That has been fixed.

Now upstream failures are surfaced as warnings and the system degrades gracefully instead of crashing.

### 4. Python SSL certificate issue on this machine

During live testing, HTTPS requests to both Smithery and the official MCP Registry failed with certificate verification errors.

Cause:

- the machine was using an old python.org Python 3.8 install with a broken or outdated certificate setup

Fix:

- ran `/Applications/Python 3.8/Install Certificates.command`

After that, live discovery started working again.

## What "Leaving a Review" Means Right Now

"Review" is currently a structured usage trace, not a marketplace review.

The stored fields are:

- `task`
- `success`
- `quality_score`
- `would_reuse`
- optional `latency_ms`
- optional `notes`

This is intentionally lightweight.

The purpose is:

- build useful ranking memory over time
- improve future local search
- capture whether a tool actually helped for a specific kind of work

## Best Current End-to-End Test Flow

The best realistic flow to test right now is:

1. Run `propose_tool_options` for a real MCP need
2. Pick one of the returned candidates
3. Run `prepare_tool_install`
4. Run `install_tool_candidate`
5. Run `smoke_test_tool_install`
6. Optionally use the installed MCP in a client like Claude Desktop
7. Run `review_installed_tool`

Good current test queries:

- `postgres database mcp`
- `filesystem mcp`
- `github pull requests mcp`

The best current candidate for a full install-path test is probably one that returns as `npm_ready`, `pypi_ready`, or `remote_ready`.

## Recommended Next Steps

### Highest-value next step

Add a real generic "try this MCP" runtime layer after smoke test.

That would let the system:

- launch/connect to an installed MCP
- list tools/resources
- run one real tool invocation
- capture actual task outcome automatically

This would turn the current flow from:

- discovery -> install -> protocol smoke test -> human review

into:

- discovery -> install -> real use -> review -> better future ranking

### Other strong next steps

- Improve installability extraction from registry/package metadata
- Add better fallback guidance for `manual_assist` entries
- Add a small one-command smoke/demo script so testing is easier than raw JSON-RPC
- Add stronger query rewriting/reranking for broader natural-language requests
- Eventually allow real tool execution and auto-generated review suggestions

## Bottom Line

The project has moved well beyond a discovery mock.

It is now a working local MCP that supports:

- local tool memory
- real upstream exploration
- blended discovery across registry + Smithery
- shortlist and human selection
- install planning
- local install state
- smoke testing
- structured reviews that improve future ranking

The main thing still missing is true generic post-install MCP usage inside this project itself.

So the system is now strong for:

- discovery
- evaluation
- install planning
- protocol-level validation
- memory/review accumulation

And it is one major step away from a full:

- "find MCP -> install MCP -> use MCP -> learn from outcome"

loop.
