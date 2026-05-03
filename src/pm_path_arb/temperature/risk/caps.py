from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import Field

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.entry_sources import entry_source_from_order
from pm_path_arb.temperature.models.audit import ObservedPortfolioState, OrderJournalRecord
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent, build_tradable_bucket_map
from pm_path_arb.temperature.models.orders import TemperatureOrder
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.types import PositionState, TemperatureEntrySource, TemperatureOrderState


class TemperatureExposureSnapshot(TemperatureBaseModel):
    bucket_notionals: dict[str, Decimal] = Field(default_factory=dict)
    event_notionals: dict[str, Decimal] = Field(default_factory=dict)
    city_day_notionals: dict[str, Decimal] = Field(default_factory=dict)
    open_order_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    open_position_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    ordinary_open_entry_order_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    breakout_open_entry_order_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    pullback_open_entry_order_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    pre_breakout_open_entry_order_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    ordinary_open_position_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    breakout_open_position_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    pullback_open_position_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    pre_breakout_open_position_sizes_by_token: dict[str, Decimal] = Field(default_factory=dict)
    global_notional_usd: Decimal = Decimal("0")
    open_order_reserved_collateral_usd: Decimal = Decimal("0")
    available_balance_usd: Decimal | None = None
    realized_pnl_usd: Decimal = Decimal("0")
    unrealized_pnl_usd: Decimal = Decimal("0")
    consecutive_execution_failures: int = 0
    unfilled_churn_by_event: dict[str, int] = Field(default_factory=dict)
    active_bucket_count_by_event: dict[str, int] = Field(default_factory=dict)
    open_position_token_ids: set[str] = Field(default_factory=set)
    open_order_token_ids: set[str] = Field(default_factory=set)
    open_exit_order_token_ids: set[str] = Field(default_factory=set)

    @staticmethod
    def city_day_key(city_key: str, target_date: date) -> str:
        return f"{city_key}:{target_date.isoformat()}"

    def bucket_notional(self, token_id: str) -> Decimal:
        return self.bucket_notionals.get(token_id, Decimal("0"))

    def event_notional(self, market_event_id: str) -> Decimal:
        return self.event_notionals.get(market_event_id, Decimal("0"))

    def city_day_notional(self, city_key: str, target_date: date) -> Decimal:
        return self.city_day_notionals.get(self.city_day_key(city_key, target_date), Decimal("0"))

    def open_order_size(self, token_id: str) -> Decimal:
        return self.open_order_sizes_by_token.get(token_id, Decimal("0"))

    def open_position_size(self, token_id: str) -> Decimal:
        return self.open_position_sizes_by_token.get(token_id, Decimal("0"))

    def active_size(self, token_id: str) -> Decimal:
        return self.open_order_size(token_id) + self.open_position_size(token_id)

    def ordinary_open_entry_order_size(self, token_id: str) -> Decimal:
        return self.ordinary_open_entry_order_sizes_by_token.get(token_id, Decimal("0"))

    def breakout_open_entry_order_size(self, token_id: str) -> Decimal:
        return self.breakout_open_entry_order_sizes_by_token.get(token_id, Decimal("0"))

    def pullback_open_entry_order_size(self, token_id: str) -> Decimal:
        return self.pullback_open_entry_order_sizes_by_token.get(token_id, Decimal("0"))

    def pre_breakout_open_entry_order_size(self, token_id: str) -> Decimal:
        return self.pre_breakout_open_entry_order_sizes_by_token.get(token_id, Decimal("0"))

    def ordinary_open_position_size(self, token_id: str) -> Decimal:
        return self.ordinary_open_position_sizes_by_token.get(token_id, Decimal("0"))

    def breakout_open_position_size(self, token_id: str) -> Decimal:
        return self.breakout_open_position_sizes_by_token.get(token_id, Decimal("0"))

    def pullback_open_position_size(self, token_id: str) -> Decimal:
        return self.pullback_open_position_sizes_by_token.get(token_id, Decimal("0"))

    def pre_breakout_open_position_size(self, token_id: str) -> Decimal:
        return self.pre_breakout_open_position_sizes_by_token.get(token_id, Decimal("0"))

    def ordinary_active_entry_size(self, token_id: str) -> Decimal:
        return self.ordinary_open_entry_order_size(token_id) + self.ordinary_open_position_size(token_id)

    def breakout_active_entry_size(self, token_id: str) -> Decimal:
        return self.breakout_open_entry_order_size(token_id) + self.breakout_open_position_size(token_id)

    def pullback_active_entry_size(self, token_id: str) -> Decimal:
        return self.pullback_open_entry_order_size(token_id) + self.pullback_open_position_size(token_id)

    def pre_breakout_active_entry_size(self, token_id: str) -> Decimal:
        return self.pre_breakout_open_entry_order_size(token_id) + self.pre_breakout_open_position_size(token_id)

    def has_pending_exit_order(self, token_id: str) -> bool:
        return token_id in self.open_exit_order_token_ids

    def event_bucket_count(self, market_event_id: str) -> int:
        return self.active_bucket_count_by_event.get(market_event_id, 0)

    def event_churn(self, market_event_id: str) -> int:
        return self.unfilled_churn_by_event.get(market_event_id, 0)


class TemperatureExposureBuilder:
    def from_observed_portfolio(
        self,
        *,
        observed: ObservedPortfolioState,
        previous: TemperatureExposureSnapshot | None = None,
    ) -> TemperatureExposureSnapshot:
        snapshot = self._base_snapshot(previous)

        for open_order in observed.open_orders:
            if open_order.open_size <= 0:
                continue
            snapshot.open_order_token_ids.add(open_order.token_id)
            snapshot.open_order_sizes_by_token[open_order.token_id] = (
                snapshot.open_order_size(open_order.token_id) + open_order.open_size
            )
            if open_order.side is Side.SELL:
                snapshot.open_exit_order_token_ids.add(open_order.token_id)
            else:
                snapshot.ordinary_open_entry_order_sizes_by_token[open_order.token_id] = (
                    snapshot.ordinary_open_entry_order_size(open_order.token_id) + open_order.open_size
                )

        for token_id, observed_size in observed.position_sizes_by_token.items():
            if observed_size <= 0:
                continue
            snapshot.open_position_token_ids.add(token_id)
            snapshot.open_position_sizes_by_token[token_id] = (
                snapshot.open_position_size(token_id) + observed_size
            )
            snapshot.ordinary_open_position_sizes_by_token[token_id] = (
                snapshot.ordinary_open_position_size(token_id) + observed_size
            )

        return snapshot

    def from_ledger(
        self,
        *,
        ledger,
        events: list[TemperatureMarketEvent] | tuple[TemperatureMarketEvent, ...],
        previous: TemperatureExposureSnapshot | None = None,
    ) -> TemperatureExposureSnapshot:
        snapshot = self._base_snapshot(previous)
        events_by_token = self._events_by_token(events)
        if previous is not None:
            self._carry_forward_unmapped_token_exposure(
                snapshot=snapshot,
                previous=previous,
                mapped_token_ids=set(events_by_token),
            )
        active_tokens_by_event: dict[str, set[str]] = {}

        for order in ledger.open_orders.values():
            if order.open_size <= 0 or order.status in _TERMINAL_ORDER_STATES:
                continue
            event = events_by_token.get(order.token_id)
            if event is None:
                continue
            self._accumulate_order(snapshot, active_tokens_by_event, event=event, order=order)

        for position in ledger.positions.values():
            if position.open_size <= 0 or position.status in _TERMINAL_POSITION_STATES:
                continue
            event = events_by_token.get(position.token_id)
            if event is None:
                continue
            self._accumulate_position(
                snapshot,
                active_tokens_by_event,
                event=event,
                position=position,
            )

        snapshot.active_bucket_count_by_event = {
            event_id: len(token_ids) for event_id, token_ids in active_tokens_by_event.items()
        }
        return snapshot

    @staticmethod
    def _carry_forward_unmapped_token_exposure(
        *,
        snapshot: TemperatureExposureSnapshot,
        previous: TemperatureExposureSnapshot,
        mapped_token_ids: set[str],
    ) -> None:
        def copy_unmapped_sizes(
            source_sizes: dict[str, Decimal],
            target_sizes: dict[str, Decimal],
        ) -> None:
            for token_id, size in source_sizes.items():
                if size <= 0 or token_id in mapped_token_ids:
                    continue
                target_sizes[token_id] = target_sizes.get(token_id, Decimal("0")) + size

        copy_unmapped_sizes(previous.open_order_sizes_by_token, snapshot.open_order_sizes_by_token)
        copy_unmapped_sizes(previous.open_position_sizes_by_token, snapshot.open_position_sizes_by_token)
        copy_unmapped_sizes(
            previous.ordinary_open_entry_order_sizes_by_token,
            snapshot.ordinary_open_entry_order_sizes_by_token,
        )
        copy_unmapped_sizes(
            previous.breakout_open_entry_order_sizes_by_token,
            snapshot.breakout_open_entry_order_sizes_by_token,
        )
        copy_unmapped_sizes(
            previous.pullback_open_entry_order_sizes_by_token,
            snapshot.pullback_open_entry_order_sizes_by_token,
        )
        copy_unmapped_sizes(
            previous.pre_breakout_open_entry_order_sizes_by_token,
            snapshot.pre_breakout_open_entry_order_sizes_by_token,
        )
        copy_unmapped_sizes(
            previous.ordinary_open_position_sizes_by_token,
            snapshot.ordinary_open_position_sizes_by_token,
        )
        copy_unmapped_sizes(
            previous.breakout_open_position_sizes_by_token,
            snapshot.breakout_open_position_sizes_by_token,
        )
        copy_unmapped_sizes(
            previous.pullback_open_position_sizes_by_token,
            snapshot.pullback_open_position_sizes_by_token,
        )
        copy_unmapped_sizes(
            previous.pre_breakout_open_position_sizes_by_token,
            snapshot.pre_breakout_open_position_sizes_by_token,
        )

        snapshot.open_order_token_ids.update(snapshot.open_order_sizes_by_token)
        snapshot.open_position_token_ids.update(snapshot.open_position_sizes_by_token)
        snapshot.open_exit_order_token_ids.update(
            token_id
            for token_id in previous.open_exit_order_token_ids
            if token_id not in mapped_token_ids and previous.open_order_size(token_id) > 0
        )

    def from_records(
        self,
        *,
        order_records: list[OrderJournalRecord],
        position_records: list[PositionThesis],
        events: list[TemperatureMarketEvent] | tuple[TemperatureMarketEvent, ...],
        as_of: datetime,
        previous: TemperatureExposureSnapshot | None = None,
        inclusive: bool = True,
    ) -> TemperatureExposureSnapshot:
        snapshot = self._base_snapshot(previous)
        events_by_token = self._events_by_token(events)
        if previous is not None:
            self._carry_forward_unmapped_token_exposure(
                snapshot=snapshot,
                previous=previous,
                mapped_token_ids=set(events_by_token),
            )
        active_tokens_by_event: dict[str, set[str]] = {}

        latest_orders: dict[str, OrderJournalRecord] = {}
        for record in sorted(order_records, key=lambda item: item.created_at):
            if not self._visible(record.created_at, as_of=as_of, inclusive=inclusive):
                continue
            latest_orders[record.order_id] = record

        for record in latest_orders.values():
            if record.open_size <= 0 or record.status in _TERMINAL_ORDER_STATES:
                continue
            event = events_by_token.get(record.token_id)
            if event is None:
                continue
            self._accumulate_order_record(snapshot, active_tokens_by_event, event=event, record=record)

        latest_positions: dict[str, PositionThesis] = {}
        for position in sorted(position_records, key=lambda item: item.updated_at):
            if not self._visible(position.updated_at, as_of=as_of, inclusive=inclusive):
                continue
            latest_positions[position.token_id] = position

        for position in latest_positions.values():
            if position.open_size <= 0 or position.status in _TERMINAL_POSITION_STATES:
                continue
            event = events_by_token.get(position.token_id)
            if event is None:
                continue
            self._accumulate_position(
                snapshot,
                active_tokens_by_event,
                event=event,
                position=position,
            )

        snapshot.active_bucket_count_by_event = {
            event_id: len(token_ids) for event_id, token_ids in active_tokens_by_event.items()
        }
        return snapshot

    @staticmethod
    def _base_snapshot(previous: TemperatureExposureSnapshot | None) -> TemperatureExposureSnapshot:
        if previous is None:
            return TemperatureExposureSnapshot()
        return TemperatureExposureSnapshot(
            available_balance_usd=previous.available_balance_usd,
            realized_pnl_usd=previous.realized_pnl_usd,
            unrealized_pnl_usd=previous.unrealized_pnl_usd,
            consecutive_execution_failures=previous.consecutive_execution_failures,
            unfilled_churn_by_event=dict(previous.unfilled_churn_by_event),
        )

    @staticmethod
    def _events_by_token(
        events: list[TemperatureMarketEvent] | tuple[TemperatureMarketEvent, ...],
    ) -> dict[str, TemperatureMarketEvent]:
        return {
            token_id: event
            for event in events
            for token_id in build_tradable_bucket_map(event.buckets)
        }

    @staticmethod
    def _visible(recorded_at: datetime, *, as_of: datetime, inclusive: bool) -> bool:
        return recorded_at <= as_of if inclusive else recorded_at < as_of

    def _accumulate_order(
        self,
        snapshot: TemperatureExposureSnapshot,
        active_tokens_by_event: dict[str, set[str]],
        *,
        event: TemperatureMarketEvent,
        order: TemperatureOrder,
    ) -> None:
        if order.side is Side.SELL:
            self._register_open_order(
                snapshot,
                active_tokens_by_event,
                event=event,
                token_id=order.token_id,
                size=order.open_size,
                is_exit_order=True,
            )
            return
        self._accumulate_notional(
            snapshot,
            active_tokens_by_event,
            event=event,
            token_id=order.token_id,
            notional=order.price * order.open_size,
            count_as_open_order=True,
            size=order.open_size,
            entry_source=entry_source_from_order(order),
        )

    def _accumulate_order_record(
        self,
        snapshot: TemperatureExposureSnapshot,
        active_tokens_by_event: dict[str, set[str]],
        *,
        event: TemperatureMarketEvent,
        record: OrderJournalRecord,
    ) -> None:
        if record.side is Side.SELL:
            self._register_open_order(
                snapshot,
                active_tokens_by_event,
                event=event,
                token_id=record.token_id,
                size=record.open_size,
                is_exit_order=True,
            )
            return
        synthetic_order = TemperatureOrder(
            order_id=record.order_id,
            token_id=record.token_id,
            side=record.side,
            status=TemperatureOrderState.RESTING,
            candidate_id=record.candidate_id or (None if record.position_id is not None else f"record:{record.order_id}"),
            position_id=record.position_id,
            rationale=record.rationale,
            entry_source=record.entry_source,
            price=record.price,
            original_size=record.original_size,
            open_size=record.open_size,
            created_at=record.created_at,
            updated_at=record.created_at,
        )
        self._accumulate_notional(
            snapshot,
            active_tokens_by_event,
            event=event,
            token_id=record.token_id,
            notional=record.price * record.open_size,
            count_as_open_order=True,
            size=record.open_size,
            entry_source=entry_source_from_order(synthetic_order),
        )

    def _accumulate_position(
        self,
        snapshot: TemperatureExposureSnapshot,
        active_tokens_by_event: dict[str, set[str]],
        *,
        event: TemperatureMarketEvent,
        position: PositionThesis,
    ) -> None:
        mark_price = position.current_price or position.entry_price
        self._accumulate_notional(
            snapshot,
            active_tokens_by_event,
            event=event,
            token_id=position.token_id,
            notional=mark_price * position.open_size,
            count_as_open_position=True,
            size=position.open_size,
            ordinary_position_size=position.source_open_size(
                TemperatureEntrySource.ORDINARY,
                include_unclassified_in_ordinary=True,
            ),
            breakout_position_size=position.source_open_size(TemperatureEntrySource.BREAKOUT),
            pullback_position_size=position.source_open_size(TemperatureEntrySource.PULLBACK),
            pre_breakout_position_size=position.source_open_size(TemperatureEntrySource.PRE_BREAKOUT),
        )

    @staticmethod
    def _accumulate_notional(
        snapshot: TemperatureExposureSnapshot,
        active_tokens_by_event: dict[str, set[str]],
        *,
        event: TemperatureMarketEvent,
        token_id: str,
        notional: Decimal,
        size: Decimal = Decimal("0"),
        count_as_open_order: bool = False,
        count_as_open_position: bool = False,
        entry_source: TemperatureEntrySource | None = None,
        ordinary_position_size: Decimal = Decimal("0"),
        breakout_position_size: Decimal = Decimal("0"),
        pullback_position_size: Decimal = Decimal("0"),
        pre_breakout_position_size: Decimal = Decimal("0"),
    ) -> None:
        city_day_key = snapshot.city_day_key(event.city_key, event.target_date)
        snapshot.bucket_notionals[token_id] = snapshot.bucket_notional(token_id) + notional
        snapshot.event_notionals[event.market_event_id] = snapshot.event_notional(event.market_event_id) + notional
        snapshot.city_day_notionals[city_day_key] = snapshot.city_day_notionals.get(city_day_key, Decimal("0")) + notional
        snapshot.global_notional_usd += notional

        active_tokens_by_event.setdefault(event.market_event_id, set()).add(token_id)
        if count_as_open_order:
            snapshot.open_order_reserved_collateral_usd += notional
            snapshot.open_order_token_ids.add(token_id)
            snapshot.open_order_sizes_by_token[token_id] = snapshot.open_order_size(token_id) + size
            effective_entry_source = entry_source or TemperatureEntrySource.ORDINARY
            if effective_entry_source is TemperatureEntrySource.ORDINARY:
                snapshot.ordinary_open_entry_order_sizes_by_token[token_id] = (
                    snapshot.ordinary_open_entry_order_size(token_id) + size
                )
            elif effective_entry_source is TemperatureEntrySource.BREAKOUT:
                snapshot.breakout_open_entry_order_sizes_by_token[token_id] = (
                    snapshot.breakout_open_entry_order_size(token_id) + size
                )
            elif effective_entry_source is TemperatureEntrySource.PULLBACK:
                snapshot.pullback_open_entry_order_sizes_by_token[token_id] = (
                    snapshot.pullback_open_entry_order_size(token_id) + size
                )
            elif effective_entry_source is TemperatureEntrySource.PRE_BREAKOUT:
                snapshot.pre_breakout_open_entry_order_sizes_by_token[token_id] = (
                    snapshot.pre_breakout_open_entry_order_size(token_id) + size
                )
        if count_as_open_position:
            snapshot.open_position_token_ids.add(token_id)
            snapshot.open_position_sizes_by_token[token_id] = snapshot.open_position_size(token_id) + size
            snapshot.ordinary_open_position_sizes_by_token[token_id] = (
                snapshot.ordinary_open_position_size(token_id) + ordinary_position_size
            )
            snapshot.breakout_open_position_sizes_by_token[token_id] = (
                snapshot.breakout_open_position_size(token_id) + breakout_position_size
            )
            snapshot.pullback_open_position_sizes_by_token[token_id] = (
                snapshot.pullback_open_position_size(token_id) + pullback_position_size
            )
            snapshot.pre_breakout_open_position_sizes_by_token[token_id] = (
                snapshot.pre_breakout_open_position_size(token_id) + pre_breakout_position_size
            )

    @staticmethod
    def _register_open_order(
        snapshot: TemperatureExposureSnapshot,
        active_tokens_by_event: dict[str, set[str]],
        *,
        event: TemperatureMarketEvent,
        token_id: str,
        size: Decimal,
        is_exit_order: bool = False,
    ) -> None:
        active_tokens_by_event.setdefault(event.market_event_id, set()).add(token_id)
        snapshot.open_order_token_ids.add(token_id)
        snapshot.open_order_sizes_by_token[token_id] = snapshot.open_order_size(token_id) + size
        if is_exit_order:
            snapshot.open_exit_order_token_ids.add(token_id)


_TERMINAL_ORDER_STATES = {
    TemperatureOrderState.CANCELED,
    TemperatureOrderState.EXPIRED,
    TemperatureOrderState.FILLED,
    TemperatureOrderState.REJECTED,
}

_TERMINAL_POSITION_STATES = {
    PositionState.CLOSED,
    PositionState.SETTLED,
    PositionState.NONE,
}
