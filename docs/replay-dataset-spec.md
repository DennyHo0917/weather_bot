# Replay Dataset Spec

## Purpose

Replay is only useful if the recorded dataset is rich enough to reproduce the original decision process. This document defines the minimum dataset contract.

## Dataset Layout

Suggested directory layout:

```text
.runtime/replay/
  {run_id}/
    config.json
    cycle_summary.jsonl
    markets.jsonl
    books.jsonl
    forecasts.jsonl
    distributions.jsonl
    feature_vectors.jsonl
    alpha_estimates.jsonl
    alpha_scores.jsonl
    pricing.jsonl
    candidates.jsonl
    risk.jsonl
    orders.jsonl
    fills.jsonl
    positions.jsonl
    reconciliation.jsonl
    resolutions.jsonl
```

Recommended analysis entrypoint:

- `scripts/run_temperature_tuning.py`

## Required Files

### `config.json`

- fully resolved runtime config,
- mode,
- enabled providers,
- version metadata.

### `markets.jsonl`

- normalized event and bucket snapshots,
- rejection records for ineligible events.

### `books.jsonl`

- normalized order book snapshots keyed by token and timestamp.

### `forecasts.jsonl`

- normalized provider forecast records,
- provider failures and staleness metadata.

### `distributions.jsonl`

- final ensemble outputs,
- audit metadata,
- disagreement metrics.

### `feature_vectors.jsonl`

- alpha feature vectors derived from pre-resolution normalized inputs,
- feature schema version,
- feature coverage metrics,
- missing-feature flags.

### `alpha_estimates.jsonl`

- residual correction outputs,
- uncertainty adjustment outputs,
- corrected estimate summaries,
- fallback reasons when alpha degrades to baseline-only.

### `alpha_scores.jsonl`

- event-local opportunity ranks,
- global opportunity ranks,
- confidence score,
- execution score,
- final score,
- suppression reasons.

### `pricing.jsonl`

- fair values,
- EV components,
- fee assumptions,
- fill penalties.

### `candidates.jsonl`

- candidate creation,
- suppression and filtering reasons,
- adjacency decisions.

### `risk.jsonl`

- cap checks,
- risk approvals and rejections,
- kill-switch events.

### `orders.jsonl`

- order intents,
- submissions,
- cancels,
- reprices,
- rejects.

### `fills.jsonl`

- fill observations,
- size,
- price,
- fill timestamp.

### `positions.jsonl`

- thesis changes,
- exit decisions,
- closure records.

### `reconciliation.jsonl`

- portfolio snapshots,
- mismatch detection,
- repair actions.

### `resolutions.jsonl`

- official event outcomes,
- settlement state,
- redeemed proceeds.
- when available for tuning, records should include:
  - `market_event_id`
  - `token_id`
  - `payout` or `payout_per_share`
  - optional `actual_temp_c` for exact realized temperature

## Replay Invariants

- replay must consume normalized records, not raw API payloads,
- record ordering must be stable and timestamped,
- order, fill, and position records must be sufficient to rebuild exposure strictly before each replayed cycle timestamp,
- same dataset and same config must produce the same decisions,
- alpha-disabled replay must reproduce baseline-only decisions exactly,
- missing files are a dataset failure, not a warning.

## Versioning

Every dataset must record:

- schema version,
- application version,
- config hash,
- provider registry version.

This prevents silent incompatibility between old data and new replay code.
