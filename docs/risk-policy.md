# Risk Policy

## Batch-Level Gates

New entries are rejected for the whole batch when:

- the manual kill switch is active,
- the forecast snapshot is not fresh,
- the same-day official observation trading guard paused the market,
- provider disagreement exceeds `POLYMARKET_TEMPERATURE_FORECAST_MAX_DISAGREEMENT_C`
  for non-`buy_no` candidates. `buy_no` candidates are exempt because their
  active forecast inputs are official Wunderground forecast / observation data.

## Candidate-Level Gates

Each candidate is then checked for:

- strictly positive EV,
- event not locked,
- tradable expected entry price,
- minimum order size after applying the configured share count.

Additional `buy_no` rules:

- ordinary `buy_no` is blocked when the live ask is below `buy_no_min_entry_price`,
- ordinary `buy_no` cannot add if the token already has a pending exit order,
- ordinary, breakout, pullback, and pre-breakout positions each size against their own active source inventory,
- breakout candidates require `BREAKOUT_ORDER_SHARES`,
- pullback candidates require `PULLBACK_ORDER_SHARES`,
- pre-breakout candidates require `PRE_BREAKOUT_ORDER_SHARES`.

## Observation / Alignment Rules

- If a contract resolves against a named station, `buy_yes` requires at least one aligned provider.
- `buy_no` is currently exempt from that station-alignment rejection path.
- Same-day breakout and pullback `buy_no` require a successful official observation snapshot.
- Ordinary same-day `buy_no` risk approval does not require that official
  observation snapshot, but ordinary same-day candidate generation requires a
  successful same-day observation with latest and observed high values.
- Ordinary same-day `buy_no` risk checks no longer read primary provider hourly
  forecasts or the removed configured local entry gate.
- When ordinary same-day `buy_no` generation does have a successful official
  observation, it skips current/near-observed buckets after the local nowcast
  guard time if the official forecast high remains materially above the
  observed high.
- Once the first same-day official observation point appears, the runtime pauses the market if that feed goes more than `POLYMARKET_TEMPERATURE_SAME_DAY_OBSERVATION_MAX_AGE_MINUTES` without an update.
- Once the local same-day observation guard time passes, the runtime pauses the whole market if the official observation feed is unavailable or still too sparse.

## Active Size Controls

- `POLYMARKET_TEMPERATURE_ORDER_SHARES`
- `POLYMARKET_TEMPERATURE_BREAKOUT_ORDER_SHARES`
- `POLYMARKET_TEMPERATURE_PULLBACK_ORDER_SHARES`
- `POLYMARKET_TEMPERATURE_PRE_BREAKOUT_ORDER_SHARES`

These are the active entry-size controls used by the risk policy today.

## Compatibility Fields

The config still exposes:

- per-order notional cap,
- per-bucket notional cap,
- per-event notional cap,
- per-city-day notional cap,
- global notional cap,
- max buckets per event,
- daily loss limit.

Those fields are retained for compatibility and future work, but the current risk approval path does not enforce them as hard entry blockers.
