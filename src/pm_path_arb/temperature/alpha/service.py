from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from pm_path_arb.temperature.config import TemperatureAlphaConfig
from pm_path_arb.temperature.alpha.features import TemperatureAlphaFeatureExtractor
from pm_path_arb.temperature.alpha.models import (
    AlphaComputationResult,
    AlphaAuditRecord,
    CorrectedTemperatureDistribution,
    CorrectedTemperatureEstimate,
)
from pm_path_arb.temperature.alpha.residuals import BaselineResidualCorrectionModel
from pm_path_arb.temperature.alpha.scoring import TemperatureAlphaScoringService
from pm_path_arb.temperature.alpha.uncertainty import BaselineUncertaintyAdjustmentModel
from pm_path_arb.temperature.models import ForecastSnapshot, TemperatureCityProfile, TemperatureDistribution
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.pricing.distribution import discretized_normal_pmf, normalize_distribution
from pm_path_arb.temperature.types import TemperatureAlphaStatus


class TemperatureAlphaService:
    def __init__(
        self,
        *,
        feature_extractor: TemperatureAlphaFeatureExtractor | None = None,
        residual_model: BaselineResidualCorrectionModel | None = None,
        uncertainty_model: BaselineUncertaintyAdjustmentModel | None = None,
        scoring_service: TemperatureAlphaScoringService | None = None,
    ) -> None:
        self._feature_extractor = feature_extractor or TemperatureAlphaFeatureExtractor()
        self._residual_model = residual_model or BaselineResidualCorrectionModel()
        self._uncertainty_model = uncertainty_model or BaselineUncertaintyAdjustmentModel()
        self._scoring_service = scoring_service or TemperatureAlphaScoringService()

    def build(
        self,
        *,
        event: TemperatureMarketEvent,
        forecast_snapshot: ForecastSnapshot,
        baseline_distribution: TemperatureDistribution,
        city_profile: TemperatureCityProfile | None = None,
        alpha_config: TemperatureAlphaConfig | None = None,
        generated_at: datetime | None = None,
    ) -> AlphaComputationResult:
        effective_generated_at = generated_at or datetime.now(UTC)
        config = alpha_config or TemperatureAlphaConfig()
        feature_vector = self._feature_extractor.build(
            event=event,
            forecast_snapshot=forecast_snapshot,
            baseline_distribution=baseline_distribution,
            city_profile=city_profile,
            generated_at=effective_generated_at,
        )
        correction = self._residual_model.correct(
            feature_vector=feature_vector,
            generated_at=effective_generated_at,
        )
        adjustment = self._uncertainty_model.adjust(
            feature_vector=feature_vector,
            generated_at=effective_generated_at,
        )
        if not config.enabled or config.force_baseline_only:
            alpha_status = TemperatureAlphaStatus.DISABLED
            fallback_reason = "alpha_disabled"
        elif feature_vector.feature_coverage_ratio < config.min_feature_coverage:
            alpha_status = TemperatureAlphaStatus.BASELINE_ONLY
            fallback_reason = "feature_coverage_below_threshold"
        elif adjustment.confidence_score < config.min_confidence_score:
            alpha_status = TemperatureAlphaStatus.BASELINE_ONLY
            fallback_reason = "confidence_below_threshold"
        else:
            alpha_status = TemperatureAlphaStatus.ALPHA_ACTIVE
            fallback_reason = None
        estimate = CorrectedTemperatureEstimate(
            estimate_id=f"est:{event.market_event_id}:{effective_generated_at.isoformat()}",
            market_event_id=event.market_event_id,
            city_key=event.city_key,
            target_date=event.target_date,
            feature_vector_id=feature_vector.feature_vector_id,
            correction_id=correction.correction_id,
            adjustment_id=adjustment.adjustment_id,
            mu_base_c=feature_vector.mu_base_c,
            sigma_base_c=feature_vector.sigma_base_c,
            delta_mu=correction.delta_mu,
            sigma_multiplier=adjustment.sigma_multiplier,
            mu_corrected_c=feature_vector.mu_base_c + correction.delta_mu,
            sigma_corrected_c=feature_vector.sigma_base_c * adjustment.sigma_multiplier,
            confidence_score=adjustment.confidence_score,
            generated_at=effective_generated_at,
        )
        if alpha_status is TemperatureAlphaStatus.ALPHA_ACTIVE:
            corrected_distribution = _build_corrected_distribution(
                event=event,
                estimate=estimate,
                baseline_distribution=baseline_distribution,
                generated_at=effective_generated_at,
            )
        else:
            corrected_distribution = CorrectedTemperatureDistribution(
                distribution_id=f"{baseline_distribution.distribution_id}:alpha",
                market_event_id=event.market_event_id,
                city_key=event.city_key,
                target_date=event.target_date,
                estimate_id=estimate.estimate_id,
                baseline_distribution_id=baseline_distribution.distribution_id,
                probabilities_by_temp_c=dict(baseline_distribution.probabilities_by_temp_c),
                support_min_c=baseline_distribution.support_min_c,
                support_max_c=baseline_distribution.support_max_c,
                generated_at=effective_generated_at,
            )
        return AlphaComputationResult(
            market_event_id=event.market_event_id,
            city_key=event.city_key,
            target_date=event.target_date,
            alpha_status=alpha_status,
            baseline_distribution_id=baseline_distribution.distribution_id,
            corrected_distribution_id=corrected_distribution.distribution_id,
            feature_vector=feature_vector,
            correction=correction,
            adjustment=adjustment,
            estimate=estimate,
            corrected_distribution=corrected_distribution,
            fallback_reason=fallback_reason,
            model_versions={
                "residual_model_version": correction.model_version,
                "uncertainty_model_version": adjustment.model_version,
            },
            created_at=effective_generated_at,
        )

    def build_audit_record(
        self,
        *,
        result: AlphaComputationResult,
        run_id: str | None = None,
        created_at: datetime | None = None,
    ) -> AlphaAuditRecord:
        effective_created_at = created_at or datetime.now(UTC)
        return AlphaAuditRecord(
            audit_id=f"audit:{result.market_event_id}:{effective_created_at.isoformat()}",
            run_id=run_id,
            market_event_id=result.market_event_id,
            city_key=result.city_key,
            target_date=result.target_date,
            baseline_distribution_id=result.baseline_distribution_id,
            corrected_distribution_id=result.corrected_distribution_id,
            feature_vector_id=result.feature_vector.feature_vector_id,
            estimate_id=result.estimate.estimate_id,
            alpha_status=result.alpha_status,
            fallback_reason=result.fallback_reason,
            model_versions=result.model_versions,
            created_at=effective_created_at,
        )

    def score_event(
        self,
        *,
        event: TemperatureMarketEvent,
        fair_values: list[BucketFairValue],
        result: AlphaComputationResult,
        forecast_snapshot: ForecastSnapshot,
        created_at: datetime | None = None,
    ):
        return self._scoring_service.score_event(
            event=event,
            fair_values=fair_values,
            estimate=result.estimate,
            forecast_snapshot=forecast_snapshot,
            created_at=created_at or datetime.now(UTC),
        )


def _build_corrected_distribution(
    *,
    event: TemperatureMarketEvent,
    estimate: CorrectedTemperatureEstimate,
    baseline_distribution: TemperatureDistribution,
    generated_at: datetime,
) -> CorrectedTemperatureDistribution:
    support_min = min(
        baseline_distribution.support_min_c,
        int(
            (
                estimate.mu_corrected_c - (Decimal("4") * estimate.sigma_corrected_c)
            ).to_integral_value(rounding=ROUND_FLOOR)
        ),
    )
    support_max = max(
        baseline_distribution.support_max_c,
        int(
            (
                estimate.mu_corrected_c + (Decimal("4") * estimate.sigma_corrected_c)
            ).to_integral_value(rounding=ROUND_CEILING)
        ),
    )
    probabilities = normalize_distribution(
        discretized_normal_pmf(
            mu=estimate.mu_corrected_c,
            sigma=estimate.sigma_corrected_c,
            support_min=support_min,
            support_max=support_max,
        )
    )
    return CorrectedTemperatureDistribution(
        distribution_id=f"{baseline_distribution.distribution_id}:alpha",
        market_event_id=event.market_event_id,
        city_key=event.city_key,
        target_date=event.target_date,
        estimate_id=estimate.estimate_id,
        baseline_distribution_id=baseline_distribution.distribution_id,
        probabilities_by_temp_c=probabilities,
        support_min_c=support_min,
        support_max_c=support_max,
        generated_at=generated_at,
    )
