# Source Tree

## Goal

This document defines the target repository layout for the rewrite. It is intentionally explicit so different engineers can work in parallel without inventing new module boundaries.

## Guiding Rules

- Reuse existing Polymarket adapters and shared infrastructure.
- Freeze the old `weather/*` strategy logic.
- Build the new system under `src/pm_path_arb/temperature/`.
- Keep domain logic isolated from live adapters.
- Keep replay and backtest close to live domain code, not in a separate mini-project.

## Target Tree

```text
docs/
  adr/
  *.md

src/pm_path_arb/
  app/
  common/
  config/
  infra/
    logging/
    metrics/
    polymarket/
    storage/
  state_machines/
  temperature/
    __init__.py
    models/
      markets.py
      forecasts.py
      pricing.py
      decisions.py
      orders.py
      positions.py
    catalog/
      discovery.py
      normalization.py
      eligibility.py
    forecast/
      base.py
      normalization.py
      freshness.py
      ensemble.py
      calibration.py
      providers/
        open_meteo.py
        noaa_gfs.py
        ecmwf.py
        icon.py
        tomorrow_io.py
        openweather.py
        accuweather.py
        tropical_tidbits.py
        windy.py
        climate_reanalyzer.py
        noaa_cdo.py
    alpha/
      models.py
      features.py
      residuals.py
      uncertainty.py
      scoring.py
      service.py
    pricing/
      distribution.py
      bucket_mapping.py
      fair_value.py
      ev.py
    risk/
      policy.py
      caps.py
      kill_switch.py
      limits.py
    execution/
      planning.py
      lifecycle.py
      simulator.py
    portfolio/
      reconciliation.py
    orchestration/
      cycle.py
      scheduler.py
      runtime.py
      session.py
    persistence/
      decision_log.py
      snapshot_store.py
      run_state.py
    replay/
      dataset.py
      runner.py
    backtest/
      simulator.py
      reporting.py
      tuning.py

scripts/
  run_temperature_paper.py
  run_temperature_paper_daemon.py
  run_temperature_live.py
  run_temperature_live_daemon.py
  run_temperature_tuning.py

tests/
  temperature/
    test_catalog_*.py
    test_forecast_*.py
    test_pricing_*.py
    test_risk_*.py
    test_execution_*.py
    test_replay_*.py
    test_backtest_*.py
```

## Reused Existing Paths

The following paths remain the default reuse targets:

- `src/pm_path_arb/infra/polymarket/*`
- `src/pm_path_arb/common/*`
- `src/pm_path_arb/config/*`
- `src/pm_path_arb/infra/logging/*`
- `src/pm_path_arb/infra/metrics/*`
- settlement-compatible storage helpers under `src/pm_path_arb/infra/storage/*`

## Legacy Paths To Freeze

The following legacy strategy modules are reference-only:

- `src/pm_path_arb/weather/discovery.py`
- `src/pm_path_arb/weather/orders.py`
- `src/pm_path_arb/weather/service.py`
- `src/pm_path_arb/weather/signals.py`
- `src/pm_path_arb/weather/wunderground.py`

They may inform migration, but they must not define the new architecture.

## Ownership Boundary

Suggested ownership by subsystem:

- one engineer can work in `catalog`,
- one in `forecast/providers` and `forecast/ensemble`,
- one in `pricing` and `risk`,
- one in `execution` and `portfolio`,
- one in `replay` / `backtest` / `persistence`.

This split minimizes write conflicts while preserving clear contracts.
