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

## `TemperatureFeatureVector`

- `feature_vector_id`
  - `string`
- `schema_version`
  - `string`
- `city_key`
  - `string`
- `target_date`
  - `date_local`
- `market_event_id`
  - `string`
- `metric`
  - `enum`
  - phase-1 expected: `daily_high`
- `timezone`
  - IANA timezone string
- `generated_at`
  - `timestamp_utc`
- `source_distribution_id`
  - `string`
- `source_forecast_snapshot_id`
  - `string`
- `mu_base_c`
  - `temperature_c`
- `sigma_base_c`
  - positive decimal Celsius
- `support_min_c`
  - integer Celsius
- `support_max_c`
  - integer Celsius
- `provider_disagreement_c`
  - `temperature_c`
- `provider_count`
  - integer
- `provider_family_count`
  - integer
- `freshness_ok`
  - `0 | 1`
- `degraded_freshness`
  - `0 | 1`
- `forecast_age_minutes`
  - integer
- `time_to_resolution_minutes`
  - integer
- `refresh_count_6h`
  - integer
- `forecast_drift_1h_c`
  - `temperature_c | null`
- `forecast_drift_3h_c`
  - `temperature_c | null`
- `forecast_drift_abs_3h_c`
  - `temperature_c | null`
- `hourly_implied_high_c`
  - `temperature_c | null`
- `daily_hourly_gap_c`
  - `temperature_c | null`
- `wind_speed_avg`
  - decimal weather-unit value or `null`
- `wind_speed_max`
  - decimal weather-unit value or `null`
- `wind_gust_max`
  - decimal weather-unit value or `null`
- `wind_speed_morning_avg`
  - decimal weather-unit value or `null`
- `wind_speed_afternoon_avg`
  - decimal weather-unit value or `null`
- `humidity_avg`
  - decimal percent or `null`
- `humidity_max`
  - decimal percent or `null`
- `humidity_morning_avg`
  - decimal percent or `null`
- `humidity_afternoon_avg`
  - decimal percent or `null`
- `dew_point_avg_c`
  - `temperature_c | null`
- `dew_point_max_c`
  - `temperature_c | null`
- `cloud_cover_avg`
  - decimal percent or `null`
- `cloud_cover_max`
  - decimal percent or `null`
- `cloud_cover_afternoon_avg`
  - decimal percent or `null`
- `precip_probability_max`
  - `probability | null`
- `precip_probability_afternoon_max`
  - `probability | null`
- `precip_amount_sum`
  - decimal precipitation amount or `null`
- `pressure_avg`
  - decimal pressure value or `null`
- `pressure_trend_3h`
  - decimal pressure delta or `null`
- `diurnal_range_c`
  - `temperature_c | null`
- `hour_of_peak_temp`
  - integer `0..23` or `null`
- `sunrise_local_hour`
  - decimal local hour or `null`
- `sunset_local_hour`
  - decimal local hour or `null`
- `daylight_minutes`
  - integer minutes or `null`
- `sunrise_to_peak_minutes`
  - integer minutes or `null`
- `peak_to_sunset_minutes`
  - integer minutes or `null`
- `feature_coverage_ratio`
  - `probability`
- `feature_flags`
  - `string[]`

Invariants:

- `schema_version` must equal the runtime feature schema id declared by the active alpha artifact
- `sigma_base_c > 0`
- `provider_count >= 1`
- `provider_family_count >= 1`
- `feature_coverage_ratio` must be in `[0, 1]`
- features must be derived only from pre-resolution information

## `ResidualCorrectionOutput`

- `correction_id`
  - `string`
- `market_event_id`
  - `string`
- `feature_vector_id`
  - `string`
- `model_version`
  - `string`
- `delta_mu`
  - `temperature_c`
- `reason_codes`
  - `string[]`
- `generated_at`
  - `timestamp_utc`

## `UncertaintyAdjustmentOutput`

- `adjustment_id`
  - `string`
- `market_event_id`
  - `string`
- `feature_vector_id`
  - `string`
- `model_version`
  - `string`
- `sigma_multiplier`
  - positive decimal
- `confidence_score`
  - `probability`
- `coverage_penalty`
  - `probability`
- `disagreement_penalty`
  - `probability`
- `generated_at`
  - `timestamp_utc`

Invariants:

- `sigma_multiplier > 0`
- `confidence_score`, `coverage_penalty`, and `disagreement_penalty` must be in `[0, 1]`

## `CorrectedTemperatureEstimate`

- `estimate_id`
  - `string`
- `market_event_id`
  - `string`
- `city_key`
  - `string`
- `target_date`
  - `date_local`
- `feature_vector_id`
  - `string`
- `correction_id`
  - `string`
- `adjustment_id`
  - `string`
- `mu_base_c`
  - `temperature_c`
- `sigma_base_c`
  - positive decimal Celsius
- `delta_mu`
  - `temperature_c`
- `sigma_multiplier`
  - positive decimal
- `mu_corrected_c`
  - `temperature_c`
- `sigma_corrected_c`
  - positive decimal Celsius
- `confidence_score`
  - `probability`
- `generated_at`
  - `timestamp_utc`

Invariants:

- `mu_corrected_c = mu_base_c + delta_mu`
- `sigma_corrected_c = sigma_base_c * sigma_multiplier`
- `sigma_corrected_c > 0`

## `CorrectedTemperatureDistribution`

- `distribution_id`
  - `string`
- `market_event_id`
  - `string`
- `city_key`
  - `string`
- `target_date`
  - `date_local`
- `estimate_id`
  - `string`
- `baseline_distribution_id`
  - `string`
- `probabilities_by_temp_c`
  - map of `int -> probability`
- `support_min_c`
  - integer Celsius
- `support_max_c`
  - integer Celsius
- `generated_at`
  - `timestamp_utc`

Invariants:

- same invariants as `TemperatureDistribution`
- `baseline_distribution_id` must reference the baseline distribution used before alpha correction

## `TemperatureRun`

- `run_id`
  - `string`
- `mode`
  - `enum`
  - `backtest`, `replay`, `paper`, `live`
- `status`
  - `enum`
  - as defined in `state-machines.md`
- `active_city_keys`
  - `string[]`
- `started_at`
  - `timestamp_utc`
- `updated_at`
  - `timestamp_utc`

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

## `ScoredTemperatureOpportunity`

- `score_id`
  - `string`
- `market_event_id`
  - `string`
- `city_key`
  - `string`
- `target_date`
  - `date_local`
- `token_id`
  - `string`
- `estimate_id`
  - `string`
- `pricing_id`
  - `string`
- `bucket_probability`
  - `probability`
- `entry_ev_net`
  - `money_usd`
- `confidence_score`
  - `probability`
- `execution_score`
  - `probability`
- `final_score`
  - decimal
- `rank_within_event`
  - integer `>= 1`
- `global_rank`
  - integer `>= 1 | null`
- `suppression_reasons`
  - `string[]`
- `created_at`
  - `timestamp_utc`

Invariants:

- `confidence_score` and `execution_score` must be in `[0, 1]`
- `final_score` must be deterministic for identical inputs
- `global_rank` may be `null` before cross-event ranking is complete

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
  - current runtime values: `buy_yes`, `buy_no`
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

## `TemperatureOrder`

- `order_id`
  - `string`
- `token_id`
  - `string`
- `side`
  - `enum`
  - `BUY`, `SELL`
- `status`
  - `enum`
  - as defined in `state-machines.md`
- `intent_id`
  - `string | null`
- `candidate_id`
  - `string | null`
- `position_id`
  - `string | null`
- `pricing_id`
  - `string | null`
- `rationale`
  - `string | null`
- `price`
  - `money_usd`
- `original_size`
  - decimal shares
- `open_size`
  - decimal shares
- `repricing_count`
  - integer
- `created_at`
  - `timestamp_utc`
- `updated_at`
  - `timestamp_utc`

Invariants:

- every order must reference at least one of `candidate_id` or `position_id`,
- `open_size <= original_size`,
- `resting` and `partial_fill` orders must carry `pricing_id` and `rationale`.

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

## `OrderJournalRecord`

- `journal_id`
  - `string`
- `order_id`
  - `string`
- `token_id`
  - `string`
- `side`
  - `enum`
  - `BUY`, `SELL`
- `status`
  - `enum`
  - as defined in `state-machines.md`
- `intent_id`
  - `string | null`
- `candidate_id`
  - `string | null`
- `position_id`
  - `string | null`
- `pricing_id`
  - `string | null`
- `rationale`
  - `string | null`
- `price`
  - `money_usd`
- `original_size`
  - decimal shares
- `open_size`
  - decimal shares
- `repricing_count`
  - integer
- `trigger`
  - `string | null`
- `from_state`
  - `string | null`
- `to_state`
  - `string | null`
- `reason`
  - `string | null`
- `payload`
  - JSON object
- `created_at`
  - `timestamp_utc`

## `FillJournalRecord`

- `fill_id`
  - `string`
- `order_id`
  - `string`
- `token_id`
  - `string`
- `side`
  - `enum`
  - `BUY`, `SELL`
- `position_id`
  - `string | null`
- `fill_role`
  - `string`
- `price`
  - `money_usd`
- `size`
  - decimal shares
- `remaining_order_size`
  - decimal shares | null
- `resulting_position_size`
  - decimal shares | null
- `created_at`
  - `timestamp_utc`

## `ObservedPortfolioState`

- `open_order_ids`
  - `string[]`
- `position_sizes_by_token`
  - map of `token_id -> decimal shares`
- `generated_at`
  - `timestamp_utc`

## `PortfolioReconciliationSnapshot`

- `snapshot_id`
  - `string`
- `healthy`
  - `bool`
- `internal_open_order_ids`
  - `string[]`
- `observed_open_order_ids`
  - `string[]`
- `missing_order_ids`
  - `string[]`
- `unexpected_order_ids`
  - `string[]`
- `internal_position_sizes_by_token`
  - map of `token_id -> decimal shares`
- `observed_position_sizes_by_token`
  - map of `token_id -> decimal shares`
- `position_size_mismatches`
  - `PositionSizeMismatch[]`
- `orphaned_position_ids`
  - `string[]`
- `reopened_position_ids`
  - `string[]`
- `actions`
  - `string[]`
- `created_at`
  - `timestamp_utc`

## `PricingSnapshot`

- `snapshot_id`
  - `string`
- `market_event_id`
  - `string`
- `city_key`
  - `string`
- `target_date`
  - `date_local`
- `forecast_snapshot_id`
  - `string`
- `distribution_id`
  - `string`
- `fair_values`
  - `BucketFairValue[]`
- `created_at`
  - `timestamp_utc`

## `AlphaAuditRecord`

- `audit_id`
  - `string`
- `run_id`
  - `string`
- `market_event_id`
  - `string`
- `city_key`
  - `string`
- `target_date`
  - `date_local`
- `baseline_distribution_id`
  - `string`
- `corrected_distribution_id`
  - `string | null`
- `feature_vector_id`
  - `string | null`
- `estimate_id`
  - `string | null`
- `alpha_status`
  - `enum`
  - `disabled`, `baseline_only`, `alpha_active`, `alpha_degraded`
- `fallback_reason`
  - `string | null`
- `model_versions`
  - object
- `created_at`
  - `timestamp_utc`

## `CycleSummaryRecord`

- `summary_id`
  - `string`
- `run_id`
  - `string`
- `mode`
  - `enum`
  - `backtest`, `replay`, `paper`, `live`
- `city_key`
  - `string`
- `target_date`
  - `date_local`
- `market_event_id`
  - `string`
- `forecast_snapshot_id`
  - `string`
- `distribution_id`
  - `string`
- `fair_value_count`
  - integer
- `candidate_count`
  - integer
- `risk_approved_count`
  - integer
- `intent_count`
  - integer
- `planned_candidate_ids`
  - `string[]`
- `expired_candidate_ids`
  - `string[]`
- `alpha_status`
  - `string | null`
- `baseline_distribution_id`
  - `string | null`
- `corrected_distribution_id`
  - `string | null`
- `top_scored_token_ids`
  - `string[]`
- `created_at`
  - `timestamp_utc`

## `DecisionLogRecord`

- `run_id`
  - `string`
- `entity_type`
  - `enum`
  - `market`, `forecast`, `pricing`, `candidate`, `order`, `position`, `reconciliation`, `alpha_feature`, `alpha_estimate`, `alpha_score`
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
