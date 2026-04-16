from __future__ import annotations

from datetime import datetime
import logging
from zoneinfo import ZoneInfo

from pydantic import Field

from pm_path_arb.temperature.catalog import CatalogCityContext, CatalogSnapshot, TemperatureMarketCatalogService
from pm_path_arb.temperature.config import TemperatureStrategyConfig
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.models import (
    TemperatureCityProfile,
    TemperatureSameDayNoAnchorState,
    TemperatureRun,
)
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.orchestration.session import (
    TemperaturePaperSessionResult,
    TemperaturePaperSessionService,
)
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot
from pm_path_arb.weather.models import CityResolutionResult, ResolvedCity


class TemperatureAutomationCityResult(TemperatureBaseModel):
    requested_name: str
    status: str
    warnings: list[str] = Field(default_factory=list)
    city_profile: TemperatureCityProfile | None = None


class TemperaturePaperAutomationResult(TemperatureBaseModel):
    city_results: list[TemperatureAutomationCityResult] = Field(default_factory=list)
    catalog_snapshots: list[CatalogSnapshot] = Field(default_factory=list)
    eligible_event_count: int = 0
    session_result: TemperaturePaperSessionResult | None = None

    @property
    def run(self) -> TemperatureRun | None:
        if self.session_result is None:
            return None
        return self.session_result.run


class TemperaturePaperDiscoveryResult(TemperatureBaseModel):
    city_results: list[TemperatureAutomationCityResult] = Field(default_factory=list)
    cities_by_key: dict[str, TemperatureCityProfile] = Field(default_factory=dict)
    catalog_snapshots: list[CatalogSnapshot] = Field(default_factory=list)
    eligible_events: list = Field(default_factory=list)


class TemperatureCityProfileMapper:
    @staticmethod
    def from_resolved_city(city: ResolvedCity) -> TemperatureCityProfile:
        return TemperatureCityProfile(
            city_key=city.city_key,
            requested_name=city.requested_name,
            display_name=city.display_name,
            timezone=city.timezone,
            latitude=city.latitude,
            longitude=city.longitude,
            country_code=city.country_code,
            country=city.country,
            admin1=city.admin1,
            market_terms=city.market_terms,
        )

    @staticmethod
    def to_catalog_context(city: TemperatureCityProfile) -> CatalogCityContext:
        return CatalogCityContext(
            city_key=city.city_key,
            display_name=city.display_name,
            timezone=city.timezone,
            search_terms=city.market_terms,
        )


class TemperaturePaperAutomationService:
    def __init__(
        self,
        *,
        city_resolution_service,
        catalog_service: TemperatureMarketCatalogService,
        session_service: TemperaturePaperSessionService,
        city_mapper: TemperatureCityProfileMapper | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._city_resolution_service = city_resolution_service
        self._catalog_service = catalog_service
        self._session_service = session_service
        self._city_mapper = city_mapper or TemperatureCityProfileMapper()
        self._logger = logger

    @staticmethod
    def _dedupe_requested_city_names(requested_city_names: list[str]) -> list[str]:
        deduped_requested_names: list[str] = []
        seen: set[str] = set()
        for city_name in requested_city_names:
            key = city_name.casefold()
            if key in seen:
                continue
            seen.add(key)
            deduped_requested_names.append(city_name)
        return deduped_requested_names

    def _resolve_city_profiles(
        self,
        requested_city_names: list[str],
    ) -> tuple[
        list[TemperatureAutomationCityResult],
        dict[str, TemperatureCityProfile],
        dict[str, TemperatureCityProfile],
    ]:
        resolution_results = self._city_resolution_service.resolve_many(
            self._dedupe_requested_city_names(requested_city_names)
        )
        city_results: list[TemperatureAutomationCityResult] = []
        cities_by_requested_name: dict[str, TemperatureCityProfile] = {}
        cities_by_key: dict[str, TemperatureCityProfile] = {}

        for result in resolution_results:
            city_profile = None
            if result.city is not None and result.status == "resolved":
                city_profile = self._city_mapper.from_resolved_city(result.city)
                cities_by_requested_name[result.requested_name.casefold()] = city_profile
                cities_by_key[city_profile.city_key] = city_profile
            city_results.append(
                TemperatureAutomationCityResult(
                    requested_name=result.requested_name,
                    status=result.status,
                    warnings=list(result.warnings),
                    city_profile=city_profile,
                )
            )
        return city_results, cities_by_requested_name, cities_by_key

    @staticmethod
    def _payload_is_breakout_resolution_candidate(payload: dict) -> bool:
        for raw_value in (
            payload.get("resolutionSource"),
            payload.get("resolution_source"),
            payload.get("description"),
            payload.get("rules"),
        ):
            if "wunderground.com" in str(raw_value or "").casefold():
                return True
        return False

    def run_once(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        now: datetime,
        step_count: int,
        run_id: str | None = None,
        export_replay_dataset: bool = True,
        limit_per_type: int = 25,
        initial_ledger: PaperExecutionLedger | None = None,
        initial_exposure: TemperatureExposureSnapshot | None = None,
        initial_same_day_no_anchor_states: dict[str, TemperatureSameDayNoAnchorState] | None = None,
    ) -> TemperaturePaperAutomationResult:
        discovery = self.discover_once(
            strategy_config=strategy_config,
            now=now,
            limit_per_type=limit_per_type,
        )
        session_result = None
        if discovery.eligible_events:
            self._log_info("正在拉取天气、计算概率并生成下单意图……")
            session_result = self._session_service.run_forecast_t1_session(
                strategy_config=strategy_config,
                events=discovery.eligible_events,
                cities_by_key=discovery.cities_by_key,
                now=now,
                step_count=step_count,
                run_id=run_id,
                export_replay_dataset=export_replay_dataset,
                initial_ledger=initial_ledger,
                initial_exposure=initial_exposure,
                initial_same_day_no_anchor_states=initial_same_day_no_anchor_states,
            )
            self._log_info("本轮评估完成。")

        return TemperaturePaperAutomationResult(
            city_results=discovery.city_results,
            catalog_snapshots=discovery.catalog_snapshots,
            eligible_event_count=len(discovery.eligible_events),
            session_result=session_result,
        )

    def discover_once(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        now: datetime,
        limit_per_type: int = 25,
    ) -> TemperaturePaperDiscoveryResult:
        city_results: list[TemperatureAutomationCityResult] = []
        cities_by_key: dict[str, TemperatureCityProfile] = {}
        snapshots: list[CatalogSnapshot] = []
        eligible_events = []
        self._log_info("正在拉取市场……")

        if self._catalog_service.supports_global_scan():
            (
                city_results,
                cities_by_key,
                snapshots,
                eligible_events,
            ) = self._run_global_discovery(strategy_config=strategy_config)
        else:
            (
                city_results,
                cities_by_key,
                snapshots,
                eligible_events,
            ) = self._run_city_search_discovery(limit_per_type=limit_per_type, strategy_config=strategy_config)

        self._log_info(
            "市场拉取完成：解析城市 %s 个，可交易事件 %s 个。",
            len(cities_by_key),
            len(eligible_events),
        )

        if eligible_events:
            self._log_info("正在按当地日期过滤市场……")
            eligible_events = self._filter_events_for_universe(
                eligible_events=eligible_events,
                now=now,
                strategy_config=strategy_config,
            )
            self._log_info("日期过滤完成：保留事件 %s 个。", len(eligible_events))

        return TemperaturePaperDiscoveryResult(
            city_results=city_results,
            cities_by_key=cities_by_key,
            catalog_snapshots=snapshots,
            eligible_events=eligible_events,
        )

    def discover_breakout_universe(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        now: datetime,
    ) -> TemperaturePaperDiscoveryResult:
        if not self._catalog_service.supports_global_scan():
            return self.discover_once(
                strategy_config=strategy_config,
                now=now,
            )

        event_payloads = self._catalog_service.scan_active_event_payloads()
        inferred_city_names_by_event_id: dict[str, str] = {}
        requested_city_names: list[str] = []
        filtered_event_payloads: list[dict] = []
        for payload in event_payloads:
            if not self._payload_is_breakout_resolution_candidate(payload):
                continue
            event_id = str(payload.get("id") or payload.get("slug") or "")
            inferred_city_name = self._catalog_service.infer_city_name(payload)
            if not event_id or not inferred_city_name:
                continue
            inferred_city_names_by_event_id[event_id] = inferred_city_name
            requested_city_names.append(inferred_city_name)
            filtered_event_payloads.append(payload)

        if not filtered_event_payloads:
            return TemperaturePaperDiscoveryResult()

        city_results, cities_by_requested_name, cities_by_key = self._resolve_city_profiles(
            requested_city_names
        )
        payloads_by_city_key: dict[str, list[dict]] = {}
        for payload in filtered_event_payloads:
            event_id = str(payload.get("id") or payload.get("slug") or "")
            inferred_city_name = inferred_city_names_by_event_id.get(event_id)
            if not inferred_city_name:
                continue
            city = cities_by_requested_name.get(inferred_city_name.casefold())
            if city is None:
                continue
            payloads_by_city_key.setdefault(city.city_key, []).append(payload)

        snapshots: list[CatalogSnapshot] = []
        eligible_events = []
        for city in cities_by_key.values():
            payloads = payloads_by_city_key.get(city.city_key, [])
            if not payloads:
                continue
            snapshot = self._catalog_service.discover_from_event_payloads(
                self._city_mapper.to_catalog_context(city),
                payloads,
            )
            filtered_snapshot_events = self._filter_events_for_universe(
                eligible_events=snapshot.eligible_events,
                now=now,
                strategy_config=strategy_config,
            )
            if not filtered_snapshot_events:
                continue
            snapshots.append(
                snapshot.model_copy(update={"eligible_events": filtered_snapshot_events})
            )
            eligible_events.extend(filtered_snapshot_events)

        return TemperaturePaperDiscoveryResult(
            city_results=city_results,
            cities_by_key=cities_by_key,
            catalog_snapshots=snapshots,
            eligible_events=eligible_events,
        )

    def _log_info(self, message: str, *args: object) -> None:
        if self._logger is None:
            return
        self._logger.info(message, *args)

    def _run_city_search_discovery(
        self,
        *,
        limit_per_type: int,
        strategy_config: TemperatureStrategyConfig,
    ) -> tuple[
        list[TemperatureAutomationCityResult],
        dict[str, TemperatureCityProfile],
        list[CatalogSnapshot],
        list,
    ]:
        resolution_results = self._city_resolution_service.resolve_many(
            strategy_config.universe.target_cities
        )
        city_results: list[TemperatureAutomationCityResult] = []
        cities_by_key: dict[str, TemperatureCityProfile] = {}

        for result in resolution_results:
            city_profile = None
            if result.city is not None and result.status == "resolved":
                city_profile = self._city_mapper.from_resolved_city(result.city)
                cities_by_key[city_profile.city_key] = city_profile
            city_results.append(
                TemperatureAutomationCityResult(
                    requested_name=result.requested_name,
                    status=result.status,
                    warnings=list(result.warnings),
                    city_profile=city_profile,
                )
            )

        snapshots: list[CatalogSnapshot] = []
        eligible_events = []
        for city in cities_by_key.values():
            snapshot = self._catalog_service.discover_city_events(
                self._city_mapper.to_catalog_context(city),
                limit_per_type=limit_per_type,
            )
            snapshots.append(snapshot)
            eligible_events.extend(snapshot.eligible_events)
        return city_results, cities_by_key, snapshots, eligible_events

    def _run_global_discovery(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
    ) -> tuple[
        list[TemperatureAutomationCityResult],
        dict[str, TemperatureCityProfile],
        list[CatalogSnapshot],
        list,
    ]:
        event_payloads = self._catalog_service.scan_active_event_payloads()
        inferred_city_names_by_event_id: dict[str, str] = {}
        requested_city_names: list[str] = []
        for payload in event_payloads:
            event_id = str(payload.get("id") or payload.get("slug") or "")
            inferred_city_name = self._catalog_service.infer_city_name(payload)
            if not event_id or not inferred_city_name:
                continue
            inferred_city_names_by_event_id[event_id] = inferred_city_name
            requested_city_names.append(inferred_city_name)

        city_results, cities_by_requested_name, cities_by_key = self._resolve_city_profiles(
            requested_city_names
        )

        payloads_by_city_key: dict[str, list[dict]] = {}
        for payload in event_payloads:
            event_id = str(payload.get("id") or payload.get("slug") or "")
            inferred_city_name = inferred_city_names_by_event_id.get(event_id)
            if not inferred_city_name:
                continue
            city = cities_by_requested_name.get(inferred_city_name.casefold())
            if city is None:
                continue
            payloads_by_city_key.setdefault(city.city_key, []).append(payload)

        snapshots: list[CatalogSnapshot] = []
        eligible_events = []
        for city in cities_by_key.values():
            payloads = payloads_by_city_key.get(city.city_key, [])
            if not payloads:
                continue
            snapshot = self._catalog_service.discover_from_event_payloads(
                self._city_mapper.to_catalog_context(city),
                payloads,
            )
            snapshots.append(snapshot)
            eligible_events.extend(snapshot.eligible_events)
        return city_results, cities_by_key, snapshots, eligible_events

    @staticmethod
    def _filter_events_for_universe(
        *,
        eligible_events: list,
        now: datetime,
        strategy_config: TemperatureStrategyConfig,
    ) -> list:
        filtered_events = []
        for event in eligible_events:
            local_today = now.astimezone(ZoneInfo(event.timezone)).date()
            days_ahead = (event.target_date - local_today).days
            if days_ahead != 0:
                continue
            allow_buy_yes = strategy_config.execution.buy_yes
            allow_buy_no = strategy_config.execution.buy_no and days_ahead == 0
            if not allow_buy_yes and not allow_buy_no:
                continue
            filtered_events.append(event)
        return filtered_events
