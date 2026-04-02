# Temperature Rewrite Docs

This directory defines the rewrite contract for the temperature-only Polymarket trading system.

## Status

- Rewrite target: approved
- Scope: temperature markets only
- Repository strategy: reuse the current repo and existing Polymarket adapters
- Implementation strategy: keep the old `weather/*` implementation frozen, build the new system in parallel
- Current runtime status:
  - paper session entry: available
  - paper daemon entry: available
  - live execution gateway: available
  - live one-shot runtime: available
  - live daemon entry: available
  - live order/portfolio reconciliation loop: available
  - live daemon settlement watcher: available
  - live position resolution-state feedback after redeem: available
  - full documented forecast source matrix: available
  - calibration-table loader: available
  - replay/backtest tuning utility: available

## Onboarding Path

An engineer joining the project should read the documents in this order:

1. `glossary.md`
2. `product-scope.md`
3. `profit-engine.md`
4. `probability-engine.md`
5. `temperature-alpha-design.md`
6. `temperature-alpha-feature-schema.md`
7. `temperature-alpha-artifacts.md`
8. `temperature-alpha-implementation.md`
9. `temperature-alpha-training.md`
10. `market-eligibility.md`
11. `forecast-sources.md`
12. `strategy-spec.md`
13. `execution-policy.md`
14. `risk-policy.md`
15. `data-model.md`
16. `schema-contract.md`
17. `data-flow.md`
18. `state-machines.md`
19. `system-context.md`
20. `architecture.md`
21. `source-tree.md`
22. `external-contracts.md`
23. `config-contract.md`
24. `runtime-modes.md`
25. `observability-spec.md`
26. `replay-dataset-spec.md`
27. `test-plan.md`
28. `ops-runbook.md`
29. `migration-plan.md`
30. `adr/0001-rewrite-inside-current-repo.md`

## Quick Orientation

- `profit-engine.md` explains where the expected value comes from and what does not count as edge.
- `probability-engine.md` freezes the deterministic ensemble, bucket mapping, and candidate-selection math.
- `temperature-alpha-design.md` defines the next modeling layer: residual correction, uncertainty adjustment, and EV-driven opportunity ranking.
- `temperature-alpha-feature-schema.md` freezes the phase-1 feature names, units, and coverage rules.
- `temperature-alpha-artifacts.md` freezes the model-manifest and artifact compatibility contract.
- `temperature-alpha-implementation.md` turns that strategy into package boundaries, runtime insertion points, and fallback rules.
- `temperature-alpha-training.md` defines the offline label, feature, evaluation, and artifact lifecycle.
- `data-flow.md` explains the full end-to-end runtime path from config to settlement.
- `state-machines.md` defines lifecycle rules so the implementation does not collapse into ad hoc branching.
- `source-tree.md` defines the target repository layout for the rewrite.
- `config-contract.md` defines which knobs live in `.env` and which remain code constants.

## Current Code Entrypoints

- Paper one-shot:
  - `scripts/run_temperature_paper.py`
- Paper daemon:
  - `scripts/run_temperature_paper_daemon.py`
- Live one-shot:
  - `scripts/run_temperature_live.py`
- Live daemon:
  - `scripts/run_temperature_live_daemon.py`
- Replay/backtest tuning:
  - `scripts/run_temperature_tuning.py`
- Live execution adapter layer:
  - `src/pm_path_arb/temperature/execution/live.py`

These replace the old assumption that `scripts/run_live*.py` are the main rewrite entrypoints. Those older scripts still target the frozen legacy weather stack.

## Decisions Already Fixed

- Only trade temperature markets.
- Only trade daily city temperature events that expose multiple temperature outcomes.
- Only buy `YES`.
- Early exit before settlement is allowed.
- Discovery is global-scan driven.
- `.env` 里的 `POLYMARKET_TEMPERATURE_TARGET_CITIES` 只作为可选兼容过滤器，不再驱动主 universe。
- Forecasting must be multi-model, not single-source.
- Execution is maker-only.
- Order maintenance uses a fixed `t1` check; if not filled, quote may be raised passively based on the order book.
- Position sizing uses a fixed risk cap, not Kelly sizing.
- The new system must support both replay/backtest and live/paper workflows.
- The live/paper entry path ranks all eligible buckets globally and only advances the top-K into new-entry evaluation.
- Market eligibility is the wide version:
  - exact buckets, bounded ranges, and open-ended buckets are all allowed when they belong to the same city/day temperature event.

## Current Open Items

These are no longer implementation gaps. They are operating and rollout tasks.

- Confirm which credential-gated providers are actually licensed and enabled in the first live deployment.
- Populate city/month calibration tables with enough resolved observations to replace the empty fallback in production.
- Tune EV thresholds and risk caps with real replay/backtest evidence before live capital is increased.
