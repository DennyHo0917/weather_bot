from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from pm_path_arb.temperature.alpha.models import TemperatureFeatureVector, UncertaintyAdjustmentOutput


class BaselineUncertaintyAdjustmentModel:
    model_version = "heuristic_uncertainty_v1"

    def adjust(
        self,
        *,
        feature_vector: TemperatureFeatureVector,
        generated_at: datetime | None = None,
    ) -> UncertaintyAdjustmentOutput:
        effective_generated_at = generated_at or datetime.now(UTC)
        coverage_penalty = Decimal("1") - feature_vector.feature_coverage_ratio
        disagreement_penalty = min(
            Decimal("1"),
            feature_vector.provider_disagreement_c / Decimal("5"),
        )
        freshness_penalty = Decimal("0.15") if feature_vector.degraded_freshness else Decimal("0")
        convective_penalty = Decimal("0")
        if (
            feature_vector.precip_probability_max is not None
            and feature_vector.precip_probability_max >= Decimal("60")
        ):
            convective_penalty += Decimal("0.10")
        if (
            feature_vector.cloud_cover_afternoon_avg is not None
            and feature_vector.cloud_cover_afternoon_avg >= Decimal("70")
        ):
            convective_penalty += Decimal("0.05")
        confidence_score = max(
            Decimal("0"),
            Decimal("1")
            - coverage_penalty
            - (disagreement_penalty / Decimal("2"))
            - freshness_penalty
            - convective_penalty,
        )
        sigma_multiplier = Decimal("1")
        sigma_multiplier += coverage_penalty * Decimal("0.50")
        sigma_multiplier += disagreement_penalty * Decimal("0.60")
        sigma_multiplier += freshness_penalty
        sigma_multiplier += convective_penalty
        if sigma_multiplier < Decimal("0.85"):
            sigma_multiplier = Decimal("0.85")
        if sigma_multiplier > Decimal("2.50"):
            sigma_multiplier = Decimal("2.50")
        return UncertaintyAdjustmentOutput(
            adjustment_id=(
                f"adj:{feature_vector.market_event_id}:{effective_generated_at.isoformat()}"
            ),
            market_event_id=feature_vector.market_event_id,
            feature_vector_id=feature_vector.feature_vector_id,
            model_version=self.model_version,
            sigma_multiplier=sigma_multiplier,
            confidence_score=confidence_score,
            coverage_penalty=coverage_penalty,
            disagreement_penalty=disagreement_penalty,
            generated_at=effective_generated_at,
        )
