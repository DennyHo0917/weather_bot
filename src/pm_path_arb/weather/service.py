from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from pm_path_arb.common.time import utc_now
from pm_path_arb.config.models import TradingConfig
from pm_path_arb.infra.polymarket.parsing import parse_decimal
from pm_path_arb.weather.models import (
    CityResolutionResult,
    CityScheduleDayState,
    ResolvedCity,
    TemperatureReference,
    WeatherCityExecutionReport,
    WeatherCycleReport,
    WeatherSignal,
)

_ZERO = Decimal("0")
_USDC_SCALE = Decimal("1000000")


def _normalize_collateral_balance(payload: dict[str, object], value: object) -> Decimal:
    amount = parse_decimal(value)
    # The authenticated collateral allowance response uses raw USDC units and
    # includes an allowances map alongside the balance payload.
    if isinstance(payload.get("allowances"), dict):
        text = str(value).strip()
        if text and text.lstrip("-").isdigit():
            return amount / _USDC_SCALE
    return amount


class WeatherTradingService:
    def __init__(
        self,
        *,
        trading_config: TradingConfig,
        portfolio_service,
        trading_client,
        city_resolution_service,
        schedule_store,
        discovery_service,
        temperature_provider,
        signal_service,
        order_manager,
        logger=None,
    ) -> None:
        self._trading_config = trading_config
        self._portfolio_service = portfolio_service
        self._trading_client = trading_client
        self._city_resolution_service = city_resolution_service
        self._schedule_store = schedule_store
        self._discovery_service = discovery_service
        self._temperature_provider = temperature_provider
        self._signal_service = signal_service
        self._order_manager = order_manager
        self._logger = logger

    def discover_markets(self, *, as_of: datetime | None = None):
        cities = self._resolved_cities()
        return self._discovery_service.discover(cities=cities, as_of=as_of)

    def preflight_summary(self, *, as_of: datetime | None = None) -> list[dict[str, object]]:
        now = as_of or utc_now()
        ledger = self._schedule_store.load()
        payload: list[dict[str, object]] = []
        for result in self._city_resolution_service.resolve_many(self._trading_config.target_cities):
            item: dict[str, object] = {
                "requested_name": result.requested_name,
                "resolution_status": result.status,
                "warnings": list(result.warnings),
            }
            if result.city is None:
                payload.append(item)
                continue
            city = result.city
            local_now = now.astimezone(ZoneInfo(city.timezone))
            state = self._state_for(ledger, city=city, now=now, create_if_missing=False)
            item.update(
                {
                    "display_name": city.display_name,
                    "timezone": city.timezone,
                    "wunderground_url": city.wunderground_url,
                    "next_order_at": self._next_order_at(city=city, local_now=local_now, state=state),
                    "schedule_status": self._schedule_status(city=city, local_now=local_now, state=state),
                }
            )
            payload.append(item)
        return payload

    def available_balance_usd(self) -> Decimal | None:
        try:
            payload = self._trading_client.get_balance_allowance(asset_type="COLLATERAL")
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        for key in ("available", "balance", "balance_available", "available_balance"):
            value = payload.get(key)
            if value not in {None, ""}:
                return _normalize_collateral_balance(payload, value)
        return None

    def effective_available_balance_usd(self) -> Decimal | None:
        balance = self.available_balance_usd()
        if balance is None:
            return None
        if not self._trading_config.use_available_balance:
            return balance
        return max(_ZERO, balance - self._trading_config.min_cash_buffer_usd)

    def settlement_due(self, *, now: datetime | None = None) -> bool:
        current = now or utc_now()
        ledger = self._schedule_store.load()
        if ledger.last_redeem_check_at is None:
            return True
        elapsed = (current - ledger.last_redeem_check_at).total_seconds()
        return elapsed >= max(self._trading_config.redeem_check_interval_minutes, 0) * 60

    def mark_settlement_check(self, *, now: datetime | None = None) -> None:
        ledger = self._schedule_store.load()
        ledger.last_redeem_check_at = now or utc_now()
        self._schedule_store.save(ledger)

    def run_cycle(self, *, mode: str) -> WeatherCycleReport:
        now = utc_now()
        available_balance = self.available_balance_usd()
        effective_balance = self.effective_available_balance_usd()
        resolution_results = self._city_resolution_service.resolve_many(self._trading_config.target_cities)
        resolved_cities = [result.city for result in resolution_results if result.city is not None]
        warnings: list[str] = []
        ledger = self._schedule_store.load()

        if (
            effective_balance is not None
            and effective_balance < self._trading_config.min_available_balance_to_scan_usd
        ):
            warnings.append("available_balance_below_minimum")
            city_reports = [
                self._balance_skip_report(result=result, now=now, ledger=ledger)
                for result in resolution_results
            ]
            self._schedule_store.save(ledger)
            return WeatherCycleReport(
                created_at=now,
                mode=mode,
                available_balance_usd=available_balance,
                effective_available_balance_usd=effective_balance,
                discovered_market_count=0,
                active_city_count=len(self._trading_config.target_cities),
                created_order_count=0,
                canceled_order_count=0,
                repriced_order_count=0,
                warnings=warnings,
                cities=city_reports,
            )

        snapshot = self._portfolio_service.snapshot(
            include_activity=False,
            limit=min(self._trading_config.portfolio_limit, 100),
            offset=self._trading_config.portfolio_offset,
        )
        effective_mode = mode
        if mode == "live_execute" and not snapshot.api_credentials_loaded:
            warnings.append("api_credentials_missing")
            effective_mode = "dry_run"
        specs = {
            spec.city_key: spec
            for spec in self._discovery_service.discover(cities=[city for city in resolved_cities if city is not None], as_of=now)
        }

        city_reports: list[WeatherCityExecutionReport] = []
        live_snapshot = snapshot
        live_effective_balance = effective_balance
        for index, result in enumerate(resolution_results):
            city_snapshot = snapshot
            city_effective_balance = None
            if effective_mode == "live_execute":
                if index > 0:
                    live_effective_balance = self.effective_available_balance_usd()
                    if (
                        live_effective_balance is not None
                        and live_effective_balance < self._trading_config.min_available_balance_to_scan_usd
                    ):
                        city_reports.append(self._balance_skip_report(result=result, now=now, ledger=ledger))
                        continue
                    live_snapshot = self._portfolio_service.snapshot(
                        include_activity=False,
                        limit=min(self._trading_config.portfolio_limit, 100),
                        offset=self._trading_config.portfolio_offset,
                    )
                city_snapshot = live_snapshot
                city_effective_balance = live_effective_balance
            city_reports.append(
                self._run_city_cycle(
                    result=result,
                    now=now,
                    ledger=ledger,
                    snapshot=city_snapshot,
                    specs=specs,
                    mode=effective_mode,
                    available_balance_usd=city_effective_balance,
                )
            )
        self._schedule_store.save(ledger)

        created_order_count = sum(
            1
            for report in city_reports
            for action in report.actions
            if action.action in {"create_order", "would_create_order"}
        )
        canceled_order_count = sum(
            1
            for report in city_reports
            for action in report.actions
            if action.action in {"cancel_order", "would_cancel_order"}
        )
        repriced_order_count = sum(
            1
            for report in city_reports
            for action in report.actions
            if action.action in {"reprice_order", "would_reprice_order"}
        )
        return WeatherCycleReport(
            created_at=now,
            mode=mode,
            available_balance_usd=available_balance,
            effective_available_balance_usd=effective_balance,
            discovered_market_count=len(specs),
            active_city_count=len(self._trading_config.target_cities),
            created_order_count=created_order_count,
            canceled_order_count=canceled_order_count,
            repriced_order_count=repriced_order_count,
            warnings=warnings,
            cities=city_reports,
        )

    def _resolved_cities(self) -> list[ResolvedCity]:
        return [
            result.city
            for result in self._city_resolution_service.resolve_many(self._trading_config.target_cities)
            if result.city is not None
        ]

    def _balance_skip_report(
        self,
        *,
        result: CityResolutionResult,
        now: datetime,
        ledger,
    ) -> WeatherCityExecutionReport:
        if result.city is None:
            return WeatherCityExecutionReport(
                city_key=result.requested_name,
                status="skipped",
                resolution_status=result.status,
                warnings=result.warnings + ["available_balance_below_minimum"],
            )
        city = result.city
        local_now = now.astimezone(ZoneInfo(city.timezone))
        state = self._state_for(ledger, city=city, now=now, create_if_missing=False)
        return WeatherCityExecutionReport(
            city_key=city.city_key,
            display_name=city.display_name,
            timezone=city.timezone,
            target_date=local_now.date(),
            local_today=local_now.date(),
            status="skipped",
            resolution_status=result.status,
            schedule_status=self._schedule_status(city=city, local_now=local_now, state=state),
            next_order_at=self._next_order_at(city=city, local_now=local_now, state=state),
            warnings=list(result.warnings) + ["available_balance_below_minimum"],
        )

    def _run_city_cycle(
        self,
        *,
        result: CityResolutionResult,
        now: datetime,
        ledger,
        snapshot,
        specs: dict[str, object],
        mode: str,
        available_balance_usd: Decimal | None = None,
    ) -> WeatherCityExecutionReport:
        if result.city is None:
            return WeatherCityExecutionReport(
                city_key=result.requested_name,
                status="skipped",
                resolution_status=result.status,
                warnings=result.warnings,
            )

        city = result.city
        local_now = now.astimezone(ZoneInfo(city.timezone))
        state = self._state_for(ledger, city=city, now=now)
        warnings = list(result.warnings)
        signal: WeatherSignal | None = None
        spec = specs.get(city.city_key)
        signal_unit = getattr(spec, "unit", "C")
        reference_source_url = self._reference_source_url(spec=spec, city=city)
        force_immediate_dry_run = mode == "dry_run"

        if state.missed_order_window and not force_immediate_dry_run:
            return WeatherCityExecutionReport(
                city_key=city.city_key,
                display_name=city.display_name,
                timezone=city.timezone,
                target_date=local_now.date(),
                local_today=local_now.date(),
                status="skipped",
                resolution_status=result.status,
                schedule_status="missed_order_window",
                next_order_at=self._next_order_at(city=city, local_now=local_now, state=state),
                warnings=warnings + ["missed_order_window"],
            )

        if state.reference is None or state.reference.source_url != reference_source_url:
            order_at = self._local_order_datetime(city=city, local_date=local_now.date())
            if local_now < order_at and not force_immediate_dry_run:
                return WeatherCityExecutionReport(
                    city_key=city.city_key,
                    display_name=city.display_name,
                    timezone=city.timezone,
                    target_date=local_now.date(),
                    local_today=local_now.date(),
                    status="pending",
                    resolution_status=result.status,
                    schedule_status="waiting_for_order_window",
                    next_order_at=self._next_order_at(city=city, local_now=local_now, state=state),
                    warnings=warnings,
                )
            try:
                reference = self._temperature_provider.fetch_daily_high(
                    city=city,
                    target_date=local_now.date(),
                    source_url=reference_source_url,
                )
                signal = self._signal_service.generate(
                    reference=reference,
                    shares_per_bucket=self._trading_config.shares_per_bucket,
                    unit=signal_unit,
                    market_spec=spec,
                )
                state.reference = reference
                state.target_bucket_values = signal.target_bucket_values
                state.shares_per_bucket = signal.shares_per_bucket
                state.order_window_opened_at = now
                state.last_updated_at = now
                self._schedule_store.set_day(ledger, state)
            except Exception as exc:
                if self._logger is not None:
                    self._logger.warning(
                        "weather city reference fetch failed",
                        extra={"city_key": city.city_key, "error": str(exc)},
                    )
                return WeatherCityExecutionReport(
                    city_key=city.city_key,
                    display_name=city.display_name,
                    timezone=city.timezone,
                    target_date=local_now.date(),
                    local_today=local_now.date(),
                    status="error",
                    resolution_status=result.status,
                    schedule_status="order_window_open",
                    next_order_at=self._next_order_at(city=city, local_now=local_now, state=state),
                    warnings=warnings + [f"{type(exc).__name__}: {exc}"],
                )
        else:
            signal = self._signal_from_state(state, unit=signal_unit, spec=spec)
            if state.target_bucket_values != signal.target_bucket_values:
                state.target_bucket_values = signal.target_bucket_values
                state.last_updated_at = now
                self._schedule_store.set_day(ledger, state)

        assert signal is not None
        order_check_due = True if force_immediate_dry_run else self._order_check_due(state=state, now=now)
        actions = []
        matched_bucket_values: list[int] = []
        status = "pending"
        schedule_status = "waiting_for_order_check"

        if order_check_due:
            schedule_status = "order_check_due"
            if spec is None:
                warnings.append("no_matching_market")
                status = "skipped"
            else:
                actions = self._order_manager.execute(
                    city=city,
                    spec=spec,
                    signal=signal,
                    snapshot=snapshot,
                    trading_config=self._trading_config,
                    order_check_due=True,
                    mode=mode,
                    available_balance_usd=available_balance_usd,
                )
                matched_bucket_values = sorted(
                    {
                        value
                        for value in signal.target_bucket_values
                        if any(bucket.matches(value) for bucket in spec.buckets)
                    }
                )
                warnings.extend(spec.warnings)
                status = "warning" if spec.warnings else "ok"
            state.last_order_check_at = now
            state.last_updated_at = now
            self._schedule_store.set_day(ledger, state)

        return WeatherCityExecutionReport(
            city_key=city.city_key,
            display_name=city.display_name,
            timezone=city.timezone,
            target_date=local_now.date(),
            local_today=local_now.date(),
            status=status,
            resolution_status=result.status,
            schedule_status=schedule_status,
            next_order_at=self._next_order_at(city=city, local_now=local_now, state=state),
            event_id=getattr(spec, "event_id", None),
            event_slug=getattr(spec, "event_slug", None),
            market_date=getattr(spec, "target_date", None),
            same_local_day=(getattr(spec, "target_date", None) == local_now.date()) if spec is not None else None,
            reference_high_f=state.reference.high_f if state.reference is not None else None,
            reference_high_c=signal.reference_high_c,
            hourly_high_f=state.reference.hourly_high_f if state.reference is not None else None,
            hourly_high_c=state.reference.hourly_high_c if state.reference is not None else None,
            reference_interval_low_f=self._reference_interval_low_f(state.reference),
            reference_interval_high_f=self._reference_interval_high_f(state.reference),
            reference_interval_low_c=self._reference_interval_low_c(state.reference),
            reference_interval_high_c=self._reference_interval_high_c(state.reference),
            target_bucket_values=signal.target_bucket_values,
            matched_bucket_values=matched_bucket_values,
            warnings=warnings,
            actions=actions,
        )

    @staticmethod
    def _reference_source_url(*, spec, city: ResolvedCity) -> str | None:
        if spec is None:
            return city.wunderground_url
        for candidate in (getattr(spec, "source_url", None), getattr(spec, "resolution_source", None)):
            if isinstance(candidate, str) and "wunderground.com" in candidate:
                return candidate
        return city.wunderground_url

    @staticmethod
    def _reference_interval_low_f(reference: TemperatureReference | None) -> Decimal | None:
        if reference is None:
            return None
        return min(reference.high_f, reference.hourly_high_f or reference.high_f)

    @staticmethod
    def _reference_interval_high_f(reference: TemperatureReference | None) -> Decimal | None:
        if reference is None:
            return None
        return max(reference.high_f, reference.hourly_high_f or reference.high_f)

    @staticmethod
    def _reference_interval_low_c(reference: TemperatureReference | None) -> Decimal | None:
        if reference is None:
            return None
        lower = reference.hourly_high_c if reference.hourly_high_c is not None else reference.high_c
        return min(reference.high_c, lower)

    @staticmethod
    def _reference_interval_high_c(reference: TemperatureReference | None) -> Decimal | None:
        if reference is None:
            return None
        upper = reference.hourly_high_c if reference.hourly_high_c is not None else reference.high_c
        return max(reference.high_c, upper)

    def _state_for(
        self,
        ledger,
        *,
        city: ResolvedCity,
        now: datetime,
        create_if_missing: bool = True,
    ) -> CityScheduleDayState | None:
        local_now = now.astimezone(ZoneInfo(city.timezone))
        local_date = local_now.date()
        state = self._schedule_store.get_day(ledger, city_key=city.city_key, local_date=local_date)
        if state is not None or not create_if_missing:
            return state
        order_at = self._local_order_datetime(city=city, local_date=local_date)
        state = CityScheduleDayState(
            city_key=city.city_key,
            local_date=local_date,
            timezone=city.timezone,
            missed_order_window=local_now > order_at,
            last_updated_at=now,
        )
        self._schedule_store.set_day(ledger, state)
        return state

    def _signal_from_state(self, state: CityScheduleDayState, *, unit: str, spec) -> WeatherSignal:
        assert state.reference is not None
        return self._signal_service.generate(
            reference=state.reference,
            shares_per_bucket=state.shares_per_bucket or self._trading_config.shares_per_bucket,
            unit=unit,
            market_spec=spec,
        )

    def _order_check_due(self, *, state: CityScheduleDayState, now: datetime) -> bool:
        if state.last_order_check_at is None:
            return True
        elapsed = (now - state.last_order_check_at).total_seconds()
        return elapsed >= max(self._trading_config.order_check_interval_minutes, 0) * 60

    def _local_order_datetime(self, *, city: ResolvedCity, local_date) -> datetime:
        local_zone = ZoneInfo(city.timezone)
        return datetime.combine(local_date, self._trading_config.local_order_time).replace(tzinfo=local_zone)

    def _next_order_at(
        self,
        *,
        city: ResolvedCity,
        local_now: datetime,
        state: CityScheduleDayState | None,
    ) -> str:
        local_date = local_now.date()
        today_window = self._local_order_datetime(city=city, local_date=local_date)
        if state is None and local_now <= today_window:
            return today_window.isoformat()
        if state is not None and not state.missed_order_window and state.reference is None and local_now <= today_window:
            return today_window.isoformat()
        next_day_window = self._local_order_datetime(city=city, local_date=local_date + timedelta(days=1))
        return next_day_window.isoformat()

    def _schedule_status(
        self,
        *,
        city: ResolvedCity,
        local_now: datetime,
        state: CityScheduleDayState | None,
    ) -> str:
        if state is None:
            return "waiting_for_order_window" if local_now <= self._local_order_datetime(city=city, local_date=local_now.date()) else "missed_order_window"
        if state.missed_order_window:
            return "missed_order_window"
        if state.reference is None:
            return "waiting_for_order_window"
        if self._order_check_due(state=state, now=local_now.astimezone(ZoneInfo("UTC"))):
            return "order_check_due"
        return "waiting_for_order_check"
