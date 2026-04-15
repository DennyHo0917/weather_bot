# Product Scope

## Goal

Operate a temperature-only Polymarket trading system that converts weather forecasts into bucket fair values, ranks opportunities, and submits live or paper trade intents through the temperature runtime.

## In Scope

- Polymarket daily city temperature markets.
- Global market discovery with optional city filtering from `.env`.
- Same-day `buy_no` entry logic, including ordinary, breakout, and pullback variants.
- Early exits and inventory maintenance for filled positions.
- Paper, replay, backtest, and live runtime support.
- Live reconciliation, settlement tracking, and redemption workflows.

## Current Runtime Boundaries

- Only same-day local events participate in paper/live entry and maintenance flows.
- The engine can still compute `buy_yes` candidates, but the scheduler currently executes only `buy_no` entries.
- Reconciliation mismatches are logged and used to refresh local state from the venue; they do not auto-pause trading.
- Position sizing is share-count based; notional caps remain compatibility config rather than active entry blockers.

## Out Of Scope

- Next-day `buy_no` re-anchor logic.
- Strict maker-only enforcement across every entry and maintenance path.
- Auto-pausing live trading purely because reconciliation found a mismatch.
- Non-temperature weather markets.
- Social-copy trading or discretionary signal following.
