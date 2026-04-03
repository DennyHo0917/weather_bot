from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from pydantic import ConfigDict, Field

from pm_path_arb.common.errors import ConfigurationError, ForecastQuorumError
from pm_path_arb.temperature.config import TemperatureForecastConfig
from pm_path_arb.temperature.forecast.calibration import (
    CalibrationAdjustment,
    NullTemperatureCalibrator,
    TemperatureCalibrator,
)
from pm_path_arb.temperature.forecast.freshness import assess_forecast_freshness
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.forecasts import (
    ForecastSnapshot,
    OfficialForecastSnapshot,
    OfficialObservationSnapshot,
    ProviderForecast,
    TemperatureDistribution,
)
from pm_path_arb.temperature.pricing.distribution import discretized_normal_pmf, normalize_distribution
from pm_path_arb.temperature.types import ForecastLifecycleState, ProviderKind, ProviderStatus

_BASE_OBSERVED_BUCKET_PROBABILITY_AFTER_PULLBACK = Decimal("0.55")
_MAX_OBSERVED_BUCKET_PROBABILITY_AFTER_PULLBACK = Decimal("0.85")
_PULLBACK_PROBABILITY_SCALE_CAP_C = Decimal("1.0")


class ProviderProfile(TemperatureBaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider_id: str
    family: str
    base_weight: Decimal
    base_sigma_c: Decimal
    counts_toward_quorum: bool = True


class WeightedProviderForecast(TemperatureBaseModel):
    provider_id: str
    family: str
    mu_c: Decimal
    sigma_c: Decimal
    freshness_multiplier: Decimal
    raw_weight: Decimal
    normalized_weight: Decimal
    support_min_c: int
    support_max_c: int
    degraded_freshness: bool
    pmf: dict[int, Decimal]


class EnsembleBuildResult(TemperatureBaseModel):
    forecast_snapshot: ForecastSnapshot
    distribution: TemperatureDistribution
    weighted_primary_providers: list[WeightedProviderForecast] = Field(default_factory=list)
    included_provider_ids: list[str] = Field(default_factory=list)
    excluded_provider_ids: list[str] = Field(default_factory=list)
    degraded_provider_ids: list[str] = Field(default_factory=list)
    provider_weights: dict[str, Decimal] = Field(default_factory=dict)
    disagreement_score_c: Decimal = Decimal("0")
    degraded_freshness: bool = False


def _apply_official_observation_constraints(
    *,
    probabilities_by_temp_c: dict[int, Decimal],
    observation: OfficialObservationSnapshot,
) -> dict[int, Decimal]:
    observed_bucket = observation.observed_high_bucket_c
    if observation.status != "success" or observed_bucket is None:
        return probabilities_by_temp_c

    constrained = {
        temp_c: probability
        for temp_c, probability in probabilities_by_temp_c.items()
        if temp_c >= observed_bucket
    }
    if observed_bucket not in constrained:
        constrained[observed_bucket] = Decimal("0.000001")
    bucket_boost = _observed_bucket_boost(observation)
    tail_decay = _tail_decay_multiplier(observation)
    adjusted: dict[int, Decimal] = {}
    for temp_c, probability in constrained.items():
        if temp_c == observed_bucket:
            adjusted[temp_c] = probability * bucket_boost
            continue
        distance = temp_c - observed_bucket
        adjusted[temp_c] = probability * (tail_decay ** Decimal(distance))
    normalized = normalize_distribution(adjusted)
    if observation.first_pullback_seen or observation.observation_finalized:
        return _enforce_observed_bucket_probability_floor(
            probabilities_by_temp_c=normalized,
            observed_bucket=observed_bucket,
            minimum_probability=_observed_bucket_probability_floor(observation),
        )
    return normalized


def _enforce_observed_bucket_probability_floor(
    *,
    probabilities_by_temp_c: dict[int, Decimal],
    observed_bucket: int,
    minimum_probability: Decimal,
) -> dict[int, Decimal]:
    observed_probability = probabilities_by_temp_c.get(observed_bucket, Decimal("0"))
    if observed_probability >= minimum_probability:
        return probabilities_by_temp_c

    remaining_probability = Decimal("1") - observed_probability
    target_remaining_probability = Decimal("1") - minimum_probability
    adjusted: dict[int, Decimal] = {}
    for temp_c, probability in probabilities_by_temp_c.items():
        if temp_c == observed_bucket:
            adjusted[temp_c] = minimum_probability
            continue
        if remaining_probability <= 0 or target_remaining_probability <= 0:
            adjusted[temp_c] = Decimal("0")
            continue
        adjusted[temp_c] = (
            probability / remaining_probability
        ) * target_remaining_probability
    return normalize_distribution(adjusted)


def _observed_bucket_probability_floor(observation: OfficialObservationSnapshot) -> Decimal:
    minimum_probability = _BASE_OBSERVED_BUCKET_PROBABILITY_AFTER_PULLBACK
    observed_high_c = observation.observed_high_c
    latest_observed_temp_c = observation.latest_observed_temp_c
    if observed_high_c is None or latest_observed_temp_c is None:
        return minimum_probability

    pullback_c = observed_high_c - latest_observed_temp_c
    if pullback_c <= 0:
        return minimum_probability

    scaled_pullback_c = min(pullback_c, _PULLBACK_PROBABILITY_SCALE_CAP_C)
    scaled_probability = minimum_probability * (Decimal("1") + scaled_pullback_c)
    return min(_MAX_OBSERVED_BUCKET_PROBABILITY_AFTER_PULLBACK, scaled_probability)


def _observed_bucket_boost(observation: OfficialObservationSnapshot) -> Decimal:
    if observation.first_pullback_seen or observation.observation_finalized:
        return Decimal("4.00")
    return Decimal("1.05")


def _tail_decay_multiplier(observation: OfficialObservationSnapshot) -> Decimal:
    if observation.first_pullback_seen or observation.observation_finalized:
        return Decimal("0.35")
    return Decimal("0.98")


PROVIDER_PROFILES: dict[str, ProviderProfile] = {
    "open_meteo": ProviderProfile(
        provider_id="open_meteo",
        family="aggregator_api",
        base_weight=Decimal("1.00"),
        base_sigma_c=Decimal("1.60"),
    ),
    "noaa_gfs": ProviderProfile(
        provider_id="noaa_gfs",
        family="gfs_family",
        base_weight=Decimal("1.15"),
        base_sigma_c=Decimal("1.40"),
    ),
    "ecmwf": ProviderProfile(
        provider_id="ecmwf",
        family="ecmwf_family",
        base_weight=Decimal("1.20"),
        base_sigma_c=Decimal("1.20"),
    ),
    "icon": ProviderProfile(
        provider_id="icon",
        family="icon_family",
        base_weight=Decimal("1.10"),
        base_sigma_c=Decimal("1.40"),
    ),
    "tomorrow_io": ProviderProfile(
        provider_id="tomorrow_io",
        family="aggregator_api",
        base_weight=Decimal("0.95"),
        base_sigma_c=Decimal("1.70"),
    ),
    "openweather": ProviderProfile(
        provider_id="openweather",
        family="aggregator_api",
        base_weight=Decimal("0.90"),
        base_sigma_c=Decimal("1.80"),
    ),
    "accuweather": ProviderProfile(
        provider_id="accuweather",
        family="aggregator_api",
        base_weight=Decimal("0.95"),
        base_sigma_c=Decimal("1.70"),
    ),
    "tropical_tidbits": ProviderProfile(
        provider_id="tropical_tidbits",
        family="reference_surface",
        base_weight=Decimal("0.00"),
        base_sigma_c=Decimal("0.00"),
        counts_toward_quorum=False,
    ),
    "windy": ProviderProfile(
        provider_id="windy",
        family="reference_surface",
        base_weight=Decimal("0.00"),
        base_sigma_c=Decimal("0.00"),
        counts_toward_quorum=False,
    ),
    "climate_reanalyzer": ProviderProfile(
        provider_id="climate_reanalyzer",
        family="reference_surface",
        base_weight=Decimal("0.00"),
        base_sigma_c=Decimal("0.00"),
        counts_toward_quorum=False,
    ),
    "noaa_cdo": ProviderProfile(
        provider_id="noaa_cdo",
        family="historical_calibration",
        base_weight=Decimal("0.00"),
        base_sigma_c=Decimal("0.00"),
        counts_toward_quorum=False,
    ),
}


def _profile_for(provider_id: str) -> ProviderProfile:
    try:
        return PROVIDER_PROFILES[provider_id]
    except KeyError as exc:
        raise ConfigurationError(f"no provider profile configured for {provider_id}") from exc


def _decimal_floor(value: Decimal) -> Decimal:
    return value.to_integral_value(rounding=ROUND_FLOOR)


def _decimal_ceil(value: Decimal) -> Decimal:
    return value.to_integral_value(rounding=ROUND_CEILING)


class TemperatureEnsembleService:
    def __init__(self, *, calibrator: TemperatureCalibrator | None = None) -> None:
        self._calibrator = calibrator or NullTemperatureCalibrator()

    def build(
        self,
        *,
        city_key: str,
        target_date: date,
        providers: list[ProviderForecast],
        config: TemperatureForecastConfig,
        built_at: datetime,
        official_observation: OfficialObservationSnapshot | None = None,
        official_forecast: OfficialForecastSnapshot | None = None,
        forecast_snapshot_id: str | None = None,
        distribution_id: str | None = None,
    ) -> EnsembleBuildResult:
        audited_providers: list[ProviderForecast] = []
        included_inputs: list[tuple[ProviderForecast, ProviderProfile, CalibrationAdjustment, Decimal]] = []
        excluded_provider_ids: list[str] = []
        degraded_provider_ids: list[str] = []

        for provider in providers:
            profile = _profile_for(provider.provider_id)
            if provider.provider_kind is not ProviderKind.PRIMARY:
                audited_providers.append(
                    provider.model_copy(
                        update={
                            "metadata": {
                                **provider.metadata,
                                "family": profile.family,
                                "counts_toward_quorum": False,
                            }
                        }
                    )
                )
                continue
            if provider.status not in {ProviderStatus.SUCCESS, ProviderStatus.STALE}:
                excluded_provider_ids.append(provider.provider_id)
                audited_providers.append(provider)
                continue
            if provider.provider_timestamp is None or provider.high_c is None:
                excluded_provider_ids.append(provider.provider_id)
                audited_providers.append(
                    provider.model_copy(update={"status": ProviderStatus.FAILED})
                )
                continue

            freshness = assess_forecast_freshness(
                pricing_time=built_at,
                provider_timestamp=provider.provider_timestamp,
                soft_staleness_minutes=config.soft_staleness_minutes,
                max_staleness_minutes=config.max_staleness_minutes,
            )
            if freshness.excluded:
                excluded_provider_ids.append(provider.provider_id)
                audited_providers.append(
                    provider.model_copy(
                        update={
                            "status": ProviderStatus.STALE,
                            "lifecycle_state": ForecastLifecycleState.STALE,
                            "metadata": {
                                **provider.metadata,
                                "family": profile.family,
                                "freshness_multiplier": str(freshness.multiplier),
                                "excluded_by_freshness": True,
                            },
                        }
                    )
                )
                continue
            if freshness.multiplier < Decimal("1.00"):
                degraded_provider_ids.append(provider.provider_id)
            adjustment = self._calibrator.adjustment_for(city_key=city_key, target_date=target_date)
            included_inputs.append((provider, profile, adjustment, freshness.multiplier))

        if len(included_inputs) < config.min_quorum:
            raise ForecastQuorumError(
                f"need at least {config.min_quorum} fresh primary providers, got {len(included_inputs)}"
            )

        family_counts: dict[str, int] = {}
        for _provider, profile, _adjustment, _freshness_multiplier in included_inputs:
            family_counts[profile.family] = family_counts.get(profile.family, 0) + 1

        weighted_providers: list[WeightedProviderForecast] = []
        total_raw_weight = Decimal("0")
        mu_values: list[Decimal] = []
        support_min = None
        support_max = None

        for provider, profile, adjustment, freshness_multiplier in included_inputs:
            mu_raw = provider.high_c
            if provider.hourly_points:
                hourly_high = max(point.temp_c for point in provider.hourly_points)
                mu_raw = max(mu_raw, hourly_high)
            mu_c = mu_raw - adjustment.bias_c
            sigma_c = profile.base_sigma_c * adjustment.sigma_multiplier
            raw_weight = (
                profile.base_weight
                * freshness_multiplier
                * (Decimal("1") / Decimal(family_counts[profile.family]))
            )
            provider_support_min = int(_decimal_floor(mu_c - (Decimal("4") * sigma_c)))
            provider_support_max = int(_decimal_ceil(mu_c + (Decimal("4") * sigma_c)))
            support_min = provider_support_min if support_min is None else min(support_min, provider_support_min)
            support_max = provider_support_max if support_max is None else max(support_max, provider_support_max)
            mu_values.append(mu_c)
            weighted_providers.append(
                WeightedProviderForecast(
                    provider_id=provider.provider_id,
                    family=profile.family,
                    mu_c=mu_c,
                    sigma_c=sigma_c,
                    freshness_multiplier=freshness_multiplier,
                    raw_weight=raw_weight,
                    normalized_weight=Decimal("0"),
                    support_min_c=provider_support_min,
                    support_max_c=provider_support_max,
                    degraded_freshness=freshness_multiplier < Decimal("1.00"),
                    pmf={},
                )
            )
            total_raw_weight += raw_weight

        if total_raw_weight <= 0:
            raise ForecastQuorumError("fresh primary providers did not produce positive ensemble weight")

        ensemble_distribution: dict[int, Decimal] = {}
        provider_weights: dict[str, Decimal] = {}
        for weighted in weighted_providers:
            normalized_weight = weighted.raw_weight / total_raw_weight
            pmf = discretized_normal_pmf(
                mu=weighted.mu_c,
                sigma=weighted.sigma_c,
                support_min=support_min or weighted.support_min_c,
                support_max=support_max or weighted.support_max_c,
            )
            provider_weights[weighted.provider_id] = normalized_weight
            for temp_c, probability in pmf.items():
                ensemble_distribution[temp_c] = ensemble_distribution.get(temp_c, Decimal("0")) + (
                    normalized_weight * probability
                )
            audited_source = next(provider for provider, _profile, _adjustment, _freshness in included_inputs if provider.provider_id == weighted.provider_id)
            audited_providers.append(
                audited_source.model_copy(
                    update={
                        "status": ProviderStatus.STALE if weighted.degraded_freshness else ProviderStatus.SUCCESS,
                        "lifecycle_state": (
                            ForecastLifecycleState.STALE
                            if weighted.degraded_freshness
                            else ForecastLifecycleState.NORMALIZED
                        ),
                        "metadata": {
                            **audited_source.metadata,
                            "family": weighted.family,
                            "mu_c": str(weighted.mu_c),
                            "sigma_c": str(weighted.sigma_c),
                            "freshness_multiplier": str(weighted.freshness_multiplier),
                            "normalized_weight": str(normalized_weight),
                        },
                    }
                )
            )

        normalized_distribution = normalize_distribution(ensemble_distribution)
        if official_observation is not None:
            normalized_distribution = _apply_official_observation_constraints(
                probabilities_by_temp_c=normalized_distribution,
                observation=official_observation,
            )
        disagreement = max(mu_values) - min(mu_values) if len(mu_values) > 1 else Decimal("0")
        snapshot = ForecastSnapshot(
            forecast_snapshot_id=forecast_snapshot_id
            or f"{city_key}:{target_date.isoformat()}:{built_at.isoformat()}:forecast",
            city_key=city_key,
            target_date=target_date,
            providers=audited_providers,
            official_observation=official_observation,
            official_forecast=official_forecast,
            built_at=built_at,
            freshness_ok=True,
            provider_disagreement_score=disagreement,
            lifecycle_state=ForecastLifecycleState.ENSEMBLED,
        )
        distribution = TemperatureDistribution(
            distribution_id=distribution_id
            or f"{city_key}:{target_date.isoformat()}:{built_at.isoformat()}:distribution",
            city_key=city_key,
            target_date=target_date,
            probabilities_by_temp_c=normalized_distribution,
            support_min_c=min(normalized_distribution),
            support_max_c=max(normalized_distribution),
            generated_at=built_at,
        )

        weighted_final: list[WeightedProviderForecast] = []
        for weighted in weighted_providers:
            weighted_final.append(
                weighted.model_copy(
                    update={
                        "normalized_weight": provider_weights[weighted.provider_id],
                        "pmf": discretized_normal_pmf(
                            mu=weighted.mu_c,
                            sigma=weighted.sigma_c,
                            support_min=distribution.support_min_c,
                            support_max=distribution.support_max_c,
                        ),
                    }
                )
            )

        return EnsembleBuildResult(
            forecast_snapshot=snapshot,
            distribution=distribution,
            weighted_primary_providers=weighted_final,
            included_provider_ids=sorted(provider_weights),
            excluded_provider_ids=sorted(excluded_provider_ids),
            degraded_provider_ids=sorted(degraded_provider_ids),
            provider_weights=provider_weights,
            disagreement_score_c=disagreement,
            degraded_freshness=bool(degraded_provider_ids),
        )
