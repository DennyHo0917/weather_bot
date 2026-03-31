# Probability Engine

## Purpose

This document freezes the phase-1 probability and pricing algorithm so different engineers do not implement different versions of the core edge engine.

## Phase-1 Principle

The first rewrite uses a deterministic weighted-mixture model over integer Celsius daily highs.

It does not use:

- discretionary overrides,
- market-implied probabilities,
- online learning inside the live loop,
- provider-specific heuristics hidden in adapter code.

## Provider Profiles

Phase-1 provider profiles are fixed as follows:

| provider_id | family | role | base_weight | base_sigma_c | live_default |
| --- | --- | --- | ---: | ---: | --- |
| `open_meteo` | `aggregator_api` | primary | 1.00 | 1.60 | yes |
| `noaa_gfs` | `gfs_family` | primary | 1.15 | 1.40 | yes |
| `ecmwf` | `ecmwf_family` | primary | 1.20 | 1.20 | optional |
| `icon` | `icon_family` | primary | 1.10 | 1.40 | yes |
| `tomorrow_io` | `aggregator_api` | primary | 0.95 | 1.70 | optional |
| `openweather` | `aggregator_api` | primary | 0.90 | 1.80 | optional |
| `accuweather` | `aggregator_api` | primary | 0.95 | 1.70 | optional |
| `tropical_tidbits` | `reference_surface` | reference | 0.00 | n/a | no |
| `windy` | `reference_surface` | reference | 0.00 | n/a | no |
| `climate_reanalyzer` | `reference_surface` | reference | 0.00 | n/a | no |
| `noaa_cdo` | `historical_calibration` | calibration | 0.00 | n/a | no |

Interpretation:

- `live_default = yes` means enabled in the first implementation profile,
- `live_default = optional` means supported by contract but disabled unless credentials and adapter readiness exist,
- reference and calibration sources do not count toward quorum.

## Phase-1 Live Quorum

The first implementation profile uses:

- required runtime quorum providers:
  - `open_meteo`
  - `noaa_gfs`
  - `icon`
- optional runtime additions:
  - `ecmwf`
  - `tomorrow_io`
  - `openweather`
  - `accuweather`

Quorum rule:

- at least 3 successful primary providers are required for new entries,
- if more than 3 are available, they all contribute subject to family dilution.

## Input Normalization

For each successful provider record:

1. convert all reported values to Celsius,
2. compute `mu_raw = max(high_c, max(hourly_points.temp_c))` when hourly points exist,
3. apply calibration bias if available,
4. compute `mu = mu_raw - bias_c`,
5. compute `sigma = base_sigma_c * sigma_multiplier`.

Phase-1 calibration fallback:

- `bias_c = 0.0`
- `sigma_multiplier = 1.0`

If a calibration table exists from `noaa_cdo`, it may override those two values deterministically by city and month. Missing calibration rows fall back to the default values above.

## Freshness Weight

Let `age_minutes = pricing_time - provider_timestamp`.

Freshness multiplier:

- `age_minutes <= soft_staleness_minutes`: `1.00`
- `soft_staleness_minutes < age_minutes <= max_staleness_minutes`: `0.75`
- `age_minutes > max_staleness_minutes`: provider excluded

`soft_staleness_minutes` and `max_staleness_minutes` are configured in `.env`.

## Family Dilution

To avoid overweighting correlated providers:

- group successful providers by `family`,
- let `family_count` be the number of successful providers in that family,
- compute `family_dilution = 1 / family_count`.

Adjusted provider weight:

`provider_weight = base_weight * freshness_multiplier * family_dilution`

Weights are normalized to sum to `1.0` across all included providers.

## Per-Provider Distribution

Each provider contributes a discretized normal distribution over integer Celsius outcomes.

For integer temperature `t`:

`provider_pmf[t] = Phi((t + 0.5 - mu) / sigma) - Phi((t - 0.5 - mu) / sigma)`

Support bounds:

- `support_min = floor(min(mu - 4 * sigma))`
- `support_max = ceil(max(mu + 4 * sigma))`

All integer temperatures in that inclusive range are evaluated.

## Ensemble Distribution

For each integer temperature `t`:

`ensemble_pmf[t] = sum(provider_weight_i * provider_pmf_i[t])`

Then normalize once more so:

`sum_t ensemble_pmf[t] = 1.0`

Invariant:

- the same normalized provider set must always produce the same distribution.

## Bucket Mapping

Bucket probabilities are computed by summing the ensemble PMF across bucket support.

Phase-1 bucket semantics:

- exact bucket `xC`
  - `P(T = x)`
- bounded bucket `[a, b]`
  - `sum_{t=a..b} P(T = t)`
- open-low bucket `(-inf, b]`
  - `sum_{t<=b} P(T = t)`
- open-high bucket `[a, +inf)`
  - `sum_{t>=a} P(T = t)`

Bucket mapping uses normalized numeric bounds, not raw labels.

## Entry Pricing Formula

For one share:

- `p_model = bucket_probability`
- `p_entry = expected maker fill price for the proposed entry quote`
- `fee_cost = venue_fee_estimate`
- `fill_penalty = base_fill_penalty + max(0, (best_ask - best_bid - tick_size) / 2)`
- `stale_penalty = stale_data_penalty if any included provider is above soft staleness but still below hard rejection else 0`
- `ev_net_entry = p_model - p_entry - fee_cost - fill_penalty - stale_penalty`

The maximum economically acceptable entry price is:

`max_entry_price = p_model - fee_cost - fill_penalty - stale_penalty - entry_ev_threshold`

## Exit Pricing Formula

For an existing `YES` position:

- `p_exit = expected maker fill price for the proposed exit quote`
- `exit_fill_penalty = base_fill_penalty + max(0, (best_ask - best_bid - tick_size) / 2) + repricing_count * tick_size`
- `ev_net_exit = p_exit - p_model - fee_exit - exit_fill_penalty`

The minimum economically acceptable exit price is:

`min_exit_price = p_model + fee_exit + exit_fill_penalty + exit_ev_threshold`

## Candidate Selection And Adjacency

Phase-1 adjacency policy is fixed:

- at most 2 buckets may be open in one event,
- the second bucket must be adjacent to the first in sorted bucket order,
- both buckets must individually pass positive EV and risk checks,
- open-ended buckets may not be paired with another open-ended bucket in the same direction,
- if multiple candidates qualify, choose the highest `ev_net_entry` first and then the highest-EV adjacent neighbor.

If no adjacent neighbor qualifies, only the best bucket is traded.

## Deterministic Tie-Break Rules

When two candidates have identical `ev_net_entry`, sort by:

1. higher `p_model`,
2. tighter bucket width,
3. lexicographically smaller `token_id`.

## Phase-1 Non-Goals

The following remain explicitly out of scope for phase 1:

- Bayesian regime switching,
- adaptive online provider reweighting,
- market-impact modeling,
- taker fallback logic.
