from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from pm_path_arb.weather.models import TemperatureBucket, TemperatureReference, WeatherMarketSpec, WeatherSignal

_ZERO = Decimal("0")
_ONE = Decimal("1")
_FIXED_TARGET_BUCKET_COUNT = 2
_WEATHER_REFERENCE_WEIGHT = Decimal("0.3")
_MARKET_PROBABILITY_WEIGHT = Decimal("0.7")


def _reference_interval(reference: TemperatureReference, *, normalized_unit: str) -> tuple[Decimal, Decimal]:
    reference_high = reference.high_f if normalized_unit == "F" else reference.high_c
    hourly_high = reference.hourly_high_f if normalized_unit == "F" else reference.hourly_high_c
    reference_low = hourly_high if hourly_high is not None else reference_high
    return min(reference_low, reference_high), max(reference_low, reference_high)


def _interval_target_values(lower_bound: Decimal, upper_bound: Decimal) -> list[int]:
    floor_value = int(lower_bound.to_integral_value(rounding=ROUND_FLOOR))
    ceiling_value = int(upper_bound.to_integral_value(rounding=ROUND_CEILING))
    return list(range(floor_value, ceiling_value + 1))


def _representative_bucket_value(bucket: TemperatureBucket, *, midpoint: Decimal) -> int | None:
    candidates = sorted({int(value) for value in bucket.bucket_values})
    if not candidates:
        return None
    return min(candidates, key=lambda value: (abs(Decimal(value) - midpoint), value))


def _market_probability_input(bucket: TemperatureBucket) -> Decimal:
    if bucket.best_bid is not None and bucket.best_ask is not None:
        return (bucket.best_bid + bucket.best_ask) / Decimal("2")
    if bucket.best_bid is not None:
        return bucket.best_bid
    if bucket.best_ask is not None:
        return bucket.best_ask
    return _ZERO


class TemperatureSignalService:
    def generate(
        self,
        *,
        reference: TemperatureReference,
        shares_per_bucket: Decimal,
        unit: str = "C",
        market_spec: WeatherMarketSpec | None = None,
    ) -> WeatherSignal:
        normalized_unit = str(unit or "C").strip().upper()
        lower_bound, upper_bound = _reference_interval(reference, normalized_unit=normalized_unit)
        target_values = self._weighted_target_values(
            reference=reference,
            lower_bound=lower_bound,
            upper_bound=upper_bound,
            market_spec=market_spec,
        )
        return WeatherSignal(
            target_bucket_values=target_values,
            shares_per_bucket=shares_per_bucket,
            reference_high_c=reference.high_c,
        )

    def _weighted_target_values(
        self,
        *,
        reference: TemperatureReference,
        lower_bound: Decimal,
        upper_bound: Decimal,
        market_spec: WeatherMarketSpec | None,
    ) -> list[int]:
        if market_spec is None or not market_spec.buckets:
            return _interval_target_values(lower_bound, upper_bound)

        midpoint = (lower_bound + upper_bound) / Decimal("2")
        scored_buckets: list[tuple[int, Decimal, Decimal]] = []
        for bucket in market_spec.buckets:
            target_value = _representative_bucket_value(bucket, midpoint=midpoint)
            if target_value is None:
                continue
            weather_input = _ONE / (_ONE + abs(Decimal(target_value) - midpoint))
            market_input = max(_market_probability_input(bucket), _ZERO)
            scored_buckets.append((target_value, weather_input, market_input))
        if not scored_buckets:
            return _interval_target_values(lower_bound, upper_bound)

        weather_total = sum(item[1] for item in scored_buckets)
        market_total = sum(item[2] for item in scored_buckets)
        ranked = sorted(
            (
                (
                    target_value,
                    (_WEATHER_REFERENCE_WEIGHT * ((weather_input / weather_total) if weather_total > _ZERO else _ZERO))
                    + (_MARKET_PROBABILITY_WEIGHT * ((market_input / market_total) if market_total > _ZERO else _ZERO)),
                    (market_input / market_total) if market_total > _ZERO else _ZERO,
                    (weather_input / weather_total) if weather_total > _ZERO else _ZERO,
                )
                for target_value, weather_input, market_input in scored_buckets
            ),
            key=lambda item: (-item[1], -item[2], -item[3], item[0]),
        )
        return [target_value for target_value, *_ in ranked[:_FIXED_TARGET_BUCKET_COUNT]]
