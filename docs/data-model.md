# Data Model

## Core Objects

See also:

- `schema-contract.md`
- `state-machines.md`

## `TemperatureMarketEvent`

- `market_event_id`
- `city_key`
- `display_name`
- `timezone`
- `target_date`
- `event_id`
- `event_slug`
- `metric`
- `resolution_source`
- `state`
- `buckets[]`

## `TemperatureBucketMarket`

- `bucket_market_id`
- `token_id`
- `condition_id`
- `raw_label`
- `bucket_label`
- `bucket_shape`
- `lower_bound_c`
- `upper_bound_c`
- `best_bid`
- `best_ask`
- `tick_size`
- `min_order_size`
- `active`

## `ForecastSnapshot`

- `forecast_snapshot_id`
- `city_key`
- `target_date`
- `providers[]`
- `built_at`
- `freshness_ok`
- `provider_disagreement_score`

## `ProviderForecast`

- `provider_forecast_id`
- `provider_id`
- `provider_kind`
- `provider_name`
- `status`
- `provider_timestamp`
- `fetched_at`
- `high_c`
- `hourly_points[]`
- `metadata`

## `TemperatureDistribution`

- `distribution_id`
- `city_key`
- `target_date`
- `probabilities_by_temp_c`
- `support_min_c`
- `support_max_c`
- `generated_at`

## `BucketFairValue`

- `pricing_id`
- `token_id`
- `bucket_probability`
- `fair_value`
- `entry_price_target`
- `exit_price_target`
- `ev_net_entry`
- `ev_net_exit`
- `explanation`

## `TradeCandidate`

- `candidate_id`
- `city_key`
- `target_date`
- `token_id`
- `side`
- `fair_value`
- `market_price`
- `edge`
- `ev_net`
- `forecast_snapshot_id`
- `risk_status`
- `decision_reason`

## `ExecutionIntent`

- `intent_id`
- `action`
- `token_id`
- `side`
- `candidate_id`
- `position_id`
- `order_id`
- `price`
- `size`
- `maker_only`
- `reason`
- `created_at`

## `PositionThesis`

- `position_id`
- `token_id`
- `entry_fair_value`
- `latest_fair_value`
- `entry_distribution_id`
- `latest_distribution_id`
- `entry_price`
- `current_price`
- `open_size`
- `exit_required`

## `DecisionLogRecord`

- `run_id`
- `entity_type`
- `entity_id`
- `city_key`
- `target_date`
- `token_id`
- `decision_type`
- `inputs_hash`
- `decision_payload`
- `created_at`

## Data Modeling Rules

- All internal temperature values are Celsius.
- Timestamps are stored as UTC.
- Raw external payloads are never used directly by business logic.
- Every executable trade decision must be reproducible from logged inputs.
- Every persisted object must carry a stable identifier so logs, replay data, and runtime state can be joined without ambiguity.
- State-bearing objects must store their lifecycle state as defined in `state-machines.md`.
- Serialized open-ended bounds use `null`, not string or numeric sentinels.
