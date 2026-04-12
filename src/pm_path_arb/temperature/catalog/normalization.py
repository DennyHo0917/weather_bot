from __future__ import annotations

import re
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from pydantic import Field

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.types import TemperatureBucketShape

_NUMBER = r"(-?\d+(?:\.\d+)?)"
_UNIT = r"(?:°\s*)?([cf])\b"
_EXACT = re.compile(rf"^\s*{_NUMBER}\s*{_UNIT}\s*$", re.IGNORECASE)
_EXACT_INLINE = re.compile(rf"(?<!\d){_NUMBER}\s*{_UNIT}", re.IGNORECASE)
_BOUNDED = re.compile(
    rf"^\s*{_NUMBER}\s*{_UNIT}\s*(?:to|-|through|and)\s*{_NUMBER}\s*(?:°\s*)?([cf])?\s*$",
    re.IGNORECASE,
)
_BOUNDED_INLINE = re.compile(
    rf"{_NUMBER}\s*{_UNIT}\s*(?:to|-|through|and)\s*{_NUMBER}\s*(?:°\s*)?([cf])?",
    re.IGNORECASE,
)
_BOUNDED_SHARED_UNIT = re.compile(
    rf"^\s*{_NUMBER}\s*(?:to|-|through|and)\s*{_NUMBER}\s*{_UNIT}\s*$",
    re.IGNORECASE,
)
_BOUNDED_SHARED_UNIT_INLINE = re.compile(
    rf"(?<!\d){_NUMBER}\s*(?:to|-|through|and)\s*{_NUMBER}\s*{_UNIT}",
    re.IGNORECASE,
)
_OPEN_HIGH = re.compile(
    rf"^\s*{_NUMBER}\s*{_UNIT}\s*(?:or\s+)?(?:higher|above|or\s+more)\s*$",
    re.IGNORECASE,
)
_OPEN_HIGH_INLINE = re.compile(
    rf"{_NUMBER}\s*{_UNIT}\s*(?:or\s+)?(?:higher|above|or\s+more)",
    re.IGNORECASE,
)
_OPEN_LOW_PREFIX = re.compile(
    rf"^\s*below\s+{_NUMBER}\s*{_UNIT}\s*$",
    re.IGNORECASE,
)
_OPEN_LOW_PREFIX_INLINE = re.compile(
    rf"below\s+{_NUMBER}\s*{_UNIT}",
    re.IGNORECASE,
)
_OPEN_LOW_SUFFIX = re.compile(
    rf"^\s*{_NUMBER}\s*{_UNIT}\s*(?:or\s+)?(?:lower|below)\s*$",
    re.IGNORECASE,
)
_OPEN_LOW_SUFFIX_INLINE = re.compile(
    rf"{_NUMBER}\s*{_UNIT}\s*(?:or\s+)?(?:lower|below)",
    re.IGNORECASE,
)


def _to_celsius(value: Decimal, unit: str) -> Decimal:
    unit_normalized = unit.upper()
    if unit_normalized == "C":
        return value
    if unit_normalized == "F":
        return (value - Decimal("32")) * Decimal("5") / Decimal("9")
    raise ConfigurationError(f"unsupported temperature unit: {unit}")


def _floor_decimal(value: Decimal) -> Decimal:
    return value.to_integral_value(rounding=ROUND_FLOOR)


def _ceil_decimal(value: Decimal) -> Decimal:
    return value.to_integral_value(rounding=ROUND_CEILING)


class ParsedBucketLabel(TemperatureBaseModel):
    raw_label: str
    normalized_label: str
    bucket_shape: TemperatureBucketShape
    reference_unit: str = "C"
    lower_bound_ref: Decimal | None = None
    upper_bound_ref: Decimal | None = None
    lower_bound_c: Decimal | None = None
    upper_bound_c: Decimal | None = None
    discrete_values_c: tuple[int, ...] = Field(default_factory=tuple)


class TemperatureBucketLabelParser:
    def parse(self, label: str) -> ParsedBucketLabel:
        text = str(label).strip()
        if not text:
            raise ConfigurationError("bucket label must not be empty")

        bounded = _BOUNDED.match(text) or _BOUNDED_INLINE.search(text)
        if bounded is None:
            bounded = _BOUNDED_SHARED_UNIT.match(text) or _BOUNDED_SHARED_UNIT_INLINE.search(text)
        if bounded is not None:
            if bounded.re in {_BOUNDED_SHARED_UNIT, _BOUNDED_SHARED_UNIT_INLINE}:
                shared_unit = bounded.group(3)
                low_ref = Decimal(bounded.group(1))
                high_ref = Decimal(bounded.group(2))
                low_c = _to_celsius(Decimal(bounded.group(1)), shared_unit)
                high_unit = bounded.group(3)
                high_c = _to_celsius(Decimal(bounded.group(2)), high_unit)
            else:
                low_ref = Decimal(bounded.group(1))
                high_ref = Decimal(bounded.group(3))
                low_c = _to_celsius(Decimal(bounded.group(1)), bounded.group(2))
                high_unit = bounded.group(4) or bounded.group(2)
                high_c = _to_celsius(Decimal(bounded.group(3)), high_unit)
            low = min(low_c, high_c)
            high = max(low_c, high_c)
            low_int = int(_floor_decimal(low))
            high_int = int(_floor_decimal(high))
            ref_low_int = int(_ceil_decimal(min(low_ref, high_ref)))
            ref_high_int = int(_floor_decimal(max(low_ref, high_ref)))
            reference_span = max(0, ref_high_int - ref_low_int) + 1 if ref_low_int <= ref_high_int else 0
            bucket_shape = (
                TemperatureBucketShape.EXACT
                if low_int == high_int and reference_span <= 1
                else TemperatureBucketShape.BOUNDED
            )
            normalized_label = (
                f"{low_int}C"
                if low_int == high_int
                else f"{low_int}C to {high_int}C"
            )
            return ParsedBucketLabel(
                raw_label=text,
                normalized_label=normalized_label,
                bucket_shape=bucket_shape,
                reference_unit=high_unit.upper(),
                lower_bound_ref=low_ref,
                upper_bound_ref=high_ref,
                lower_bound_c=Decimal(low_int),
                upper_bound_c=Decimal(high_int),
                discrete_values_c=tuple(range(low_int, high_int + 1)),
            )

        open_high = _OPEN_HIGH.match(text) or _OPEN_HIGH_INLINE.search(text)
        if open_high is not None:
            low_c = _to_celsius(Decimal(open_high.group(1)), open_high.group(2))
            low_int = int(_floor_decimal(low_c))
            return ParsedBucketLabel(
                raw_label=text,
                normalized_label=f"{low_int}C or higher",
                bucket_shape=TemperatureBucketShape.OPEN_HIGH,
                reference_unit=open_high.group(2).upper(),
                lower_bound_ref=Decimal(open_high.group(1)),
                upper_bound_ref=None,
                lower_bound_c=Decimal(low_int),
                upper_bound_c=None,
                discrete_values_c=(low_int,),
            )

        open_low = (
            _OPEN_LOW_PREFIX.match(text)
            or _OPEN_LOW_PREFIX_INLINE.search(text)
            or _OPEN_LOW_SUFFIX.match(text)
            or _OPEN_LOW_SUFFIX_INLINE.search(text)
        )
        if open_low is not None:
            high_c = _to_celsius(Decimal(open_low.group(1)), open_low.group(2))
            high_int = int(_floor_decimal(high_c))
            return ParsedBucketLabel(
                raw_label=text,
                normalized_label=f"below {high_int}C",
                bucket_shape=TemperatureBucketShape.OPEN_LOW,
                reference_unit=open_low.group(2).upper(),
                lower_bound_ref=None,
                upper_bound_ref=Decimal(open_low.group(1)),
                lower_bound_c=None,
                upper_bound_c=Decimal(high_int),
                discrete_values_c=(high_int,),
            )

        exact = _EXACT.match(text) or _EXACT_INLINE.search(text)
        if exact is not None:
            value_c = _to_celsius(Decimal(exact.group(1)), exact.group(2))
            rounded = int(_floor_decimal(value_c))
            value = Decimal(rounded)
            return ParsedBucketLabel(
                raw_label=text,
                normalized_label=f"{rounded}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                reference_unit=exact.group(2).upper(),
                lower_bound_ref=Decimal(exact.group(1)),
                upper_bound_ref=Decimal(exact.group(1)),
                lower_bound_c=value,
                upper_bound_c=value,
                discrete_values_c=(rounded,),
            )

        raise ConfigurationError(f"unsupported bucket label shape: {text}")
