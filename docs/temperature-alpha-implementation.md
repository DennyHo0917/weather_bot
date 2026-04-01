# Temperature Alpha Implementation

## Purpose

This document turns `temperature-alpha-design.md` into an implementation-ready engineering plan.

It answers:

- which new modules should exist,
- where they connect into the current runtime,
- what each module owns,
- what the online fallback rules are.

## Design Goal

Add a new alpha layer without breaking the current deterministic temperature stack.

That means:

- the existing ensemble remains the baseline,
- the new alpha layer is inserted as an optional correction stage,
- runtime must degrade cleanly to the current behavior when alpha features or models are unavailable.

## New Module Boundary

The recommended future package is:

```text
src/pm_path_arb/temperature/
  alpha/
    __init__.py
    features.py
    residuals.py
    uncertainty.py
    scoring.py
    service.py
    models.py
```

This keeps the alpha logic separate from:

- raw forecast ingestion,
- deterministic baseline ensemble,
- execution and portfolio state.

## Responsibility Split

### `alpha/features.py`

Owns feature extraction from normalized inputs.

Inputs:

- `ForecastSnapshot`
- `TemperatureDistribution` from the baseline ensemble
- weighted-provider metadata
- current market event
- current time

Outputs:

- `TemperatureFeatureVector`

This module does not know anything about Polymarket pricing or order placement.

### `alpha/residuals.py`

Owns `delta_mu` estimation.

Inputs:

- `TemperatureFeatureVector`

Outputs:

- `ResidualCorrectionOutput.delta_mu`

This module should be replaceable:

- simple rules,
- linear model,
- gradient boosting,
- or other offline-trained models.

### `alpha/uncertainty.py`

Owns `sigma_multiplier` and confidence estimation.

Inputs:

- `TemperatureFeatureVector`
- optional residual-model metadata

Outputs:

- `sigma_multiplier`
- `confidence_score`

This separation is deliberate.

The residual target and the uncertainty target should not be forced into one artifact if they evolve at different speeds.

### `alpha/scoring.py`

Owns opportunity ranking above raw EV.

Inputs:

- corrected bucket probabilities
- fair values / `EV_net`
- book quality metrics
- confidence score
- optional inventory context

Outputs:

- `ScoredTemperatureOpportunity`

This module does not decide order placement directly.

It only ranks and annotates candidates.

### `alpha/service.py`

Owns orchestration of the alpha layer.

Inputs:

- baseline forecast ensemble result
- event
- pricing snapshot context
- runtime clock

Outputs:

- corrected distribution
- scoring outputs
- full audit payload

This is the only alpha module that higher-level orchestration should call.

## Proposed Data Contracts

### `TemperatureFeatureVector`

Minimum online fields:

- `feature_vector_id`
- `schema_version`
- `city_key`
- `target_date`
- `market_event_id`
- `metric`
- `timezone`
- `generated_at`
- `source_distribution_id`
- `source_forecast_snapshot_id`
- `mu_base_c`
- `sigma_base_c`
- `support_min_c`
- `support_max_c`
- `provider_disagreement_c`
- `provider_count`
- `provider_family_count`
- `freshness_ok`
- `degraded_freshness`
- `forecast_age_minutes`
- `time_to_resolution_minutes`
- `refresh_count_6h`
- `forecast_drift_1h_c`
- `forecast_drift_3h_c`
- `forecast_drift_abs_3h_c`
- `hourly_implied_high_c`
- `daily_hourly_gap_c`
- `wind_speed_avg`
- `wind_speed_max`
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
- `sunrise_local_hour`
- `sunset_local_hour`
- `daylight_minutes`
- `sunrise_to_peak_minutes`
- `peak_to_sunset_minutes`
- `feature_coverage_ratio`

### `ResidualCorrectionOutput`

- `correction_id`
- `model_version`
- `delta_mu`
- `reason_codes`
- `generated_at`

### `UncertaintyAdjustmentOutput`

- `adjustment_id`
- `model_version`
- `sigma_multiplier`
- `confidence_score`
- `coverage_penalty`
- `disagreement_penalty`
- `generated_at`

### `CorrectedTemperatureEstimate`

- `estimate_id`
- `mu_base_c`
- `sigma_base_c`
- `delta_mu`
- `sigma_multiplier`
- `mu_corrected_c`
- `sigma_corrected_c`
- `confidence_score`
- `generated_at`

### `ScoredTemperatureOpportunity`

- `score_id`
- `market_event_id`
- `token_id`
- `bucket_probability`
- `entry_ev_net`
- `confidence_score`
- `execution_score`
- `final_score`
- `rank_within_event`
- `global_rank`
- `suppression_reasons`

## Runtime Insertion Point

The current runtime flow is approximately:

1. providers
2. baseline ensemble
3. distribution
4. fair value
5. candidate selection
6. risk
7. execution

The new flow should become:

1. providers
2. baseline ensemble
3. baseline distribution
4. alpha feature extraction
5. residual correction
6. uncertainty adjustment
7. corrected distribution
8. fair value
9. alpha scoring
10. candidate selection
11. risk
12. execution

## Integration Rules

### Rule 1. Baseline remains first-class

The alpha layer must consume the baseline output, not bypass it.

### Rule 2. Alpha must be optional

If the alpha model is disabled, missing, stale, or fails validation:

- use baseline distribution unchanged,
- mark alpha status as degraded,
- continue pricing and execution.

### Rule 3. Alpha must be auditable

Every corrected distribution must record:

- baseline mean and width,
- applied correction,
- applied width adjustment,
- feature coverage,
- confidence score,
- model versions.

### Rule 4. Alpha must not mutate provider records

Provider normalization belongs to `forecast/*`.

Alpha reads normalized outputs only.

## Proposed Runtime Status Flags

The alpha layer should expose a lightweight runtime status:

- `disabled`
- `baseline_only`
- `alpha_active`
- `alpha_degraded`

These are operational flags, not state-machine replacements.

## Alpha Status Precedence

The runtime should assign `alpha_status` using this priority order:

1. `disabled`
   - operator forced baseline-only, or alpha config is off
2. `baseline_only`
   - alpha is enabled in principle, but no valid manifest/artifact set is available
3. `alpha_degraded`
   - manifest loaded, but the current event cannot safely use full alpha due to coverage, confidence, or validation failure
4. `alpha_active`
   - corrected distribution is actually used for pricing and scoring

Rules:

- `disabled` takes precedence over every other state,
- `baseline_only` should be used for configuration/artifact-level unavailability,
- `alpha_degraded` should be used for event-level or cycle-level degradation after artifacts loaded successfully,
- `alpha_active` must only be emitted when corrected outputs replaced the baseline distribution in pricing.

## Online Fallback Policy

### Fallback triggers

Fallback to baseline-only when:

- feature coverage ratio is below threshold,
- required features are missing,
- correction model artifact is unavailable,
- model version is unknown,
- `sigma_multiplier` is outside accepted bounds,
- corrected distribution fails normalization,
- confidence score falls below minimum threshold.

### Fallback behavior

When fallback triggers:

- use baseline distribution,
- set `confidence_score` to a baseline-only value,
- record an audit reason,
- do not block trading automatically unless policy says so.

Recommended phase-1 fallback defaults:

- `disabled`
  - baseline distribution only
  - no alpha scoring delta
  - audit still records manifest/config context when available
- `baseline_only`
  - baseline distribution only
  - `confidence_score` may remain non-null, but it must be tagged as baseline-derived
- `alpha_degraded`
  - baseline distribution only for pricing
  - degraded feature vector, estimate, and fallback reason should still be persisted when available

## Book-Scoring Boundary

Execution quality scoring belongs in alpha only up to the ranking layer.

That means alpha may compute:

- spread penalty,
- rough fill probability,
- book-thinness penalty.

But alpha must not:

- choose order lifecycle states,
- choose repricing transitions,
- decide cancel/replace mechanics.

Those remain in `execution/*`.

## Event-Level Ranking Boundary

Alpha scoring should happen before the current candidate selector narrows inventory.

Recommended sequence:

1. compute all bucket scores for one event,
2. rank within event,
3. hand ranked outputs to candidate selection,
4. preserve adjacency rules and risk caps downstream.

This avoids duplicating event-structure logic in alpha.

## Score Determinism Rules

Phase-1 scoring must remain deterministic for identical inputs.

Recommended ordering:

1. compute `final_score = EV_net_entry * confidence_score * execution_score`
2. suppress any candidate with `EV_net_entry <= 0`
3. within one event, break score ties by:
   - higher `EV_net_entry`
   - higher `confidence_score`
   - lower spread
   - lexicographically smaller `token_id`

This ordering is only for ranking stability. It does not bypass downstream risk rules.

## Model Artifact Strategy

Phase-1 recommendation:

- keep model artifacts local file based,
- version them explicitly,
- do not make runtime depend on remote model serving.

Suggested artifact layout:

```text
.runtime/temperature/models/
  residual_model.json
  uncertainty_model.json
  calibration_table.json
  model_manifest.json
```

The manifest should contain:

- artifact version
- training window
- feature schema version
- city coverage
- creation timestamp

## Persistence Requirements

The following records should be persisted in replay datasets once alpha is implemented:

- `feature_vectors.jsonl`
- `alpha_adjustments.jsonl`
- `alpha_scores.jsonl`

These should be separate from:

- `forecasts.jsonl`
- `distributions.jsonl`
- `pricing.jsonl`

because the baseline and alpha outputs need to be comparable.

## Ownership Model

Recommended ownership by engineer:

- `forecast/*` owner: provider normalization, baseline ensemble
- `alpha/features.py`: one engineer
- `alpha/residuals.py` and `alpha/uncertainty.py`: one engineer or one research owner
- `alpha/scoring.py`: one engineer with pricing context
- `replay/backtest/tuning`: one engineer or research owner

## Implementation Order

Recommended coding order:

1. add alpha models and file contracts
2. add feature extraction from current normalized forecasts
3. add baseline-only alpha service that returns zero correction
4. wire corrected distribution into pricing behind a feature flag
5. add persisted alpha audit records
6. add residual model implementation
7. add uncertainty model implementation
8. add scoring layer
9. compare baseline vs alpha in replay

This order keeps the runtime shippable at every step.

## Explicit Non-Goals

This implementation plan does not require:

- deep neural networks,
- online learning,
- remote inference serving,
- direct bucket-classification models,
- replacing current execution logic.

## Final Engineering Decision

The recommended implementation path is:

- add a new `temperature/alpha` package,
- keep the current baseline ensemble untouched,
- use residual and uncertainty corrections to build a corrected distribution,
- keep ranking and execution explicitly separated,
- keep baseline fallback available at all times.
