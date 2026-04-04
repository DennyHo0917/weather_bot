from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from pm_path_arb.common.types import RedemptionTaskStatus, SettlementActionType
from pm_path_arb.domain.entities.settlement import RedemptionTask
from pm_path_arb.domain.entities.live_portfolio import (
    LiveActivitySnapshot,
    LivePortfolioSnapshot,
    LivePositionSnapshot,
)
from pm_path_arb.infra.storage.redemption import FileRedemptionTaskStore
from pm_path_arb.live.settlement import SettlementWatcherService


class _FakePortfolioService:
    def __init__(self, snapshots: list[LivePortfolioSnapshot]) -> None:
        self._snapshots = snapshots
        self._index = 0
        self.calls: list[dict[str, object]] = []

    def snapshot(self, **kwargs) -> LivePortfolioSnapshot:
        self.calls.append(kwargs)
        idx = min(self._index, len(self._snapshots) - 1)
        snapshot = self._snapshots[idx]
        self._index += 1
        return snapshot


class _PagedFakePortfolioService:
    def __init__(self, snapshots_by_offset: dict[int, LivePortfolioSnapshot]) -> None:
        self._snapshots_by_offset = snapshots_by_offset
        self.calls: list[dict[str, object]] = []

    def snapshot(self, **kwargs) -> LivePortfolioSnapshot:
        self.calls.append(kwargs)
        offset = int(kwargs.get("offset", 0))
        return self._snapshots_by_offset[offset]


class _FakeTradingClient:
    def __init__(self) -> None:
        self.cancelled: list[str] = []

    def get_open_orders(self, *, market_id: str | None = None, **kwargs):
        del kwargs
        if market_id == "0xcond-redeem":
            return [{"id": "order-1"}]
        return []

    def cancel_order(self, order_id: str):
        self.cancelled.append(order_id)
        return {"canceled": [order_id]}


class _FakeRelayerClient:
    def __init__(self) -> None:
        self.redeem_calls: list[tuple[str, list[int], str | None]] = []
        self.neg_risk_redeem_calls: list[tuple[str, list[int], str | None]] = []
        self.merge_calls: list[tuple[str, list[int], int, str | None]] = []
        self.neg_risk_merge_calls: list[tuple[str, int, str | None]] = []
        self.states_by_transaction_id: dict[str, str] = {}

    def is_available(self) -> bool:
        return True

    def execute_redeem_positions(self, *, condition_id: str, index_sets: list[int], metadata: str | None = None):
        transaction_id = f"redeem-{len(self.redeem_calls) + 1}"
        self.redeem_calls.append((condition_id, index_sets, metadata))
        return {"transaction_id": transaction_id, "transaction_hash": f"0x{transaction_id}"}

    def execute_neg_risk_redeem_positions(self, *, condition_id: str, amounts: list[int], metadata: str | None = None):
        transaction_id = f"neg-risk-redeem-{len(self.neg_risk_redeem_calls) + 1}"
        self.neg_risk_redeem_calls.append((condition_id, amounts, metadata))
        return {"transaction_id": transaction_id, "transaction_hash": f"0x{transaction_id}"}

    def execute_merge_positions(self, *, condition_id: str, partition: list[int], amount_raw: int, metadata: str | None = None):
        transaction_id = f"merge-{len(self.merge_calls) + 1}"
        self.merge_calls.append((condition_id, partition, amount_raw, metadata))
        return {"transaction_id": transaction_id, "transaction_hash": f"0x{transaction_id}"}

    def execute_neg_risk_merge_positions(self, *, condition_id: str, amount_raw: int, metadata: str | None = None):
        transaction_id = f"neg-risk-merge-{len(self.neg_risk_merge_calls) + 1}"
        self.neg_risk_merge_calls.append((condition_id, amount_raw, metadata))
        return {"transaction_id": transaction_id, "transaction_hash": f"0x{transaction_id}"}

    def get_transaction(self, transaction_id: str):
        state = self.states_by_transaction_id.get(transaction_id, "STATE_NEW")
        return [{"id": transaction_id, "state": state}]


class _MissingTransactionIdRelayerClient(_FakeRelayerClient):
    def execute_redeem_positions(self, *, condition_id: str, index_sets: list[int], metadata: str | None = None):
        self.redeem_calls.append((condition_id, index_sets, metadata))
        return {"transaction_id": None, "transaction_hash": "0xmissing"}


class _FakeMarketStatusClient:
    def __init__(self, payloads_by_event_id: dict[str, dict[str, object]]) -> None:
        self._payloads_by_event_id = payloads_by_event_id
        self.calls: list[str] = []

    def get_event(self, event_id: str) -> dict[str, object]:
        self.calls.append(event_id)
        return self._payloads_by_event_id[event_id]


def _snapshot(*positions: LivePositionSnapshot, activities: list[LiveActivitySnapshot] | None = None) -> LivePortfolioSnapshot:
    now = datetime(2026, 3, 24, tzinfo=timezone.utc)
    return LivePortfolioSnapshot(
        funder_address="0x2222222222222222222222222222222222222222",
        api_credentials_loaded=True,
        total_value_usd=None,
        current_positions=list(positions),
        closed_positions=[],
        recent_activity=activities or [],
        open_orders=[],
        generated_at=now,
    )


def _position(*, condition_id: str, asset: str, size: str, redeemable: bool = False, mergeable: bool = False, opposite_asset: str | None = None) -> LivePositionSnapshot:
    return LivePositionSnapshot(
        proxy_wallet="0x2222222222222222222222222222222222222222",
        asset=asset,
        condition_id=condition_id,
        size=size,
        redeemable=redeemable,
        mergeable=mergeable,
        opposite_asset=opposite_asset,
    )


def _temperature_position(*, condition_id: str, asset: str, size: str, redeemable: bool = False) -> LivePositionSnapshot:
    return LivePositionSnapshot(
        proxy_wallet="0x2222222222222222222222222222222222222222",
        asset=asset,
        condition_id=condition_id,
        size=size,
        redeemable=redeemable,
        title="Highest temperature in Chongqing on April 4?",
        event_slug="highest-temperature-in-chongqing-on-april-4-2026",
    )


def _redeem_activity(*, condition_id: str, title: str, slug: str, usdc_size: str = "0") -> LiveActivitySnapshot:
    return LiveActivitySnapshot(
        proxy_wallet="0x2222222222222222222222222222222222222222",
        activity_type="REDEEM",
        condition_id=condition_id,
        usdc_size=usdc_size,
        price="0",
        size="0",
        title=title,
        slug=slug,
        timestamp=datetime(2026, 3, 24, tzinfo=timezone.utc),
    )


def test_settlement_watcher_submits_once_and_marks_confirmed_tasks_succeeded(tmp_path: Path) -> None:
    service = SettlementWatcherService(
        portfolio_service=_FakePortfolioService(
            [
                _snapshot(
                    _position(condition_id="0xcond-redeem", asset="winner", size="10", redeemable=True),
                    _position(condition_id="0xcond-merge", asset="yes-asset", opposite_asset="no-asset", size="5", mergeable=True),
                    _position(condition_id="0xcond-merge", asset="no-asset", opposite_asset="yes-asset", size="5", mergeable=True),
                ),
                _snapshot(
                    _position(condition_id="0xcond-redeem", asset="winner", size="10", redeemable=True),
                    _position(condition_id="0xcond-merge", asset="yes-asset", opposite_asset="no-asset", size="5", mergeable=True),
                    _position(condition_id="0xcond-merge", asset="no-asset", opposite_asset="yes-asset", size="5", mergeable=True),
                ),
                _snapshot(),
            ]
        ),
        trading_client=_FakeTradingClient(),
        relayer_client=_FakeRelayerClient(),
        task_store=FileRedemptionTaskStore(tmp_path / "ledger.json"),
        poll_interval_seconds=0,
        max_retries=3,
        backoff_seconds=0,
    )

    first = service.run_cycle()

    assert first.candidate_count == 2
    assert first.submitted_count == 2
    assert {task.action_type for task in first.tasks} == {
        SettlementActionType.REDEEM,
        SettlementActionType.MERGE,
    }
    assert all(task.status == RedemptionTaskStatus.SUBMITTED for task in first.tasks)

    service._relayer_client.states_by_transaction_id = {  # type: ignore[attr-defined]
        task.last_transaction_id: "STATE_CONFIRMED"
        for task in first.tasks
        if task.last_transaction_id is not None
    }
    second = service.run_cycle()
    third = service.run_cycle()

    assert second.confirmed_count == 2
    assert third.succeeded_count == 2
    assert all(task.status == RedemptionTaskStatus.SUCCEEDED for task in third.tasks)


def test_settlement_watcher_retries_when_submission_lacks_transaction_id(tmp_path: Path) -> None:
    service = SettlementWatcherService(
        portfolio_service=_FakePortfolioService(
            [
                _snapshot(
                    _position(condition_id="0xcond-redeem", asset="winner", size="10", redeemable=True),
                ),
                _snapshot(
                    _position(condition_id="0xcond-redeem", asset="winner", size="10", redeemable=True),
                ),
            ]
        ),
        trading_client=_FakeTradingClient(),
        relayer_client=_MissingTransactionIdRelayerClient(),
        task_store=FileRedemptionTaskStore(tmp_path / "ledger.json"),
        poll_interval_seconds=0,
        max_retries=2,
        backoff_seconds=0,
    )

    first = service.run_cycle()
    second = service.run_cycle()

    assert first.submitted_count == 0
    assert first.retryable_count == 1
    assert first.tasks[0].status == RedemptionTaskStatus.RETRYABLE
    assert first.tasks[0].last_transaction_id is None
    assert first.tasks[0].last_error == "relayer submission missing transaction_id"

    assert second.submitted_count == 0
    assert second.failed_count == 1
    assert second.tasks[0].status == RedemptionTaskStatus.FAILED
    assert second.tasks[0].last_transaction_id is None


def test_settlement_watcher_routes_negative_risk_redeem_through_adapter(tmp_path: Path) -> None:
    relayer = _FakeRelayerClient()
    service = SettlementWatcherService(
        portfolio_service=_FakePortfolioService(
            [
                _snapshot(
                    LivePositionSnapshot(
                        proxy_wallet="0x2222222222222222222222222222222222222222",
                        asset="yes-asset",
                        condition_id="0xcond-neg-risk",
                        size="10",
                        redeemable=True,
                        outcome="Yes",
                        outcome_index=0,
                        negative_risk=True,
                    ),
                ),
            ]
        ),
        trading_client=_FakeTradingClient(),
        relayer_client=relayer,
        task_store=FileRedemptionTaskStore(tmp_path / "ledger.json"),
        poll_interval_seconds=0,
        max_retries=3,
        backoff_seconds=0,
    )

    first = service.run_cycle()

    assert first.submitted_count == 1
    assert relayer.redeem_calls == []
    assert relayer.neg_risk_redeem_calls == [
        (
            "0xcond-neg-risk",
            [10_000_000, 0],
            first.tasks[0].task_key,
        )
    ]


def test_settlement_watcher_warns_when_zero_payout_redeem_is_hidden_from_positions(tmp_path: Path) -> None:
    service = SettlementWatcherService(
        portfolio_service=_FakePortfolioService(
            [
                _snapshot(
                    activities=[
                        _redeem_activity(
                            condition_id="0xcond-hidden",
                            title="Will the highest temperature in Wellington be 21°C on April 4?",
                            slug="highest-temperature-in-wellington-on-april-4-2026-21c",
                        )
                    ]
                ),
            ]
        ),
        trading_client=_FakeTradingClient(),
        relayer_client=_FakeRelayerClient(),
        task_store=FileRedemptionTaskStore(tmp_path / "ledger.json"),
        poll_interval_seconds=0,
        max_retries=3,
        backoff_seconds=0,
    )

    report = service.run_cycle()

    assert report.candidate_count == 0
    assert report.submitted_count == 0
    assert report.warnings == [
        "redeem_recorded_zero_payout_hidden_position:highest-temperature-in-wellington-on-april-4-2026-21c:0xcond-hidden"
    ]


def test_settlement_watcher_redeems_gamma_resolved_negative_risk_positions_even_when_data_api_lags(
    tmp_path: Path,
) -> None:
    relayer = _FakeRelayerClient()
    portfolio = _FakePortfolioService(
        [
            _snapshot(
                LivePositionSnapshot(
                    proxy_wallet="0x2222222222222222222222222222222222222222",
                    asset="yes-asset",
                    event_id="322584",
                    condition_id="0xcond-neg-risk",
                    size="0.6",
                    redeemable=False,
                    outcome="Yes",
                    outcome_index=0,
                    negative_risk=True,
                ),
            ),
        ]
    )
    market_status = _FakeMarketStatusClient(
        {
            "322584": {
                "markets": [
                    {
                        "closed": True,
                        "umaResolutionStatus": "resolved",
                        "clobTokenIds": ["yes-asset", "no-asset"],
                    }
                ]
            }
        }
    )
    service = SettlementWatcherService(
        portfolio_service=portfolio,
        trading_client=_FakeTradingClient(),
        relayer_client=relayer,
        task_store=FileRedemptionTaskStore(tmp_path / "ledger.json"),
        market_status_client=market_status,
        poll_interval_seconds=0,
        max_retries=3,
        backoff_seconds=0,
    )

    first = service.run_cycle()

    assert portfolio.calls[0]["size_threshold"] == 0.0
    assert first.submitted_count == 1
    assert relayer.neg_risk_redeem_calls == [
        (
            "0xcond-neg-risk",
            [600_000, 0],
            first.tasks[0].task_key,
        )
    ]
    assert market_status.calls == ["322584"]


def test_settlement_watcher_pages_and_filters_positions_for_scoped_daemons(tmp_path: Path) -> None:
    relayer = _FakeRelayerClient()
    portfolio = _PagedFakePortfolioService(
        {
            0: _snapshot(
                *[
                    _position(
                        condition_id=f"0xcond-btc-{idx}",
                        asset=f"btc-winner-{idx}",
                        size="0.5",
                        redeemable=True,
                    )
                    for idx in range(100)
                ],
            ),
            100: _snapshot(
                _temperature_position(
                    condition_id="0xcond-temp",
                    asset="temp-winner",
                    size="12",
                    redeemable=True,
                ),
            ),
        }
    )
    service = SettlementWatcherService(
        portfolio_service=portfolio,
        trading_client=_FakeTradingClient(),
        relayer_client=relayer,
        task_store=FileRedemptionTaskStore(tmp_path / "ledger.json"),
        position_filter=lambda position: str(position.event_slug or "").startswith("highest-temperature-in-"),
        poll_interval_seconds=0,
        max_retries=3,
        backoff_seconds=0,
    )

    report = service.run_cycle()

    assert [call["offset"] for call in portfolio.calls] == [0, 100]
    assert report.candidate_count == 1
    assert relayer.redeem_calls == [
        ("0xcond-temp", [1, 2], report.tasks[0].task_key)
    ]


def test_settlement_watcher_replaces_legacy_standard_redeem_task_for_negative_risk_position(tmp_path: Path) -> None:
    relayer = _FakeRelayerClient()
    store = FileRedemptionTaskStore(tmp_path / "ledger.json")
    now = datetime(2026, 3, 24, tzinfo=timezone.utc)
    position = LivePositionSnapshot(
        proxy_wallet="0x2222222222222222222222222222222222222222",
        asset="yes-asset",
        condition_id="0xcond-neg-risk",
        size="10",
        redeemable=True,
        outcome="Yes",
        outcome_index=0,
        negative_risk=True,
    )
    task_key = SettlementWatcherService._redeem_task_key(
        "0x2222222222222222222222222222222222222222",
        position,
        10_000_000,
    )
    store.save_all(
        {
            task_key: RedemptionTask(
                task_key=task_key,
                action_type=SettlementActionType.REDEEM,
                funder_address="0x2222222222222222222222222222222222222222",
                condition_id="0xcond-neg-risk",
                asset="yes-asset",
                outcome="Yes",
                size_tokens=Decimal("10"),
                amount_raw=10_000_000,
                index_sets=[1, 2],
                status=RedemptionTaskStatus.CONFIRMED,
                created_at=now,
                updated_at=now,
            )
        }
    )
    service = SettlementWatcherService(
        portfolio_service=_FakePortfolioService([_snapshot(position)]),
        trading_client=_FakeTradingClient(),
        relayer_client=relayer,
        task_store=store,
        poll_interval_seconds=0,
        max_retries=3,
        backoff_seconds=0,
    )

    first = service.run_cycle()

    assert first.submitted_count == 1
    assert first.skipped_duplicate_count == 0
    assert relayer.neg_risk_redeem_calls == [
        ("0xcond-neg-risk", [10_000_000, 0], task_key)
    ]
