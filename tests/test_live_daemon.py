import json
import time
from threading import Event, Thread

import httpx

from pm_path_arb.app.live_daemon import LiveDaemonConfig, LiveDaemonService, LiveCycleReport
from pm_path_arb.common.errors import CycleStopRequestedError
from pm_path_arb.domain.entities.live_portfolio import LivePortfolioReconciliationReport
from pm_path_arb.weather.models import WeatherCityExecutionReport, WeatherCycleReport


class _FakeRunner:
    def __init__(self, *, stop_reason: str | None = None) -> None:
        self.config = LiveDaemonConfig(
            enabled=True,
            mode="dry_run",
            cycle_interval_seconds=0,
            cycle_jitter_seconds=0,
            failure_backoff_seconds=5,
            failure_backoff_max_seconds=30,
            max_consecutive_failures=2,
            auto_redeem=False,
            portfolio_limit=100,
            portfolio_offset=0,
        )
        self._stop_reason = stop_reason

    def stop_reason(self) -> str | None:
        return self._stop_reason

    def run_cycle(self, cycle_number: int) -> LiveCycleReport:
        return LiveCycleReport(
            cycle_number=cycle_number,
            mode="dry_run",
            started_at="2026-03-24T00:00:00+00:00",
            finished_at="2026-03-24T00:00:01+00:00",
            weather=WeatherCycleReport(
                created_at="2026-03-24T00:00:00+00:00",
                mode="dry_run",
                available_balance_usd="100",
                effective_available_balance_usd="75",
                discovered_market_count=1,
                active_city_count=1,
                created_order_count=0,
                canceled_order_count=0,
                repriced_order_count=0,
                warnings=[],
                cities=[
                    WeatherCityExecutionReport(
                        city_key="shanghai",
                        display_name="Shanghai, Shanghai, China",
                        timezone="Asia/Shanghai",
                        target_date="2026-03-24",
                        local_today="2026-03-24",
                        status="ok",
                        schedule_status="order_check_due",
                        event_slug="highest-temperature-in-shanghai-on-march-24-2026",
                        market_date="2026-03-24",
                        same_local_day=True,
                    )
                ],
            ),
            portfolio_reconciliation=LivePortfolioReconciliationReport(
                funder_address="0x2222222222222222222222222222222222222222",
                api_credentials_loaded=True,
                total_value_usd="100",
                current_position_count=0,
                closed_position_count=0,
                activity_count=0,
                open_order_count=0,
                position_proxy_wallet_mismatches=0,
                activity_proxy_wallet_mismatches=0,
                order_owner_mismatches=0,
                position_condition_ids_without_open_orders=[],
                open_order_markets_without_positions=[],
                warnings=[],
                generated_at="2026-03-24T00:00:01+00:00",
            ),
            warnings=[],
        )


class _AlwaysFailRunner(_FakeRunner):
    def __init__(self) -> None:
        super().__init__()
        self._calls = 0

    def stop_reason(self) -> str | None:
        if self._calls >= 2:
            return "test_stop"
        return None

    def run_cycle(self, cycle_number: int) -> LiveCycleReport:
        del cycle_number
        self._calls += 1
        raise httpx.ConnectError("temporary network failure", request=httpx.Request("GET", "https://example.com"))


class _FakeStopEvent:
    def __init__(self) -> None:
        self.waits = []
        self._event = Event()

    def is_set(self) -> bool:
        return self._event.is_set()

    def set(self) -> None:
        self._event.set()

    def wait(self, timeout=None) -> bool:
        self.waits.append(timeout)
        return False


class _CooperativeRunner(_FakeRunner):
    def __init__(self, stop_event: Event) -> None:
        super().__init__()
        self._stop_event = stop_event

    def run_cycle(self, cycle_number: int) -> LiveCycleReport:
        del cycle_number
        while not self._stop_event.is_set():
            time.sleep(0.01)
        raise CycleStopRequestedError("cycle stop requested during test")


def test_live_daemon_runs_multiple_cycles_and_stops_at_max_cycles() -> None:
    daemon = LiveDaemonService(cycle_runner=_FakeRunner())

    report = daemon.run(max_cycles=2)

    assert report.final_status == "STOPPED"
    assert report.stop_reason == "max_cycles_reached"
    assert report.cycle_count == 2


def test_live_daemon_applies_exponential_backoff_for_consecutive_failures() -> None:
    stop_event = _FakeStopEvent()
    daemon = LiveDaemonService(cycle_runner=_AlwaysFailRunner(), stop_event=stop_event)

    report = daemon.run()

    assert report.final_status == "STOPPED"
    assert report.stop_reason == "test_stop"
    assert len(report.errors) == 2
    assert stop_event.waits[:2] == [5, 10]


def test_live_daemon_writes_report_and_heartbeat_files(tmp_path) -> None:
    report_path = tmp_path / "daemon-report.json"
    heartbeat_path = tmp_path / "daemon-heartbeat.json"
    daemon = LiveDaemonService(
        cycle_runner=_FakeRunner(),
        report_path=report_path,
        heartbeat_path=heartbeat_path,
    )

    report = daemon.run(max_cycles=1)

    assert report.final_status == "STOPPED"
    persisted = json.loads(report_path.read_text(encoding="utf-8"))
    heartbeat = json.loads(heartbeat_path.read_text(encoding="utf-8"))
    assert persisted["cycle_count"] == 1
    assert heartbeat["phase"] == "stopped"
    city = heartbeat["last_cycle"]["weather"]["cities"][0]
    assert city["local_today"] == "2026-03-24"
    assert city["market_date"] == "2026-03-24"
    assert city["same_local_day"] is True


def test_live_daemon_can_stop_mid_cycle_without_force_kill() -> None:
    stop_event = Event()
    daemon = LiveDaemonService(cycle_runner=_CooperativeRunner(stop_event), stop_event=stop_event)
    result = {}

    def _run() -> None:
        result["report"] = daemon.run()

    thread = Thread(target=_run)
    thread.start()
    time.sleep(0.05)
    daemon.request_stop("signal:2")
    thread.join(timeout=2)

    assert thread.is_alive() is False
    assert result["report"].stop_reason == "signal:2"
