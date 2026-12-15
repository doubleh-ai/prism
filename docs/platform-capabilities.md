# Native platform capabilities

Prism Native dispatches tools in-process through `server/agent/tools.py` and `server/capabilities.py`. The former CLI/MCP execution protocol is retired. No part of the application may depend on or fall back to Claude Code CLI, external Skills or a loopback bridge.

## Catalogs and permissions

| Endpoint | Scope |
|---|---|
| `GET /api/agent/tools` | Actual Native allowlist for authenticated research |
| `GET /api/capabilities` | Platform catalog; listing does not grant Agent access |
| `GET /api/convs/{id}/capability-calls` | Current owner's saved call records for a conversation |
| `GET /api/capability-calls?view=market&limit=20` | Current owner's calls, optionally filtered by workspace |

Native tools can read market data, indicators, industry context, owned reports, watchlists and existing task status. Source and knowledge tools have their own bounded readers. A run can record its own research scope, claims and relation candidates.

`platform_guide` returns navigation and operating instructions for the seven research workspaces and the shared Copilot. Use `topic: "all"` for the catalog or supply a topic or short query for relevant sections.

`platform_guide(topic="copilot_actions")` projects the current action registry with each action's closed parameter schema and example. In either response mode, `workbench_action` can create supported indicators, scan market, watchlist or supplied candidates, open a chart with an indicator, add watchlist items and navigate workspaces. The client can follow the server's `prism.ui_intent.v1` events. Replaying an event does not execute the server action again.

Astock remains a third-party Python engine outside the owned research runtime; only its owned saved history is available. The retired Vibe feature has been removed from the application, including its routes, frontend assets and write paths; its historical rows are retained but no longer read.

## Quantitative market reads

| Read-only tool | When to use it |
|---|---|
| `ashare_kline_batch` | Compare OHLCV for up to 30 stocks, ETFs or indexes. Fields identify the requested and effective adjustment, data date, provenance, and cache status. Native may shorten each series for the model context. |
| `ashare_sasac_dividend_screen` | Find dividend stocks by disclosed state ownership, or check an explicit list of securities. Returns controller and shareholder evidence, the yield calculation window and continuous dividend years. |
| `market_breadth_sentiment` | Read market participation, ordinary limit-up and limit-down statistics, failed limit-up rate, relative turnover, and sentiment derived from documented weights. The Panorama thermometer displays the summary. |
| `margin_and_capital_flows` | Compare Shanghai and Shenzhen financing balances and per-security financing behavior. The daily buy-share denominator is same-day turnover. A dated exchange list establishes non-eligibility. |
| `futures_term_structure` | Compare near and deferred contract prices using exchange settlements or a same-session Sina quote fallback. Assess warehouse receipt coverage against dominant-contract open interest when dates and units can be aligned. |

These tools also appear in the 23-tool [standalone MCP catalog](API.md#standalone-read-only-mcp).
The MCP batch returns the requested series windows. Both interfaces retain observation dates,
the source where available, and explicit missing or stale data.

## Execution contract

Each tool has a closed input schema, explicit read/write semantics and real account, conversation and Native parent-run authorization. Model arguments cannot select another user or provide arbitrary Shell, SQL, filesystem paths, administrator or deployment commands. Runtime budgets, per-run call identifiers and parameter-conflict checks bound execution. New platform entries do not automatically become Agent tools.

Background work must retain its real Lease until derived resources finish and required results are saved. Cancellation or a returned HTTP response does not prove that a thread or resource has stopped. Tool failures remain explicit; neither tools nor model transport may switch to the retired CLI backend.

## Saved results and evidence

Call records carry `call_id`, `run_id`, `conv_id`, capability, status, times, safe input/result summaries and a target page. Updates replace the same running card; opening a card reads the saved result without repeating the action. Owner checks apply to both the call and target record.

Research time, source publication time, retrieval time and data period remain distinct. Curated graph links and historical reports are unverified context until independently checked. A successful tool response proves collection/execution, not factual accuracy or investment quality.

See [Native Agent](native-agent-framework.md) for exact budgets, protocols and API routes, [Architecture](ARCHITECTURE.md) for extension steps, and [Work lifecycle](work-lifecycle.md) for drain and completion requirements. Historical CLI design is available in Git history and must not be used as current setup or recovery instructions.
