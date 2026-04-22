from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import TypeVar

T = TypeVar("T")

_CITY_POLICY_ALIASES = {
    "helsingfors": "helsinki",
    "jakarta pusat": "jakarta",
    "new york city": "new york",
    "nyc": "new york",
    "são paulo": "sao paulo",
}

_HIGH_ACCURACY_CITY_KEYS = frozenset(
    {
        "amsterdam",
        "austin",
        "dallas",
        "london",
        "madrid",
        "new york",
        "singapore",
        "toronto",
        "warsaw",
    }
)

_CONSERVATIVE_CITY_KEYS = frozenset(
    {
        "busan",
        "houston",
        "jakarta",
        "jeddah",
        "lagos",
        "taipei",
    }
)


def normalize_city_policy_key(value: str | None) -> str:
    return " ".join(str(value or "").split()).casefold()


def canonical_city_policy_key(value: str | None) -> str:
    normalized = normalize_city_policy_key(value)
    return _CITY_POLICY_ALIASES.get(normalized, normalized)


def city_policy_lookup_keys(*values: str | None) -> tuple[str, ...]:
    keys: list[str] = []
    seen: set[str] = set()
    for raw in values:
        normalized = canonical_city_policy_key(raw)
        if normalized and normalized not in seen:
            seen.add(normalized)
            keys.append(normalized)
        raw_value = str(raw or "").strip()
        if not raw_value:
            continue
        prefix = canonical_city_policy_key(raw_value.split(",", maxsplit=1)[0])
        if prefix and prefix not in seen:
            seen.add(prefix)
            keys.append(prefix)
    return tuple(keys)


def resolve_city_policy_value(
    mapping: Mapping[str, T],
    *,
    city_key: str | None = None,
    display_name: str | None = None,
) -> T | None:
    for key in city_policy_lookup_keys(city_key, display_name):
        value = mapping.get(key)
        if value is not None:
            return value
    return None


def is_high_accuracy_city(*, city_key: str | None = None, display_name: str | None = None) -> bool:
    return any(key in _HIGH_ACCURACY_CITY_KEYS for key in city_policy_lookup_keys(city_key, display_name))


def is_conservative_city(*, city_key: str | None = None, display_name: str | None = None) -> bool:
    return any(key in _CONSERVATIVE_CITY_KEYS for key in city_policy_lookup_keys(city_key, display_name))


def city_size_multiplier(
    *,
    city_key: str | None = None,
    display_name: str | None = None,
    high_accuracy_multiplier: Decimal = Decimal("1.0"),
    conservative_multiplier: Decimal = Decimal("1.0"),
) -> Decimal:
    if is_conservative_city(city_key=city_key, display_name=display_name):
        return conservative_multiplier
    if is_high_accuracy_city(city_key=city_key, display_name=display_name):
        return high_accuracy_multiplier
    return Decimal("1.0")
