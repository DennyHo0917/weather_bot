# State Machines

## Purpose

The rewrite should not encode lifecycle rules as scattered `if/else` branches. This document defines the allowed states and transitions for the major runtime objects.

## 1. Run State Machine

States:

- `bootstrapping`
- `ready`
- `degraded`
- `paused`
- `stopped`

Allowed transitions:

- `bootstrapping -> ready`
  - config, adapters, and minimum provider quorum are available.
- `bootstrapping -> paused`
  - manual kill switch or fatal preflight failure.
- `ready -> degraded`
  - non-fatal provider loss or partial data degradation while still safe to continue holding and reconciling.
- `degraded -> ready`
  - required health recovers.
- `ready -> paused`
  - risk breach, lost quorum, parser drift, or reconciliation mismatch.
- `degraded -> paused`
  - degradation crosses the safe-trading boundary.
- `paused -> ready`
  - operator resumes after state is verified clean.
- `* -> stopped`
  - process shutdown.

Invariant:

- new entries are allowed only in `ready`.

## 2. Market State Machine

States:

- `discovered`
- `normalized`
- `eligible`
- `tradable`
- `locked`
- `resolved`
- `archived`
- `rejected`

Allowed transitions:

- `discovered -> normalized`
  - market payload parsed successfully.
- `normalized -> eligible`
  - passes city/date/type rules.
- `eligible -> tradable`
  - active order book and timing window are valid.
- `eligible -> rejected`
  - fails timing, resolution, or schema checks.
- `tradable -> locked`
  - event close to resolution; no new quotes allowed.
- `locked -> resolved`
  - official outcome published.
- `resolved -> archived`
  - settlement and audit completed.

Invariant:

- only `tradable` markets may generate new entry candidates.

## 3. Forecast State Machine

States:

- `missing`
- `fetched`
- `normalized`
- `ensembled`
- `stale`
- `invalid`
- `archived`

Allowed transitions:

- `missing -> fetched`
  - raw provider data received.
- `fetched -> normalized`
  - payload parsed into `ProviderForecast`.
- `normalized -> ensembled`
  - provider quorum and normalization checks passed.
- `normalized -> invalid`
  - schema failure or impossible value.
- `ensembled -> stale`
  - freshness threshold exceeded.
- `stale -> ensembled`
  - refreshed successfully.
- `ensembled -> archived`
  - event resolved and snapshot retained for replay.

Invariant:

- pricing may only consume `ensembled` forecasts.

## 4. Candidate State Machine

States:

- `identified`
- `priced`
- `risk_rejected`
- `risk_approved`
- `execution_planned`
- `expired`

Allowed transitions:

- `identified -> priced`
  - bucket fair value computed.
- `priced -> risk_rejected`
  - EV or cap rules fail.
- `priced -> risk_approved`
  - EV and risk pass.
- `risk_approved -> execution_planned`
  - a valid maker quote exists.
- `risk_approved -> expired`
  - the book moved or the thesis decayed before quoting.

Invariant:

- only `execution_planned` candidates can create orders.

## 5. Order State Machine

States:

- `planned`
- `submitting`
- `resting`
- `partial_fill`
- `filled`
- `cancel_pending`
- `canceled`
- `expired`
- `rejected`
- `error_pending_reconcile`

Allowed transitions:

- `planned -> submitting`
  - execution adapter is called.
- `submitting -> resting`
  - exchange accepts order.
- `submitting -> rejected`
  - exchange rejects order.
- `resting -> partial_fill`
  - partial execution observed.
- `resting -> filled`
  - full execution observed.
- `resting -> cancel_pending`
  - reprice, risk exit, or shutdown.
- `cancel_pending -> canceled`
  - cancellation confirmed.
- `resting -> expired`
  - event closed or quote age exceeded.
- `submitting -> error_pending_reconcile`
  - network ambiguity; ownership unknown.
- `error_pending_reconcile -> resting`
  - reconciliation confirms live order.
- `error_pending_reconcile -> canceled`
  - reconciliation confirms no live order.

Invariant:

- `resting` and `partial_fill` orders must have an owning market, quote rationale, and latest fair value snapshot id.

## 6. Position State Machine

States:

- `none`
- `opening`
- `open`
- `reducing`
- `closed`
- `settled`
- `orphaned_needs_reconcile`

Allowed transitions:

- `none -> opening`
  - first fill observed.
- `opening -> open`
  - the position has stable inventory and thesis state.
- `open -> reducing`
  - passive exit order is live.
- `reducing -> open`
  - exit order canceled and inventory remains.
- `reducing -> closed`
  - exit fully fills.
- `open -> settled`
  - event resolves with remaining inventory.
- `open -> orphaned_needs_reconcile`
  - external portfolio no longer matches internal ledger.
- `orphaned_needs_reconcile -> open`
  - reconciliation restores consistent inventory.

Invariant:

- every `open` position must reference both entry thesis and latest thesis.

## 7. Resolution State Machine

States:

- `awaiting_official_result`
- `resolved_yes`
- `resolved_no`
- `redeem_pending`
- `redeemed`
- `archived`

Allowed transitions:

- `awaiting_official_result -> resolved_yes`
- `awaiting_official_result -> resolved_no`
- `resolved_yes -> redeem_pending`
- `redeem_pending -> redeemed`
- `resolved_yes -> archived`
- `resolved_no -> archived`
- `redeemed -> archived`

Invariant:

- archived events must be replayable from stored snapshots and decision logs.
