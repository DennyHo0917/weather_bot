# ADR 0001: Rewrite Inside The Current Repository

## Status

Accepted

## Context

The current repository already contains working infrastructure for:

- Polymarket auth and wallet handling
- Gamma market discovery
- CLOB public and authenticated trading access
- Data API portfolio access
- settlement and redemption helpers

The existing strategy implementation is not suitable as a base for the new system because it is built around single-source weather inputs and a non-EV-driven execution model.

## Decision

Keep the rewrite inside the current repository, reuse the existing Polymarket infrastructure, and implement the new trading engine in a parallel module tree instead of incrementally mutating the legacy `weather/*` strategy.

## Consequences

Positive:

- adapter reuse lowers rewrite cost
- portfolio and settlement integration remain available
- old and new behavior can coexist during migration

Negative:

- legacy and rewrite code will coexist for a period
- package structure remains partially historical until cleanup

## Follow-Up

- Freeze legacy strategy modules.
- Build the rewrite under `src/pm_path_arb/temperature/`.
- Cut over only after replay, backtest, and paper validation.

