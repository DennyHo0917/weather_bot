from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from pm_path_arb.temperature.alpha.models import ResidualCorrectionOutput, TemperatureFeatureVector


class BaselineResidualCorrectionModel:
    model_version = "heuristic_residual_v1"

    def correct(
        self,
        *,
        feature_vector: TemperatureFeatureVector,
        generated_at: datetime | None = None,
    ) -> ResidualCorrectionOutput:
        effective_generated_at = generated_at or datetime.now(UTC)
        delta_mu = Decimal("0")
        reason_codes: list[str] = []

        if feature_vector.cloud_cover_afternoon_avg is not None:
            if feature_vector.cloud_cover_afternoon_avg >= Decimal("70"):
                delta_mu -= Decimal("0.25")
                reason_codes.append("high_afternoon_cloud_cover")
            elif feature_vector.cloud_cover_afternoon_avg <= Decimal("20"):
                delta_mu += Decimal("0.15")
                reason_codes.append("low_afternoon_cloud_cover")

        if feature_vector.humidity_afternoon_avg is not None:
            if feature_vector.humidity_afternoon_avg >= Decimal("80"):
                delta_mu -= Decimal("0.15")
                reason_codes.append("high_afternoon_humidity")
            elif feature_vector.humidity_afternoon_avg <= Decimal("40"):
                delta_mu += Decimal("0.05")
                reason_codes.append("low_afternoon_humidity")

        if feature_vector.wind_speed_afternoon_avg is not None:
            if feature_vector.wind_speed_afternoon_avg >= Decimal("18"):
                delta_mu -= Decimal("0.20")
                reason_codes.append("high_afternoon_wind")
            elif feature_vector.wind_speed_afternoon_avg <= Decimal("8"):
                delta_mu += Decimal("0.05")
                reason_codes.append("calm_afternoon_wind")

        if feature_vector.precip_probability_afternoon_max is not None:
            if feature_vector.precip_probability_afternoon_max >= Decimal("60"):
                delta_mu -= Decimal("0.20")
                reason_codes.append("high_afternoon_precip_probability")

        if feature_vector.peak_to_sunset_minutes is not None:
            if feature_vector.peak_to_sunset_minutes >= 120:
                delta_mu += Decimal("0.10")
                reason_codes.append("long_post_peak_heating_window")
            elif feature_vector.peak_to_sunset_minutes <= 30:
                delta_mu -= Decimal("0.05")
                reason_codes.append("short_post_peak_heating_window")

        if feature_vector.pressure_trend_3h is not None:
            if feature_vector.pressure_trend_3h >= Decimal("0.8"):
                delta_mu += Decimal("0.05")
                reason_codes.append("rising_pressure")
            elif feature_vector.pressure_trend_3h <= Decimal("-0.8"):
                delta_mu -= Decimal("0.05")
                reason_codes.append("falling_pressure")

        if delta_mu > Decimal("1.50"):
            delta_mu = Decimal("1.50")
            reason_codes.append("delta_mu_clamped_high")
        elif delta_mu < Decimal("-1.50"):
            delta_mu = Decimal("-1.50")
            reason_codes.append("delta_mu_clamped_low")

        if not reason_codes:
            reason_codes.append("no_residual_adjustment")
        return ResidualCorrectionOutput(
            correction_id=f"corr:{feature_vector.market_event_id}:{effective_generated_at.isoformat()}",
            market_event_id=feature_vector.market_event_id,
            feature_vector_id=feature_vector.feature_vector_id,
            model_version=self.model_version,
            delta_mu=delta_mu,
            reason_codes=reason_codes,
            generated_at=effective_generated_at,
        )
