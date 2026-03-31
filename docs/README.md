# Temperature Rewrite Docs

This directory defines the rewrite contract for the temperature-only Polymarket trading system.

## Status

- Rewrite target: approved
- Scope: temperature markets only
- Repository strategy: reuse the current repo and existing Polymarket adapters
- Implementation strategy: keep the old `weather/*` implementation frozen, build the new system in parallel

## Onboarding Path

An engineer joining the project should read the documents in this order:

1. `glossary.md`
2. `product-scope.md`
3. `profit-engine.md`
4. `probability-engine.md`
5. `market-eligibility.md`
6. `forecast-sources.md`
7. `strategy-spec.md`
8. `execution-policy.md`
9. `risk-policy.md`
10. `data-model.md`
11. `schema-contract.md`
12. `data-flow.md`
13. `state-machines.md`
14. `system-context.md`
15. `architecture.md`
16. `source-tree.md`
17. `external-contracts.md`
18. `config-contract.md`
19. `runtime-modes.md`
20. `observability-spec.md`
21. `replay-dataset-spec.md`
22. `test-plan.md`
23. `ops-runbook.md`
24. `migration-plan.md`
25. `adr/0001-rewrite-inside-current-repo.md`

## Quick Orientation

- `profit-engine.md` explains where the expected value comes from and what does not count as edge.
- `probability-engine.md` freezes the deterministic ensemble, bucket mapping, and candidate-selection math.
- `data-flow.md` explains the full end-to-end runtime path from config to settlement.
- `state-machines.md` defines lifecycle rules so the implementation does not collapse into ad hoc branching.
- `source-tree.md` defines the target repository layout for the rewrite.
- `config-contract.md` defines which knobs live in `.env` and which remain code constants.

## Decisions Already Fixed

- Only trade temperature markets.
- Only trade daily city temperature events that expose multiple temperature outcomes.
- Only buy `YES`.
- Early exit before settlement is allowed.
- Only trade cities explicitly listed in `.env`.
- Forecasting must be multi-model, not single-source.
- Execution is maker-only.
- Order maintenance uses a fixed `t1` check; if not filled, quote may be raised passively based on the order book.
- Position sizing uses a fixed risk cap, not Kelly sizing.
- The new system must support both replay/backtest and live/paper workflows.
- Market eligibility is the wide version:
  - exact buckets, bounded ranges, and open-ended buckets are all allowed when they belong to the same city/day temperature event.

## Current Open Items

These are no longer blockers for core implementation, but they still need tuning or operational confirmation before production rollout.

- Confirm which optional paid providers are actually licensed and enabled in the first live deployment.
- Replace phase-1 default calibration fallback with historical calibration tables once datasets are ready.
- Tune EV thresholds and risk caps with replay/backtest evidence before live capital is increased.
