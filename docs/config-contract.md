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
- `POLYMARKET_TEMPERATURE_LOCAL_START_TIME`
  - local activation time used by the runtime.
- `POLYMARKET_TEMPERATURE_CITY_ENTRY_HOUR_MAP_JSON`
  - optional JSON object keyed by city name / city_key; overrides the global same-day local entry gate for matching cities.

## Forecast

- `POLYMARKET_TEMPERATURE_FORECAST_PROVIDERS`
  - active for `buy_yes` ensemble analysis and alpha features; a buy-no-only
    runtime with `POLYMARKET_TEMPERATURE_BUY_YES=false` builds official-only
    snapshots instead of requiring these primary providers.
- `POLYMARKET_TEMPERATURE_FORECAST_MIN_QUORUM`
- `POLYMARKET_TEMPERATURE_FORECAST_SOFT_STALENESS_MINUTES`
- `POLYMARKET_TEMPERATURE_FORECAST_MAX_STALENESS_MINUTES`
- `POLYMARKET_TEMPERATURE_FORECAST_MAX_DISAGREEMENT_C`
- `POLYMARKET_TEMPERATURE_SUPPLEMENTARY_OBSERVATION_SOURCES`
  - optional CSV; currently supports `aviationweather`.
  - when enabled, Wunderground official observation snapshots include
    supplementary AviationWeather METAR observations with raw reports and cloud
    layers for audit/replay and observed-bucket stop-loss confirmation.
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
opens it no earlier than the configured start time and, when Wunderground
official forecast peak metadata is available, no earlier than predicted peak
time plus the confirmation minutes. Without a usable official peak, it falls
back to the fallback local time. If the official forecast still points above the
observed bucket, the runtime treats an exact observed hit as possible
warming-through until the observed high has stalled for the confirmation window;
clear cloud signals extend that wait and blocked cloud / rain / fog signals
shorten it.

The previous next-day re-anchor controls have been removed from the runtime and no longer belong in the active contract.

## Active Sizing Controls

- `POLYMARKET_TEMPERATURE_ORDER_SHARES`
- `POLYMARKET_TEMPERATURE_BREAKOUT_ORDER_SHARES`
- `POLYMARKET_TEMPERATURE_PULLBACK_ORDER_SHARES`
- `POLYMARKET_TEMPERATURE_CITY_HIGH_ACCURACY_CITIES`
- `POLYMARKET_TEMPERATURE_CITY_HIGH_ACCURACY_MULTIPLIER`
- `POLYMARKET_TEMPERATURE_CITY_CONSERVATIVE_CITIES`
- `POLYMARKET_TEMPERATURE_CITY_CONSERVATIVE_MULTIPLIER`
- `POLYMARKET_TEMPERATURE_CITY_HOT_BIAS_CITIES`
- `POLYMARKET_TEMPERATURE_CITY_COLD_BIAS_CITIES`
- `POLYMARKET_TEMPERATURE_ORDINARY_PRICE_BAND_LE_090_MULTIPLIER`
- `POLYMARKET_TEMPERATURE_ORDINARY_PRICE_BAND_LE_093_MULTIPLIER`
- `POLYMARKET_TEMPERATURE_ORDINARY_PRICE_BAND_LE_095_MULTIPLIER`
- `POLYMARKET_TEMPERATURE_ORDINARY_PRICE_BAND_LE_096_MULTIPLIER`

These are the controls that currently determine entry size.
The city multipliers and ordinary price-band multipliers only affect ordinary `buy_no`
entry sizing. They do not affect breakout sizing. The runtime applies the high-accuracy
multiplier to the configured city pool, the conservative multiplier to the configured
hot-bias city pool, and then applies the ordinary price-band multiplier based on the
proposed ordinary entry price. If the city lists are omitted, the runtime falls back to
the current built-in defaults.

The directional same-day protected-band controls are separate from sizing. The runtime
uses `POLYMARKET_TEMPERATURE_CITY_HOT_BIAS_CITIES` to shift the ordinary same-day
`buy_no` protected band up by `1°C`, and `POLYMARKET_TEMPERATURE_CITY_COLD_BIAS_CITIES`
to widen the lower side by `1°C`.
If either list is omitted, that directional protected-band adjustment stays disabled
for the missing side.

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
- `POLYMARKET_TEMPERATURE_OBSERVATION_AUDIT_JSONL`
  - optional JSONL path for official observation audit records. When set, each
    official observation fetch appends the Wunderground snapshot and any
    supplementary AviationWeather METAR/cloud metadata without affecting trading.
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
