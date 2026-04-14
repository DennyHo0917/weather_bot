from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP

from pm_path_arb.temperature.models.forecasts import OfficialObservationSnapshot
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket


def _to_fahrenheit(value_c: Decimal) -> Decimal:
    return (value_c * Decimal("9") / Decimal("5")) + Decimal("32")


def _to_celsius(value_f: Decimal) -> Decimal:
    return (value_f - Decimal("32")) * Decimal("5") / Decimal("9")


def round_temperature_bucket_for_unit(value: Decimal, *, unit: str) -> int:
    target_unit = unit.upper()
    if target_unit == "F":
        return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if target_unit != "C":
        raise ValueError(f"unsupported temperature unit: {unit}")
    lower_bucket = value.to_integral_value(rounding=ROUND_FLOOR)
    if value - lower_bucket >= Decimal("0.7"):
        return int(lower_bucket + 1)
    return int(lower_bucket)


def observed_high_bucket_for_unit(
    observation: OfficialObservationSnapshot | None,
    *,
    unit: str,
) -> int | None:
    if observation is None or observation.status != "success":
        return None
    target_unit = unit.upper()
    if target_unit == "C":
        return observation.observed_high_bucket_c

    observed_high = observation.observed_high_ref
    source_unit = observation.reference_unit.upper()
    if observed_high is None:
        observed_high_c = observation.observed_high_c
        if observed_high_c is None:
            return None
        observed_high = _to_fahrenheit(observed_high_c)
        source_unit = "F"

    if source_unit != target_unit:
        if source_unit == "C" and target_unit == "F":
            observed_high = _to_fahrenheit(observed_high)
        elif source_unit == "F" and target_unit == "C":
            observed_high = _to_celsius(observed_high)
        else:
            return None
    return round_temperature_bucket_for_unit(observed_high, unit=target_unit)


def bucket_contains_observed_high(
    bucket: TemperatureBucketMarket | None,
    observation: OfficialObservationSnapshot | None,
) -> bool:
    if bucket is None:
        return False
    observed_high_bucket = observed_high_bucket_for_unit(
        observation,
        unit=bucket.reference_unit,
    )
    if observed_high_bucket is None:
        return False
    return bucket.contains_integer_value(
        observed_high_bucket,
        unit=bucket.reference_unit,
    )


def bucket_invalidated_by_observed_high(
    bucket: TemperatureBucketMarket,
    observation: OfficialObservationSnapshot | None,
) -> bool:
    observed_high_bucket = observed_high_bucket_for_unit(
        observation,
        unit=bucket.reference_unit,
    )
    if observed_high_bucket is None:
        return False
    return bucket.strictly_below_integer_value(
        observed_high_bucket,
        unit=bucket.reference_unit,
    )


def bucket_is_strictly_above_observed_high(
    bucket: TemperatureBucketMarket,
    observation: OfficialObservationSnapshot | None,
) -> bool:
    observed_high_bucket = observed_high_bucket_for_unit(
        observation,
        unit=bucket.reference_unit,
    )
    if observed_high_bucket is None:
        return False
    return bucket.strictly_above_integer_value(
        observed_high_bucket,
        unit=bucket.reference_unit,
    )
