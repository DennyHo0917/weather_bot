from __future__ import annotations

from decimal import Decimal

from pm_path_arb.temperature.models.forecasts import TemperatureDistribution
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket
from pm_path_arb.temperature.types import TemperatureBucketShape


def bucket_probability(
    distribution: TemperatureDistribution,
    bucket: TemperatureBucketMarket,
) -> Decimal:
    if bucket.bucket_shape is TemperatureBucketShape.EXACT:
        key = int(bucket.lower_bound_c or 0)
        return distribution.probabilities_by_temp_c.get(key, Decimal("0"))

    if bucket.bucket_shape is TemperatureBucketShape.BOUNDED:
        low = int(bucket.lower_bound_c or 0)
        high = int(bucket.upper_bound_c or 0)
        return sum(
            distribution.probabilities_by_temp_c.get(temp_c, Decimal("0"))
            for temp_c in range(low, high + 1)
        )

    if bucket.bucket_shape is TemperatureBucketShape.OPEN_LOW:
        high = int(bucket.upper_bound_c or distribution.support_max_c)
        return sum(
            probability
            for temp_c, probability in distribution.probabilities_by_temp_c.items()
            if temp_c <= high
        )

    low = int(bucket.lower_bound_c or distribution.support_min_c)
    return sum(
        probability
        for temp_c, probability in distribution.probabilities_by_temp_c.items()
        if temp_c >= low
    )
