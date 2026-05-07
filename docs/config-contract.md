# Config Contract

This file documents the temperature runtime knobs that matter for current behavior.

## Polymarket Integration

- `POLYMARKET_CLOB_HOST`
  - CLOB REST host. After the Polymarket v2 cutover, production should use the canonical `https://clob.polymarket.com` host. `https://clob-v2.polymarket.com` was the migration test host and currently redirects to production.
- `POLYMARKET_BUILDER_CODE`
  - optional CLOB v2 builder attribution code (`bytes32`). When set, it is passed through the v2 SDK `BuilderConfig` so new orders inherit the code. The existing `POLYMARKET_BUILDER_*` HMAC credentials remain relayer-only.

## Universe

- `POLYMARKET_TEMPERATURE_TARGET_CITIES`
  - optional CSV filter.
- `POLYMARKET_TEMPERATURE_BLACKLIST_CITIES`
  - optional CSV denylist; blocks new entries for blacklisted cities while keeping discovery and inventory maintenance active.
- `POLYMARKET_TEMPERATURE_GLOBAL_TOP_K_BUCKETS`
  - global ranking cutoff before new-entry evaluation.
- `POLYMARKET_TEMPERATURE_MAX_DAYS_AHEAD`
  - retained compatibility field; current runtime still only participates in same-day local events.

Ordinary same-day `buy_no` entries no longer use a configured local activation
time. The entry window opens automatically at two hours before the official
forecast's predicted local peak temperature time for each event. Pre-breakout
uses a separate event-local midnight-to-predicted-peak window.

## Forecast

- `POLYMARKET_TEMPERATURE_FORECAST_PROVIDERS`
  - active for `buy_yes` ensemble analysis and alpha features; a buy-no-only
    runtime with `POLYMARKET_TEMPERATURE_BUY_YES=false` builds official-only
    snapshots instead of requiring these primary providers.
  - default is `open_meteo` only. `open_meteo`, `noaa_gfs`, `ecmwf`, and `icon`
    all use `api.open-meteo.com`; enabling several of them consumes the same
    upstream request budget.
- `POLYMARKET_TEMPERATURE_FORECAST_MIN_QUORUM`
- `POLYMARKET_TEMPERATURE_FORECAST_PROVIDER_CACHE_TTL_MINUTES`
  - in-process TTL for successful provider forecasts keyed by provider,
    city/date, coordinates, timezone, and resolution source. Default `60`.
- `POLYMARKET_TEMPERATURE_FORECAST_OPEN_METEO_429_COOLDOWN_MINUTES`
  - when an Open-Meteo-backed provider returns HTTP 429, skip fresh requests to
    the shared Open-Meteo host for this many minutes and use any fresh cache
    entry when available. Default `60`.
- `POLYMARKET_TEMPERATURE_FORECAST_SOFT_STALENESS_MINUTES`
- `POLYMARKET_TEMPERATURE_FORECAST_MAX_STALENESS_MINUTES`
- `POLYMARKET_TEMPERATURE_FORECAST_MAX_DISAGREEMENT_C`
- `POLYMARKET_TEMPERATURE_SUPPLEMENTARY_OBSERVATION_SOURCES`
  - optional CSV; currently supports `aviationweather`.
  - when enabled, Wunderground official observation snapshots include
    supplementary AviationWeather METAR observations with raw reports, cloud
    layers, weather codes, visibility, wind, dew point, and pressure metadata
    for audit/replay and tail-risk or stop-loss context.
- `POLYMARKET_TEMPERATURE_SUPPLEMENTARY_OBSERVATION_TIMEOUT_SECONDS`
  - timeout for supplementary observation fetches; timeout/failure is recorded
    as audit metadata and does not fail the primary official observation.
- `POLYMARKET_TEMPERATURE_SUPPLEMENTARY_OBSERVATION_ALERT_DELTA_C`
  - absolute Celsius delta threshold for Wunderground vs supplementary
    observation warnings. Exceeding this writes warning metadata/audit records
    only; it does not block candidate generation, risk approval, or orders.
- `POLYMARKET_TEMPERATURE_SAME_DAY_OBSERVATION_GUARD_LOCAL_TIME`
- `POLYMARKET_TEMPERATURE_SAME_DAY_OBSERVATION_MAX_AGE_MINUTES`
- `POLYMARKET_TEMPERATURE_SAME_DAY_OBSERVATION_MIN_POINTS_AFTER_GUARD`
- `POLYMARKET_TEMPERATURE_CALIBRATION_TABLE_JSON`

## Pricing

- `POLYMARKET_TEMPERATURE_ENTRY_EV_THRESHOLD`
- `POLYMARKET_TEMPERATURE_EXIT_EV_THRESHOLD`
- `POLYMARKET_TEMPERATURE_FILL_PENALTY`
- `POLYMARKET_TEMPERATURE_STALE_DATA_PENALTY`

Temperature live pricing fetches the market fee rate from the CLOB `/fee-rate`
endpoint for the relevant token and subtracts the Polymarket temperature taker
fee from entry EV. If the live fee lookup is unavailable for a weather token,
the runtime falls back to the current weather default of `500` bps. There is no
active environment override for this fee rate.

## Execution

- `POLYMARKET_TEMPERATURE_T1_SECONDS`
- `POLYMARKET_TEMPERATURE_MAX_QUOTE_AGE_SECONDS`
- `POLYMARKET_TEMPERATURE_BUY_YES`
- `POLYMARKET_TEMPERATURE_BUY_NO`
- `POLYMARKET_TEMPERATURE_BREAKOUT_ENABLED`
- `POLYMARKET_TEMPERATURE_PULLBACK_ENABLED`
- `POLYMARKET_TEMPERATURE_BUY_NO_MIN_ENTRY_PRICE`
- `POLYMARKET_TEMPERATURE_BUY_NO_MAX_ENTRY_PRICE`
- `POLYMARKET_TEMPERATURE_BREAKOUT_BUY_NO_MAX_ENTRY_PRICE`
- `POLYMARKET_TEMPERATURE_PRE_BREAKOUT_PAPER_ENABLED`
- `POLYMARKET_TEMPERATURE_PRE_BREAKOUT_TAKER_BUY_NO_MAX_ENTRY_PRICE`
- `POLYMARKET_TEMPERATURE_PRE_BREAKOUT_MAKER_BUY_NO_MAX_ENTRY_PRICE`
- `POLYMARKET_TEMPERATURE_PRE_BREAKOUT_ORDER_SHARES`
- `POLYMARKET_TEMPERATURE_MAKER_TICK_IMPROVEMENT`
- `POLYMARKET_TEMPERATURE_ENTRY_BUFFER_TICKS`
- `POLYMARKET_TEMPERATURE_EXIT_BUFFER_TICKS`
- `POLYMARKET_TEMPERATURE_OBSERVED_BUCKET_STOP_LOSS_START_LOCAL_TIME`
- `POLYMARKET_TEMPERATURE_OBSERVED_BUCKET_STOP_LOSS_CONFIRMATION_MINUTES`
- `POLYMARKET_TEMPERATURE_OBSERVED_BUCKET_STOP_LOSS_FALLBACK_LOCAL_TIME`
- `POLYMARKET_TEMPERATURE_MAX_REPRICES_PER_ORDER`
- `POLYMARKET_TEMPERATURE_REPRICE_STEP_TICKS`
- `POLYMARKET_TEMPERATURE_MIN_QUOTE_LIFETIME_SECONDS`
- `POLYMARKET_TEMPERATURE_MIN_LIFECYCLE_T1_CYCLES`
- `POLYMARKET_TEMPERATURE_MAX_UNFILLED_CHURN_PER_EVENT`

Observed-bucket stop loss is only for ordinary `buy_no` inventory. The runtime
opens it no earlier than the configured start time and only after a matching
observed touch inside the official predicted peak local time window, currently
+/- 90 minutes, has aged by the confirmation minutes. Observed touches outside
that predicted-peak window, including overnight first touches, do not imply the
daily high has already been reached. Finalized observations can force the path
open immediately. If the official forecast still points above the observed
bucket, the runtime treats an exact observed hit as possible warming-through
until the observed high has stalled for the confirmation window; clear cloud
signals extend that wait and blocked cloud / rain / fog signals shorten it. The
fallback local-time setting is retained for configuration compatibility but is
not used for this non-finalized exact-bucket stop-loss inference.

Pre-breakout logging is observation-driven. When paper logging is enabled, it
records the current finite bucket containing the
official observed high when the observation trend signal is warming, from
event-local midnight until the official forecast predicted peak local time.
Breakout qualification uses the probability of reaching the next integer
threshold above that bucket, for example 28C-or-higher from a 27C bucket or
62F-or-higher from a 60-61F bucket. Open-ended wide buckets are skipped. It uses
a dedicated event-local midnight-to-predicted-peak window, separate from the
ordinary `buy_no` forecast-peak window. Next-bucket proximity uses the legacy
continuous trigger gap limit of 0.75C equivalent, with `.7` next-bucket rounding
for both Celsius and Fahrenheit market units; source-observation tick distance
is recorded for audit but is not the hard entry gate. Weak warming and candidate
warming are diagnostic only; opened taker paper lifecycle records require
`breakout_ready` warming, visible NO ask depth for the simulated size, and
positive net entry EV. The taker and maker max-entry settings are paper
qualification caps only; they do not create execution intents. The default paper
caps are 0.80 for taker entries and 0.70 for maker entries. Qualified taker paper
entries are written to
`execution/pre_breakout_paper_journal.jsonl` as `opened` lifecycle records.
Maker entries remain quote diagnostics unless a real fill source is added; they
are not written as opened lifecycle positions. A paper NO entry is settled as
won immediately when the latest official observed high breaks above the target
bucket upper bound. Entries that have not broken out remain open until a
finalized official observation can settle the final outcome. Settled records
include the observed bucket, payout, and per-share and total simulated PnL.
Paper taker entries are deduplicated by event, NO token, and channel.

When `POLYMARKET_TEMPERATURE_PRE_BREAKOUT_ORDER_SHARES` is configured, qualified
pre-breakout taker signals also become live-capable `buy_no` entry intents with
`entry_source=pre_breakout`. The default env value is 5 shares. Live submission
uses an immediate-or-cancel taker path and rechecks visible NO ask depth before
submitting. Live pre-breakout also requires `breakout_ready` warming, applies a
late-window official-forecast-headroom veto, and does not re-enter the same
token after a finalized non-breakout paper loss. Maker quotes remain diagnostics
only.

The previous next-day re-anchor controls have been removed from the runtime and no longer belong in the active contract.

## Active Sizing Controls

- `POLYMARKET_TEMPERATURE_ORDER_SHARES`
- `POLYMARKET_TEMPERATURE_BREAKOUT_ORDER_SHARES`
- `POLYMARKET_TEMPERATURE_PULLBACK_ORDER_SHARES`
- `POLYMARKET_TEMPERATURE_PRE_BREAKOUT_ORDER_SHARES`

These are the only controls that currently determine entry size. Ordinary
`buy_no`, breakout `buy_no`, pullback `buy_no`, and pre-breakout `buy_no` each
use their configured fixed share count directly. City-based and ordinary
price-band position multipliers are no longer part of the active runtime
contract.

## Compatibility Risk Fields

The runtime still parses the following fields:

- `POLYMARKET_TEMPERATURE_MAX_ORDER_NOTIONAL_USD`
- `POLYMARKET_TEMPERATURE_MAX_BUCKET_NOTIONAL_USD`
- `POLYMARKET_TEMPERATURE_MAX_EVENT_NOTIONAL_USD`
- `POLYMARKET_TEMPERATURE_MAX_CITY_DAY_NOTIONAL_USD`
- `POLYMARKET_TEMPERATURE_MAX_GLOBAL_NOTIONAL_USD`
- `POLYMARKET_TEMPERATURE_MAX_BUCKETS_PER_EVENT`
- `POLYMARKET_TEMPERATURE_DAILY_LOSS_LIMIT_USD`
- `POLYMARKET_TEMPERATURE_MAX_POSITION_AGE_T1_CYCLES`
- `POLYMARKET_TEMPERATURE_MAX_CONSECUTIVE_EXECUTION_FAILURES`

Today they are mostly compatibility / observability fields. The active entry path relies primarily on the share-count controls above.

## Runtime

- `POLYMARKET_TEMPERATURE_MODE`
- `POLYMARKET_TEMPERATURE_DECISION_LOG_JSONL`
  - when configured, the decision log also receives same-day high-anchor
    correction audit records. These records compare Wunderground anchors,
    primary provider highs, official observations, and METAR context, and record
    the unified protected-anchor buckets used to gate ordinary same-day `buy_no`
    candidates. They also include fixed guard reasons for provider-maximum
    upper-tail protection, Wunderground-vs-observed-high gap protection, and
    suppressive METAR blocking of latest-near-high upper-tail protection. When
    `buy_no` is enabled and `buy_yes` is disabled, the runtime may fetch
    configured primary providers as anchor-protection sidecar data without
    making primary-provider quorum a live order dependency.
- `POLYMARKET_TEMPERATURE_OBSERVATION_AUDIT_JSONL`
  - optional JSONL path for official observation audit records. When set, each
    official observation fetch appends the Wunderground snapshot and any
    supplementary AviationWeather METAR metadata used by the runtime.
  - the configured path is treated as a base filename. Runtime writes daily
    shards as `<stem>.<YYYY-MM-DD><suffix>` and keeps only the current UTC day
    plus the previous six UTC days. Older daily shards are deleted during audit
    writes; a legacy unsharded file at the configured path is deleted once its
    file mtime falls outside the same seven-day window.
- `POLYMARKET_TEMPERATURE_SNAPSHOT_DIR`
- `POLYMARKET_TEMPERATURE_REPLAY_DATASET_DIR`
- `POLYMARKET_TEMPERATURE_KILL_SWITCH_FILE`

## Utility Watchers

- `POLYMARKET_USER_WATCH_ADDRESS`
  - standalone user-trade watcher target address; does not alter the temperature runtime.
- `POLYMARKET_USER_WATCH_POLL_INTERVAL_SECONDS`
  - polling interval for the standalone watcher.
- `POLYMARKET_USER_WATCH_TRADES_LIMIT`
  - recent trade window fetched from Data API on each poll.
- `POLYMARKET_USER_WATCH_STATE_JSON`
  - local watcher dedupe state file used across restarts.
