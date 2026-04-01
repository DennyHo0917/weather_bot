# External Contracts

## Polymarket Interfaces To Reuse

- Gamma API
  - market and event discovery
- CLOB public API
  - order book snapshots
  - fee rate
- CLOB trading API
  - authenticated order creation, posting, cancellation
- Data API
  - positions, activity, account value
- Relayer
  - settlement and redemption support

## Existing Internal Adapters

These are the canonical adapter entry points unless a hard limitation is discovered:

- `src/pm_path_arb/infra/polymarket/gamma.py`
- `src/pm_path_arb/infra/polymarket/clob_public.py`
- `src/pm_path_arb/infra/polymarket/clob_trading.py`
- `src/pm_path_arb/infra/polymarket/data_api.py`
- `src/pm_path_arb/infra/polymarket/relayer.py`

## Weather Provider Contract

Every forecast provider adapter must return a normalized record with:

- provider name
- city key
- target date
- fetched timestamp
- provider forecast timestamp
- daily high in Celsius
- optional hourly highs in Celsius
- optional model spread or confidence metadata
- raw-source trace metadata

## Forecast Ensemble Contract

The ensemble builder must produce:

- normalized provider set
- provider freshness status
- provider disagreement metrics
- final probability distribution over integer Celsius outcomes
- audit metadata describing how the distribution was produced

## Alpha Artifact Contract

When the alpha layer is enabled, runtime must also consume:

- feature schema version,
- model manifest,
- residual model artifact,
- uncertainty model artifact,
- optional calibration table.

These artifacts are local runtime dependencies, not remote services in phase-1.

The alpha artifact contract is defined in:

- `temperature-alpha-feature-schema.md`
- `temperature-alpha-artifacts.md`

Runtime must reject artifacts on schema mismatch and degrade to baseline-only.

## Market Normalization Contract

Each discovered market bucket must include at minimum:

- city key
- target date
- event id / slug
- token id
- bucket boundaries in Celsius
- current best bid / best ask
- tick size
- min order size
- resolution source metadata

## Execution Contract

The execution layer receives:

- candidate bucket
- internal fair value
- expected maker price
- EV metrics
- risk approval result

The execution layer returns:

- no-trade decision, or
- create/reprice/cancel/exit order instruction with full reasoning

## Reliability Requirements

- all external requests must be timeout bounded;
- all provider responses must be freshness checked;
- external payload parsing must be explicit and typed;
- failures must degrade safely to no-trade, not best-effort trading.
