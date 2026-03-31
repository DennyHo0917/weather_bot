# Product Scope

## Goal

Build a temperature-only Polymarket trading system that prices city daily temperature markets from a multi-model forecast distribution and trades only when the market is mispriced relative to the internal fair value model.

## In Scope

- Polymarket daily city temperature markets.
- Markets where a single city/date event exposes multiple temperature outcomes through separate `YES/NO` contracts.
- Trading only the `YES` side of eligible temperature buckets.
- Passive maker order placement and passive repricing.
- Early exit of previously acquired `YES` positions before resolution.
- Market discovery only for cities configured in `.env`.
- Paper trading, replay/backtest, and live trading.
- Portfolio and settlement integration using existing Polymarket infrastructure.

## Out Of Scope

- Rain, snow, cloudy, sunny, humidity, wind, or other non-temperature weather markets.
- Climate or long-horizon seasonal markets.
- Markets outside the configured city allowlist.
- Taker execution.
- Kelly sizing in the first rewrite.
- Social-copy trading, signal mirroring, or following named accounts.

## Product Boundaries

- The system is a trading engine, not a generic weather analytics platform.
- The system may use multiple weather sources, but the only executable output is a Polymarket trade decision.
- Settlement and redemption are supporting workflows, not the core alpha engine.

## First Release Acceptance

The first rewrite release is acceptable only if it can:

- discover eligible temperature events for configured cities,
- build a normalized probability distribution from multiple forecast models,
- map that distribution into Polymarket bucket fair values,
- compute net EV for candidate trades,
- place and maintain maker-only `YES` orders,
- exit positions early when the thesis deteriorates,
- run in replay/backtest and paper mode with deterministic outputs.

