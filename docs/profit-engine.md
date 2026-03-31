# Profit Engine

## Core Thesis

The strategy is profitable only if it can estimate the probability of each temperature bucket more accurately than the market is currently pricing it, then monetize that gap with maker-only execution.

This is not a generic "weather goes up or down" bet. It is a repeated mispricing trade:

1. estimate a city/day temperature distribution,
2. map that distribution into market bucket probabilities,
3. compare model probability with market price,
4. trade only when the gap remains positive after costs and execution penalties.

## What Counts As Edge

Real edge comes from the combination of:

- multiple independent weather models,
- correct normalization into one internal temperature distribution,
- correct mapping from temperature outcomes to Polymarket bucket outcomes,
- correct net-EV filtering after fees and fill assumptions,
- disciplined maker-only execution,
- early exit when the thesis weakens or the market overprices the held bucket.

## What Does Not Count As Edge

The following do not qualify as strategy edge:

- buying what the market already thinks is most likely,
- ranking buckets partly by the market's own probability,
- using a single public forecast source as the thesis,
- assuming a posted quote will fill at the desired size,
- relying on PnL screenshots from other traders,
- treating early exit as guaranteed liquidity.

## Profit Formula

For a single `YES` share with payout `1.00` at resolution:

`EV_hold = p_model - p_entry - fee_entry - fill_penalty - stale_data_penalty`

Where:

- `p_model` is the internal bucket probability,
- `p_entry` is the expected maker fill price,
- `fee_entry` is the expected fee cost,
- `fill_penalty` is the cost of assuming a favorable fill that may not happen,
- `stale_data_penalty` discounts edge when forecast freshness is weak.

The strategy enters only when `EV_hold > entry_threshold`.

## Early Exit Economics

The system is allowed to sell an existing `YES` position before resolution, but early exit is not the basis for entry approval.

Entry approval must stand on its own resolution EV.

Early exit is used for:

- reducing variance,
- releasing capital,
- harvesting repricing when the market moves toward fair value,
- cutting weakened positions before resolution.

For an existing position:

`EV_exit_delta = p_exit_net - hold_value_net`

If the expected value of exiting now exceeds the expected value of continuing to hold, and the exit can be done passively, the position should be reduced or closed.

## Where The System Makes Money

The profit stack has four layers:

### 1. Probability Advantage

The model estimates bucket probabilities better than the quoted market.

### 2. Price Capture

The execution layer buys only at passive prices that preserve positive EV.

### 3. Repricing Capture

If the market later moves toward the model's fair value, the system can sell passively above entry and realize gains before settlement.

### 4. Capital Reuse

By exiting weakened or already-repriced positions, capital becomes available for the next mispriced event.

## Example

Suppose the ensemble assigns a bucket probability of `0.38`.

- passive `YES` quote can be posted at `0.29`,
- expected fees and penalties sum to `0.02`,
- net edge is `0.38 - 0.29 - 0.02 = 0.07`.

This is a valid candidate if risk policy allows it.

If the market later reprices to `0.44` while the refreshed fair value is `0.41`, the system may exit passively because the position is now overpriced by the market even though it was underpriced at entry.

## Failure Modes

Most bad trades will come from one of these failures:

- stale or lagging forecast data,
- model correlation mistaken for independent confirmation,
- incorrect bucket parsing,
- incorrect resolution-source interpretation,
- false edge caused by assuming fills that do not happen,
- excessive repricing that destroys maker discipline,
- holding after the thesis has decayed.

## Design Implications

The codebase must enforce the following:

- fair value must be computed independently from market ranking,
- raw provider payloads must be normalized before business logic sees them,
- entry approval must include fees and fill penalties,
- exit logic must reuse the same fair value engine as entry logic,
- every decision must be logged so realized PnL can be decomposed into model quality, execution quality, and risk behavior.
