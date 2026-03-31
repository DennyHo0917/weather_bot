# Forecast Sources

## Purpose

This document defines the forecast-source registry for the rewrite and explains how each source contributes to the pricing engine.

## Source Policy

The user requirement is to cover the full source set mentioned in the prior Grok summary. The implementation therefore reserves adapters or reference integrations for all listed sources.

However, not every named source should be treated the same way.

The registry separates:

- primary machine-readable forecast sources,
- secondary reference surfaces,
- historical calibration sources.

Only machine-readable forecast sources count toward the live trading quorum by default.

## Phase-1 Enablement Matrix

The phase-1 implementation freezes provider status as follows:

| provider_id | status | counts_toward_live_quorum | notes |
| --- | --- | --- | --- |
| `open_meteo` | enabled | yes | required primary |
| `noaa_gfs` | enabled | yes | required primary |
| `icon` | enabled | yes | required primary |
| `ecmwf` | supported_optional | yes | enable only with licensed access |
| `tomorrow_io` | supported_optional | yes | enable only with stable credentials |
| `openweather` | supported_optional | yes | lower-priority optional |
| `accuweather` | supported_optional | yes | lower-priority optional |
| `tropical_tidbits` | reference_only | no | no live quorum use |
| `windy` | reference_only | no | no live quorum use |
| `climate_reanalyzer` | reference_only | no | no live quorum use |
| `noaa_cdo` | calibration_only | no | historical calibration only |

## Primary Machine-Readable Forecast Sources

These are eligible to feed the ensemble directly when a stable programmatic integration and licensing path exists.

### `open_meteo`

Role:

- free structured forecast source,
- daily highs and hourly trajectory,
- can proxy some model families.

### `noaa_gfs`

Role:

- direct forecast model input for U.S.-run GFS data,
- strong baseline structured model source.

### `ecmwf`

Role:

- premium global model source,
- important independent model family.

### `icon`

Role:

- additional independent model family,
- useful for ensemble diversity.

### `tomorrow_io`

Role:

- structured commercial forecast API,
- useful for timestamped daily and hourly data.

### `openweather`

Role:

- structured commercial/public API,
- additional provider diversity.

### `accuweather`

Role:

- structured commercial API,
- additional provider diversity and cross-check value.

## Secondary Reference Surfaces

These sources are useful for validation, auditing, and manual investigation, but they should not silently become hard trading dependencies unless they expose a supported machine-readable contract.

### `tropical_tidbits`

Role:

- reference surface for GFS and ECMWF visual outputs,
- useful for model sanity checks and manual comparison.

### `windy`

Role:

- reference surface and visualization layer,
- useful for operator validation and anomaly review.

### `climate_reanalyzer`

Role:

- reference surface,
- useful for checking model alignment and broad context.

## Historical Calibration Source

### `noaa_cdo`

Role:

- historical climate observations,
- calibration of model error distributions,
- sanity bounds for unusual markets,
- replay and backtest enrichment.

This source is not the main same-day edge source, but it is important for calibration and validation.

## Integration Rules

- every provider must map into the common `ProviderForecast` schema,
- provider timestamp and fetch timestamp are both mandatory,
- providers missing city/day support must fail explicitly,
- quota or credential failure must be visible in logs and health summaries,
- reference-only sources must not count toward live quorum unless promoted intentionally.

## Ensemble Rules

- production live pricing requires at least three successful primary machine-readable providers,
- secondary reference surfaces can add audit metadata but should not distort the core probability engine,
- historical calibration data informs weighting and error bands, not same-day direction by itself,
- the ensemble must remain deterministic for the same normalized inputs.
- phase-1 ensemble math is defined in `probability-engine.md`.

## Access Rules

- prefer official APIs or licensed feeds,
- do not depend on ad hoc HTML parsing or unsanctioned scraping,
- if a named source is not legally or technically available for direct runtime integration, keep it as a documented reference source and mark the adapter disabled.

## Output Requirements

For each cycle, the system must record:

- which providers were enabled,
- which providers succeeded,
- which providers counted toward quorum,
- each provider's freshness status,
- the final disagreement score,
- the exact ensemble weighting metadata.
