# Strategy Spec

## Objective

Trade only when the internal model-derived fair value for a city temperature bucket exceeds the market-implied price by a positive margin large enough to remain profitable after fees, quote placement constraints, and expected execution slippage.

See also:

- `profit-engine.md`
- `probability-engine.md`
- `execution-policy.md`
- `data-flow.md`

## Market Universe

- Only events for cities listed in `.env`.
- Only same-day city temperature events.
- Only events with multiple temperature outcomes for the same city/date.
- Only active, tradable markets with valid CLOB token ids and observable order books.

## Trade Direction

- Entry: `BUY YES` only.
- Exit: reduce or close existing `YES` positions by passive sell orders when exit conditions are met.
- The system does not initiate `NO` positions.

## Forecasting Inputs

- The pricing engine must use multiple forecast models.
- Every provider must be normalized into a common internal schema.
- All temperatures are converted to Celsius internally.
- The system builds a probability distribution over the event's possible maximum temperature outcomes.

## Minimum Forecasting Requirements

- At least 3 forecast sources enabled in production.
- Each source contributes:
  - provider timestamp,
  - forecasted daily high,
  - optional hourly trajectory,
  - optional confidence or ensemble spread,
  - source freshness metadata.
- The ensemble method must be deterministic and documented.
- The phase-1 deterministic algorithm is defined in `probability-engine.md`.

## Fair Value Construction

1. Build a normalized city/day forecast set from all enabled sources.
2. Convert forecast inputs into an internal probability distribution over integer Celsius outcomes.
3. Map those probabilities into Polymarket bucket probabilities.
4. Convert bucket probabilities into fair values.
5. Compare fair values against observable maker entry prices.
6. Trade only when `EV_net > entry_threshold`.

Important:

- fair value must be computed independently from market ranking,
- the strategy is not allowed to reuse market probability as a weighting signal,
- early exit may improve realized returns, but entry approval must stand on resolution EV first.

## Entry Formula

The implementation must explicitly compute:

- `p_model`: internal probability for a bucket
- `p_entry`: expected maker fill price
- `fee_cost`
- `fill_penalty`
- `ev_net = p_model * payout - p_entry - fee_cost - fill_penalty`

The phase-1 formulas for `max_entry_price`, `min_exit_price`, and `fill_penalty` are defined in `probability-engine.md`.

## Entry Rules

- Only maker quotes are allowed.
- The system never crosses the spread.
- The system never posts if forecast freshness is stale.
- The system never posts if order book depth is missing or invalid.
- The system may open one or more adjacent bucket positions in the same event, but only if each candidate is positive EV and risk limits allow it.
- Phase-1 adjacency is frozen at a maximum of 2 buckets per event.

## Order Maintenance

- `t0`: city-local strategy activation time, derived from configuration.
- `t1`: fixed order maintenance interval.
- At each `t1`, the system checks:
  - whether the order filled,
  - whether the book moved,
  - whether the thesis changed,
  - whether the remaining EV still justifies the quote.
- If the order is not filled and EV remains positive, the quote may be raised passively according to the current book.
- Repricing must stay maker-only.
- Repricing must stop when the next passive price would violate EV or risk constraints.
- Repricing logic is specified in `execution-policy.md`.

## Exit Rules

Early exit is allowed and expected.

The system should attempt to reduce or close an existing `YES` position when one or more conditions are true:

- updated fair value falls below the current market by more than the exit threshold,
- the forecast distribution materially shifts away from the held bucket,
- time-to-resolution becomes too short relative to remaining edge,
- risk policy requires inventory reduction.

Exit orders must also be maker-only.
Exit policy is specified in `execution-policy.md`.

## Non-Goals For The Rewrite

- No discretionary/manual forecast interpretation inside the strategy engine.
- No dependence on social sentiment or X-post summaries.
- No single-source trading logic.

## Open Strategy Parameters

- paid-provider enablement by environment
- city/month calibration table availability

These parameters must be configured through the contract defined in `config-contract.md`.
