from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from pm_path_arb.common.types import Side
from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
    TemperatureRuntimeConfig,
    TemperatureStrategyConfig,
    TemperatureUniverseConfig,
)
from pm_path_arb.app.temperature_live_manual import run_env_temperature_live
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.models import TemperatureOrder, TemperatureRun
from pm_path_arb.temperature.orchestration import (
    TemperaturePaperAutomationResult,
    TemperaturePaperBatchResult,
    TemperaturePaperSessionResult,
)
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot
from pm_path_arb.temperature.types import TemperatureOrderState, TemperatureRuntimeMode
from pm_path_arb.temperature.models import PortfolioReconciliationSnapshot


class _FakeAutomationService:
    def __init__(self, *, with_session_result: bool = False) -> None:
        self.calls = []
        self._with_session_result = with_session_result

    def run_once(self, **kwargs) -> TemperaturePaperAutomationResult:
        self.calls.append(kwargs)
        if not self._with_session_result:
            return TemperaturePaperAutomationResult(eligible_event_count=1)
        now = kwargs["now"]
        return TemperaturePaperAutomationResult(
            eligible_event_count=1,
            session_result=TemperaturePaperSessionResult(
                run=TemperatureRun(
                    run_id=kwargs.get("run_id") or "live-run-1",
                    mode=TemperatureRuntimeMode.LIVE,
                    active_city_keys=["london"],
                    started_at=now,
                    updated_at=now,
                ),
                batch_result=TemperaturePaperBatchResult(
                    ledger=PaperExecutionLedger(
                        open_orders={
                            "exchange-1": TemperatureOrder(
                                order_id="exchange-1",
                                token_id="token-1",
                                side=Side.BUY,
                                status=TemperatureOrderState.RESTING,
                                candidate_id="cand-1",
                                price=Decimal("0.21"),
                                original_size=Decimal("5"),
                                open_size=Decimal("5"),
                                created_at=now,
                                updated_at=now,
                            )
                        }
                    ),
                    exposure=TemperatureExposureSnapshot(),
                ),
            ),
        )


class _FakeTradingClient:
    def load_api_credentials(self):
        return object()


class _FakeLiveReconciliationService:
    def __init__(self) -> None:
        self.calls = []

    def reconcile(self, *, ledger, now, tracked_token_ids=None):
        self.calls.append(
            {
                "ledger": ledger,
                "now": now,
                "tracked_token_ids": tracked_token_ids,
            }
        )
        return SimpleNamespace(
            reconciliation=SimpleNamespace(
                snapshot=PortfolioReconciliationSnapshot(
                    snapshot_id="recon-1",
                    healthy=True,
                    created_at=now,
                )
            ),
            ledger=ledger,
        )


def _strategy_config() -> TemperatureStrategyConfig:
    return TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["london"]),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(t1_seconds=180),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.LIVE),
    )


def test_run_env_temperature_live_defaults_to_single_step() -> None:
    automation_service = _FakeAutomationService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
        trading_client=_FakeTradingClient(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
    )
    context = SimpleNamespace()
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)

    payload = run_env_temperature_live(
        context,
        now=now,
        stack=stack,
    )

    assert payload["step_count"] == 1
    assert payload["mode"] == "live"
    assert payload["discovery_mode"] == "global_scan"
    assert payload["configured_city_filter"] == ["london"]
    assert payload["global_top_k_buckets"] == 10
    assert payload["api_credentials_loaded"] is True
    assert payload["portfolio_reconciliation"] is None
    assert automation_service.calls[0]["step_count"] == 1
    assert automation_service.calls[0]["export_replay_dataset"] is False


def test_run_env_temperature_live_rejects_non_positive_step_count() -> None:
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
        trading_client=_FakeTradingClient(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
    )

    with pytest.raises(ConfigurationError, match="step_count"):
        run_env_temperature_live(SimpleNamespace(), stack=stack, step_count=0)


def test_run_env_temperature_live_includes_portfolio_reconciliation_when_session_exists() -> None:
    automation_service = _FakeAutomationService(with_session_result=True)
    reconciliation_service = _FakeLiveReconciliationService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
        trading_client=_FakeTradingClient(),
        live_reconciliation_service=reconciliation_service,
    )
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)

    payload = run_env_temperature_live(
        SimpleNamespace(),
        now=now,
        stack=stack,
    )

    assert payload["portfolio_reconciliation"]["healthy"] is True
    assert reconciliation_service.calls[0]["ledger"].open_orders["exchange-1"].status is TemperatureOrderState.RESTING
