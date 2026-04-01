# Temperature Alpha Artifacts

## Purpose

This document defines the runtime artifact contract for the temperature alpha layer.

It answers:

- what model artifacts exist,
- how they are versioned,
- where they live,
- what the runtime must validate before using them.

## Artifact Strategy

Phase-1 uses local file artifacts only.

There is no remote model-serving dependency in phase-1.

Reasons:

- simpler deployment,
- deterministic fallback behavior,
- easier replay and audit,
- fewer operational failure modes.

## Artifact Root

Suggested root:

```text
.runtime/temperature/models/
```

Recommended phase-1 files:

```text
.runtime/temperature/models/
  model_manifest.json
  residual_model.json
  uncertainty_model.json
  calibration_table.json
  evaluation_report.json
```

## Required Files

### `model_manifest.json`

This is mandatory whenever alpha is enabled.

It is the single source of truth for:

- schema compatibility,
- artifact versions,
- scope of validity,
- activation status.

### `residual_model.json`

Required for non-baseline residual correction.

Contains:

- model family/type,
- coefficients or tree payload,
- expected feature schema version,
- training metadata.

### `uncertainty_model.json`

Required for non-baseline uncertainty adjustment.

Contains:

- model family/type,
- coefficients or rule payload,
- expected feature schema version,
- training metadata.

### `calibration_table.json`

Optional but recommended.

Contains:

- city/month bias and sigma adjustments,
- generation metadata,
- sample counts.

### `evaluation_report.json`

Not required for runtime inference, but strongly recommended for operator audit.

Contains:

- baseline-vs-alpha metrics,
- validation windows,
- promotion notes,
- known weaknesses.

## Manifest Contract

Minimum manifest payload:

```json
{
  "artifact_set_version": "alpha_v1_2026_04_01",
  "feature_schema_version": "temperature_alpha_features_v1",
  "metric_scope": ["daily_high"],
  "city_scope": ["*"],
  "supported_runtime_modes": ["paper", "replay"],
  "promotion_level": "paper_enabled",
  "min_feature_coverage": "0.80",
  "min_confidence_score": "0.35",
  "training_start_date": "2025-01-01",
  "training_end_date": "2026-03-15",
  "generated_at": "2026-04-01T00:00:00Z",
  "alpha_enabled": true,
  "residual_model": {
    "version": "residual_v1",
    "path": "residual_model.json",
    "required": true
  },
  "uncertainty_model": {
    "version": "uncertainty_v1",
    "path": "uncertainty_model.json",
    "required": true
  },
  "calibration_table": {
    "version": "calibration_v1",
    "path": "calibration_table.json",
    "required": false
  }
}
```

## Manifest Fields

### Required top-level fields

- `artifact_set_version`
- `feature_schema_version`
- `metric_scope`
- `city_scope`
- `supported_runtime_modes`
- `promotion_level`
- `min_feature_coverage`
- `min_confidence_score`
- `training_start_date`
- `training_end_date`
- `generated_at`
- `alpha_enabled`
- `residual_model`
- `uncertainty_model`

### Optional top-level fields

- `calibration_table`
- `notes`
- `promotion_ticket`
- `evaluation_report_path`

## Model Payload Contract

Phase-1 allows simple model families only:

- `linear`
- `rules`
- `tree_ensemble`

Every model payload must include:

- `model_type`
- `model_version`
- `feature_schema_version`
- `features`
- `artifact_created_at`

### Example residual model payload

```json
{
  "model_type": "linear",
  "model_version": "residual_v1",
  "feature_schema_version": "temperature_alpha_features_v1",
  "intercept": "0.12",
  "features": {
    "provider_disagreement_c": "-0.18",
    "wind_speed_max": "-0.03",
    "humidity_avg": "-0.01",
    "cloud_cover_avg": "-0.02"
  },
  "artifact_created_at": "2026-04-01T00:00:00Z"
}
```

## Runtime Validation

The runtime must validate all of the following before activating alpha:

- manifest file exists,
- manifest parses cleanly,
- `feature_schema_version` matches the runtime extractor,
- `metric_scope` includes the current metric,
- city is in scope or `*` is allowed,
- current runtime mode is in `supported_runtime_modes`,
- residual and uncertainty artifacts exist when required,
- artifact file versions match the manifest,
- all numeric fields parse cleanly.

## Effective Activation Policy

The runtime should activate alpha only when all of the following are true:

- `POLYMARKET_TEMPERATURE_ALPHA_ENABLED=true`
- `POLYMARKET_TEMPERATURE_ALPHA_FORCE_BASELINE_ONLY=false`
- manifest `alpha_enabled=true`
- current runtime mode is allowed by the manifest
- current city and metric are in scope
- required artifacts validate cleanly

Effective thresholds should be the stricter of config and manifest:

- `effective_min_feature_coverage = max(config_min_feature_coverage, manifest_min_feature_coverage)`
- `effective_min_confidence_score = max(config_min_confidence_score, manifest_min_confidence_score)`

This prevents a loose artifact manifest from silently weakening operator safety overrides.

## Fallback Rules

### Full fallback to baseline-only

Fallback when:

- manifest missing,
- schema mismatch,
- required artifact missing,
- artifact parse failure,
- current city not covered,
- current metric not covered.

### Partial fallback

Allow:

- calibration active with residual disabled,
- residual active with uncertainty disabled only if policy explicitly permits,
- uncertainty active with residual disabled only if policy explicitly permits.

Phase-1 recommendation:

- if either residual or uncertainty model fails validation, use `baseline_only`.

## Artifact Promotion Levels

Suggested manifest field:

- `promotion_level`

Allowed values:

- `shadow_only`
- `paper_enabled`
- `live_limited`
- `live_default`

Runtime policy should never promote itself automatically.

## Compatibility Rules

Artifacts are compatible only when all of the following match:

- `feature_schema_version`
- `metric_scope`
- `supported_runtime_modes`
- supported runtime mode expectations
- unit conventions

Artifacts are not compatible across schema versions, even if the field names look similar.

## Suggested Future Config

When the alpha layer is implemented, recommended runtime settings are:

- `POLYMARKET_TEMPERATURE_ALPHA_ENABLED`
- `POLYMARKET_TEMPERATURE_ALPHA_MANIFEST_JSON`
- `POLYMARKET_TEMPERATURE_ALPHA_MIN_FEATURE_COVERAGE`
- `POLYMARKET_TEMPERATURE_ALPHA_MIN_CONFIDENCE_SCORE`
- `POLYMARKET_TEMPERATURE_ALPHA_FORCE_BASELINE_ONLY`
- `POLYMARKET_TEMPERATURE_ALPHA_MIN_CONFIDENCE_SCORE`
- `POLYMARKET_TEMPERATURE_ALPHA_FORCE_BASELINE_ONLY`

These are future config knobs and should not be treated as implemented yet.

## Replay / Audit Requirements

Every run using alpha should persist:

- manifest version used,
- residual model version used,
- uncertainty model version used,
- calibration table version used,
- whether runtime fell back to baseline-only.

This should be stored in:

- run bootstrap logs,
- alpha audit records,
- replay dataset metadata.

## Operator Checklist

Before enabling alpha in paper or live:

1. verify manifest path
2. verify feature schema version match
3. verify city coverage
4. verify metric coverage
5. verify evaluation report is attached
6. verify promotion level is appropriate

## Final Artifact Decision

Phase-1 runtime artifacts are local, explicit, versioned files controlled by a manifest.

The runtime must never infer artifact compatibility heuristically.
