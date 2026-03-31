from __future__ import annotations

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.temperature.forecast.base import TemperatureForecastProvider
from pm_path_arb.temperature.types import ProviderKind


class ForecastProviderRegistry:
    def __init__(self, providers: list[TemperatureForecastProvider] | None = None) -> None:
        self._providers: dict[str, TemperatureForecastProvider] = {}
        for provider in providers or []:
            self.register(provider)

    def register(self, provider: TemperatureForecastProvider) -> None:
        if provider.provider_id in self._providers:
            raise ConfigurationError(f"duplicate forecast provider id: {provider.provider_id}")
        self._providers[provider.provider_id] = provider

    def get(self, provider_id: str) -> TemperatureForecastProvider:
        try:
            return self._providers[provider_id]
        except KeyError as exc:
            raise ConfigurationError(f"forecast provider is not registered: {provider_id}") from exc

    def require(self, provider_ids: list[str]) -> list[TemperatureForecastProvider]:
        return [self.get(provider_id) for provider_id in provider_ids]

    def primary_providers(self) -> list[TemperatureForecastProvider]:
        return [
            provider
            for provider in self._providers.values()
            if provider.provider_kind is ProviderKind.PRIMARY
        ]

    def all_ids(self) -> list[str]:
        return sorted(self._providers)
