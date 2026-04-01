# Observability Spec

## Purpose

This document defines the minimum logs, metrics, and audit records required to operate and debug the rewrite.

## Logging Principles

- every trade decision must be reconstructable,
- structured logs are mandatory,
- operator-facing summaries do not replace machine-readable journals,
- failure paths must log the same identifiers as success paths.

## Required Event Logs

The system must emit structured events for:

- run bootstrap,
- city cycle start and end,
- market discovered,
- market rejected,
- forecast fetch success,
- forecast fetch failure,
- ensemble built,
- alpha feature vector built,
- alpha estimate produced,
- alpha fallback triggered,
- alpha score assigned,
- candidate priced,
- candidate risk approved,
- candidate risk rejected,
- order submitted,
- order rejected,
- order canceled,
- order repriced,
- fill observed,
- exit planned,
- position closed,
- reconciliation mismatch,
- settlement completed,
- kill switch triggered.

## Required Fields

Every structured event should include, when applicable:

- `run_id`
- `mode`
- `city_key`
- `target_date`
- `event_id`
- `token_id`
- `candidate_id`
- `position_id`
- `order_id`
- `forecast_snapshot_id`
- `distribution_id`
- `feature_vector_id`
- `estimate_id`
- `score_id`
- `alpha_status`
- `fallback_reason`
- `feature_coverage_ratio`
- `artifact_set_version`
- `feature_schema_version`
- `residual_model_version`
- `uncertainty_model_version`
- `decision_reason`
- `created_at`

## Metrics

The system must expose at least:

- provider success rate by source,
- provider freshness lag,
- provider disagreement score,
- alpha feature coverage ratio,
- alpha fallback count,
- alpha active count,
- alpha confidence score,
- alpha confidence score by status,
- alpha-vs-baseline score delta,
- eligible market count,
- priced candidate count,
- risk-approved candidate count,
- submitted order count,
- resting order count,
- cancel and reprice count,
- fill count,
- passive fill rate,
- realized PnL,
- unrealized PnL,
- exposure by city-day,
- exposure by event,
- stale-data blocks,
- parser-failure blocks,
- churn blocks.

## Cardinality Guardrails

- do not emit high-cardinality labels for raw slugs or free-form strings unless they are in logs rather than metrics,
- use event ids and token ids in logs, not metric label sets,
- summary dashboards should aggregate by provider, city, mode, and state.

## Audit Artifacts

The following files are required for live and paper runs:

- decision log JSONL,
- forecast snapshot store,
- alpha audit store,
- order journal,
- fill journal,
- reconciliation snapshot,
- cycle summary record.

## Alert Conditions

At minimum, alert when:

- provider quorum fails,
- alpha feature coverage collapses,
- alpha artifact version is incompatible,
- config/manifest alpha threshold mismatch appears,
- alpha fallback rate spikes above normal baseline,
- freshness breaches block trading,
- parser drift appears,
- reconciliation mismatch appears,
- daily loss limit is hit,
- churn limit is hit,
- live mode runs without decision-log writes.
