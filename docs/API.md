# Prism API Reference

## Portfolio preview and bounded linear futures risk (candidate)

`GET/PUT /api/preferences/portfolio` keep owner binding, CSRF and optimistic
`expected_version`. Optional `futures_equity` is a decimal string distinct from
cash. `share_with_agent` defaults to false; when enabled, only the current risk
summary is frozen for new owned Native runs, without per-position rows.

Security positions retain their existing contract. Futures positions require
`asset_class: futures`, a concrete `SHFE/INE/DCE:PRODUCTYYMM` code, integral
positive `quantity`, decimal `price` and `multiplier`, CNY, an explicit
`price_as_of` instant, and `side: long|short`. Optional
`broker_margin_rate_pct`, `terms_as_of`, public HTTPS `source_url` and ISO
`last_trading_date` support margin/date checks; missing inputs remain unassessed.
Responses include existing rules plus optional bounded `scenarios`.

`POST /api/preferences/portfolio/import-preview` accepts closed JSON fields
`csv_text`, `currency`, and optional explicit `price_as_of` fallback. It requires
the same authentication, account binding and CSRF, parses at most 64KiB/100 rows
in memory, and returns `positions`, `counts`, `ignored_columns`, and
`input_basis: user_supplied_preview`. No file or portfolio is saved. The caller
must preview and then use the existing versioned PUT to persist. Unsupported
columns are excluded; malformed or ambiguous rows reject the entire preview.
Full field names, meanings and limits are in [the portfolio guide](portfolio-risk.md).

## DoubleH

Signed-in users enter at `/` and open research at `/prism`.
`GET /api/platform` lists Prism as the available product.
`/knowledge?id=...` opens the claim in the Prism research library.
`/preferences` opens research preferences and portfolio checks within Prism.

## Native research chat

Research chat uses Prism's owned direct HTTP runtime. The entire application prohibits Claude Code CLI execution or fallback; external Skills and retired MCP adapters are not execution backends. This reference describes repository source, not an instance's deployment state. Implementation and migration limits are in [Native Agent](native-agent-framework.md) and [Project Guide](PROJECT_GUIDE.md).

- `GET /api/agent/workflows` and `GET /api/agent/tools`: authenticated Native method and tool catalogs. The tool catalog returns `{"capabilities":[...]}`.
- `POST /api/agent/chat/stream`: authenticated, CSRF-protected research start. Provide `question` and an existing owned `conv_id`; a stable `request_id` deduplicates the same input. Optional `model` and one `workflow` select the configured model and method. Reusing an identifier with different input returns 409.
- Conversation creation and Native research start also accept `X-Prism-Account` as an optional browser context fence. A value that differs from the authenticated account returns 409 before creation or model admission. It is not a login credential; clients without the header still require the same authentication and record ownership.
- `GET /api/agent/runs/{run_id}` and `/events?after_seq=N`: owned status and ordered persisted events.
- `GET /api/agent/runs/{run_id}/stream?after_seq=N`: observe/replay only; this does not start or repeat model work.
- `POST /api/agent/chat/cancel`: provide owned `conv_id` and optional `run_id`. `cancel_requested` is intent; `stopped` is true only after a terminal state.

SSE frames carry `agent.run_id`, `agent.seq`, `agent.status` and `agent.event`. Readers deduplicate sequence numbers and reconnect with GET. Browser refresh checks owned history before attaching to the existing run. Execution `completed` is distinct from research `unreviewed`; collection and historical reuse do not certify facts. `/api/chat/stream` and `/api/chat/cancel` only alias Native behavior. No environment flag enables the old runner. `/api/chat/respond` returns 409 and asks the user to send a new message.

Owned conversation history reads platform SQLite only. `history_migration.status` distinguishes `imported`, `pending_import` and `not_required`; pending import still exposes existing platform messages. The explicit offline importer is not an API or startup job and never restores a CLI runtime dependency. The retired Vibe feature has been removed from the application. Its routes (including the former `GET /api/vibe/plans` history endpoints), frontend assets and write paths no longer exist. Historical `vibe_plans` rows are retained in the database for compatibility and are no longer read or written by the code.

Endpoints are JSON over HTTP unless a stream or file is documented.
Authentication is via a session
cookie (`token`) issued by `/api/login`. The cookie is `HttpOnly`
and `Secure` when configured; `SameSite=strict` by default.

The Native `platform_guide` tool accepts an optional `query` of at most 120
characters and an optional `topic`. Use `all` for the catalog or choose
`overview`, `lhb_board`, `futures_global`, `radar_intel`, `market_kline`,
`screener_indicators`, `copilot_privacy`, or `copilot_actions`. The guide returns section
summaries and their entry paths.

## PWA and Web Push

The install manifest is public at `/manifest.webmanifest`. The service worker
at `/static/sw.js` can control `/prism` and `/futures` with scope `/`.
Web Push routes require a signed-in account. The state-changing routes also
require `X-Requested-With: XMLHttpRequest`.

| Endpoint | Request and response |
|---|---|
| `GET /api/web-push/vapid-public-key` | Returns the Base64URL `public_key` for `PushManager.subscribe`. |
| `GET /api/web-push/status` | Returns `subscriptions` and `max_subscriptions` (12). Each device includes its `id`, `endpoint_id`, `gateway_host`, `device_label`, preferences, timestamps, and a redacted `last_status`. |
| `POST /api/web-push/subscribe` | Accepts `endpoint`, `keys` (`p256dh`, `auth`) and `device_label`. Returns `ok` and the redacted `subscription`. The endpoint must be an approved HTTPS browser push service. |
| `PUT /api/web-push/preferences` | Accepts `subscription_id` and fields to change among `enabled`, `min_tier` (`T0` or `T1`), `notify_watchlist`, `notify_watchman`, and `notify_briefing`. Returns `ok` and the updated redacted `subscription`. |
| `POST /api/web-push/unsubscribe` | Removes the caller's current subscription by `endpoint`. |
| `DELETE /api/web-push/subscriptions/{sub_id}` | Removes an owned device by `id`. |
| `POST /api/web-push/test` | Accepts `subscription_id` and returns `ok` and a redacted `status`. Success means the browser push service accepted the message. |

Subscriptions are account-scoped. Status responses and diagnostics omit the
full endpoint and browser encryption keys. An expired endpoint is removed when
the gateway returns HTTP 404 or 410. `GET /api/admin/radar-ops` includes aggregate
`web_push` counters and an empty `push_channels` list for existing readers.
The Intel WeChat configuration and ingestion routes continue to accept inbound
messages into the circle intelligence pool.

## Standalone read-only MCP

Configure a dedicated `PRISM_MCP_READ_TOKEN` of 32–512 printable non-space
ASCII characters. In `PRISM_INTERNAL_TOKEN_DIRECTORY` mode the server reads
the private `mcp-read-token` file. Clients send `Authorization: Bearer` with
that credential. A chat session and `conv_id` are unnecessary.
Missing or invalid credentials return HTTP 401. A supplied disallowed
`Origin` returns HTTP 403. Both responses use fixed public messages.

- `GET /api/internal/mcp/symbols` returns a read-only directory of public stock codes and names in `items`. Resolve names and initials locally. It accepts no query parameters and returns 503 when no directory is available.
- `GET /api/internal/mcp/tools` lists the allowed tools and argument schemas.
- `POST /api/internal/mcp/call` accepts `name`, optional `arguments` and
  optional `request_id`. The response contains `ok` and either `tool` and
  `data`, or `error` with `code`, `message` and `retryable`.
- `POST /api/internal/mcp/rpc` accepts MCP JSON-RPC over HTTP. Initialize with
  `2024-11-05`, `2025-03-26` or `2025-06-18`, then invoke `tools/list` and
  `tools/call`.

Tool calls time out after 30 seconds by default. `platform_health_probe` has a
3-second timeout and `futures_spot_history` allows up to 50 seconds. The bearer
identity shares a limit of 360 tool calls per minute per server process.
`platform_health_probe` is exempt from this quota.

Frequently read market results can be served from memory while a single
background refresh runs. Cache hits preserve observation dates, units and
source freshness flags. Once a result ages out of its reuse window, a read
waits for the provider. With a configured MCP read token, Prism pre-warms
selected A-share, ETF and futures reads every 75 seconds on Shanghai weekdays
from 09:15 to 15:15 and every 15 minutes otherwise. Set
`PRISM_DISABLE_MCP_WARMER=1` to disable the pre-warmer. It pauses during drain.
Rate limits and MCP tool telemetry count client calls only.
Futures snapshots, global macro parity and market thermometer reads use
session-aware SWR windows. For the first two tools, continuous trading uses
a 45-second freshness limit and a 300-second reuse limit. The Shanghai call auction,
midday break and post-close phases use phase-specific windows.

For stdio clients, run `python -m server.capabilities_mcp` with
`PRISM_CAPABILITY_URL` set to the loopback service URL, such as
`http://127.0.0.1:8088`, and supply `PRISM_MCP_READ_TOKEN` in the bridge process
environment. When `PRISM_CAPABILITY_TOKEN` is set, the bridge uses the existing
conversation-scoped capability service.

### Market research tools

The catalog has 24 tools. `tools/list` provides the full input schemas and
advertises every tool as read-only and non-destructive.

| Tool | Arguments | Result |
|---|---|---|
| `etf_opportunity_pool` | No arguments. | Curated ETF pool quotes, T+0 and stamp-tax flags, IOPV and premium/discount metrics when disclosed, linked futures five-year percentile and basis previews, and `share_flow` net creation/redemption previews. |
| `ashare_observations` | `symbols` (1–30 six-digit A-share or ETF codes). | Latest price, `previous_close`, change percentage, turnover, intraday volume pace, MA20 bias, five-session volume ratio, 20-session high drawdown, observation date, and source metadata. |
| `ashare_quotes` | `symbols` (1–50 stock, ETF or index codes, optionally prefixed with `sh`, `sz`, or `bj`). | Public real-time/close quotes with observation timestamps, units, and unavailable symbols when upstream omits a code. |
| `ashare_kline` | `symbol`, optional `period` (`daily`, `weekly`, `monthly`, default `daily`), `limit` (5–500, default 60), and `adjustment` (`none`, `qfq`, `hfq`, default `none`). | Time-ordered OHLCV bars, `adjustment`, `effective_adjustment`, `cache_hit`, units, Shanghai observation date, and provider provenance with freshness. An index returns `effective_adjustment: "none"` for every adjustment request. Missing bars yield `status: "unavailable"`. |
| `ashare_kline_batch` | `symbols` (1–30 stock, ETF or index codes), optional `period` and `adjustment` as in `ashare_kline`, and `limit` (5–500, default 250 per symbol). | Single-series results in input order, `symbol_count`, `cache_hit_count`, and `unavailable_symbols`. Fetch concurrency is limited to eight symbols. |
| `market_thermometer` | No arguments. | Equity and representative futures observations plus `breadth_summary` with advance/decline counts and ratio, limit counts, failed limit-up rate, sentiment score and regime, status, and observation date. After a 2-second breadth wait, the tool uses the retained snapshot or returns an unavailable breadth summary while the refresh completes in the background. |
| `market_breadth_sentiment` | Optional `include_sectors` (default `true`). | Shanghai, Shenzhen and Beijing A-share advance/decline breadth, regular price-limit statistics, turnover and 20-session baseline, intraday volume pace (`intraday_vol_pace_ratio`), volume-price divergence (`volume_price_divergence`), weighted sentiment score, and optional industry leaders and laggards. The Sina industry fallback requires matching Sina index dates. Includes methodology, date, provenance, and unavailable fields. |
| `margin_and_capital_flows` | Optional `symbols` (1–30 six-digit stock or ETF codes) and `days` (5–60, default 20 disclosure observations). | `market_margin` gives Shanghai and Shenzhen financing balance and its 5- and 20-session changes. Optional per-security rows give financing balance, 5- and 20-session net financing buys, same-day `margin_buy_turnover_pct`, provider-reported main net inflow when available, and a crowding tag. |
| `futures_term_structure` | Optional `symbols` (1–80 domestic futures varieties). Omission selects 16 core varieties. | Near, dominant and deferred contract prices, spread percentage, linear annualized long roll yield, and warehouse receipt coverage. Restricted or uncovered exchange reports can fall back to same-session Sina settlement or closing quotes. Convertible receipts must match the official settlement date. Sina curves can use receipts up to three calendar days older, with both dates reported. |
| `radar_recent_events` | `limit` (1–50, default 25) and optional `min_tier`. `T0` selects T0 events. `T1` selects T0 and T1. `T2` or omission includes all tiers. | Recent events with public source URLs, deterministic `macro_theme`, normalized `direction` (`tailwind`/`headwind`/`neutral`), `related_assets` (empty when no clear macro theme matches), and available tier, score, theme, echo count, window tag, and tape verdict. Recent events also include `policy_authority_tier` and `has_hard_numbers` as described below. |
| `ashare_fundamentals` | `symbols`, a list of 1–20 six-digit A-share codes, and optional `as_of` (`YYYY-MM-DD`). | Batched valuation, financial metrics, currency, source, timestamp and freshness in `items`. Tencent valuations are supplemented with Sina disclosed indicators and Eastmoney quarterly disclosures when available, preserving `notice_date`, `revision_date` and `quarterly_source_url` for as-of visibility checks. `unavailable_fields` lists missing metrics. Observed zeros remain numeric. Duplicate codes are coalesced and failures appear in `unavailable_symbols`. |
| `ashare_industry_constituents` | `industry_code` (one of 11 Shenwan coal/steel level-1 and level-3 codes). | Current dated constituent list (`items[{symbol, name, included_on}]`), `count`, `data_as_of`, `source_ref`, `status`, `stale`, `cache_hit`, and `reason_code` under schema `ashare.industry.v1`. Industry membership does not measure revenue exposure or reconstruct historical index membership. |
| `ashare_calendar` | `symbols`, a list of 1–30 six-digit codes, and optional `start_date`, `end_date`, and `as_of`. | Public earnings appointments and revisions, restricted-share expirations, and ex-dividend events. Each row identifies its source, dates and status. Point-in-time filtering, checked symbols and unavailable reasons distinguish historically known events, quiet dates and unavailable coverage. |
| `ashare_sasac_dividend_screen` | `ownership_scope` (`central_sasac` by default, `all_central`, `local_sasac`, or `all_state`), optional `symbols` (1–50 six-digit codes), `min_dividend_yield_pct` (0–30, default 3.5), `min_consecutive_years` (0–20, default 1), `exclude_st` (default true), and `limit` (1–50, default 20). | Disclosure-based class, controller, leading shareholder, report date and source, along with quote, dividend and valuation fields when available. Returns counts, unavailable symbols and examples of ownership exclusions. Omit symbols to screen a bounded candidate pool. |
| `etf_share_flows` | Optional `symbols`, a list of 1–30 six-digit ETF codes, `start_date`, `end_date`, and `limit` (1–250, default 30). | Disclosed daily shares, unit NAV, estimated net creation in CNY, and current divergence signals. Bullish signals require net creation on the signal date, and bearish signals require net redemption. Includes unavailable symbols and reasons, with a separate status for unchanged shares and disclosure lag. |
| `equity_valuation_percentiles` | `symbols`, a list of 1–30 six-digit codes, optional `as_of` (`YYYY-MM-DD`) and `history_days` (0–120, default 0). | Trailing five-year PE, PB and cash yield percentiles with sample counts, metric-level unavailable reasons and public provenance. The as-of date bounds observations and eligible disclosures. ETFs report the unadjusted daily price source used for cash yield, either Eastmoney or Sina. ETF equity valuations require constituent history. |
| `supply_chain_bridge` | Optional `chain_id` (up to 32 characters) and `symbol` (uppercase futures code or six-digit A-share stock code, optionally prefixed with `sh`, `sz`, or `bj`). Omit both for all chains. | Chain metadata and source, `linked_futures`, upstream and downstream futures, margin observations or previews, and deduplicated linked equities. Every equity includes its role, stage, chain identity, primary `linked_future`, all `linked_futures` and quote availability. Queries with no matching chain return `not_found`. |
| `futures_wind_vane` | Optional `limit` (1–96, default 12). | Representative futures quotes and spot basis previews. Equity-index basis uses same-day index and futures closes in points. When a warehouse receipt is collected, `warehouse_receipt` includes its quantity, change, unit, observation date, and source URL. |
| `futures_snapshot` | Futures `symbol`, optional `history_limit` (0–320). | Research snapshot for a single variety. A positive limit requests recent bars and the price unit where known. A shorter series is returned when older history cannot be aligned. If the direct warehouse report is unavailable for a covered product, Prism uses a collected report from the cached overview or the inventory reader. `warehouse_receipt` preserves numeric `quantity`, including zero, `change`, `unit`, `source_url`, and `data_as_of`, and uses the same date in `report_date`. Cash-settled and Treasury futures report `warehouse_receipt.applicable: false` with their settlement type. |
| `dragon_tiger_overview` | `kind` (`ashare`, `futures`, `both`, default `both`), optional A-share `date` (`YYYY-MM-DD`), and `limit` (1–40 per list, default 15). | The requested `ashare` and/or `futures` sections include observation dates and public sources. `ashare` preserves disclosure summaries and flags for institutional buying and retail concentration. `futures` preserves member positioning changes. |
| `global_macro_parity` | Optional domestic futures `symbol`. | With a symbol, returns linked overseas benchmarks and available parity notes. Without one, returns all benchmark definitions with available quotes. Both forms include `usdcnh` and available `cross_spreads` such as the Brent − WTI spread, COMEX gold/silver ratio, and COMEX–LME copper premium. |
| `futures_spot_history` | Futures `symbol`, optional `start_date` and `end_date` (`YYYY-MM-DD`), and `limit` (5–600, default 260). | Observed spot prices in `items` and `observations`, plus `aligned_basis` and `missing_dates`. Each `items` row includes `date`, `price`, `unit`, and `source`. Basis uses observations aligned by date and unit. Unverified units yield `unit_unverified`. Each array is bounded by `limit`. |
| `circle_public_intel` | Optional `limit` (1–50, default 20). | Active, non-expired public circle intelligence items with timestamps, structured scenario branches, and verification metadata. |
| `platform_health_probe` | No arguments. | Version, validated deployed revision, response timestamp, aggregate 24-hour errors and process-local telemetry for all 24 tools. The error count is cached for 2 seconds. `latency_warning_ms` is 800. |

`ashare_sasac_dividend_screen` distinguishes the State Council SASAC from
other central state entities such as the Ministry of Finance and Central Huijin,
and from local state controllers. The classification uses disclosed controller or
shareholder names. The screen uses cash distributions that have taken effect.
If annual payouts from two fiscal years fall within 365 days, it keeps only the
most recent fiscal year's annual payout and retains interim payouts in the window.
When no payout went ex-dividend in that window, a recent completed fiscal year
can supply the cash dividend total. `dividend_window` identifies the method used.

A-share fundamentals preserve actual `reporting_period` and provide
`latest_quarter`, `report_period`, `deducted_net_profit_yoy_pct`,
`profit_turnaround` and `roe_ttm` when available. A `YYYY-MM-DD` reporting date
more than 210 days before the current Shanghai date sets both
`reporting_period_expired` and `stale` to `true`. A valid date within the limit
sets `reporting_period_expired` to `false`. A missing or unparseable date leaves
`reporting_period_expired` null.

`ps_ttm` divides Tencent market capitalization by positive trailing
twelve-month operating revenue from Eastmoney, with both values in CNY.
For interim reports, trailing revenue uses current year-to-date revenue
plus the prior full year minus the prior comparable year-to-date period.
Eastmoney's reported cumulative revenue can also fill a missing Sina
`revenue` field.

At an explicit `as_of`, fundamentals check report visibility against the
Shanghai cutoff using the announcement date or the statutory filing deadline
when the announcement date is missing. A historical Eastmoney disclosure can
supply the relevant financial summary.
`pit_verified` marks a usable point-in-time row and `notice_date` gives
the verified announcement date when available. A report filtered out with no
usable replacement yields `pit_filtered_unavailable`, with null metrics and
`pit_excluded_report_period` when known. Later market multiples are omitted.
The 210-day reporting-period check uses the requested cutoff.
`equity_valuation_percentiles` can attach a `pit_series` when `history_days`
is positive. Each row recalculates percentiles using observations through that
row's date within the available history.

Adjusted `ashare_kline` and `ashare_kline_batch` bars can include
`raw_open`, `raw_high`, `raw_low`, `raw_close` and `adj_factor` when
the unadjusted bar is available for the same observation date. The factor is
adjusted close divided by unadjusted close. Rows without a verified pair omit
the additional fields.

Radar events include `policy_authority_tier` with values `top_leadership`
(top-level meetings and directives), `ministry_official` (formal ministry,
central bank or regulator releases), `other_public` (other public policy news
and commentary), or `null`. The boolean `has_hard_numbers` marks explicit rates,
ratios, or funding amounts tied to a public policy measure. Dates, policy and
security identifiers, and market figures are excluded. Unverified reports from
non-official domains have a null tier and `has_hard_numbers: false`.

Supply chains report `source` as `Prism 跨市场产业链图谱` and
`midcap_price_band_cny` as `[5.0, 80.0]`. The equity field
`midcap_elastic_candidate` is `true` at either boundary and within the band,
`false` outside it, and null when the quote or price is unavailable.
`lead_lag.status` compares fresh mean futures and equity changes. A gap of at
least 1.5 percentage points signals `futures_leading` or `equity_leading`.
A smaller gap is `aligned`. Missing inputs yield `awaiting_quotes`.

Calendar and valuation batches allow 4.2 and 4.5 seconds respectively for
source reads. ETF share publications, NAV, price history and current quotes
are collected concurrently with 4-second source batch budgets. A-share
observations reuse cached daily K lines. The thermometer, futures wind vane
and supply chain bridge share a 15-second futures overview cache.

Daily K lines and finalized spot-history observations share
`market_series_cache.db` under the configured data directory (`STOCK_DATA_DIR`).
The daily store uses the effective adjustment and the Shanghai trading date.
Same-day bars are eligible after 15:35 Shanghai time on weekdays. If an
incremental adjusted tail differs from the most recent overlapping cached close
by over 0.05%, the chain refetches the requested window before replacing the
old adjusted series. Spot history persists confirmed `no_publication` and
`not_listed` days and retries transient failures on later reads.

Breadth uses regular price limits of 10% for the main board, 20% for STAR
Market and ChiNext, and 30% for the Beijing Stock Exchange. Limit statistics
exclude ST, *ST and identifiable special sessions. The failed limit-up rate is
the share of stocks that touched their upper limit and later traded below it.
Turnover uses the combined Shanghai Composite and Shenzhen Component value.
The response publishes score weights and the inputs used.

The Shanghai and Shenzhen financing total subtracts the same-day Beijing
exchange amounts from the combined disclosure. The financing field uses
`RZYE`, and combined financing and securities lending uses `RZRQYE` in a
separate field. A date or source gap leaves affected fields null. The
`not_margin_eligible` status requires confirmation from a dated exchange list.

The term structure uses active contracts from a single exchange bulletin.
The dominant contract has the largest daily volume, with open interest and
code breaking ties. The deferred contract is the third active delivery month,
or the second when only two are available. The annualized roll yield equals
`(near_price - deferred_price) / near_price * (12 / month_gap) * 100`.
The squeeze tag uses the published thresholds in `methodology` and requires
same-day warehouse and open-interest values with compatible units. DCE
settlement coverage includes soybean meal and iron ore. Its warehouse
observations use the separately attributed secondary source.

Health states are `idle`, `healthy`, `cache_hit`, `degraded`, `no_data`,
`timeout`, `error` and `recovered`. Fresh partial batches with observations count
as successful reads. Stale results are `degraded` with `stale_data`, and uncached
partial batches with no observations are `no_data` with `partial_unavailable`.
Empty results use `no_data` when no more specific status applies. An empty
`circle_public_intel` result is `healthy`. Business tool calls rejected by the
quota are `degraded` with `rate_limited`. A healthy read after a failure or
degraded result is `recovered`.

Per-tool telemetry reports `calls`, `last_success_at`, `latency_ms` (the same
value as `last_latency_ms`), `avg_latency_ms`, `cold_latency_ms` (first non-cache
read), and `warm_latency_ms` (latest successful read served from the cache,
including stale cached data). `last_cache_hit` identifies whether the latest
call used the cache and is null before the first call or on quota rejection.
Quota rejections leave the latest successful read and the cold and warm read
latencies intact.
`latency_warning` is true when the latest latency exceeds 800 ms. `error_code`
is a bounded public code. `retryable` is null without an error, true for
`timeout`, `unavailable`, `upstream_error`, `rate_limited`, `stale_data`,
`source_timeout`, `network_error` and `http_error`, and false for other codes.
Telemetry resets with the server process.

## Feedback (candidate)

Private user feedback and administrator review, not an execution/deployment API.
All writes require the existing authenticated CSRF protections; unknown JSON
fields and duplicate keys are rejected, with a 32 KiB request-body limit.

| Endpoint | Access and behavior |
|---|---|
| `POST /api/feedback` | Signed-in user; `category` (`bug` / `suggestion`), `title` (1–120), `description` (1–6000), optional local `page`, closed-enum `feature`, `repair_scope` and UUID `request_id`. Scope defaults to `unknown`; known scopes must match the feature. Returns `ok`, `reused`, `feedback`. |
| `GET /api/feedback` | Own records only; optional `category`, `status`, `feature`, `before_id`, `limit` (default 50, capped at 100). Returns `items`, `next_before_id`. |
| `GET /api/feedback/{id}` | Own detail and user-visible update history, or 404. |
| `GET /api/admin/feedback` | Administrator queue; same filters plus Shanghai `review_batch_date` (`YYYY-MM-DD`). |
| `GET /api/admin/feedback/{id}` | Administrator detail, including owner and review actors. |
| `POST /api/admin/feedback/{id}/update` | Administrator; `status`, nonempty `public_reply`, optional `verification`, `target_version`, full-40-hex `target_revision`, `expected_revision`. Appends history; stale expected revision returns 409. |

Bug submissions start at `triaging`; suggestions at `pending_review` with a
Shanghai-day batch. Category-specific status sets are defined in
`server/feedback.py`. `fixed` requires at least 12 characters of verification
and a version such as `v0.21.0`; this records the maintainer's claim, not proof
of deployment. Replies are visible to the submitting user, not a public issue.

Stored page context contains only the site path, without query/fragment.
Fixed credential patterns are redacted and common private-key blocks rejected;
this is not exhaustive secret detection. No conversation body or attachment
is collected automatically. Creation is limited to six requests/minute/user;
administrator updates to 60/minute. Same owner, UUID and cleaned content reuse
one record; conflicting content returns 409 without replacing the original.
Feedback content never grants tool, code execution or release authority.

### Restricted feedback worker

These candidate endpoints are disabled unless a dedicated
`PRISM_FEEDBACK_WORKER_TOKEN` is configured. They authenticate only the bounded
`X-Prism-Feedback-Token` header; browser cookies and administrator sessions do
not grant this identity. Keep its value out of source, prompts and logs.

- `GET /api/internal/feedback`: queue filters as above, plus `review_batch_date`;
  owner and request identifiers are removed.
- `GET /api/internal/feedback/{id}`: limited detail/history, with review actors
  represented as worker or administrator rather than account names.
- `GET /api/internal/feedback/diagnostics`: finite derived diagnostic fields;
  no raw messages, stacks, account names or request context.
- `POST /api/internal/feedback/{id}/update`: same bounded update fields, mandatory
  `expected_revision` and fixed actor `system:feedback-worker`. `fixed` also
  requires `target_version` to equal the running `APP_VERSION` and
  `target_revision` to equal its full deployed revision, plus verification text.

Only the exact numeric-ID worker POST route uses this dedicated authentication
instead of browser CSRF. Authentication is rechecked after reading the body;
rotation/disable during a request rejects its write. The worker cannot access
other APIs, execute a repair or deploy a release. Matching release fields are
not proof of real verification; task activation and production acceptance are
separate from implementing these endpoints.

### Suggestion-only review candidate

All four internal feedback roles also support fixed private token files selected
by the service operator through `PRISM_INTERNAL_TOKEN_DIRECTORY`. This explicit
mode has no environment fallback; roles and HTTP permissions are unchanged.
See `server/internal_tokens.py` for filenames, permissions and rotation. Request parameters cannot select a credential path.

`/api/internal/feedback-review` requires a distinct `PRISM_FEEDBACK_REVIEW_TOKEN`
via `X-Prism-Review-Token` (32–512 printable ASCII characters), with exactly one
`X-Prism-Expected-Revision` matching the full served revision. Monitor, worker and
review secrets must differ; shared values fail closed. Cookie-bearing requests
are rejected. Responses are `no-store`, authentication is limited per direct peer,
and mutating requests require the ordinary `X-Requested-With: XMLHttpRequest`.
No role is configured or cloud consumer started by default.

- `GET /queue?batch_date=YYYY-MM-DD&after_id=0&limit=10`: current Shanghai date
  only, due from 09:30; at most 10 pending suggestions from enabled accounts.
  Returns bounded redacted title/description, feature and item revision, without
  user identity, paths, history, bugs or diagnostics. Earlier pending batches
  are included. `next_after_id` paginates oldest first.
- `POST /{id}/decision`: strict JSON containing canonical UUID `request_id`,
  integer `expected_revision`, `batch_date`, `status` (`accepted`, `deferred`,
  `declined`, `needs_info`), concrete `reason` (4–1200 characters), `priority`
  (`low`, `normal`, `high`), up to 8 short `dependencies`, `risk`
  (`ordinary`, `owner_decision`) and a closed `topic`. Adoption for owner-only
  impact, email/SMS activation or cross-product private-content linkage is
  rejected. Fixed/in-progress/release status cannot be written by this identity.
- `GET /receipts/{request_id}`: exact durable decision receipt. A 404 cannot
  establish that an earlier POST never happened and must not cause automatic
  replay. Existing receipts can be read or replayed idempotently after their
  original batch; changed payloads using the same identifier conflict.

The item update, owner-visible history and receipt commit atomically after
rechecking active ownership, pending status, item version, due date and runtime
binding. New writes are capped at 200 per Shanghai day. Accepted replies state
that adoption enters planning and is not deployment. Deleted accounts/feedback
purge their receipts. No code, spending, sharing or release right follows from
an accepted suggestion. See the product principles for the user workflow;
the independently configured scheduler and model routing remain private ops.

### Restricted bug progress

`POST /api/internal/feedback-progress/{id}/update` uses a separate
`PRISM_FEEDBACK_PROGRESS_TOKEN` in `X-Prism-Progress-Token`, the current full
`X-Prism-Expected-Revision`, and `X-Requested-With: XMLHttpRequest`. Browser
cookies and tokens shared with monitoring, suggestion review or the legacy
feedback worker are rejected. The identity cannot read report text or accounts,
review suggestions, call models, mark a fix or deploy code.

The closed body contains canonical UUID `request_id`, integer CAS
`expected_revision`, the report's 12-hex `reported_revision`, and `stage`:
`triaging`, `reproducing`, `candidate_validated`, `validating`, `awaiting_review`,
`awaiting_release`, `needs_info`, `not_reproduced`, `blocked`, or `validation_failed`.
Public messages are fixed by the server; caller text and verification claims are
not accepted. Only active bugs from the current reported version are writable.
Closed, paused, disabled-account, stale-CAS and regressing stages are rejected.

`GET /api/internal/feedback-progress/receipts/{request_id}` returns an immutable,
bounded receipt for reconciliation. A 404 never proves that an uncertain POST
was not applied. Identical requests return the same receipt; the same unchanged
stage under a new UUID does not duplicate history or increment the item version.
Receipts include `changed`, `stage`, `revision_number`, `fingerprint`, and the
applied runtime revision; `fixed` and `deployed` are always false. Deleting the
account or feedback removes related progress and receipts. Actual fix closure
requires separate deployment and user-flow verification.

### Read-only feedback monitoring candidate

`GET /api/internal/feedback-monitor/queue` and
`GET /api/internal/feedback-monitor/diagnostics` use a separate
`X-Prism-Monitor-Token` header and `PRISM_FEEDBACK_MONITOR_TOKEN` configuration.
They are disabled by default. The token must be 32–512 characters without
whitespace, distinct from the feedback worker token. If both configured values
are equal, both identities fail closed. Cookies do not grant monitoring access;
the monitoring token cannot read full feedback, update its status, or access
administrator APIs. Responses are `no-store`. Authentication attempts are
bounded to 60/minute per direct peer; forwarded headers do not set this identity.

The queue exposes only numeric IDs/revision counters/times and validated
category, feature, status and release metadata. It does not select titles,
descriptions, user names, paths, replies, verification text or history. Diagnostic
signals contain fixed error codes/classes, counts and version scope; arbitrary
method names, raw errors, stacks and request context are omitted. Anonymous
access refusals, unmatched paths and explicit cancellation records are not in
the diagnostic kind allowlist. Signals, including those with the current version
label, still require reproduction; a version label does not certify an exact
deployed revision. These endpoints never change feedback or resolve diagnostics.

Both streams may include a `repair_scope` from the closed map in
[`server/repair_scopes.py`](../server/repair_scopes.py). Unknown scopes are omitted;
queue scopes must match `feature`. Diagnostics may additionally include a short
origin `revision`; receiving-server metadata does not establish that origin.
Legacy records and deferred outcomes without commit provenance are not backfilled.
A matching client-reported revision remains an untrusted reproduction hint, not
proof of loaded assets or permission to modify code.

Both accept `since` (inclusive Unix seconds, default 0), `after_id` (default 0)
and `limit` (1–100, default 50). Queue additionally accepts `category=bug` or
`suggestion` (default bug). Unknown, duplicate, invalid or future-time parameters
return 422 without echoing input. The response includes `schema`, `kind`,
`poll_started_at`, `next_after_id`, `items`, release metadata, `read_only: true`,
`signals_verified: false` and `user_text_included: false`.

To poll safely, retain the **first page's** `poll_started_at`, keep `since`
unchanged while following `next_after_id`, and advance the checkpoint only after
all pages succeed. The next cycle resets `after_id` to 0 and uses the retained
start time inclusively (optionally with an overlap). Deduplicate queue items by
`(id, revision_number)` and diagnostics by `(id, occurrences, last_seen)`; a
changed old item or a same-second update must be reconsidered. Do not advance on
an incomplete pass. Server-clock rollback requires replay from an earlier
checkpoint. This is a current-state feed, not a durable every-transition log;
deleted or resolved records need not appear, and a missing record does not prove
a fix. Large backlogs can be processed in bounded passes with checkpoints.

This is an application interface candidate, not an installed cloud consumer.
Production configuration, private client integration, identity provisioning and
deployed contract verification remain separate controlled work. Metadata alone
cannot support a reasoned review of a user's suggestion; do not claim a review
or an empty queue without authorized content access and a completed read.

## Cross-cutting

- **Request ID**: every response carries `X-Request-ID`. Clients
  may supply their own; the server uses it for log correlation.
- **CSRF**: every state-changing request (POST/PUT/DELETE/PATCH)
  must include `X-Requested-With: XMLHttpRequest`. The frontend
  `App.api()` wrapper does this automatically.
- **Validation errors**: 422 with `{"detail": "...", "errors": [...]}`.
- **Rate limit**: 429 on `chat` (20/min/user) and `login`
  (10/min/IP).

## Health and release observations

### `GET /health/ready`

Public, read-only basic application/database readiness. No session, CLI,
model call, skill scan, or third-party probe is required. The database
check performs `SELECT 1`.

- 200 when `status` is `ready`; 503 when it is `unready`.
- Only these fields are returned:

```json
{
  "status": "ready",
  "version": "unknown",
  "deployed_revision": "unknown",
  "checked_at": 0,
  "tz": "Asia/Shanghai"
}
```

The example is illustrative, not an observed instance. `checked_at` is a Unix timestamp in seconds. The revision is a full
40-character hexadecimal commit identifier or `unknown`; missing or
invalid version metadata is also `unknown`. Unknown deployment identity
does not imply an unavailable database. Conversely, `ready` does not
verify model access, market data, authenticated user flows, production
identity, or a completed release. Deployment acceptance must separately
match the observed revision to the immutable candidate and verify the
required features. The Docker healthcheck uses this endpoint.

### `GET /api/admin/health`

Requires an administrator session. Returns local Native configuration
checks for the database, Native runtime entry points, tool catalog and
configured model endpoints/credentials, without their secret values.
It does not start a model, scan Skills or invoke a CLI. This snapshot is
not a live integration or release acceptance test.

### `GET /api/admin/operations`

Requires an administrator session. Returns read-only release observations
for the configured Prism repository: actual GitHub workflow states and
links, observation time/cache freshness, candidate-only delivery limits,
and metadata for this application instance. GitHub observations may be
cached for 180 seconds; failures or stale data must remain visible rather
than becoming a passing result. No GitHub token is exposed or required by
the public-repository observer.

This observation endpoint cannot authorize a deployment or recovery.
CI and candidate workflow results are not deployment records.
GitHub links open the real workflow page; cancellation there requires
GitHub confirmation and does not roll back any environment. There is no
deployment, restart, cancellation, or rollback mutation on this endpoint.

### `GET /api/releases`

Requires a normal authenticated session. Returns application version,
declared deployment revision, and entries parsed from `CHANGELOG.md`.
These are descriptive metadata, not proof that a production release
completed. See [release-process.md](release-process.md) for the current
scope and requirements for a future production controller.

## Auth

### `POST /api/login`

Body: `{"username": "...", "password": "..."}`

- 200: `{"user": "alice"}` + sets the `token` cookie.
- 403: wrong credentials.
- 422: malformed body.
- 429: rate-limited.

### `POST /api/logout`

- 200: `{"ok": true}`. Clears the `token` cookie.

### `GET /api/me`

- 200: `{"user": "alice"}` if authenticated.
- 401: no valid session.

## Conversations

### `GET /api/convs`

List active (non-deleted) conversations for the current user.

- 200: `[{"id": "...", "title": "...", "skill": "..."}]`

### `POST /api/convs`

Create a new conversation.

Body: `{"skill": "prism-research"}` (optional; the built-in default).

- 200: `{"id": "..."}`

### `GET /api/convs/{cid}`

Get a conversation and its message history.

- 200: `{"id": "...", "title": "...", "skill": "...",
  "messages": [{"role": "user|assistant", "content": "..."}]}`
- 404: not found / not yours / in trash.

### `DELETE /api/convs/{cid}`

Soft delete (move to trash).

- 200: `{"ok": true}`

### `POST /api/convs/{cid}/restore`

Restore from trash.

- 200: `{"ok": true}`

### `DELETE /api/convs/{cid}/permanent`

Hard delete — also removes all messages.

- 200: `{"ok": true}`

### `PUT /api/convs/{cid}/skill`

Change the stored built-in research-method alias for a conversation; this does not load an external Skill.

Body: `{"skill": "serenity"}`

- 200: `{"ok": true}`

### `POST /api/convs/batch-delete`

Soft delete multiple at once.

Body: `{"ids": ["id1", "id2", ...]}` (max 200)

- 200: `{"ok": true, "count": N}`

### `GET /api/trash`

List soft-deleted conversations.

- 200: `[{"id": "...", "title": "...", "skill": "...",
  "deleted_at": 1717100000}]`

## Chat

### `POST /api/chat/stream`

Stream an AI response using Server-Sent Events. A per-run `research` event
precedes `{"pulse": "start"}`, followed by `text`, `tool`, `think`, `ref`,
optional `status` and `platform_call` events, and finally `[DONE]`.

Body: `{"question": "...", "workflow": "prism-research",
"conv_id": "...", "model": "minimax-m3", "request_id": "stable-request-id"}`

- 200: `Content-Type: text/event-stream`
- 422: empty question.
- 422: malformed body.
- 429: rate-limited.

`{"research": context}` carries `schema_version`, `run_id`, `as_of` (the
actual request timestamp with a UTC offset), `timezone: "Asia/Shanghai"`,
`date`, and `engine`. The assistant message persists both `research` and a
`{"t":"research","research":context}` chunk. This is the research cutoff,
not a claim that all underlying data is current to that time.

Sources remain individual `{"ref": source}` events / `{"t":"ref", ...source}`
chunks. In addition to `url`, `title`, and `snippet`, they may include
`run_id`, `tool`, `tool_call_id`, `source_kind`, `evidence_status`,
`retrieved_at`, and `published_at`. `external_web`, `platform_data`, and
`historical_research` distinguish provenance. `retrieved` means successful
collection, **not verified factual accuracy**. Unknown publication or
collection dates remain null / absent; do not substitute the current date.
Historical sources without reliable run information are not reassigned to
the latest response.

`{"platform_call": record}` reports actual platform tool execution. Updates
with the same `call_id` replace the previous running state. Persisted chunks
use `{"t":"platform_call","call":record}`. `{"status":"..."}` carries visible
operational notices; it is not model reasoning. Methods are versioned built-in
prompts, with no external Skill loading or execution fallback.

`agent.event: "ui_intent"` carries a `ui_intent` envelope with
`protocol: "prism.ui_intent.v1"`, `action_id`, `label`, `view`, `params` and
optional `focus_id`. Scan intents are available as soon as the job starts.
`research_finalized` includes the boolean `report_worthy` recommendation.

### Platform capabilities and call history

These read endpoints require the normal authenticated session and return
only records owned by the current user.

| Endpoint | Result |
|---|---|
| `GET /api/capabilities` | `{"capabilities":[...]}` — platform catalog; the Agent allowlist is `/api/agent/tools` |
| `GET /api/convs/{conv_id}/capability-calls` | `{"calls":[record]}` for an owned conversation |
| `GET /api/capability-calls?view=market&limit=20` | `{"calls":[record]}` filtered by workspace; `view` is optional |

Each catalog entry includes `id`, `label`, `description`, `input_schema`,
`source_kind`, `read_only`, and `target_view`.

Each call record includes `call_id`, `run_id`, `capability_id`, `label`,
`status` (`running`, `completed`, or `failed`), `conv_id`, `created_at`,
`completed_at`, `input_summary`, `result_summary`, `source_kind`, and
`target: {"view": "...", "id": "...", "ticker": "..."}`. Optional target
fields are omitted when they do not apply. Views are `market`, `futures`,
`industry`, `indicators`, `screener`, `reports`, and `analysis`.

Capability results link to existing records; **navigation does not execute
the capability again**. `scan_start` creates a task and advertises
`read_only: false`. `analysis_start`
remains a catalog entry with `available: false` and an `unavailable_reason`;
it cannot create tasks. A completed *start call*
means that a task was accepted, not that the underlying research finished;
open the task or use its status capability to inspect progress. Platform
call records are not original external evidence.

The Agent uses a per-run stdio MCP bridge to the authenticated internal
capability endpoints. These are not browser-facing execution APIs. The
bridge base is `PRISM_INTERNAL_API_URL` (default
`http://127.0.0.1:8088`), which must point to the same Prism instance using
a numeric loopback host and explicit port. Custom service ports require
updating this variable; external hosts and redirects are rejected.

### `POST /api/chat/respond`

Legacy compatibility endpoint. Interactive CLI prompts are retired; authenticated requests always return HTTP 409 instructing the client to send a new user message in the conversation.

- 409: `{"error": "请在当前对话中发送补充信息，继续本次研究"}`

### `POST /api/chat/cancel`

Compatibility alias for `POST /api/agent/chat/cancel`. Requests cancellation of the owned Native Agent run for `conv_id` (and optional `run_id`).

Body: `{"conv_id": "...", "run_id": "..."}`

- 200: `{"ok": true, "cancel_requested": true|false, "stopped": true|false, ...}`

## Reports

### `POST /api/reports/archive-message`

Archive an owned, completed Native Agent answer. Send `{"run_id":"…"}`
with the session cookie and `X-Requested-With: XMLHttpRequest`. A successful
request returns `{"ok":true,"report":{…}}`. Repeating the request returns the
same snapshot. Conversation reads expose the snapshot ID as `archived_report_id`
on the assistant payload while the report exists in the library.

### `GET /api/convs/{cid}/reports`

List all generated report files for a conversation.

- 200: `{"reports": [{"filename": "...", "size": N, "mtime": N,
  "kind": "html|pdf|csv|md|json"}]}`

### `GET /api/reports/{cid}/{filename:path}`

Serve a single report file. Filename must be a plain basename
(no `..`, no `/`, no NUL). File is capped at 50 MB.

- 200: file content with appropriate MIME type.
- 400: bad filename or unsupported extension.
- 401: redirect to `/login` if no session.
- 404: not found.
- 413: file too large.

## Analysis (v0.10+)

Astock 7-agent LangGraph pipeline. Launched from the "一键分析" button in
the market panel.

### `POST /api/analysis/start`

Launch a new analysis for a ticker.

Body: `{"ticker": "600519", "name": "贵州茅台"}`

- 200: `{"analysis_id": "a1b2c3d4e5f6", "status": "started"}`
- 400: ticker missing.
- 500: engine startup failure.

### `GET /api/analysis/{analysis_id}/stream`

SSE event stream for analysis progress. Each event is `data: {json}\n\n`.

Event types:

| Event | Shape |
|---|---|
| `heartbeat` | `{"type": "heartbeat"}` (every 500ms while running) |
| `stage` | `{"type": "stage", "stage": "analysts", "progress_pct": 40, "elapsed": 12.3}` |
| `agent_done` | `{"type": "agent_done", "agent": "market", "node": "Market Analyst", "elapsed": 15.1}` |
| `done` | `{"type": "done", "report": {...}, "signal": "BUY", "elapsed": 180.5}` |
| `error` | `{"type": "error", "message": "...", "elapsed": 45.0}` |

Stages (in order): `analysts` → `debate` → `research` → `trader` → `risk` → `decision`.

### `GET /api/analysis/{analysis_id}/report`

Fetch the completed analysis report.

- 200: `{"id": "...", "ticker": "600519", "name": "贵州茅台", "status": "done",
  "signal": "BUY", "report": {"analyst_reports": {...}, "investment_debate": {...},
  "trader_plan": "...", "risk_debate": {...}, "final_decision": "..."},
  "elapsed": 180.5}`
- 404: analysis not found or still running.

## Industry Graph (v0.10+)

Industry chain knowledge graph with geo-distribution. Accumulates over time
as each analysis feeds new nodes/edges.

### `GET /api/industry/graph`

Query nodes + edges with optional filters.

Params: `ticker`, `category`, `country`, `q` (search), `depth` (1-5, default 2),
`min_confidence` (0.0-1.0, default 0.2).

- 200: `{"nodes": [...], "edges": [...], "total_nodes": N, "total_edges": M}`

### `GET /api/industry/geo`

Geo-region data for world-map rendering. Returns 12 countries with key industries
and per-country node counts.

- 200: `{"regions": [{"country_code": "CN", "country_name": "中国", "continent": "Asia",
  "key_industries": ["稀土","光伏",...], "node_count": 42}, ...]}`

### `GET /api/industry/search?q={query}&limit={n}`

Fuzzy search on industry node names. `q` required, `limit` 1-100 (default 20).

- 200: `{"results": [{"id": "...", "name": "...", "category": "...", "confidence": 0.8}, ...]}`

### `GET /api/industry/ticker/{ticker}/chain`

Upstream/downstream chain for a specific ticker.

- 200: `{"ticker": "600519", "nodes": [...], "edges": [...]}`

## Technical Indicators (v0.10+)

Computed server-side via pandas-ta. No TA-Lib required.

### `GET /api/indicators/{ticker}`

Params:
- `expr` (required): pipe-separated indicator expressions. Example:
  `macd(12,26,9)|rsi(14)|sma(20)|boll(20,2)`
- `period` (optional): `1d|1w|1m`, default `1d`.
- `limit` (optional): 1-500, default 120.

- 200: `{"ticker": "600519", "period": "1d",
  "results": {"macd(12,26,9)": {"macd": [...], "signal": [...], "histogram": [...]},
  "rsi(14)": {"rsi": [...]}}, "timestamps": [...]}`
- 400: invalid expression or period.

Supported indicators: `sma`, `ema`, `macd`, `rsi`, `boll` (Bollinger Bands),
`kdj`, `atr`, `obv`, `cci`, `willr`, `mfi`, `adx`, `stoch`, `vwap`, `ichimoku`, etc.

Results are cached per-ticker for 60s.

### Quantitative screener

`GET /api/indicators/universe/summary` accepts optional `ownership_filter`
with `any` as the default. A state ownership scope counts candidates after
applying market, board and ST settings. The scan verifies disclosures for
these candidates when it runs.

`POST /api/indicators/{id}/scan-jobs` accepts the same `ownership_filter`
values as the MCP screen plus `any`, and an optional `min_dividend_yield`
from 0 to 30 percent. Both fields may be combined with technical filters.
Matches include the ownership tier, controller, cash dividend yield and
consecutive dividend years when available.

## Utility

### `GET /api/models`

- 200: `[{"id": "...", "name": "..."}]`

### `GET /api/skills`

Compatibility alias for the built-in Native workflow catalog. It does not scan disk or enumerate external Skills; use `GET /api/agent/workflows` for new clients.

### `POST /api/explain-term`

Generate a brief AI explanation for a term.

Body: `{"term": "HBM4", "context": "optional, ≤ 200 chars"}`

- 200: `{"term": "...", "explanation": "...", "cached": true|false}`

## Market data (v0.6+)

Quotes, K-line, fundamentals, and search are powered by a pluggable
provider chain (akshare / baostock) with a SQLite TTL cache. All
endpoints require authentication and are GET-only.

Ticker format: `^[A-Za-z0-9.\-]{1,16}$` (6-digit A-share, 5-digit
HK, US alpha, etc.). Providers reject truly bogus tickers with 404.

### `GET /api/quote/{ticker}`

Real-time quote.

- 200: `{"ticker": "...", "price": 1680.5, "change": 12.3,
  "change_pct": 0.74, "open": ..., "high": ..., "low": ...,
  "prev_close": ..., "volume": ..., "turnover": ...,
  "timestamp": 1718700000, "source": "akshare", "stale": false}`
- 404: ticker not found by any provider.
- 503: `{"error": "no_provider_available", "detail": "..."}` when
  all providers fail and no cached value is usable.

Tick sanity checks quarantine anomalous quotes from the normal cache and
prefer a valid provider result or a clean stale quote. If only an anomalous
quote is available, it carries `suspect_tick: true` and `anomaly_flags`.

### `GET /api/quote/{ticker}/kline`

K-line bars. Query params: `period` ∈ `1d|1w|1m|5m|15m|30m|60m`
(default `1d`); `limit` 1..500 (default `120`);
`adjustment` ∈ `none|qfq|hfq` (default `none`, unadjusted).
Index requests use unadjusted levels. For stocks and ETFs, provider fallbacks
and caches match the requested adjustment. The response reports the effective
series adjustment.

- 200: `{"ticker": "...", "period": "1d", "stale": false, "adjustment": "none",
  "kline": [{"timestamp": ..., "open": ..., "high": ..., "low": ...,
  "close": ..., "volume": ..., "turnover": null, "adjustment": "none"}, ...]}`
- Missing turnover remains `null`, distinct from zero; it is not estimated from volume and close.
- 400: invalid period or limit.
- 422: invalid adjustment.
- 503: no provider available.

### `GET /api/fundamentals/{ticker}`

Fundamental metrics (PE/PB/ROE/market cap, etc.).

- 200: `{"ticker": "...", "pe": ..., "pb": ..., "roe": ...,
  "market_cap": ..., "...": ..., "timestamp": ..., "source": "...",
  "stale": false}`
- 404: ticker not found.
- 503: no provider available.

### `GET /api/market/calendar`

Pass 1–30 comma-separated A-share or ETF codes as `symbols`. `start_date`,
`end_date` and `as_of` use `YYYY-MM-DD`. The default window runs from seven
calendar days before through 90 days after `as_of` or today's Shanghai date.
At an explicit `as_of`, events with unknown or later announcement dates are
excluded and an earnings revision is used only when its disclosure was known.
Actual dates after the anchor are suppressed. Sources without disclosure dates
have limited historical coverage. `items` identifies the event
type, scheduled and actual dates, available revision history, status and
source. `checked_symbols` includes successful reads with zero events.
`pit_filtered_count` and `unavailable_reasons` describe excluded rows and
missing coverage, including ETF data gaps. A reversed window is invalid.

### `GET /api/market/etf-flows`

Pass up to 30 comma-separated ETF codes as optional `symbols`. Omit it to
check the curated ETF pool. Optional `start_date` and `end_date` use
`YYYY-MM-DD`; `limit` bounds all returned `items` (1–250, default 30), with the
latest row per ETF prioritized before older rows. `net_creation_shares` is
the change in disclosed shares, and `net_creation_cny` values it at the
same-day unit NAV. `flow_status` distinguishes `available`, `zero_change`,
`update_lag` and `unavailable`. Lagged rows include both the disclosure date
and latest known quote date. `summary_signals` highlights bullish share
divergence. `unavailable_reasons` identifies unsupported codes and missing
source inputs. A reversed window is invalid.

### `GET /api/valuation-percentiles/{ticker}` and `GET /api/valuation-percentiles`

Pass one six-digit code in the path or 1–30 comma-separated codes as batch
`symbols`. Both variants accept `as_of=YYYY-MM-DD` and return `items` and
`unavailable_symbols`. Percentiles rank a metric from the latest observation
in a trailing 1,825-day window ending on the anchor. A missing latest metric
stays `null`. History needs at least 250 trading
observations across a span of at least 365 days. PE ranks use at least 250
positive PE observations. Non-positive current PE yields a metric-level
reason while another supported metric can still return its percentile.
Equity ETF constituent valuations and non-equity ETF valuation scope have
separate unavailable reasons. Cash distributions and prices may support a
trailing yield where constituent-level PE or PB is unavailable.

### `GET /api/search?q={query}&limit={n}`

Search tickers by code or name. `q` is required (≤ 32 chars);
`limit` 1..50 (default 10).

- 200: `{"hits": [{"ticker": "600519", "name": "贵州茅台",
  "market": "SH"}, ...]}`
- No match: `{"hits": []}`.

### `GET /api/data-providers`

Health check for the provider chain.

- 200: `{"providers": [{"name": "akshare", "healthy": true}, ...]}`

### Cache & failover semantics

- TTL: `quote=60s`, `kline=300s`, `fundamentals=86400s` (configurable).
- Settled daily K lines also use the persistent market-series cache described
  in [Standalone read-only MCP](#standalone-read-only-mcp).
- Each cache key is per-provider: `quote:akshare:600519`,
  `quote:baostock:600519`, etc. — one provider's failure doesn't
  poison another's cache.
- On all-provider failure: chain returns the most-recent expired
  value with `"stale": true`. The router returns 200 with stale
  data, not 503, so the UI can degrade gracefully.
- Failed provider calls are themselves cached for
  `PROVIDER_FAIL_CACHE_SECONDS=30` to avoid hammering a broken
  endpoint.

## SSE event shapes (chat stream)

Each event line is `data: {json}\n\n`:

| Event | Shape |
| --- | --- |
| `pulse:start` | `{"pulse": "start"}` |
| text chunk | `{"text": "..."}` |
| tool call | `{"tool": "Bash", "n": 1, "d": "..."}` |
| tool = AskUserQuestion | `{"tool": "AskUserQuestion", "n": 1, "ask": "...", "opts": [...]}` |
| thinking | `{"think": "..."}` |
| reference | `{"ref": {"url": "...", "title": "...", "snippet": "..."}}` |
| error | `{"error": "..."}` |
| done | `data: [DONE]\n\n` |

## Research preferences and futures

All endpoints require the signed-in owner. Writes retain CSRF checks and a
32 KiB closed JSON schema; unknown keys and duplicate fields fail. Optional
`X-Prism-Account` binds the page to its initial account and rejects a mismatch.

| Endpoint | Behavior |
|---|---|
| `GET/PUT /api/preferences/research` | Own explicit profile or `configured:false`; writes require `expected_version` |
| `GET /api/futures/products` | Fixed supported product catalog |
| `GET /api/futures/{symbol}/snapshot` | Bounded public daily observation with dates, calculations and gaps; 12 reads/minute/account |

The snapshot's `technical` fields include `raw_ret_20d_pct`,
`roll_adjusted_ret_20d_pct`, `roll_adjusted_change_pct` and `roll_events_20d`.
Opening gaps and open-interest changes flag suspected rolls. Adjusted returns
remove those opening gaps, while each event records its date, gap percentage
and open-interest jump. The original continuous bars are retained.

On supported domestic futures detail pages, the signed-in account can research a question,
save a choice and return to its evidence. The following routes use the same
symbol throughout. Sessions are `current` or a fixed historical replay
(`2026-11-19` for JM, `2026-11-16` for RB and M, and `2026-11-17` for EC).

| Endpoint | Request and result |
|---|---|
| `POST /api/futures/{symbol}/research` | Send `question` and optional `session`. The result includes dated evidence and available choices. A draft with choices can be saved for one hour. |
| `POST /api/futures/{symbol}/judgments` | Send the returned `analysis_id` and `choice_id` to freeze a judgment. Repeating the same choice returns the saved record. |
| `GET /api/futures/{symbol}/judgments` | Lists this account's saved judgments for the selected `session`, with cursor pagination. |
| `GET /api/futures/{symbol}/judgments/{id}/review` | Uses the saved rule and evidence baseline. A pending result can be checked again when a matching observation becomes available. A final result is retained. |
| `DELETE /api/futures/{symbol}/judgments/{id}` | Removes the account's saved judgment for this symbol. |

CU uses the current session. Multi-part questions return `sections`, `conflicts`
and `gaps`. For `metric=basis_spread`, `near_strength` requires a rising
spot-minus-futures basis and a falling far-minus-near settlement spread.
`near_weakness` reverses both tests. Save the returned choice to freeze the
contracts, date, unit, source documents and target. The target is five calendar
days later, advanced past a weekend. Review starts at 16:00 Shanghai time.
Missing disclosures can be checked again. A verified contract roll is retained
as `unverifiable` with `reason_code=cu_contract_roll`. Split or flat moves are
`observed`. Neither result counts as a directional win or loss.

JM records saved before the shared routes retain their original review rules.
RB inventory comparisons use successive weekly observations for the same survey
and sample. Terminal purchases are a separate series with a Shanghai scope.
M distinguishes soybean stocks, meal stocks and planned versus actual crushing.
EC tracks the published SCFIS Europe index in points. A futures contract's daily
settlement and its final settlement window are reported separately.

Profile fields: `style` conservative/balanced/aggressive, `horizon`
short/medium/long, integer `max_position_pct` 1-100, integer
`max_drawdown_pct` 1-50 and boolean `allow_leverage`. Each Native run captures a
stable profile version; current preferences never rewrite existing runs. Actual
holdings are not assumed and `portfolio_risk_status` remains `not_evaluated`.

The research workspace and Native `futures_snapshot`, `futures_inventory`,
`futures_basis` and `futures_spread` accept the same product codes.
Use `GET /api/futures/products` for the catalog and
`GET /api/futures/panel/catalog` for supported dimensions. DCE continuous
series come from the existing Sina daily K-line path because the DCE site
rejects automated requests. Mapped DCE varieties use the public 99期货 warehouse
series (see `futures_inventory`). The public cache retains
collection time. Continuous series are not executable contracts; missing
fundamentals and capital flow are explicit. The research Agent has no trading tools. Feedback accepts `futures` and
`preferences` among its registered feature names.

The read-only `futures_inventory` tool accepts all registered
products plus an optional `date` (`YYYY-MM-DD`). It returns the product's
warrant quantity, daily change, source URL and data date from the official
exchange warrant report (SHFE/INE 2016 onwards, CZCE 2017 onwards, GFEX daily
subtotals in lots). Mapping covers additional SHFE, INE and CZCE products.
Mapped DCE varieties read the public 99期货 warrant series, which is labelled as a
secondary source, keeps the disclosed lot unit (`unit: "手"`) without tonne
conversion, and publishes no same-day change, so `change` is the difference to
the previous disclosed row (`change_basis: delta_vs_previous_disclosed_row`).
For the latest DCE observation, the reader looks back up to 30 calendar days
and preserves the actual disclosure date and reported zero quantities. A
request with a specific `date` reads that date only.
Products without a mapped physical warrant series return an explicit
`inventory_unavailable` with a reason; quantities are never estimated,
aggregated or filled with zero. Collected
observations become an `original_obtained` market-data snapshot document
through the existing evidence ledger, keyed by product and data date.

`futures_spread` takes one covered product and one trading day and returns that
day's nearest and farthest priced listed delivery months, their settlement
prices and `far_minus_near`, together with the listed-contract calendar. It only
works for the SHFE/INE products with a mapped listed-contract calendar; other products, missing calendars, missing settlement reports or
fewer than two priced months return `status: spread_unavailable` with a
`reason_code` and no number. DCE M/C/I/P explicitly return
`contract_months_not_covered`: the DCE site answers 412 and the alternative
sources do not publish a verifiable complete listed-contract calendar, so no
near/far settlement pair is fabricated from same-day quotes. The observation is rendered into owned pages and
recorded as an original market-data document, so a reported spread figure goes
through the existing claim locator. It is a same-day settlement difference, not
an executable spread quote, a spot basis or a trading recommendation.

The read-only `futures_basis` tool takes one registered product and an optional
`date` (`YYYY-MM-DD`) and returns that day's spot price, main-contract futures
price and `basis` (`spot_price - futures_price`) from the public 100ppi
spot-versus-futures table, with the data date, source URL, `basis_direction`
and the source's published difference (used only as a consistency check). The
first response is a `HW_CHECK` JavaScript check page; its cookie value is
extracted and the same address is requested again. An unsolvable check page
returns `reason_code: challenge_unsolved`, a missing data date returns
`report_not_found`, a product absent from that date returns
`product_not_listed`, and a spot/futures pair whose quoted units disagree
returns `source_price_mismatch`. This applies to glass, live hogs and eggs.
Products without a mapped comparable row return `symbol_not_covered`. An
unavailable result carries no prices, is never estimated, unit-converted or
substituted from another date. Collected observations become original
market-data documents through the existing evidence ledger with access method
`futures_basis`, keyed by product and data date. For coke (`J`), the source
quotes both prices in CNY per tonne and discloses the difference in spot and
futures grades. The basis and historical replay include that source note.

The read-only `futures_spot_history` tool takes a product code or continuous
contract plus required `start_date`/`end_date` (`YYYY-MM-DD`) and returns the
daily spot-price series that the same 100ppi spot-versus-futures table printed
for that product, reusing the `futures_basis` `HW_CHECK` flow and parser. Each
observation is exactly `{date, price, unit, source, access_method}` in the
product's futures quote unit; only dates the source actually lists are
returned, so non-trading days, unpublished dates and unrecognised pages are
omitted rather than interpolated or zero-filled. Units are explicit per
product. Gold uses 元/克 and silver uses 元/千克. Glass uses the source-page
conversion `元/平方米*80=元/吨`. Live hog spot prices convert from 元/公斤 to
元/吨 by a factor of 1,000, and egg spot prices convert from 元/公斤 to
元/500千克 by a factor of 500. Every converted price is checked
against the same row's main-contract futures price and a ratio outside
`[0.5, 2]` fails as `unit_unverified`. The overview can use the same dated
row after the normalized spread also matches the source's published spread.
The spot basis and replay mappings cover 14 additional products.
A series with fewer than 250 observations or a
first-to-last span under 365 days returns `backtest_ready: false` with
`insufficient_observations`/`span_too_short`. Ranges longer than 1,000 days or
720 weekdays return `range_too_large`; before 2013-01-04 returns
`range_before_source_history`; a dated contract such as `CU2701` returns
`contract_not_supported`; uncovered products return `symbol_not_covered`; a
failed day aborts the whole read as `spot_history_unavailable` with no partial
series. `aligned_basis` reports the verified same-day `spot_price`,
`futures_close`, `basis` (`spot_price - futures_close`), `basis_rate_pct`
and `unit` for each observation. `missing_dates` lists weekdays skipped
because a source did not publish the report, did not list the product,
returned invalid data, or encountered a challenge, timeout or error. Each
entry includes a status, Chinese explanation and an available error code.
Collected series are rendered into owned pages and recorded as an
original market-data document with access method `futures_spot_history`, so a
reported spot figure goes through the existing claim locator.

Futures sources are independent: unavailable continuous prices leave `latest`
and technical values null, without discarding collected exchange or warehouse
reports. `coverage` describes the market-data components, `status: partial`
retains usable components for 30 seconds, and fully collected market components
use a 300-second cache. This status does not certify fundamental research or
portfolio suitability. No source collected returns 503 with
`X-Prism-Data-Status: unavailable` and `Retry-After: 30`, without caching a result.

For RB and SC, `fundamental_supply` reads at most three fixed NBS release-index
pages and two distinct monthly industrial releases, within six seconds and a
1 MiB limit per body, without authentication, redirects or automatic retries.
RB selects national pig iron, crude steel and steel products; SC selects crude
oil production and refinery throughput. `observations` retains each release's
period, publication date, body digest, monthly/combined-period amounts,
year-to-date amounts where reported and official year-on-year percentages.
Identical desktop/mobile tables count once; conflicting tables, units, dates
or missing metrics reject that release. The series describes national
enterprises above designated size, not deliverable output, inventory, operating
rates or global supply; throughput is not refined-product output. Missing
coverage is not filled from aggregates or other products. Monthly
periods remain separate from the daily `date_alignment` comparison.

For AU, the same `fundamental_supply` component discovers up to two distinct
cumulative periods from at most three fixed China Gold Association statistics
index pages. Requests share a six-second deadline, 1 MiB bodies and the same
no-authentication, no-redirect and no-retry boundaries. The parser verifies the
article's source credit, publication date, period and headline/body agreement.
`series_kind: gold_year_to_date_production_consumption` retains national domestic
and imported raw-material production, their reported total, consumption and its
three reported categories in tonnes, with original signed year-on-year changes.
`period_kind: year_to_date` always starts on January 1; figures are neither
differenced into quarters nor forced to balance after rounding. Imported
raw-material production is not customs bullion imports; these statistics do not
establish global supply, deliverable gold, inventory, basis or capital flows.
Each article's digest and original URL remain available. Cumulative periods do
not enter the daily date-alignment comparison. CU fundamentals remain uncovered.

Official reports start from the server's Shanghai calendar date, independently
of a missing or stale secondary price feed. Only an actual dated HTTP 404 permits
a query for the preceding date, at most three distinct calendar dates per
source within the shared 15-second budget. Network, TLS, access, rate-limit and
schema errors do not trigger earlier-date queries. This bounded window is not
a trading calendar or a guarantee of the latest published report. SHFE/INE
parsers check the report's actual date; collected reports are retained while
another source checks an older date. `source_attempts`, `observation_dates`,
`report_date_basis: bounded_calendar_window` and `date_alignment` preserve this
distinction. A mixed-date snapshot must not be treated as a same-day comparison.

For M, the DCE public protocol uses fixed HTTP POST endpoints with no credentials,
cookies, redirects, access-challenge handling or automatic retries. This path is
retained only to report the challenge: M warehouse inventory now reads the
public 99期货 series (unit `手`, `source.kind: secondary_warehouse_series`). The
protocol's metadata retains `transport_authenticated: false` and
`original_verified: false`. Echoed
dates must match; when none is provided, `date_provenance: request_parameter`
identifies a query date rather than a confirmed report date. Those components
appear in `observation_date_gaps`, are excluded from `observation_dates`, and
cannot establish `date_alignment: same_day`. HTTP 412 is
`automated_access_restricted`, not a missing report or permission to query an
older date. The 412 observed on 2026-11-22 from two independent networks is an
interactive anti-automation challenge page; the adapter inspects only a bounded
prefix of that response and reports `blocked_by: anti_automation_challenge`
without echoing upstream script, HTML or cookies. It does not execute or solve
the challenge, retry, or substitute unverified data. Warehouse totals retain the
reported lot unit; member rankings are not covered by this protocol. This
adapter does not expand portfolio repricing coverage or certify live DCE data
availability. Per-variety source availability is recorded in
[futures data sources](FUTURES_DATA_SOURCES.md).

For the supported SHFE/INE calendars, `contract_dates` and `exchange_parameters` independently read
SHFE's combined dated business reports. The first returns per-contract
`listed_on`, `listed_expiry_date`, `delivery_start` and `delivery_end`; the
second returns separately named speculative/hedge long/short margin percentages
and upper/lower limit percentages. Missing ratios remain null; special limits
set `additional_limit_notice_required`. Both retain source URL, body hash and
actual report/update dates. These are exchange observations, not confirmed
current broker requirements or delivery eligibility. `calendar_adjustments_status`
remains unassessed: the published calendar excludes holiday adjustments. Neither
source updates portfolio records. New CZCE/CFFEX/GFEX products do not read
contract-date or exchange-parameter reports; those components stay `not_covered`
for them. Details are in [futures research](futures-research.md).

Error metadata is a finite code and optional HTTP status, never upstream error
text, response bodies or headers. Cancellation propagates without starting more
source requests or caching an unfinished result.

## v0.23.0 completion work (unreleased)

### Portfolio repricing (unreleased)

`PortfolioUpdate` adds `allow_market_pricing` (default false) and
`futures_equity_basis` (`unverified` or `marked_to_reference_prices`). The marked
basis requires futures equity and reference prices at the snapshot instant.
Mainland code aliases cannot be used to split the same security into separate
concentration buckets; new duplicate holdings are rejected.

`POST /api/preferences/portfolio/reprice` takes only `expected_version` and needs
session, CSRF and matching account identity. The saved permission is checked
before any source request and again before returning; portfolio/profile changes
conflict. It returns a no-store, read-only estimate with `positions`, actual
market dates/bases, missing coverage, preserved assumptions and deterministic
`risk`. It does not replace saved prices, balances or history. It uses at most
four concurrent source tasks and ten seconds of caller waiting per batch, at most six batches per
account per minute. Already-started blocking work remains owned by the lifecycle
manager after a caller timeout; timeout is not proof that it stopped. Missing/expired/ambiguous prices are unavailable, not zero;
partial coverage cannot silently mix new quotes and old inputs into a passed
portfolio assessment. Unknown broker rules remain not evaluated.

The Native-only `portfolio_risk` tool takes no arguments. Both the run's initial
sharing permission and the current matching portfolio version are required,
in addition to market-pricing permission. It returns financial summary amounts
and rules without asset IDs, quantities or per-position URLs. The first result,
including failed/unknown acquisition, is fixed for the run; a new call ID cannot
restart it. Cancellation and current authorization are checked before starting
additional sources and before returning. See [portfolio risk](portfolio-risk.md).

### Research evidence

Native runs may include one isolated-context excerpt review within the existing
research model-call, output, time and daily quotas. `model_review` on the run,
research read and frozen revision records finite status, packet/method digests,
assessments bound to real claim/passage IDs, usage completeness and unreviewed
claim count. Knowledge details retain an advisory per claim without changing
human review state. No browser/model tool can invoke the review writer or grant
it permissions. See [excerpt review](research-quality.md) for bounds and semantics.

Research reads, claim registration, structured historical reads and knowledge
details include live `history_checks`. It compares explicit owner-scoped numeric
signatures before the bounded conflicting-result window: at most 60 current
claims, 80 historical differing claims and 20 conflict groups, with a scan-time
limit. Matching subjects, metric, accounting basis, closed period, dimension and
currency are required. Ineligible reviews and deleted conversations are excluded;
unreadable data, timeout and truncation keep `coverage_incomplete` visible.
`conflicts` contains current/history claim IDs, normalized values and original
research targets. It never certifies meaning, source independence or correctness,
and never rewrites a frozen revision. Same values do not constitute verification.

Industrial `evidence_graph.synthesis` supplies a five-dimension collection and
analysis brief for the existing Native tools. It covers the current relation
window only, retains missing dimensions and never reports research complete.
Only eligible supply hypotheses form material-flow paths; commercial stages and
invalidators remain explicit, and substitution/cost/certification/demand relations
are not material-flow edges. Historical numeric differences block reuse of the
affected support until the evidence is reconciled; incomplete comparisons stay
visible as review status, without inventing a conflict.

Graph evidence retains each claim's `model_review` advisory. Relation summaries
include reviewed, unreviewed, incomplete and flagged support IDs, even when the
compact response omits that claim's detail. Negative or partial support prevents
automatic path reuse and directs the existing Agent to check the cited excerpts;
it does not change human review state. Missing/unfinished reviews remain in
`review_gaps`, including on path hypotheses. Positive advisory never establishes
semantic verification, source independence or a commercial relationship.

These additions are development contracts, not proof of a deployed version.
All private results are owner-scoped and must not be cached. Mutations require
the existing CSRF protection and reject account switches.

| Endpoint | Behavior |
|---|---|
| `GET/PUT /api/preferences/portfolio` | Own explicit security positions, currency, cash/debt and observation times; writes compare `expected_version` and return deterministic risk rules |
| `GET /api/knowledge/items?query=...&before=...&limit=30` | Search the account's structured claims with full-text ranking, entity alias expansion and bounded cursor pagination |
| `GET /api/knowledge/items/{id}` | Claim, source passages, review history and affected owned research |
| `PUT /api/knowledge/items/{id}/review` | `expected_version`, state, note, optional correction link; reviewed claims require a future validity time, incomplete citations cannot be promoted |
| `GET/PUT /api/user/model-settings` | Current account only. PUT changes `preferred_model`. Both return per-account request counts, estimated spend and optional advisory usage. Responses are not cached. |
| `GET/PUT /api/admin/model-routes[/{purpose}]` | Administrator-only `research` model selection and bounded request/token/time quotas; only registered model IDs, no key material |
| `GET /api/industry/research?q=...&before=...&limit=20` | Owned structured relationship candidates, original source excerpts, supporting/opposing claim review state, finite transmission hypotheses and cursor pagination; background seed edges excluded |

`usage` uses Shanghai calendar days. Estimates aggregate known tokens per model.
`unknown_calls` includes incomplete metering. If every request lacks both counts,
tokens and cost are null. A measured zero stays zero. `quota.daily_calls_limit`
is the personal cap. `platform_daily_calls_limit` is shared across research
requests. `team_usage.status` is `disabled`, `unavailable` or `available`.
Only the last includes `current` and `prior_holds` grouped by turn opening month.
A turn may use multiple requests. Confirmed costs and pending holds are in CNY.
Neither the usage read nor a model preference change releases held amounts.

Application model settings cover investment research. Historical
`work_planning`, `feedback_triage`, `suggestion_review` and `validation` settings
and usage records are retained. These purposes cannot be saved, resolved or
newly reserved. Editing a model route does not refund unknown, failed or
reserved calls. Cloud triage, suggestion review and engineering use the private
operations console and its own model budget. Native release model acceptance
requires its separately reviewed finite permit.

Portfolio decimals are strings, not binary floats. At most 100 unique securities
are accepted. Quotes older than seven days, future observations and mixed
currencies without FX are unevaluated. Optional `equity_peak`, `peak_as_of` and
signed `net_flows_since_peak` enable drawdown against a supplied high-water mark;
these user-supplied values are not independently verified prices or NAV history.
The profile endpoint's older `portfolio_risk_status` is not a risk certificate;
the portfolio response contains actual version-bound rule results.

Public PDF reads retain the same DNS/TLS/host policy. Bodies are capped at 8 MiB;
an isolated Python parser has CPU/memory/time limits, no inherited credentials,
and is killed and reaped on timeout while its parent auxiliary work remains
owned. The default excerpt covers at most ten pages and 32,768 characters. Page
numbers, total pages and body hash accompany the excerpt. Encrypted, scanned,
invalid and timed-out documents retain explicit gaps; PDF metadata is not used
to invent a publication date. This parser is not a CLI Agent or a model fallback.

Futures snapshots include `exchange_daily` for mapped SHFE, INE, CZCE, CFFEX and GFEX products. Exact-date official contract
reports include `contracts`, `active_contract` (largest daily reported volume),
quote unit, a two-contract settlement `curve`, and separately ranked
`member_positioning` columns for the SHFE and INE adapters. Their original report
URLs and body hashes are retained. The CZCE text report, CFFEX GBK CSV and GFEX
POST JSON adapters are fixed-address and bounded; CFFEX is reachable over plain
http only, GFEX needs the adapter's application User-Agent and an EdgeOne
challenge page is reported as `automated_access_restricted` without executing or
echoing it. The three new adapters cover daily contracts only: member rankings,
warehouse receipts, contract dates/parameters and production fundamentals stay
`not_covered`. Missing/invalid data stays unavailable; it does not invalidate
the continuous bars. A far-minus-near price difference is not spot basis. The
ranking samples differ across columns and dates; they do not establish net
capital flow, whole-market direction or personal portfolio suitability.

Relationship traversal forms at most 30 acyclic two/three-link hypotheses per
bounded page. Product/period overlap, capacity, substitution and downstream
orders still need semantic review. Revoked/expired/disputed/replaced supports,
missing source passages and opposing evidence block automatic path reuse. The
Agent receives a compact summary; original owned research retains full detail.
The structured knowledge index uses SQLite FTS5 over claim statements, entities
and metrics. When full-text search is unavailable or produces no matches,
the handler retries with bounded substring matching. The Native Agent's
`knowledge_search` also expands entity aliases when matching the account's
archived report titles and visible answer text. It filters all owned rows
before applying a maximum matching window of 200 reports and 200 research
versions, and excludes deleted conversations. Search results retain their
review state and source links for further verification.
