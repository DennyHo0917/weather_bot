# Execution Policy

## Principle

Execution exists to preserve model edge, not to force fills. The system is maker-only and must remain maker-only through entry, repricing, and exit.

## Inputs

The execution layer receives:

- risk-approved candidate,
- latest fair value,
- latest order book,
- current open-order state,
- current position state,
- execution config from `.env`.

## Entry Quote Construction

For a `YES` entry:

1. compute the maximum economically acceptable entry price,
2. compute the best passive improvement over the current bid,
3. choose the lower of those two values,
4. reject the quote if it would cross the spread or violate min size / tick rules.

In formula form:

- `economic_ceiling = floor_to_tick(max_entry_price - entry_buffer_ticks * tick_size)`
- `passive_improvement = best_bid + maker_tick_improvement * tick_size`
- `entry_quote = min(economic_ceiling, passive_improvement)`

Phase-1 edge-case rules:

- if `best_bid` is missing, set `passive_improvement = tick_size`,
- if `best_ask` is missing, do not place a new quote,
- if `best_bid >= best_ask`, treat the book as invalid and do not place a new quote,
- submitted size must be rounded down to venue lot constraints,
- if rounded size falls below `min_order_size`, reject the intent.

Reject when:

- `entry_quote >= best_ask`,
- `entry_quote <= 0`,
- resulting EV is not positive,
- quote would exceed configured caps,
- book is stale or malformed.

## Repricing Policy

Repricing happens only on `t1`.

At each `t1`, the system evaluates:

- fill status,
- latest fair value,
- latest book shape,
- remaining time to resolution,
- risk state,
- current reprice count.

Allowed actions:

- keep resting order unchanged,
- cancel and replace with a better passive price,
- cancel and do not replace,
- mark the event locked and stop quoting.

For next-day `buy_no`, the policy is stricter than normal `t1` repricing:

- the system still refreshes the official forecast every cycle,
- the first eligible official forecast becomes the event's anchor center,
- later official updates do not immediately move live trading,
- a re-anchor requires a persistent shift:
  - at least `next_day_shift_threshold_c` or `next_day_shift_threshold_f`,
  - confirmed by `next_day_shift_confirmations` consecutive refreshes,
  - while still at least `next_day_shift_min_hours_before_target_day` before the target city's local day starts,
- once that re-anchor is confirmed, stale resting next-day `buy_no` entry orders from the old thesis are canceled,
- already filled inventory is not force-rotated just because the forecast drifted.

Reprice formula:

- `next_passive_improvement = current_quote + reprice_step_ticks * tick_size`
- `next_quote = min(economic_ceiling_now, next_passive_improvement)`

Reprice preconditions:

- the quote must have rested for at least `min_quote_lifetime_seconds`,
- no reprice occurs while the order is in an ambiguous external state,
- partial fills preserve the remaining quote only if the residual size still exceeds venue minimum size.

Repricing stops when any of the following becomes true:

- `next_quote >= best_ask`,
- `next_quote > economic_ceiling_now`,
- max reprices reached,
- quote age exceeds limit,
- thesis is no longer positive EV,
- event is too close to resolution.

## Exit Quote Construction

For an existing `YES` position, exit also stays passive.

1. compute the minimum acceptable exit price,
2. compute a passive improvement over the current ask,
3. choose the higher of those two values,
4. reject the exit order if it would cross the spread or if liquidity is too poor to justify churn.

In formula form:

- `economic_floor = ceil_to_tick(min_exit_price + exit_buffer_ticks * tick_size)`
- `passive_ask_improvement = best_ask - maker_tick_improvement * tick_size`
- `exit_quote = max(economic_floor, passive_ask_improvement)`

Reject when:

- `exit_quote <= best_bid`,
- resulting exit is worse than the hold decision,
- position is already in an unresolved order transition.
- if `best_ask` is missing, do not create a new exit order,
- if `best_bid >= best_ask`, treat the book as invalid and hold.

## Order Ownership Rules

- every submitted order must be associated with one candidate id or position id,
- ambiguous submission results move the order to `error_pending_reconcile`,
- no second order may be created for the same intent until reconciliation completes.

## Churn Control

The system must guard against fake activity that does not improve EV.

Required controls:

- maximum reprices per order,
- maximum unfilled churn per event,
- minimum quote lifetime unless the thesis breaks,
- pause new quoting if churn indicates the market is too thin or too reactive.

Phase-1 defaults for these controls are defined in `config-contract.md`.

## Event Lock Policy

An event becomes `locked` when:

- time to resolution is below the configured minimum lifecycle window,
- the number of remaining `t1` cycles is too small for a sane maker lifecycle,
- provider freshness can no longer be maintained.

When locked:

- no new entries,
- optional passive exits still allowed if risk requires them,
- all lifecycle decisions continue to be logged.

Phase-1 lock threshold:

- an event is locked when fewer than `min_lifecycle_t1_cycles` repricing cycles remain before resolution.

## Design Consequences

- execution must remain a thin policy layer on top of pricing and risk,
- execution must never recompute fair value independently,
- maker-only discipline is a hard invariant, not a best effort preference.
