from __future__ import annotations

from datetime import UTC, datetime

import httpx
from pydantic import SecretStr

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.forecast.normalization import (
    build_disabled_provider_forecast,
    build_provider_forecast,
)
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.types import ProviderKind


class NoaaCdoCalibrationProvider:
    provider_id = "noaa_cdo"
    provider_kind = ProviderKind.HISTORICAL_CALIBRATION

    def __init__(
        self,
        *,
        api_token: str | SecretStr | None = None,
        host: str = "https://www.ncei.noaa.gov",
        timeout_s: float = 20.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._api_token = api_token.get_secret_value() if isinstance(api_token, SecretStr) else api_token
        self._client = http_client or httpx.Client(
            base_url=host.rstrip("/"),
            timeout=timeout_s,
            headers={"User-Agent": "pm-temperature-bot"},
        )

    def fetch(self, request: ForecastRequest) -> ProviderForecast:
        fetched_at = datetime.now(UTC)
        if not self._api_token:
            return build_disabled_provider_forecast(
                provider_id=self.provider_id,
                provider_kind=self.provider_kind,
                provider_name="NOAA CDO",
                request=request,
                reason="missing_api_token",
                contract_alignment_mode="historical_reference_only",
                metadata={"endpoint_path": "/cdo-web/api/v2/datasets"},
                fetched_at=fetched_at,
            )

        try:
            response = self._client.get(
                "/cdo-web/api/v2/datasets",
                headers={"token": self._api_token},
                params={"limit": 1},
            )
            response.raise_for_status()
        except Exception as exc:
            raise ExternalApiUnavailableError(
                f"{self.provider_id} metadata request failed for {request.city_key}: {exc}"
            ) from exc

        return build_provider_forecast(
            provider_id=self.provider_id,
            provider_kind=self.provider_kind,
            provider_name="NOAA CDO",
            request=request,
            fetched_at=fetched_at,
            high_c=None,
            hourly_points=[],
            contract_alignment_mode="historical_reference_only",
            metadata={
                "endpoint_path": "/cdo-web/api/v2/datasets",
                "role": "historical_calibration",
                "provider_timestamp_source": "fetched_at",
            },
        )
