# Profit Engine

## Core Thesis

The strategy makes money only if it estimates bucket probabilities better than the market and then captures that edge through the execution policy the runtime actually uses.

## What Counts As Edge

- multiple forecast providers,
- correct normalization,
- correct bucket mapping,
- positive EV after fees and penalties,
- disciplined entry filtering,
- timely exit and inventory maintenance.

## What Does Not Count As Edge

- ranking buckets by market consensus alone,
- treating a single public forecast as sufficient,
- assuming every posted quote fills,
- assuming execution is always passive or always maker-only.

## Economics

Entry approval is based on modeled EV after:

- entry price assumption,
- fee cost,
- fill penalty,
- stale-data penalty.

Early exit helps realize or protect value, but it is not the basis for approving a new entry.
