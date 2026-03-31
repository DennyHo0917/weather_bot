from __future__ import annotations

import math
from decimal import Decimal


def _normal_cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def discretized_normal_pmf(
    *,
    mu: Decimal,
    sigma: Decimal,
    support_min: int,
    support_max: int,
) -> dict[int, Decimal]:
    if sigma <= 0:
        raise ValueError("sigma must be positive")
    mu_float = float(mu)
    sigma_float = float(sigma)
    pmf: dict[int, Decimal] = {}
    for temp_c in range(support_min, support_max + 1):
        upper = ((temp_c + 0.5) - mu_float) / sigma_float
        lower = ((temp_c - 0.5) - mu_float) / sigma_float
        probability = max(0.0, _normal_cdf(upper) - _normal_cdf(lower))
        pmf[temp_c] = Decimal(str(probability))
    return pmf


def normalize_distribution(probabilities_by_temp_c: dict[int, Decimal]) -> dict[int, Decimal]:
    total = sum(probabilities_by_temp_c.values(), start=Decimal("0"))
    if total <= 0:
        raise ValueError("distribution total probability must be positive")
    return {
        temp_c: probability / total
        for temp_c, probability in sorted(probabilities_by_temp_c.items())
    }
