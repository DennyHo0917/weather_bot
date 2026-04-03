# Config Contract

## Purpose

This document defines which runtime parameters belong in `.env`, how they are named, and what constraints they must satisfy.

## Naming Rule

- existing venue and credential settings continue to use the current `APP_*` and `POLYMARKET_*` names,
- new temperature-strategy settings should use the `POLYMARKET_TEMPERATURE_*` prefix,
- old weather-strategy knobs stay for legacy runs only and must not control the rewrite.

## Configuration Groups

## 1. Existing Shared Settings To Reuse

These remain the canonical source for shared infrastructure:

- `APP_ENV`
- `APP_LOG_LEVEL`
- `APP_LOG_STDOUT`
- `APP_LOG_FILE`
- `APP_ERROR_LOG_FILE`
- `APP_LOG_MAX_BYTES`
- `APP_LOG_BACKUP_COUNT`
- `POLYMARKET_CHAIN_ID`
- `POLYMARKET_GAMMA_HOST`
- `POLYMARKET_CLOB_HOST`
- `POLYMARKET_DATA_API_HOST`
- `POLYMARKET_RELAYER_HOST`
- signer and API credential variables
- optional weather-provider credential variables:
  - `POLYMARKET_TOMORROW_API_KEY`
  - `POLYMARKET_OPENWEATHER_API_KEY`
  - `POLYMARKET_ACCUWEATHER_API_KEY`
  - `POLYMARKET_NOAA_CDO_API_TOKEN`

## 2. Required Temperature Strategy Settings

### Universe

- `POLYMARKET_TEMPERATURE_TARGET_CITIES`
  - CSV
  - optional
  - compatibility whitelist for narrowing the discovered universe during testing
  - deduplicated case-insensitively

- `POLYMARKET_TEMPERATURE_GLOBAL_TOP_K_BUCKETS`
  - integer
  - required in `paper` and `live`
  - minimum `1`
  - limits how many globally ranked buckets may enter fresh risk/execution on one cycle

- `POLYMARKET_TEMPERATURE_EVENT_METRIC`
  - enum
  - initial allowed value: `daily_high`
  - future values require explicit resolver support

### Schedule

- `POLYMARKET_TEMPERATURE_LOCAL_START_TIME`
  - `HH` or `HH:MM`
  - city-local activation time

- `POLYMARKET_TEMPERATURE_T1_SECONDS`
  - integer
  - `>= 30`
  - periodic order/position reevaluation interval

- `POLYMARKET_TEMPERATURE_MAX_QUOTE_AGE_SECONDS`
  - integer
  - `> POLYMARKET_TEMPERATURE_T1_SECONDS`
  - hard age limit before a resting quote must be canceled or refreshed

### Forecast

- `POLYMARKET_TEMPERATURE_FORECAST_PROVIDERS`
  - CSV
  - enabled provider ids
  - phase-1 default:
    - `open_meteo,noaa_gfs,icon`

- `POLYMARKET_TEMPERATURE_FORECAST_MIN_QUORUM`
  - integer
  - minimum successful providers required for pricing
  - phase-1 default: `3`

- `POLYMARKET_TEMPERATURE_FORECAST_MAX_STALENESS_MINUTES`
  - integer
  - maximum age from provider timestamp to pricing time
  - phase-1 default: `180`

- `POLYMARKET_TEMPERATURE_FORECAST_SOFT_STALENESS_MINUTES`
  - integer
  - lower threshold where degraded freshness penalty begins
  - phase-1 default: `90`

- `POLYMARKET_TEMPERATURE_FORECAST_MAX_DISAGREEMENT_C`
  - decimal
  - maximum allowed ensemble disagreement before new entries are blocked
  - phase-1 default: `2.5`

- `POLYMARKET_TEMPERATURE_CALIBRATION_TABLE_JSON`
  - optional path
  - if present, loads deterministic city/month bias and sigma adjustments
  - if absent, runtime falls back to zero bias and unit sigma multiplier

### Pricing

- `POLYMARKET_TEMPERATURE_ENTRY_EV_THRESHOLD`
  - decimal dollars per share
  - must be positive
  - phase-1 default: `0.04`

- `POLYMARKET_TEMPERATURE_EXIT_EV_THRESHOLD`
  - decimal dollars per share
  - may be zero or positive
  - phase-1 default: `0.02`

- `POLYMARKET_TEMPERATURE_FILL_PENALTY`
  - decimal dollars per share
  - conservative execution penalty used in EV
  - phase-1 default: `0.01`

- `POLYMARKET_TEMPERATURE_STALE_DATA_PENALTY`
  - decimal dollars per share
  - additional EV discount for borderline freshness
  - phase-1 default: `0.02`

### Execution

- `POLYMARKET_TEMPERATURE_MAKER_TICK_IMPROVEMENT`
  - integer
  - minimum `0`
  - phase-1 default: `1`

- `POLYMARKET_TEMPERATURE_ENTRY_BUFFER_TICKS`
  - integer
  - extra safety buffer deducted from the economic ceiling
  - phase-1 default: `0`

- `POLYMARKET_TEMPERATURE_EXIT_BUFFER_TICKS`
  - integer
  - extra safety buffer added to the economic floor
  - phase-1 default: `1`

- `POLYMARKET_TEMPERATURE_MAX_REPRICES_PER_ORDER`
  - integer
  - maximum passive raises or lowers for one order lifecycle
  - phase-1 default: `3`

- `POLYMARKET_TEMPERATURE_REPRICE_STEP_TICKS`
  - integer
  - how many ticks a quote may move on one `t1`
  - phase-1 default: `1`

- `POLYMARKET_TEMPERATURE_MIN_QUOTE_LIFETIME_SECONDS`
  - integer
  - quote must rest at least this long before routine repricing
  - phase-1 default: `90`

- `POLYMARKET_TEMPERATURE_MIN_LIFECYCLE_T1_CYCLES`
  - integer
  - minimum remaining cycles before resolution required for new entries
  - phase-1 default: `3`

- `POLYMARKET_TEMPERATURE_MAX_UNFILLED_CHURN_PER_EVENT`
  - integer
  - kill-switch input for excessive cancel/reprice loops
  - phase-1 default: `8`

- `POLYMARKET_TEMPERATURE_NEXT_DAY_SHIFT_THRESHOLD_C`
  - integer
  - minimum persistent forecast-center drift, in Celsius, required before next-day `buy_no` may re-anchor
  - phase-1 default: `2`

- `POLYMARKET_TEMPERATURE_NEXT_DAY_SHIFT_THRESHOLD_F`
  - integer
  - minimum persistent forecast-center drift, in Fahrenheit, required before next-day `buy_no` may re-anchor
  - phase-1 default: `3`

- `POLYMARKET_TEMPERATURE_NEXT_DAY_SHIFT_CONFIRMATIONS`
  - integer
  - how many consecutive forecast refreshes must confirm the new center before next-day `buy_no` cancels old resting orders and switches thesis
  - phase-1 default: `2`

- `POLYMARKET_TEMPERATURE_NEXT_DAY_SHIFT_MIN_HOURS_BEFORE_TARGET_DAY`
  - integer
  - minimum remaining hours before the target city's local day starts; below this window the system keeps the old next-day anchor instead of re-anchoring
  - phase-1 default: `2`

### Risk

- `POLYMARKET_TEMPERATURE_MAX_ORDER_NOTIONAL_USD`
  - decimal
  - phase-1 default: `20`

- `POLYMARKET_TEMPERATURE_MAX_BUCKET_NOTIONAL_USD`
  - decimal
  - phase-1 default: `40`

- `POLYMARKET_TEMPERATURE_MAX_EVENT_NOTIONAL_USD`
  - decimal
  - phase-1 default: `60`

- `POLYMARKET_TEMPERATURE_MAX_CITY_DAY_NOTIONAL_USD`
  - decimal
  - phase-1 default: `60`

- `POLYMARKET_TEMPERATURE_MAX_GLOBAL_NOTIONAL_USD`
  - decimal
  - phase-1 default: `120`

- `POLYMARKET_TEMPERATURE_MAX_BUCKETS_PER_EVENT`
  - integer
  - phase-1 default: `2`

- `POLYMARKET_TEMPERATURE_DAILY_LOSS_LIMIT_USD`
  - decimal
  - phase-1 default: `30`

- `POLYMARKET_TEMPERATURE_MAX_POSITION_AGE_T1_CYCLES`
  - integer
  - forced reduction review threshold for aged inventory
  - phase-1 default: `8`

- `POLYMARKET_TEMPERATURE_MAX_CONSECUTIVE_EXECUTION_FAILURES`
  - integer
  - kill-switch threshold
  - phase-1 default: `3`

### Runtime And Persistence

- `POLYMARKET_TEMPERATURE_MODE`
  - enum
  - `backtest`, `replay`, `paper`, `live`

- `POLYMARKET_TEMPERATURE_DECISION_LOG_JSONL`
  - path

- `POLYMARKET_TEMPERATURE_SNAPSHOT_DIR`
  - path

- `POLYMARKET_TEMPERATURE_REPLAY_DATASET_DIR`
  - path

- `POLYMARKET_TEMPERATURE_KILL_SWITCH_FILE`
  - optional path

## 3. Future Alpha Settings

These are not implemented yet, but they are the intended config contract for the next modeling layer.

- `POLYMARKET_TEMPERATURE_ALPHA_ENABLED`
  - boolean
  - enables the alpha correction layer above the deterministic baseline

- `POLYMARKET_TEMPERATURE_ALPHA_MANIFEST_JSON`
  - path
  - points to `model_manifest.json` under the alpha artifact root

- `POLYMARKET_TEMPERATURE_ALPHA_MIN_FEATURE_COVERAGE`
  - probability
  - if runtime feature coverage drops below this threshold, alpha falls back to baseline-only

- `POLYMARKET_TEMPERATURE_ALPHA_MIN_CONFIDENCE_SCORE`
  - probability
  - if confidence drops below this threshold, alpha ranking should be suppressed or degraded

- `POLYMARKET_TEMPERATURE_ALPHA_FORCE_BASELINE_ONLY`
  - boolean
  - operator override that disables alpha while keeping artifact loading and audits visible

## Validation Rules

- invalid config fails fast before any trading loop begins,
- all decimals must parse cleanly into the internal money type,
- configured city filters must resolve to known city metadata,
- provider ids must map to known adapters,
- `POLYMARKET_TEMPERATURE_FORECAST_MIN_QUORUM` must be less than or equal to the enabled primary provider count, not merely the raw provider count,
- `live` mode requires explicit paths for decision logs and snapshot storage,
- credential-gated providers may be configured without keys, but they will emit explicit `disabled` provider records until credentials are supplied.
- future alpha config must fail closed to baseline-only, never to unvalidated alpha behavior.

## Compatibility Plan

The rewrite may initially read legacy settings for backward compatibility, but the target steady state is:

- shared infra from existing `APP_*` and `POLYMARKET_*`,
- strategy behavior from `POLYMARKET_TEMPERATURE_*` only.

## Phase-1 Default Profile

These defaults are intended to unblock implementation and provide a conservative first operating profile:

- `POLYMARKET_TEMPERATURE_T1_SECONDS=180`
- `POLYMARKET_TEMPERATURE_MAX_QUOTE_AGE_SECONDS=900`
- `POLYMARKET_TEMPERATURE_FORECAST_PROVIDERS=open_meteo,noaa_gfs,icon`
- `POLYMARKET_TEMPERATURE_FORECAST_MIN_QUORUM=3`
- `POLYMARKET_TEMPERATURE_FORECAST_SOFT_STALENESS_MINUTES=90`
- `POLYMARKET_TEMPERATURE_FORECAST_MAX_STALENESS_MINUTES=180`
- `POLYMARKET_TEMPERATURE_FORECAST_MAX_DISAGREEMENT_C=2.5`
- `POLYMARKET_TEMPERATURE_ENTRY_EV_THRESHOLD=0.04`
- `POLYMARKET_TEMPERATURE_EXIT_EV_THRESHOLD=0.02`
- `POLYMARKET_TEMPERATURE_FILL_PENALTY=0.01`
- `POLYMARKET_TEMPERATURE_STALE_DATA_PENALTY=0.02`
- `POLYMARKET_TEMPERATURE_MAKER_TICK_IMPROVEMENT=1`
- `POLYMARKET_TEMPERATURE_ENTRY_BUFFER_TICKS=0`
- `POLYMARKET_TEMPERATURE_EXIT_BUFFER_TICKS=1`
- `POLYMARKET_TEMPERATURE_MAX_REPRICES_PER_ORDER=3`
- `POLYMARKET_TEMPERATURE_REPRICE_STEP_TICKS=1`
- `POLYMARKET_TEMPERATURE_MIN_QUOTE_LIFETIME_SECONDS=90`
- `POLYMARKET_TEMPERATURE_MIN_LIFECYCLE_T1_CYCLES=3`
- `POLYMARKET_TEMPERATURE_MAX_UNFILLED_CHURN_PER_EVENT=8`
- `POLYMARKET_TEMPERATURE_MAX_ORDER_NOTIONAL_USD=20`
- `POLYMARKET_TEMPERATURE_MAX_BUCKET_NOTIONAL_USD=40`
- `POLYMARKET_TEMPERATURE_MAX_EVENT_NOTIONAL_USD=60`
- `POLYMARKET_TEMPERATURE_MAX_CITY_DAY_NOTIONAL_USD=60`
- `POLYMARKET_TEMPERATURE_MAX_GLOBAL_NOTIONAL_USD=120`
- `POLYMARKET_TEMPERATURE_MAX_BUCKETS_PER_EVENT=2`
- `POLYMARKET_TEMPERATURE_DAILY_LOSS_LIMIT_USD=30`
- `POLYMARKET_TEMPERATURE_MAX_POSITION_AGE_T1_CYCLES=8`
- `POLYMARKET_TEMPERATURE_MAX_CONSECUTIVE_EXECUTION_FAILURES=3`
