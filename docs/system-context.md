# System Context

## Mission

Build a temperature-only trading system that turns multi-model weather information into executable Polymarket trade decisions, with a bias toward conservative entry approval and exchange-truth reconciliation.

## Internal Subsystems

- `catalog`
  - discovers and normalizes temperature market events.
- `forecast`
  - fetches provider data and builds city/day snapshots.
- `alpha`
  - optional ranking and correction layer.
- `pricing`
  - maps distributions into bucket fair values and EV.
- `risk`
  - applies freshness, disagreement, lock-state, and share-count entry controls.
- `execution`
  - turns approved opportunities into entry, cancel, replace, and exit intents.
- `portfolio`
  - rebuilds local state from orders, fills, and reconciliation snapshots.
- `persistence`
  - stores decision logs, snapshots, and replay artifacts.
- `orchestration`
  - runs paper and live cycles.

## Trust Boundary

- Market and weather adapters may be wrong, late, or schema-shifted.
- Business logic runs only on normalized internal models.
- Portfolio state prefers venue observations over stale local assumptions.

## Safety Boundary

- Ambiguous new-entry inputs should fail to no-trade.
- Reconciliation mismatch should be visible and recover local state from the venue.
- The system should not assume that a mismatch implies automatic pause or stop.
