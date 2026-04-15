# Data Flow

## Purpose

This document describes the end-to-end runtime path for the global temperature-market scanner. It is the quickest way for an engineer to understand how information moves through the system.

## One-Cycle Overview

```text
.env/config
  -> global market discovery
  -> city inference and resolution
  -> market normalization
  -> forecast ingestion
  -> forecast normalization
  -> ensemble distribution
  -> alpha feature extraction
  -> alpha residual correction
  -> alpha uncertainty adjustment
  -> corrected distribution
  -> bucket fair value
  -> alpha opportunity scoring
  -> candidate scoring
  -> risk approval
  -> execution intent
  -> order lifecycle
  -> position lifecycle
  -> reconciliation and logs
```

## Stage 0: Bootstrap

Inputs:

- `.env`
- optional YAML config
- static city metadata
- runtime mode selection

Outputs:

- `RunContext`
- optional city whitelist
- provider registry
- risk and execution parameters

Rules:

- missing required credentials fail closed in `live`,
- invalid strategy config fails before any market call,
- the resolved config is logged once per run.

## Stage 1: Market Discovery

Inputs:

- Polymarket Gamma market/event payloads.

Outputs:

- `TemperatureMarketEvent[]`
- `TemperatureBucketMarket[]`

Rules:

- raw market payloads are parsed only inside adapters,
- only same-city, same-date, multi-outcome temperature events survive,
- city inference happens from market metadata and then resolves into internal city profiles,
- each bucket is normalized into Celsius bounds.

Persistence:

- discovered market snapshot,
- rejection reasons for ineligible events.

## Stage 2: Order Book Snapshot

Inputs:

- token ids from eligible buckets,
- CLOB public book payloads.

Outputs:

- normalized best bid / best ask / depth view per token.

Rules:

- missing or malformed books produce `no-trade`,
- no domain logic consumes raw book payloads.

Persistence:

- order book snapshot keyed by token id and timestamp.

## Stage 3: Forecast Ingestion

Inputs:

- resolved city profile,
- parsed resolution contract,
- target date,
- provider registry.

Outputs:

- `ProviderForecast[]`

Rules:

- provider adapters emit one normalized schema,
- fetch timestamp and provider timestamp are both preserved,
- failed providers are recorded explicitly, not ignored silently.

Persistence:

- raw payload trace,
- normalized provider forecast records,
- provider health summary.

## Stage 4: Ensemble Construction

Inputs:

- `ProviderForecast[]`

Outputs:

- `ForecastSnapshot`
- `TemperatureDistribution`

Rules:

- at least the configured provider quorum must succeed,
- disagreement and staleness are calculated here,
- the output is a probability distribution over integer Celsius values, not a single point estimate.

Persistence:

- ensemble audit record,
- disagreement metrics,
- distribution snapshot.

## Stage 5: Alpha Feature Extraction

Inputs:

- `ForecastSnapshot`
- baseline `TemperatureDistribution`
- weighted provider metadata,
- normalized event metadata,
- current time.

Outputs:

- `TemperatureFeatureVector`

Rules:

- features must only use information available before resolution,
- missing feature groups degrade coverage rather than fabricating values,
- baseline ensemble outputs remain unchanged in this stage.

Persistence:

- feature vector record,
- feature coverage summary,
- missing-feature reasons.

## Stage 6: Alpha Estimation

Inputs:

- `TemperatureFeatureVector`
- optional model artifacts,
- optional calibration table.

Outputs:

- `ResidualCorrectionOutput`
- `UncertaintyAdjustmentOutput`
- `CorrectedTemperatureEstimate`
- corrected `TemperatureDistribution`

Rules:

- alpha is optional and must degrade cleanly to baseline,
- fallback to baseline occurs on artifact/version/coverage failures,
- corrected distribution must remain deterministic and normalized.

Persistence:

- alpha estimate audit,
- fallback reason if baseline-only mode is used,
- corrected distribution snapshot.

## Stage 7: Bucket Pricing

Inputs:

- corrected `TemperatureDistribution`
- normalized market buckets,
- current books,
- fee schedule.

Outputs:

- `BucketFairValue[]`

Rules:

- each market bucket receives an internally computed probability,
- fair value is independent from the market's current ranking,
- net EV includes fees and fill penalties.

Persistence:

- fair value snapshot per token,
- pricing explanation payload.

## Stage 8: Alpha Opportunity Scoring

Inputs:

- `BucketFairValue[]`
- corrected distribution metadata,
- confidence score,
- book quality metrics.

Outputs:

- `ScoredTemperatureOpportunity[]`

Rules:

- event-level ranking occurs before global ranking,
- confidence and execution quality may suppress apparent EV,
- scoring does not replace risk policy or execution state transitions.

Persistence:

- scored-opportunity list,
- event-local and global rank outputs,
- suppression reasons.

## Stage 9: Candidate Generation

Inputs:

- `ScoredTemperatureOpportunity[]`
- market books,
- existing inventory.

Outputs:

- `TradeCandidate[]`

Rules:

- only positive-EV candidates continue,
- adjacency rules are applied here for same-event multi-bucket positions,
- existing inventory can suppress duplicate or contradictory entries.

Persistence:

- candidate list,
- filtered candidate reasons.

## Stage 10: Risk Gate

Inputs:

- `TradeCandidate[]`
- portfolio exposure,
- open orders,
- configured caps and kill switches.

Outputs:

- risk-approved candidates,
- risk-rejected candidates with explicit reasons.

Rules:

- fixed caps are checked at order, bucket, event, city-day, and global levels,
- stale data or excessive disagreement blocks new entries,
- risk can force exit behavior for old positions.

Persistence:

- risk decision record,
- updated exposure snapshot.

## Stage 11: Execution Planning

Inputs:

- risk-approved candidates,
- live order book,
- current active orders,
- execution policy.

Outputs:

- `ExecutionIntent[]`

Rules:

- entry and exit prices are chosen here,
- repricing occurs only on `t1` boundaries,
- quotes are canceled if EV or execution constraints fail.

Persistence:

- planned actions,
- no-trade reasons when a candidate cannot be quoted safely.

## Stage 12: Order Lifecycle

Inputs:

- execution intents,
- authenticated Polymarket trading adapter,
- order and fill updates.

Outputs:

- resting orders,
- fills,
- cancellations,
- reprices,
- rejects.

Rules:

- order ownership must be reconciled after every external action,
- idempotent retries are required for ambiguous failures,
- partial fills keep the position and remaining quote state consistent.

Persistence:

- order journal,
- fill journal,
- external request/response trace ids.

## Stage 10: Position Management

Inputs:

- fills,
- latest fair value,
- current time to resolution,
- risk policy.

Outputs:

- updated `PositionThesis`,
- exit candidates,
- hold decisions.

Rules:

- entry and exit reuse the same pricing engine,
- every open position is reevaluated at each `t1`,
- inventory state must remain reconstructable from logs alone.

Persistence:

- position thesis history,
- exit decision records.

## Stage 11: Reconciliation And Settlement

Inputs:

- Data API positions,
- activity stream,
- relayer / settlement state.

Outputs:

- reconciled portfolio state,
- redeemed payouts,
- final resolved-event records.

Rules:

- live portfolio must match internal state or trading pauses,
- resolved events transition to archive after reconciliation.

Persistence:

- portfolio snapshot,
- settlement ledger,
- archived event outcome record.

## Shared Path Across Modes

`backtest`, `replay`, `paper`, and `live` must share Stages 3 through 10.

Only the data source and execution sink change by mode. Pricing, risk, and state transitions must not fork by runtime mode.
