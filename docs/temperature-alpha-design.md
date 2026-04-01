# Temperature Alpha Design

## Purpose

This document defines the next strategy layer above the current temperature rewrite foundation.

The current system already does:

- market discovery and eligibility,
- multi-provider forecast ingestion,
- ensemble distribution building,
- bucket fair value / EV calculation,
- paper and live execution.

The next layer is responsible for improving the local probability estimate before market pricing and ranking are computed.

## Core Thesis

Raw provider highs are not enough to produce durable edge.

The objective is therefore not:

- "pick the provider with the best-looking temperature",
- "average more weather APIs",
- "output a single final temperature and bet on it".

The objective is:

1. build a baseline ensemble for the resolved physical variable,
2. model the residual error of that baseline using additional meteorological context,
3. model uncertainty width, not only point correction,
4. convert the corrected distribution into bucket probabilities,
5. rank opportunities by net EV and execution quality.

## Trading Objective

The system should optimize for:

- long-run net expected value,
- probability calibration quality,
- risk-adjusted opportunity selection.

It should not optimize for:

- raw hit rate,
- lowest average forecast error alone,
- top-1 point forecast accuracy without bucket probabilities.

## Scope

Phase-1 of this alpha layer should only cover:

- city daily-high temperature events,
- exact buckets, bounded buckets, and open-ended buckets,
- `YES`-only trading,
- maker-only execution.

It should not yet mix:

- daily low temperature,
- specific-hour temperature markets,
- feel-like / heat-index / other derived metrics.

## System Position

This layer sits between the current forecast ensemble and the current pricing engine.

The intended path is:

1. `forecast providers`
2. `baseline ensemble`
3. `feature extraction`
4. `residual correction model`
5. `uncertainty model`
6. `corrected temperature distribution`
7. `bucket mapping`
8. `EV / ranking`
9. `risk / execution`

## Modeling Principle

The model should predict **ensemble error**, not the final temperature directly.

Define:

- `mu_base`: baseline ensemble mean temperature
- `sigma_base`: baseline ensemble width
- `T_actual`: resolved actual daily high

Then train:

- `delta_mu = T_actual - mu_base`
- `sigma_multiplier`

This avoids double-counting information already embedded in provider forecasts.

## Baseline Layer

The baseline layer is the existing deterministic ensemble.

It should output at minimum:

- `mu_base`
- `sigma_base`
- provider-weight metadata
- provider disagreement
- support bounds
- provider freshness summary

This remains the anchor model even when correction is unavailable.

## Feature Layer

The correction model should consume two groups of features.

### 1. Baseline / model-state features

- `mu_base`
- `sigma_base`
- provider disagreement
- provider count
- provider family composition
- freshness degradation flags
- forecast drift over the last `n` refreshes
- difference between daily-high forecast and hourly implied high
- city key
- month / season
- time to resolution

### 2. Meteorological context features

- max forecast wind speed
- average wind speed
- wind gust
- average relative humidity
- max relative humidity
- dew point
- cloud cover
- precipitation probability
- precipitation amount
- surface pressure
- diurnal temperature range
- hour of forecast peak temperature
- local sunrise time
- local sunset time
- total daylight minutes
- minutes from forecast peak to sunset
- optional solar-radiation or sunshine proxy if available

These should be aggregated over the same resolved day window, not mixed from arbitrary timestamps.

Phase-1 guidance:

- wind, humidity, dew point, and cloud features may use fixed local windows such as `06:00-11:59` and `12:00-17:59`,
- sunrise/sunset/daylight features should come from deterministic city/date astronomy lookup,
- the feature layer should prefer residual-correction signals such as "how much heating window remains after the forecast peak" over naive calendar-only seasonality.

## Model Outputs

The model layer should return:

- `delta_mu`
- `sigma_multiplier`
- `confidence_score`
- feature-availability metadata

Then:

- `mu_corrected = mu_base + delta_mu`
- `sigma_corrected = sigma_base * sigma_multiplier`

Hard constraints:

- `sigma_multiplier > 0`
- `sigma_corrected` must be clamped into a conservative range
- when the model is unavailable, fallback is:
  - `delta_mu = 0`
  - `sigma_multiplier = 1`

## Probability Engine

The corrected point and width are not the final trading output.

They must be converted into a discrete temperature distribution:

- generate integer Celsius PMF centered at `mu_corrected`
- use `sigma_corrected` for dispersion
- normalize over support
- preserve deterministic output for identical inputs

This produces `P(T = t)` for integer `t`.

Only after that may the system compute:

- exact-bucket probabilities,
- bounded-range probabilities,
- open-tail probabilities.

## Scoring Layer

The system should not rank markets only by corrected temperature confidence.

It should rank by trade quality.

### Required scores

#### Confidence score

This measures trust in the local distribution:

- provider disagreement penalty
- feature completeness
- calibration coverage
- time-to-resolution weight
- historical sample support by city/month

#### Execution score

This measures whether the edge is actionable:

- spread penalty
- fill probability
- depth / capacity
- bucket tail-risk penalty

#### Trade score

This measures actual opportunity:

- `EV_net_entry`
- optional early-exit attractiveness
- risk-cap fit

### Final ranking

Recommended phase-1 ranking:

`final_score = EV_net_entry * confidence_score * execution_score`

Notes:

- `EV_net_entry` remains the dominant term.
- `confidence_score` should suppress uncertain model outputs.
- `execution_score` should suppress fake opportunities in bad books.

## Candidate Selection Rules

Ranking should happen in two passes:

1. rank opportunities within each event,
2. rank surviving event-level winners across the full market universe.

This prevents one event with many adjacent buckets from flooding the global queue.

Phase-1 recommendation:

- keep the best one or two adjacent buckets per event,
- then compute global top-K for execution.

## Research Targets

This layer needs explicit offline targets.

### Primary targets

- residual MAE of `delta_mu`
- calibration quality of bucket probabilities
- Brier score
- log loss if probability outputs are used directly
- realized net PnL in replay/backtest

### Secondary targets

- distribution sharpness
- feature coverage rate
- provider-outage robustness
- city/month stability

## Data Requirements

To train and validate this layer, replay datasets must include:

- normalized forecast snapshots
- weighted ensemble outputs
- meteorological feature snapshots used for correction
- market books
- decision logs
- final resolution outcome
- optional resolved actual temperature when derivable

The training dataset should be keyed by:

- city
- target date
- market event id

## Proposed Future Contracts

The current codebase does not yet need these modules implemented, but engineering should target contracts like:

- `BaselineTemperatureEstimate`
- `TemperatureFeatureVector`
- `ResidualCorrectionOutput`
- `CorrectedTemperatureDistribution`
- `ScoredTemperatureOpportunity`

Minimum fields:

### `TemperatureFeatureVector`

- `city_key`
- `target_date`
- `mu_base`
- `sigma_base`
- `provider_disagreement_c`
- `time_to_resolution_minutes`
- `wind_max`
- `wind_avg`
- `humidity_avg`
- `dew_point_avg`
- `cloud_cover_avg`
- `precip_probability_max`
- `forecast_drift_c`

### `ResidualCorrectionOutput`

- `delta_mu`
- `sigma_multiplier`
- `confidence_score`
- `model_version`
- `feature_coverage_ratio`

### `ScoredTemperatureOpportunity`

- `market_event_id`
- `token_id`
- `bucket_probability`
- `ev_net_entry`
- `confidence_score`
- `execution_score`
- `final_score`
- `rank_within_event`
- `global_rank`

## Rollout Plan

The alpha layer should be rolled out in four steps.

### Step 1. Offline shadow modeling

- build features from historical replay datasets,
- derive `delta_mu` and `sigma_multiplier`,
- evaluate calibration and Brier score,
- do not change live behavior yet.

### Step 2. Replay ranking comparison

- compare baseline ranking vs corrected ranking,
- measure whether corrected ranking improves realized net PnL,
- keep execution simulation unchanged.

### Step 3. Paper trading shadow

- compute corrected scores in runtime,
- record both baseline and corrected candidates,
- only execute baseline until corrected ranking is validated.

### Step 4. Controlled live enablement

- use corrected ranking for a subset of cities or low capital limits,
- keep fallback to baseline ranking,
- monitor confidence-score drift and calibration breakdowns.

## Failure Modes

The implementation must explicitly defend against these cases:

- missing weather context features,
- provider outages,
- correction model producing overconfident narrow sigma,
- covariate leakage from post-resolution data,
- city/month sample scarcity,
- false high scores on wide spreads or thin books.

## Design Decision

The recommended phase-1 alpha architecture is:

- deterministic baseline ensemble,
- residual correction model for `delta_mu`,
- uncertainty model for `sigma_multiplier`,
- corrected PMF generation,
- EV-driven ranking with confidence and execution penalties.

This is preferred over a direct "predict winning bucket" model because:

- it stays aligned with the physical resolved variable,
- it is easier to calibrate,
- it degrades gracefully to the current baseline,
- it is easier to audit in replay and backtest.
