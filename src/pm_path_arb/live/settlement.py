from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
import json
from typing import Any

from pm_path_arb.common.time import utc_now
from pm_path_arb.common.types import RedemptionTaskStatus, SettlementActionType
from pm_path_arb.domain.entities.live_portfolio import LivePortfolioSnapshot, LivePositionSnapshot
from pm_path_arb.domain.entities.settlement import RedemptionTask, SettlementReport

_ZERO = Decimal("0")
_PORTFOLIO_PAGE_SIZE = 100
_MAX_FILTERED_PORTFOLIO_PAGES = 10
_MAX_REDEEM_ACTIVITY_WARNINGS = 20
_ACTIVITY_LOOKBACK_LIMIT = 500


def _normalize_open_orders(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
    return []


def _string_or_none(value: Any) -> str | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    return text or None


def _task_sort_key(task: RedemptionTask) -> tuple[int, str, str]:
    action_rank = 0 if task.action_type == SettlementActionType.REDEEM else 1
    return (action_rank, task.condition_id, task.task_key)


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value in (None, ""):
        return False
    return str(value).strip().casefold() == "true"


def _normalize_activity_type(value: Any) -> str | None:
    text = _string_or_none(value)
    if text is None:
        return None
    return text.strip().upper()


def _is_temperature_market_text(*values: str | None) -> bool:
    for value in values:
        if value is None:
            continue
        normalized = value.strip().casefold()
        if "highest-temperature" in normalized or "highest temperature" in normalized:
            return True
    return False


def _clob_token_ids(value: Any) -> list[str]:
    if isinstance(value, list):
        return [token_id for item in value if (token_id := _string_or_none(item)) is not None]
    if not isinstance(value, str):
        return []
    text = value.strip()
    if not text:
        return []
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None
        if isinstance(parsed, list):
            return [token_id for item in parsed if (token_id := _string_or_none(item)) is not None]
    return [token_id for part in text.split(",") if (token_id := _string_or_none(part)) is not None]


def _neg_risk_redeem_amounts(*, position: LivePositionSnapshot, amount_raw: int) -> list[int] | None:
    if amount_raw <= 0:
        return None
    outcome_index = position.outcome_index
    if outcome_index == 0:
        return [amount_raw, 0]
    if outcome_index == 1:
        return [0, amount_raw]

    outcome = _string_or_none(position.outcome)
    if outcome is None:
        return None
    if outcome.casefold() == "yes":
        return [amount_raw, 0]
    if outcome.casefold() == "no":
        return [0, amount_raw]
    return None


class SettlementWatcherService:
    def __init__(
        self,
        *,
        portfolio_service,
        trading_client,
        relayer_client,
        task_store,
        market_status_client=None,
        position_filter=None,
        poll_interval_seconds: int,
        max_retries: int,
        backoff_seconds: int,
        portfolio_limit: int = 100,
        portfolio_offset: int = 0,
    ) -> None:
        self._portfolio_service = portfolio_service
        self._trading_client = trading_client
        self._relayer_client = relayer_client
        self._task_store = task_store
        self._market_status_client = market_status_client
        self._position_filter = position_filter
        self._poll_interval_seconds = max(poll_interval_seconds, 0)
        self._max_retries = max(max_retries, 0)
        self._backoff_seconds = max(backoff_seconds, 0)
        self._portfolio_limit = portfolio_limit
        self._portfolio_offset = portfolio_offset
        self._last_run_at = None

    def run_cycle(self) -> SettlementReport:
        now = utc_now()
        if self._last_run_at is not None and self._poll_interval_seconds > 0:
            elapsed = (now - self._last_run_at).total_seconds()
            if elapsed < self._poll_interval_seconds:
                return SettlementReport(
                    created_at=now,
                    relayer_available=self._relayer_client.is_available(),
                    candidate_count=0,
                    submitted_count=0,
                    confirmed_count=0,
                    succeeded_count=0,
                    retryable_count=0,
                    skipped_duplicate_count=0,
                    failed_count=0,
                    canceled_open_order_count=0,
                    warnings=["settlement_poll_not_due"],
                    tasks=sorted(self._task_store.load_all().values(), key=_task_sort_key),
                )

        self._last_run_at = now
        tasks = self._task_store.load_all()
        warnings: list[str] = []
        submitted_count = 0
        confirmed_count = 0
        succeeded_count = 0
        retryable_count = 0
        skipped_duplicate_count = 0
        failed_count = 0
        canceled_open_order_count = 0

        snapshot = self._load_snapshot()
        warnings.extend(self._redeem_activity_warnings(snapshot))
        candidates = self._discover_candidates(snapshot=snapshot, now=now)
        candidate_keys = set(candidates.keys())

        for task_key, existing in list(tasks.items()):
            if existing.status not in {
                RedemptionTaskStatus.SUBMITTED,
                RedemptionTaskStatus.CONFIRMED,
                RedemptionTaskStatus.RETRYABLE,
            }:
                continue

            if existing.status == RedemptionTaskStatus.RETRYABLE:
                if existing.next_retry_at is not None and existing.next_retry_at > now:
                    continue
            elif existing.last_transaction_id:
                refreshed = self._refresh_task(existing, candidate_keys=candidate_keys, now=now)
                tasks[task_key] = refreshed
                if refreshed.status == RedemptionTaskStatus.CONFIRMED:
                    confirmed_count += 1
                elif refreshed.status == RedemptionTaskStatus.SUCCEEDED:
                    succeeded_count += 1
                elif refreshed.status == RedemptionTaskStatus.RETRYABLE:
                    retryable_count += 1
                elif refreshed.status == RedemptionTaskStatus.FAILED:
                    failed_count += 1

        if not self._relayer_client.is_available():
            if candidates:
                warnings.append("relayer_unavailable")
            self._task_store.save_all(tasks)
            return SettlementReport(
                created_at=now,
                relayer_available=False,
                candidate_count=len(candidates),
                submitted_count=submitted_count,
                confirmed_count=confirmed_count,
                succeeded_count=succeeded_count,
                retryable_count=retryable_count,
                skipped_duplicate_count=skipped_duplicate_count,
                failed_count=failed_count,
                canceled_open_order_count=canceled_open_order_count,
                warnings=warnings,
                tasks=sorted(tasks.values(), key=_task_sort_key),
            )

        for candidate in sorted(candidates.values(), key=_task_sort_key):
            existing = tasks.get(candidate.task_key)
            legacy_neg_risk_task = (
                existing is not None
                and candidate.negative_risk
                and not existing.negative_risk
            )
            if existing is not None and existing.status in {
                RedemptionTaskStatus.SUBMITTED,
                RedemptionTaskStatus.CONFIRMED,
                RedemptionTaskStatus.SUCCEEDED,
                RedemptionTaskStatus.FAILED,
            } and not legacy_neg_risk_task:
                skipped_duplicate_count += 1
                continue
            if (
                existing is not None
                and existing.status == RedemptionTaskStatus.RETRYABLE
                and existing.next_retry_at is not None
                and existing.next_retry_at > now
                and not legacy_neg_risk_task
            ):
                skipped_duplicate_count += 1
                continue

            base_attempts = existing.attempt_count if existing is not None else 0
            try:
                canceled_open_order_count += self._cancel_open_orders(candidate.condition_id)
                submission = self._submit_candidate(candidate)
                transaction_id = _string_or_none(submission.get("transaction_id"))
                if transaction_id is None:
                    raise RuntimeError("relayer submission missing transaction_id")
                tasks[candidate.task_key] = candidate.model_copy(
                    update={
                        "attempt_count": base_attempts + 1,
                        "status": RedemptionTaskStatus.SUBMITTED,
                        "last_transaction_id": transaction_id,
                        "last_transaction_hash": _string_or_none(submission.get("transaction_hash")),
                        "last_error": None,
                        "next_retry_at": None,
                        "updated_at": now,
                    }
                )
                submitted_count += 1
            except Exception as exc:  # pragma: no cover - covered via fake relayer failures
                failed_task = candidate.model_copy(
                    update={
                        "attempt_count": base_attempts + 1,
                        "status": (
                            RedemptionTaskStatus.RETRYABLE
                            if base_attempts + 1 < self._max_retries
                            else RedemptionTaskStatus.FAILED
                        ),
                        "last_error": str(exc),
                        "next_retry_at": (
                            now + timedelta(seconds=self._backoff_seconds)
                            if base_attempts + 1 < self._max_retries
                            else None
                        ),
                        "updated_at": now,
                    }
                )
                tasks[candidate.task_key] = failed_task
                warnings.append(f"settlement_submit_failed:{candidate.task_key}:{type(exc).__name__}")
                if failed_task.status == RedemptionTaskStatus.RETRYABLE:
                    retryable_count += 1
                else:
                    failed_count += 1

        self._task_store.save_all(tasks)
        return SettlementReport(
            created_at=now,
            relayer_available=True,
            candidate_count=len(candidates),
            submitted_count=submitted_count,
            confirmed_count=confirmed_count,
            succeeded_count=succeeded_count,
            retryable_count=retryable_count,
            skipped_duplicate_count=skipped_duplicate_count,
            failed_count=failed_count,
            canceled_open_order_count=canceled_open_order_count,
            warnings=warnings,
            tasks=sorted(tasks.values(), key=_task_sort_key),
        )

    def _load_snapshot(self) -> LivePortfolioSnapshot:
        page_size = min(max(self._portfolio_limit, 1), _PORTFOLIO_PAGE_SIZE)
        base_offset = max(self._portfolio_offset, 0)
        first_page_limit = max(page_size, _ACTIVITY_LOOKBACK_LIMIT) if self._position_filter is None else page_size
        first_page = self._portfolio_service.snapshot(
            include_activity=True,
            limit=first_page_limit,
            offset=base_offset,
            size_threshold=0.0,
        )
        if self._position_filter is None:
            return first_page

        filtered_positions: list[LivePositionSnapshot] = [
            position
            for position in first_page.current_positions
            if self._position_filter(position)
        ]
        current_page_size = len(first_page.current_positions)
        pages_loaded = 1
        offset = base_offset + page_size

        while current_page_size >= page_size and pages_loaded < _MAX_FILTERED_PORTFOLIO_PAGES:
            page = self._portfolio_service.snapshot(
                include_activity=False,
                limit=page_size,
                offset=offset,
                size_threshold=0.0,
            )
            filtered_positions.extend(
                position
                for position in page.current_positions
                if self._position_filter(position)
            )
            current_page_size = len(page.current_positions)
            pages_loaded += 1
            offset += page_size

        return first_page.model_copy(update={"current_positions": filtered_positions})

    def _redeem_activity_warnings(self, snapshot: LivePortfolioSnapshot) -> list[str]:
        visible_condition_ids = {
            condition_id
            for position in [*snapshot.current_positions, *snapshot.closed_positions]
            if (condition_id := _string_or_none(position.condition_id)) is not None
        }
        temperature_warnings: list[str] = []
        other_warnings: list[str] = []
        seen_conditions: set[str] = set()

        activities = sorted(
            snapshot.recent_activity,
            key=lambda item: item.timestamp or snapshot.generated_at,
            reverse=True,
        )

        for activity in activities:
            if _normalize_activity_type(activity.activity_type) != "REDEEM":
                continue
            condition_id = _string_or_none(activity.condition_id)
            if condition_id is None or condition_id in visible_condition_ids or condition_id in seen_conditions:
                continue

            seen_conditions.add(condition_id)
            descriptor = _string_or_none(activity.slug) or _string_or_none(activity.title) or condition_id
            if activity.usdc_size == _ZERO:
                warning = f"redeem_recorded_zero_payout_hidden_position:{descriptor}:{condition_id}"
            else:
                warning = f"redeem_recorded_hidden_position:{descriptor}:{condition_id}"
            if _is_temperature_market_text(activity.slug, activity.title):
                temperature_warnings.append(warning)
            else:
                other_warnings.append(warning)

        combined = [*temperature_warnings, *other_warnings]
        return combined[:_MAX_REDEEM_ACTIVITY_WARNINGS]

    def _refresh_task(
        self,
        task: RedemptionTask,
        *,
        candidate_keys: set[str],
        now,
    ) -> RedemptionTask:
        if task.last_transaction_id is None:
            return task
        transactions = self._relayer_client.get_transaction(task.last_transaction_id)
        transaction = transactions[0] if transactions else {}
        state = _string_or_none(transaction.get("state"))
        if state in {"STATE_MINED", "STATE_CONFIRMED"}:
            if task.task_key not in candidate_keys:
                return task.model_copy(
                    update={
                        "status": RedemptionTaskStatus.SUCCEEDED,
                        "last_transaction_state": state,
                        "updated_at": now,
                        "completed_at": now,
                    }
                )
            return task.model_copy(
                update={
                    "status": RedemptionTaskStatus.CONFIRMED,
                    "last_transaction_state": state,
                    "updated_at": now,
                }
            )
        if state in {"STATE_FAILED", "STATE_INVALID"}:
            attempts = task.attempt_count
            return task.model_copy(
                update={
                    "status": (
                        RedemptionTaskStatus.RETRYABLE
                        if attempts < self._max_retries
                        else RedemptionTaskStatus.FAILED
                    ),
                    "last_transaction_state": state,
                    "next_retry_at": (
                        now + timedelta(seconds=self._backoff_seconds)
                        if attempts < self._max_retries
                        else None
                    ),
                    "updated_at": now,
                }
            )
        return task

    def _submit_candidate(self, task: RedemptionTask) -> dict[str, str | None]:
        if task.action_type == SettlementActionType.REDEEM:
            if task.negative_risk:
                amounts = task.redeem_amounts
                if amounts is None:
                    raise RuntimeError("negative risk redeem task missing redeem_amounts")
                return self._relayer_client.execute_neg_risk_redeem_positions(
                    condition_id=task.condition_id,
                    amounts=amounts,
                    metadata=task.task_key,
                )
            return self._relayer_client.execute_redeem_positions(
                condition_id=task.condition_id,
                index_sets=task.index_sets,
                metadata=task.task_key,
            )
        if task.negative_risk:
            return self._relayer_client.execute_neg_risk_merge_positions(
                condition_id=task.condition_id,
                amount_raw=task.amount_raw or 0,
                metadata=task.task_key,
            )
        return self._relayer_client.execute_merge_positions(
            condition_id=task.condition_id,
            partition=task.partition or [1, 2],
            amount_raw=task.amount_raw or 0,
            metadata=task.task_key,
        )

    def _cancel_open_orders(self, condition_id: str) -> int:
        canceled = 0
        open_orders = _normalize_open_orders(
            self._trading_client.get_open_orders(market_id=condition_id)
        )
        for order in open_orders:
            order_id = _string_or_none(order.get("id")) or _string_or_none(order.get("orderID"))
            if order_id is None:
                continue
            payload = self._trading_client.cancel_order(order_id)
            canceled_items = payload.get("canceled") if isinstance(payload, dict) else None
            if isinstance(canceled_items, list) and order_id in {str(item) for item in canceled_items}:
                canceled += 1
        return canceled

    def _discover_candidates(
        self,
        *,
        snapshot: LivePortfolioSnapshot,
        now,
    ) -> dict[str, RedemptionTask]:
        candidates: dict[str, RedemptionTask] = {}
        merge_groups: dict[tuple[str, str], dict[str, Any]] = defaultdict(dict)
        gamma_resolved_tokens_by_event: dict[str, set[str]] = {}

        for position in snapshot.current_positions:
            amount_raw = self._position_amount_raw(position)
            if amount_raw <= 0 or position.condition_id is None:
                continue

            if position.redeemable or self._is_gamma_resolved_negative_risk_position(
                position,
                gamma_resolved_tokens_by_event=gamma_resolved_tokens_by_event,
            ):
                redeem_amounts = (
                    _neg_risk_redeem_amounts(position=position, amount_raw=amount_raw)
                    if position.negative_risk
                    else None
                )
                if position.negative_risk and redeem_amounts is None:
                    continue
                task = RedemptionTask(
                    task_key=self._redeem_task_key(snapshot.funder_address, position, amount_raw),
                    action_type=SettlementActionType.REDEEM,
                    funder_address=snapshot.funder_address,
                    condition_id=position.condition_id,
                    asset=position.asset,
                    opposite_asset=position.opposite_asset,
                    outcome=position.outcome,
                    event_slug=position.event_slug or position.slug,
                    size_tokens=self._raw_to_tokens(amount_raw),
                    amount_raw=amount_raw,
                    index_sets=[1, 2],
                    redeem_amounts=redeem_amounts,
                    negative_risk=position.negative_risk,
                    status=RedemptionTaskStatus.PENDING,
                    created_at=now,
                    updated_at=now,
                )
                candidates[task.task_key] = task

            if position.mergeable:
                pair_key = self._merge_pair_key(position)
                group_key = (position.condition_id, pair_key)
                existing = merge_groups.get(group_key)
                if not existing or amount_raw < existing["amount_raw"]:
                    merge_groups[group_key] = {
                        "position": position,
                        "amount_raw": amount_raw,
                    }

        for (condition_id, pair_key), item in merge_groups.items():
            position: LivePositionSnapshot = item["position"]
            amount_raw = item["amount_raw"]
            task = RedemptionTask(
                task_key=f"{snapshot.funder_address}:merge:{condition_id}:{pair_key}:{amount_raw}",
                action_type=SettlementActionType.MERGE,
                funder_address=snapshot.funder_address,
                condition_id=condition_id,
                asset=position.asset,
                opposite_asset=position.opposite_asset,
                outcome=position.outcome,
                event_slug=position.event_slug or position.slug,
                size_tokens=self._raw_to_tokens(amount_raw),
                amount_raw=amount_raw,
                index_sets=[1, 2],
                partition=[1, 2],
                negative_risk=position.negative_risk,
                status=RedemptionTaskStatus.PENDING,
                created_at=now,
                updated_at=now,
            )
            candidates[task.task_key] = task

        return candidates

    def _is_gamma_resolved_negative_risk_position(
        self,
        position: LivePositionSnapshot,
        *,
        gamma_resolved_tokens_by_event: dict[str, set[str]],
    ) -> bool:
        if self._market_status_client is None or not position.negative_risk:
            return False
        event_id = _string_or_none(position.event_id)
        asset = _string_or_none(position.asset)
        if event_id is None or asset is None:
            return False
        resolved_tokens = gamma_resolved_tokens_by_event.get(event_id)
        if resolved_tokens is None:
            try:
                resolved_tokens = self._resolved_tokens_for_event(event_id)
            except Exception:
                resolved_tokens = set()
            gamma_resolved_tokens_by_event[event_id] = resolved_tokens
        return asset in resolved_tokens

    def _resolved_tokens_for_event(self, event_id: str) -> set[str]:
        if self._market_status_client is None:
            return set()
        payload = self._market_status_client.get_event(event_id)
        if not isinstance(payload, dict):
            return set()
        markets = payload.get("markets")
        if not isinstance(markets, list):
            return set()
        resolved_tokens: set[str] = set()
        for market in markets:
            if not isinstance(market, dict):
                continue
            if not _truthy(market.get("closed")):
                continue
            if (_string_or_none(market.get("umaResolutionStatus")) or "").casefold() != "resolved":
                continue
            resolved_tokens.update(_clob_token_ids(market.get("clobTokenIds")))
        return resolved_tokens

    @staticmethod
    def _position_amount_raw(position: LivePositionSnapshot) -> int:
        size = abs(position.size)
        return int((size * Decimal("1000000")).to_integral_value())

    @staticmethod
    def _raw_to_tokens(amount_raw: int) -> Decimal:
        return Decimal(amount_raw) / Decimal("1000000")

    @staticmethod
    def _merge_pair_key(position: LivePositionSnapshot) -> str:
        assets = sorted(
            item
            for item in {
                _string_or_none(position.asset),
                _string_or_none(position.opposite_asset),
            }
            if item is not None
        )
        return "|".join(assets) if assets else "unknown"

    @staticmethod
    def _redeem_task_key(funder_address: str, position: LivePositionSnapshot, amount_raw: int) -> str:
        asset_key = (
            _string_or_none(position.asset)
            or _string_or_none(position.outcome)
            or str(position.outcome_index or "unknown")
        )
        return f"{funder_address}:redeem:{position.condition_id}:{asset_key}:{amount_raw}"
