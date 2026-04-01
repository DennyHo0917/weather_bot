# Temperature Alpha Feature Schema

## Purpose

This document freezes the phase-1 online and offline feature schema for the temperature alpha layer.

It answers:

- which features are required,
- how each feature is derived,
- which features are optional,
- which features are forbidden from using future information.

## Schema Version

Phase-1 schema id:

- `temperature_alpha_features_v1`

Any runtime artifact must declare the exact schema version it expects.

## Feature Design Rules

- every feature must be derivable from normalized pre-resolution data,
- feature names must be stable and snake_case,
- units must be explicit,
- missing values must remain `null`, not fake defaults,
- the runtime must compute `feature_coverage_ratio`,
- derived features must be deterministic for identical normalized inputs.

## Aggregation Windows

All windowed feature aggregation must use the target city's local clock on the target date.

- whole-day window
  - local `00:00` through `23:59`
- morning window
  - local `06:00` through `11:59`
- afternoon window
  - local `12:00` through `17:59`
- daylight window
  - local sunrise through local sunset on the target date

If no normalized hourly points exist inside a required aggregation window, the windowed feature must be `null`.

Solar and daylight features are derived from city coordinates, target date, and timezone metadata. They must not depend on any post-resolution observation.

## Feature Groups

## 1. Identity Features

These are keys, not predictive signals.

- `city_key`
- `target_date`
- `market_event_id`
- `metric`
- `target_month`
- `target_week_of_year`
- `target_day_of_year`
- `timezone`

## 2. Baseline Ensemble Features

These describe the deterministic baseline before alpha correction.

- `mu_base_c`
  - mean temperature implied by the baseline distribution
- `sigma_base_c`
  - width parameter from the baseline estimate
- `support_min_c`
  - lower support bound of the baseline distribution
- `support_max_c`
  - upper support bound of the baseline distribution
- `provider_disagreement_c`
  - ensemble disagreement score
- `provider_count`
  - successful providers included in the primary ensemble
- `provider_family_count`
  - distinct model families represented
- `freshness_ok`
  - boolean encoded as `0/1`
- `degraded_freshness`
  - boolean encoded as `0/1`

## 3. Forecast Refresh Features

These describe forecast evolution before decision time.

- `forecast_age_minutes`
  - age of the newest usable forecast relative to decision time
- `time_to_resolution_minutes`
  - time until the market's resolved weather window is complete
- `refresh_count_6h`
  - number of usable ensemble refreshes in the last 6 hours
- `forecast_drift_1h_c`
  - `mu_base(now) - mu_base(now - 1h)` if available
- `forecast_drift_3h_c`
  - `mu_base(now) - mu_base(now - 3h)` if available
- `forecast_drift_abs_3h_c`
  - absolute 3h drift
- `hourly_implied_high_c`
  - max hourly forecast point for the target day
- `daily_hourly_gap_c`
  - `mu_base_c - hourly_implied_high_c`

## 4. Provider Structure Features

These describe relative composition, not weather itself.

- `weight_open_meteo`
- `weight_noaa_gfs`
- `weight_ecmwf`
- `weight_icon`
- `weight_tomorrow_io`
- `weight_openweather`
- `weight_accuweather`
- `provider_success_ratio`
  - successful enabled providers / enabled providers
- `provider_disabled_ratio`
  - disabled enabled providers / enabled providers

If a provider is not enabled, its weight feature may be `0`.

## 5. Meteorological Context Features

These are aggregated from normalized hourly/day-level forecasts for the same resolved day.

### Wind

- `wind_speed_avg`
- `wind_speed_max`
- `wind_gust_max`
- `wind_speed_morning_avg`
- `wind_speed_afternoon_avg`

### Humidity / Moisture

- `humidity_avg`
- `humidity_max`
- `humidity_morning_avg`
- `humidity_afternoon_avg`
- `dew_point_avg_c`
- `dew_point_max_c`

### Clouds / Precipitation

- `cloud_cover_avg`
- `cloud_cover_max`
- `cloud_cover_afternoon_avg`
- `precip_probability_max`
- `precip_probability_afternoon_max`
- `precip_amount_sum`

### Pressure / Thermal Shape

- `pressure_avg`
- `pressure_trend_3h`
- `diurnal_range_c`
- `hour_of_peak_temp`

### Solar / Daylight

- `sunrise_local_hour`
- `sunset_local_hour`
- `daylight_minutes`
- `sunrise_to_peak_minutes`
- `peak_to_sunset_minutes`

## 6. Market Structure Features

These are allowed only for scoring and uncertainty, not direct weather prediction.

- `bucket_count`
- `exact_bucket_count`
- `bounded_bucket_count`
- `open_bucket_count`
- `median_spread`
- `mean_spread`
- `min_tick_size`
- `best_event_liquidity_proxy`
- `has_open_tail_buckets`

## 7. Coverage / Quality Features

- `feature_coverage_ratio`
  - fraction of non-null required phase-1 predictive fields
- `critical_feature_missing`
  - `0/1`
- `city_month_sample_count`
  - historical sample count available for calibration
- `calibration_available`
  - `0/1`

## Required Phase-1 Predictive Features

These must be present for alpha to run in `alpha_active` mode:

- `mu_base_c`
- `sigma_base_c`
- `provider_disagreement_c`
- `provider_count`
- `time_to_resolution_minutes`
- `hourly_implied_high_c`
- `hour_of_peak_temp`
- `wind_speed_max`
- `humidity_avg`
- `dew_point_avg_c`
- `cloud_cover_avg`
- `precip_probability_max`
- `sunset_local_hour`
- `daylight_minutes`
- `feature_coverage_ratio`

If any of these are missing, alpha should fall back to `baseline_only` or `alpha_degraded`.

## Derived Formulas

### `mu_base_c`

Compute:

- `sum(temp_c * p(temp_c))`

using the baseline distribution only.

### `sigma_base_c`

Compute:

- square root of baseline variance from the same distribution.

### `diurnal_range_c`

Compute:

- `max(hourly_temp_c) - min(hourly_temp_c)` over the resolved day.

### `hour_of_peak_temp`

Compute:

- local hour of the maximum hourly forecast point for the target day,
- if multiple hours tie, use the earliest.

### Morning / Afternoon Aggregates

Compute:

- morning averages over local `06:00-11:59`
- afternoon averages over local `12:00-17:59`
- use arithmetic mean for average features
- use window maximum for max features
- if the window is empty, store `null`

This applies to:

- `wind_speed_morning_avg`
- `wind_speed_afternoon_avg`
- `humidity_morning_avg`
- `humidity_afternoon_avg`
- `cloud_cover_afternoon_avg`
- `precip_probability_afternoon_max`

### `sunrise_local_hour`

Compute:

- the decimal local hour of sunrise on the target date using city coordinates and timezone metadata.

Example:

- `06.50` means approximately `06:30` local time.

### `sunset_local_hour`

Compute:

- the decimal local hour of sunset on the target date using the same city/date astronomical lookup.

### `daylight_minutes`

Compute:

- minutes between local sunrise and local sunset on the target date.

### `sunrise_to_peak_minutes`

Compute:

- minutes from local sunrise to the earliest local hour associated with `hour_of_peak_temp`,
- store `null` when `hour_of_peak_temp` is unavailable.

### `peak_to_sunset_minutes`

Compute:

- minutes from the earliest local hour associated with `hour_of_peak_temp` to local sunset,
- negative values are allowed when the forecast peak is after sunset,
- store `null` when `hour_of_peak_temp` is unavailable.

### `feature_coverage_ratio`

Compute:

- `non_null_required_feature_count / total_required_feature_count`

using the required phase-1 predictive feature set.

## Forbidden Inputs

The following must never appear in the feature vector used for training or runtime scoring:

- actual resolved temperature
- settlement outcome
- redeemed proceeds
- any post-resolution observation
- any market move after the decision timestamp

## Serialization Rules

The serialized feature record should include:

- all raw feature fields,
- `schema_version`,
- `generated_at`,
- `source_distribution_id`,
- `source_forecast_snapshot_id`

Suggested JSONL payload shape:

```json
{
  "feature_vector_id": "fv:...",
  "schema_version": "temperature_alpha_features_v1",
  "city_key": "london",
  "target_date": "2026-04-01",
  "market_event_id": "event-1",
  "mu_base_c": "21.37",
  "sigma_base_c": "1.42",
  "provider_disagreement_c": "0.88",
  "feature_coverage_ratio": "0.92",
  "generated_at": "2026-04-01T02:00:00Z"
}
```

## Runtime Validation Rules

At runtime, feature extraction must fail closed to baseline-only when:

- `schema_version` is unknown,
- a required feature is malformed,
- a temperature field is not in Celsius,
- `feature_coverage_ratio` is below the configured threshold,
- decision time is after the market's valid pre-resolution window.

## Future Extensions

Phase-2 may add:

- solar radiation features,
- station altitude / inland-coastal flags,
- local climate normals,
- city-specific lagged actual observations if legally and operationally available before resolution.

Those additions require a schema version bump.
