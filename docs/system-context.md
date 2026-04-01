# System Context

## Mission

Build a temperature-only trading system that turns multi-model weather information into disciplined maker-only trades on Polymarket.

## Internal Subsystems

- `catalog`
  - discovers and normalizes market events and buckets.
- `forecast`
  - fetches provider data and builds a city/day temperature distribution.
- `alpha`
  - extracts pre-resolution features, applies residual and uncertainty corrections, and ranks opportunities above baseline EV.
- `pricing`
  - maps the distribution into bucket fair values and net EV.
- `risk`
  - enforces fixed caps, freshness limits, disagreement limits, and kill switches.
- `execution`
  - converts approved candidates into maker orders, reprices, and exits.
- `portfolio`
  - tracks positions, open orders, and thesis state.
- `persistence`
  - stores snapshots, decision logs, and replay data.
- `orchestration`
  - runs the cycle by city and by runtime mode.
- `replay` / `backtest`
  - re-run the same logic on recorded or historical inputs.

## External Dependencies

### Trading Venue

- Polymarket Gamma API for discovery.
- Polymarket CLOB public API for book data.
- Polymarket CLOB trading API for order actions.
- Polymarket Data API for positions and activity.
- Polymarket relayer for settlement-compatible workflows.

### Weather Inputs

- machine-readable forecast providers,
- reference-only weather surfaces,
- historical climate source for calibration and sanity checks.

### Operator Inputs

- `.env` and config files,
- runtime mode selection,
- manual kill switch,
- deployment environment.

### Runtime Storage

- decision logs,
- snapshot store,
- replay datasets,
- metrics and logs.

## Trust Boundaries

The system must assume all external data can be late, malformed, incomplete, or behaviorally changed.

Therefore:

- raw market payloads are trusted only inside adapters,
- raw forecast payloads are trusted only inside adapters,
- business logic runs only on normalized internal models,
- execution does not trust its own prior assumptions without reconciliation.

## Safety Boundary

The system must fail to `no-trade` when:

- provider quorum is lost,
- parsing fails,
- freshness rules fail,
- risk state is unknown,
- order ownership is inconsistent.

It must never "best effort" into live trading when the state is ambiguous.

## Operator Mental Model

An operator should think of the system as six linked loops:

1. discover the right market,
2. price the event better than the market,
3. optionally improve the baseline estimate with alpha correction,
4. check whether the edge survives costs,
5. quote passively,
6. reevaluate on `t1`,
7. reconcile and archive.

## Engineer Read Order

For implementation work:

1. read `profit-engine.md`,
2. read `data-flow.md`,
3. read `state-machines.md`,
4. read `source-tree.md`,
5. read `external-contracts.md`,
6. then start coding.
