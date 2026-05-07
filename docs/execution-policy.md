# Execution Policy

## Scope

This document describes the current execution behavior implemented by the temperature runtime. It is intentionally descriptive, not aspirational.

## Entry Submission

- `buy_yes`
  - priced with a passive quote derived from fair value and the current bid.
  - rejected if the quote would cross the spread.
- ordinary same-day `buy_no`
  - rejected if `best_ask` is missing or below `buy_no_min_entry_price`.
  - usually quoted at `best_ask`.
  - if the spread is wider than 5 ticks and `best_bid` exists, quoted at `best_bid` instead.
- breakout / pullback `buy_no`
  - use the live ask side directly.
  - new-high breakout can use `best_ask + tick`.
  - breakout entry cap uses `POLYMARKET_TEMPERATURE_BREAKOUT_BUY_NO_MAX_ENTRY_PRICE` against the actual breakout quote.

Entry EV subtracts the Polymarket temperature taker fee using the venue fee-rate
lookup for the relevant token. Ordinary and breakout `buy_no` entry scoring use
the same fee-adjusted EV before risk approval.

## Scheduler Reality

- The planner can emit both `buy_yes` and `buy_no` entry intents.
- The batch scheduler currently forwards only risk-approved `buy_no` entry intents to execution.
- Protected-band YES baskets are kept out of `ExecutionIntent` generation and
  cannot be submitted by live execution. Qualified signals are written to a
  dedicated paper journal as simulated basket openings, de-duplicated by event,
  protected anchor, and remaining YES leg set. Already-invalidated legs are
  excluded. A basket is only marked qualified when every remaining YES leg has
  top-ask depth, the same taker size can be filled immediately across all legs,
  and the remaining top-ask sum is at most 0.96; the simulated basket size is the
  minimum top-ask size across those legs. Live runs also require the effective
  available balance, after the configured cash buffer, to cover the full basket
  notional for that executable size. Paper settlement waits for a finalized
  official observation and records payout plus realized PnL in the same journal.
- Pre-breakout observations record taker and maker `buy_no` entry prices for
  the current observed-high bucket from event-local midnight until the official
  forecast predicted peak local time. Breakout probability is a local
  observation/METAR nowcast; the official forecast high is only used for the peak
  window and audit context. Taker paper lifecycle entries require `breakout_ready`
  warming, visible NO ask depth across the best three ask levels for the
  simulated size, a three-level simulated taker VWAP at or below the entry cap,
  and positive net entry EV. Weak or candidate warming remains diagnostic only. A maker paper quote is
  diagnostic only unless a real fill source is added, so it is not recorded as an
  opened position.
- Pre-breakout live entries use only the qualified taker path, are tagged with
  `entry_source=pre_breakout`, use the configured pre-breakout share count, and
  recheck the best three NO ask levels immediately before submitting a FAK order.
  If the first three ask levels can fill the target size and their simulated
  VWAP is at or below the entry cap, the FAK limit price is set to the last ask
  level required to fill that size. Live entries are vetoed late in the window when the official forecast high lacks
  headroom to the next bucket and are blocked after a same-token taker paper
  record settles as a finalized non-breakout loss.

## Repricing

- Entry review runs on each `t1`.
- Ordinary `buy_no` orders use a fixed 180-second recheck window before routine replacement.
- General quote-age handling still exists through `max_quote_age_seconds`.
- A stale ordinary `buy_no` is replaced with:
  - `best_bid` on a wide spread, or
  - `best_ask` otherwise.
- ordinary `buy_no` entry orders are canceled if the live ask drops below `buy_no_min_entry_price` or rises above `buy_no_max_entry_price`.

## Exit Behavior

- Passive exits are built from fair value and the current ask.
- If the position has reached the configured passive-exit inventory threshold, the exit quote can be forced to `0.99`.
- `required_exit` may use `best_bid` when available, which is more aggressive than the passive path.
- Ordinary `buy_no` observed-bucket stop loss is gated by local time and by the
  official predicted peak local time window. For non-finalized observations,
  the runtime only treats an observed bucket as a possible final high when that
  bucket was touched within +/- 90 minutes of the official predicted peak time
  and that touch has aged past the confirmation window. Touches outside that
  predicted-peak window, including overnight first touches, do not open this
  stop-loss path. If the forecast still points above the observed bucket, the
  runtime delays the required exit while the move can still be warming-through;
  observed stalling then re-enables the stop, with clear clouds extending and
  blocked cloud / rain / fog shortening the confirmation window.

## Maker-Only Reality

- `maker_only` remains a field on `ExecutionIntent`.
- The runtime does not treat maker-only as a hard invariant.
- Live execution submits the requested price directly and does not independently enforce a maker-only venue order type for every path.

## Maintenance

- Next-day `buy_no` re-anchor and stale-anchor cancellation are no longer part of the runtime.
- Maintenance still synthesizes fair values for held `buy_no` positions when only the live ask is available and an exit decision is needed.

## Reconciliation

- Reconciliation records mismatches and refreshes local order / position state from venue observations.
- A mismatch does not automatically pause the trading loop.
