# Market Eligibility

## Purpose

This document defines which Polymarket events belong to the temperature strategy universe and how their buckets are normalized.

## Eligible Event Shape

An event is eligible only if all of the following are true:

- it can be resolved to one known city profile,
- it resolves on a single city-day temperature metric,
- it exposes multiple mutually exclusive temperature outcomes,
- it has active tradable token ids,
- it has a parseable resolution source,
- its resolution source is specific enough to audit the official source or station contract,
- it is early enough before resolution for maker quoting to be meaningful.

## Supported Market Families

The strategy uses the wide eligibility definition.

Supported bucket shapes:

- exact temperature buckets
- bounded range buckets
- open-ended low buckets
- open-ended high buckets

Examples:

- `30C`
- `28C to 29C`
- `below 10C`
- `28C or higher`

## Initial Metric Scope

Phase 1 only supports markets that resolve on one scalar daily temperature measurement for one city and one date.

The initial implementation target is:

- daily maximum / daily high temperature events

If a market resolves on a different metric, such as daily low, it requires an explicit resolver profile before it becomes eligible.

## Ineligible Events

Reject events when any of the following are true:

- climate or seasonal markets rather than same-day weather,
- rain, snow, wind, humidity, UV, or other non-temperature metrics,
- multi-city or multi-date bundles,
- ambiguous or missing bucket labels,
- overlapping outcomes that are not mutually exclusive,
- missing resolution-source metadata,
- no visible order book,
- market too close to resolution to complete a sane maker lifecycle.

## Normalization Rules

- all internal bucket bounds are stored in Celsius,
- open-ended low buckets are logically `lower = -inf` but serialized as `lower_bound_c = null`,
- open-ended high buckets are logically `upper = +inf` but serialized as `upper_bound_c = null`,
- bounded buckets store inclusive logical bounds and a canonical display label,
- original raw labels are preserved for audit.

## Event Grouping Rules

Discovery must group outcomes by:

- city,
- target date,
- resolution metric,
- event id.

Mixed groups are not allowed. For example, one event cannot combine daily high and daily low buckets in the same trading universe.

## Resolution Rules

The event stays eligible only if the official resolution source can be mapped to one internal metric definition.

The implementation must know:

- what station or official source resolves the event,
- what timezone the target date uses,
- what unit conversion is required,
- how to interpret inclusive bucket boundaries at resolution time.

If any of these are unclear, the event is rejected.

Eligibility only answers whether the market rule can be interpreted. It does not guarantee the current forecast set is aligned enough to trade.

- If a market specifies a concrete station, the market may still be catalog-eligible but trade-ineligible until forecast data reports station-level contract alignment.
- `city_coordinates_fallback` is considered interpretable for research and audit, but not sufficient for entry approval when the market resolves to a named or identified station.

## Eligibility Output

The catalog layer must emit both:

- `eligible` markets,
- explicit rejection records.

The rejection record is not optional. It is required for debugging discovery quality and replaying why a market was not traded.
