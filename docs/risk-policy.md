# Risk Policy

## Principles

- Preserve capital first.
- Do not trade without a measurable edge.
- Do not let one city/day dominate the portfolio.
- Do not convert a maker-only system into hidden taker behavior via aggressive repricing.

## Hard Rules

- Only configured cities may be traded.
- Only positive-EV candidates may be traded.
- Only maker orders may be submitted.
- Only fixed-cap sizing is allowed in the first rewrite.
- If market data or forecast data is stale, do not trade.

## Risk Buckets

The implementation must support fixed notional caps at all of the following levels:

- per order
- per bucket
- per event
- per city-day
- global portfolio

Phase-1 default caps:

- per order: `20 USD`
- per bucket: `40 USD`
- per event: `60 USD`
- per city-day: `60 USD`
- global portfolio: `120 USD`

All caps remain independently configurable.

## Inventory Rules

- Maximum number of simultaneously active buckets per event must be capped.
- Maximum aged inventory before forced reevaluation must be capped.
- Existing positions must be reevaluated every `t1`.

Phase-1 defaults:

- maximum buckets per event: `2`
- maximum position age before forced reduction review: `8 * t1`
- new entry suppression begins as soon as an event reaches the `locked` state

## Market Integrity Rules

Do not trade when any of the following are true:

- order book is missing,
- tick size or min order size is invalid,
- market is near resolution and quote lifecycle is too short,
- the event resolves to a specific station but no successful provider is aligned to that station-level contract,
- forecast providers disagree beyond a configured tolerance,
- provider timestamps exceed freshness limits.

Phase-1 defaults:

- max provider disagreement for new entries: `2.5C`
- soft staleness threshold: `90 minutes`
- hard staleness threshold: `180 minutes`

Station-alignment rule:

- if `resolution_source.station_id` or `resolution_source.station_name` is present, at least one successful or stale provider forecast must report a station-level `contract_alignment_mode`;
- `city_coordinates_fallback`, `reference_surface_only`, `historical_reference_only`, and failed pre-alignment fetches are not sufficient for live or paper entry approval;
- this gate sits before normal cap sizing and duplicate-inventory checks.

## Kill Switches

The new system must support:

- manual global kill switch,
- daily loss kill switch,
- consecutive execution failure kill switch,
- stale data kill switch,
- excessive unfilled quote churn kill switch.

Phase-1 defaults:

- daily loss limit: `30 USD`
- consecutive execution failure limit: `3`
- maximum unfilled churn per event: `8`

## Required Risk Metrics

- gross notional at risk
- event-level concentration
- city-level concentration
- open order reserved collateral
- realized PnL
- unrealized PnL
- canceled/repriced order counts
- forecast disagreement score

## Open Items

- production tuning based on replay/backtest evidence
- calibration-table rollout by city and season
- optional paid-provider enablement by environment

## Forced Reduction Rules

Forced reduction begins when any of the following is true:

- daily loss kill switch has triggered,
- city-day or global cap is breached due to fills,
- the event is `locked` and inventory remains,
- latest fair value drops at least `0.03` below the average entry price,
- forecast freshness is beyond the hard staleness threshold.

Forced reduction actions:

1. cancel resting entry orders for the event,
2. block new entries for the event,
3. allow only passive exit intents,
4. if no economically acceptable passive exit exists, keep holding but continue reevaluation on each `t1`.
