# Schema Contract

## Purpose

This document upgrades the data model from an object list into a field-level implementation contract.

## Primitive Conventions

- `temperature_c`
  - decimal number in Celsius
- `probability`
  - decimal number in `[0, 1]`
- `money_usd`
  - decimal number in dollars
- `timestamp_utc`
  - RFC 3339 UTC string
- `date_local`
  - `YYYY-MM-DD` in market-local date semantics
- `enum`
  - case-sensitive string from a fixed list

## Open-Ended Bounds

For serialized schemas:

- `lower_bound_c = null` means open-ended low
- `upper_bound_c = null` means open-ended high

Logical probability math still treats these as `-inf` and `+inf`.

## `TemperatureMarketEvent`

- `market_event_id`
  - `string`
  - stable internal id for one normalized event
- `city_key`
  - `string`
  - normalized city identifier
- `display_name`
  - `string`
- `timezone`
  - IANA timezone string
- `target_date`
  - `date_local`
- `event_id`
  - `string`
  - external venue event id
- `event_slug`
  - `string`
- `metric`
  - `enum`
  - phase-1 allowed: `daily_high`
- `resolution_source`
  - `object`
  - station/source metadata required to audit settlement
- `state`
  - `enum`
  - as defined in `state-machines.md`
- `buckets`
  - `TemperatureBucketMarket[]`

## `TemperatureBucketMarket`

- `bucket_market_id`
  - `string`
- `token_id`
  - `string`
- `condition_id`
  - `string`
- `raw_label`
  - `string`
- `bucket_label`
  - `string`
- `bucket_shape`
  - `enum`
  - `exact`, `bounded`, `open_low`, `open_high`
- `lower_bound_c`
  - `temperature_c | null`
- `upper_bound_c`
  - `temperature_c | null`
- `best_bid`
  - `money_usd | null`
- `best_ask`
  - `money_usd | null`
- `tick_size`
  - `money_usd`
- `min_order_size`
  - decimal shares
- `active`
  - `bool`

Invariants:

- exact bucket: `lower_bound_c == upper_bound_c`
- bounded bucket: both bounds present and `lower_bound_c < upper_bound_c`
- open-low bucket: `lower_bound_c == null`
- open-high bucket: `upper_bound_c == null`

## `ForecastSnapshot`

- `forecast_snapshot_id`
  - `string`
- `city_key`
  - `string`
- `target_date`
  - `date_local`
- `providers`
  - `ProviderForecast[]`
- `built_at`
  - `timestamp_utc`
- `freshness_ok`
  - `bool`
- `provider_disagreement_score`
  - `temperature_c`

## `ProviderForecast`

- `provider_forecast_id`
  - `string`
- `provider_id`
  - `string`
- `provider_kind`
  - `enum`
  - `primary`, `reference_surface`, `historical_calibration`
- `provider_name`
  - `string`
- `status`
  - `enum`
  - `success`, `stale`, `failed`, `disabled`
- `provider_timestamp`
  - `timestamp_utc | null`
- `fetched_at`
  - `timestamp_utc`
- `high_c`
  - `temperature_c | null`
- `hourly_points`
  - array of `{ts_utc: timestamp_utc, temp_c: temperature_c}`
- `metadata`
  - JSON object

`metadata` rules:

- adapter-specific keys are allowed,
- business logic may only depend on documented keys:
  - `model_family`
  - `source_trace`
  - `raw_units`
  - `city_query`

## `TemperatureDistribution`

- `distribution_id`
  - `string`
- `city_key`
  - `string`
- `target_date`
  - `date_local`
- `probabilities_by_temp_c`
  - map of `int -> probability`
- `support_min_c`
  - integer Celsius
- `support_max_c`
  - integer Celsius
- `generated_at`
  - `timestamp_utc`

Invariants:

- all keys are integers,
- all probabilities are non-negative,
- the probability sum must equal `1.0 +/- 1e-6`,
- no keys may exist outside `[support_min_c, support_max_c]`.

## `BucketFairValue`

- `pricing_id`
  - `string`
- `token_id`
  - `string`
- `bucket_probability`
  - `probability`
- `fair_value`
  - `money_usd`
- `entry_price_target`
  - `money_usd`
- `exit_price_target`
  - `money_usd`
- `ev_net_entry`
  - `money_usd`
- `ev_net_exit`
  - `money_usd`
- `explanation`
  - object with required keys:
    - `provider_ids`
    - `fee_cost`
    - `fill_penalty`
    - `stale_penalty`
    - `formula_version`

## `TradeCandidate`

- `candidate_id`
  - `string`
- `city_key`
  - `string`
- `target_date`
  - `date_local`
- `token_id`
  - `string`
- `side`
  - `enum`
  - phase-1 allowed: `buy_yes`
- `fair_value`
  - `money_usd`
- `market_price`
  - `money_usd`
- `edge`
  - `money_usd`
- `ev_net`
  - `money_usd`
- `forecast_snapshot_id`
  - `string`
- `risk_status`
  - `enum`
  - `pending`, `approved`, `rejected`
- `decision_reason`
  - `string`

## `ExecutionIntent`

- `intent_id`
  - `string`
- `action`
  - `enum`
  - `create`, `cancel`, `replace`, `exit`, `hold`
- `token_id`
  - `string`
- `side`
  - `enum | null`
  - `BUY`, `SELL`
- `candidate_id`
  - `string | null`
- `position_id`
  - `string | null`
- `order_id`
  - `string | null`
- `price`
  - `money_usd | null`
- `size`
  - decimal shares
- `maker_only`
  - `bool`
- `reason`
  - `string`
- `created_at`
  - `timestamp_utc`

Invariants:

- every intent must reference at least one of `candidate_id`, `position_id`, or `order_id`,
- `create` intents require `candidate_id`,
- `replace` and `cancel` intents require `order_id`,
- `exit` intents require `position_id`,
- `create`, `replace`, and `exit` intents require `side`, tradable `price`, and positive `size`.

## `PositionThesis`

- `position_id`
  - `string`
- `token_id`
  - `string`
- `entry_fair_value`
  - `money_usd`
- `latest_fair_value`
  - `money_usd`
- `entry_distribution_id`
  - `string`
- `latest_distribution_id`
  - `string`
- `entry_price`
  - `money_usd`
- `current_price`
  - `money_usd | null`
- `open_size`
  - decimal shares
- `exit_required`
  - `bool`

## `DecisionLogRecord`

- `run_id`
  - `string`
- `entity_type`
  - `enum`
  - `market`, `forecast`, `pricing`, `candidate`, `order`, `position`, `reconciliation`
- `entity_id`
  - `string`
- `city_key`
  - `string | null`
- `target_date`
  - `date_local | null`
- `token_id`
  - `string | null`
- `decision_type`
  - `string`
- `inputs_hash`
  - `string`
- `decision_payload`
  - object with required keys:
    - `inputs`
    - `outputs`
    - `reasons`
    - `state_before`
    - `state_after`
- `created_at`
  - `timestamp_utc`

## Serialization Rules

- persisted decimals must not use binary float formatting,
- enum values are lowercase snake_case,
- arrays preserve source order unless the contract says otherwise,
- missing optional values use `null`, not sentinel strings.
