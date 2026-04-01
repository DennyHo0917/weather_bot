# Temperature Alpha Training

## Purpose

This document defines the offline research and training loop for the temperature alpha layer.

It answers:

- how labels are constructed,
- how features are generated,
- how models are trained and validated,
- how runtime artifacts are produced.

## Training Objective

The alpha layer should improve:

- bucket probability calibration,
- replay/backtest net EV realization,
- ranking quality across the market universe.

It should not optimize only:

- top-1 temperature hit rate,
- raw MAE on point forecasts,
- per-provider forecast error in isolation.

## Label Strategy

The preferred label is not the raw temperature directly.

For each resolved event:

- `T_actual`: resolved actual daily-high temperature
- `mu_base`: baseline ensemble mean
- `sigma_base`: baseline ensemble width

Construct labels:

- `delta_mu_target = T_actual - mu_base`
- `abs_error_target = abs(T_actual - mu_base)`
- `sigma_multiplier_target`

### `sigma_multiplier_target`

Phase-1 recommendation:

- define from historical absolute error,
- map larger residual magnitude to a larger width multiplier,
- clamp to a conservative range.

Example:

`sigma_multiplier_target = clamp(abs_error_target / sigma_base, lower, upper)`

This can be refined later, but the target must stay deterministic.

## Training Unit

The training row should be one resolved market event for one city-day metric.

Unit key:

- `city_key`
- `target_date`
- `metric`
- `market_event_id`

## Dataset Requirements

Each row should include:

- baseline ensemble summary
- normalized weather context features
- market structure summary
- actual resolved temperature
- payout/resolution outcome

Required source files:

- replay dataset bundle
- resolution records
- optional city/month calibration table

## Feature Construction

Feature construction must use only information available before resolution.

### Allowed feature sources

- forecast snapshots recorded before or at decision time
- weighted baseline ensemble metadata
- book and market metadata available at decision time
- city/month static metadata
- city coordinates and astronomical calendar derived from the target date

### Forbidden feature sources

- post-resolution weather observations
- realized market outcome labels during feature generation
- settlement status leaked into the feature row

## Feature Groups

### Baseline state

- `mu_base_c`
- `sigma_base_c`
- `provider_disagreement_c`
- `provider_count`
- `provider_family_count`
- `degraded_freshness`
- `forecast_age_minutes`

### Temporal context

- `time_to_resolution_minutes`
- `target_month`
- `target_week_of_year`
- `local_start_hour`
- `refresh_count_6h`
- `forecast_drift_3h_c`
- `sunrise_local_hour`
- `sunset_local_hour`
- `daylight_minutes`
- `sunrise_to_peak_minutes`
- `peak_to_sunset_minutes`

### Meteorological context

- `wind_speed_max`
- `wind_speed_avg`
- `wind_gust_max`
- `wind_speed_morning_avg`
- `wind_speed_afternoon_avg`
- `humidity_avg`
- `humidity_max`
- `humidity_morning_avg`
- `humidity_afternoon_avg`
- `dew_point_avg_c`
- `dew_point_max_c`
- `cloud_cover_avg`
- `cloud_cover_max`
- `cloud_cover_afternoon_avg`
- `precip_probability_max`
- `precip_probability_afternoon_max`
- `precip_amount_sum`
- `pressure_avg`
- `pressure_trend_3h`
- `diurnal_range_c`
- `hour_of_peak_temp`

## Phase-1 Aggregation Rules

Feature extraction must use deterministic local-time windows:

- whole-day aggregates
  - local `00:00-23:59`
- morning aggregates
  - local `06:00-11:59`
- afternoon aggregates
  - local `12:00-17:59`
- daylight-derived features
  - astronomical sunrise/sunset for the city and target date

Phase-1 recommendations:

- keep `wind_speed_max`, `humidity_avg`, `dew_point_avg_c`, `cloud_cover_avg`, and `precip_probability_max` as whole-day features,
- keep `wind_speed_morning_avg`, `humidity_morning_avg` as optional stability features,
- keep `wind_speed_afternoon_avg`, `humidity_afternoon_avg`, `cloud_cover_afternoon_avg`, and `precip_probability_afternoon_max` as optional afternoon-heating features,
- always derive `sunset_local_hour` and `daylight_minutes`,
- derive `sunrise_to_peak_minutes` and `peak_to_sunset_minutes` whenever hourly forecast coverage is available.

These solar features are valuable because daily-high temperature often depends on how much effective heating window remains before the city reaches sunset.

### Market context

- `bucket_count`
- `has_exact_buckets`
- `has_open_buckets`
- `median_spread`
- `best_event_liquidity_proxy`

Market context should only affect ranking and uncertainty, not pretend to predict the weather itself.

## Training Splits

The split strategy must avoid temporal leakage.

Recommended split order:

1. train on older months,
2. validate on newer months,
3. hold out the latest window for final replay comparison.

Never randomly split rows across adjacent dates in the same city-month regime when evaluating live-like performance.

## Phase-1 Model Family

Recommended phase-1 model family:

- residual model: linear model, GAM, or gradient boosting
- uncertainty model: simpler regression or calibrated rules

Reason:

- interpretable,
- easier to audit,
- easier to degrade to baseline,
- lower operational risk than complex sequence models.

## Training Outputs

The offline job should produce:

- residual model artifact
- uncertainty model artifact
- calibration table suggestion
- feature schema version
- evaluation report

## Evaluation Metrics

### Baseline metrics

- residual MAE
- residual RMSE
- calibration error
- distribution sharpness

### Trading metrics

- replay net PnL
- average EV realization
- Brier score by bucket
- top-K ranking precision
- confidence-weighted realized return

### Comparison requirement

Every training run must report:

- baseline-only metrics
- alpha-corrected metrics
- delta between the two

No model should be promoted without an explicit baseline comparison.

## Replay Evaluation Protocol

Promotion should use replay in three modes:

### 1. Forecast-only comparison

Compare:

- baseline `mu_base`, `sigma_base`
- alpha `mu_corrected`, `sigma_corrected`

This isolates weather-model benefit from market/execution noise.

### 2. Pricing comparison

Compare:

- baseline bucket probabilities
- alpha bucket probabilities
- resulting `EV_net`

This isolates decision-quality change.

### 3. End-to-end replay/backtest comparison

Compare:

- selected opportunities
- simulated fills
- net PnL
- turnover
- capital usage

This isolates trading-value change.

## Promotion Gate

A new alpha artifact should only be considered promotable when:

- calibration improves or is at least unchanged,
- replay net PnL improves on the validation window,
- no large degradation appears in any major city,
- confidence score remains correlated with realized reliability,
- fallback coverage remains operationally acceptable.

## Confidence Construction

Confidence score should be trained or derived from:

- feature coverage
- provider disagreement
- city/month sample support
- historical validation error

It should not be a generic model confidence number without empirical grounding.

## Artifact Versioning

Every produced artifact must record:

- `artifact_version`
- `feature_schema_version`
- `training_start_date`
- `training_end_date`
- `city_coverage`
- `metric_scope`
- `generated_at`

The runtime must reject artifacts whose schema version does not match the current online feature schema.

## Shadow Rollout

Before alpha affects live ranking, run it in shadow:

1. baseline runtime executes trades,
2. alpha runtime computes corrected distributions in parallel,
3. replay-style audit records compare both candidate rankings,
4. promotion decision happens only after sufficient shadow history.

## Runtime Artifact Generation

The offline training job should write:

```text
.runtime/temperature/models/
  residual_model.json
  uncertainty_model.json
  calibration_table.json
  model_manifest.json
  evaluation_report.json
```

## Scheduled Research Loop

Recommended cadence:

- replay export: continuous
- evaluation refresh: daily or weekly
- artifact retraining: weekly or when enough new resolved rows accumulate
- live promotion: manual approval only

## Failure Cases To Track

The research loop must surface:

- city regimes with low sample counts,
- feature drift,
- model confidence collapse,
- overfitting to one season,
- improvement in MAE but degradation in trading EV,
- alpha selecting wider-spread or lower-fill opportunities.

## Minimum Deliverables Before Coding

Before implementing the online alpha layer, research should first deliver:

1. finalized feature schema
2. deterministic label-construction rules
3. replay comparison notebook or report
4. artifact manifest format
5. promotion gate checklist

## Final Research Decision

The correct offline loop is:

- build labels from baseline residuals,
- train residual and uncertainty components separately,
- compare against baseline in replay/backtest,
- export small local artifacts,
- promote only with explicit validation against trading outcomes.
