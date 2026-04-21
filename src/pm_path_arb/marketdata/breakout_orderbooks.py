from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from pm_path_arb.common.time import utc_now
from pm_path_arb.domain.value_objects.price_level import PriceLevel
from pm_path_arb.infra.polymarket.parsing import parse_datetime, parse_decimal
from pm_path_arb.infra.polymarket.ws_messages import parse_timestamp

_TOP_LEVEL_COUNT = 2


@dataclass(slots=True)
class BreakoutTopBook:
    token_id: str
    bid_levels: tuple[PriceLevel, ...] = ()
    ask_levels: tuple[PriceLevel, ...] = ()
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None
    ts_local: datetime = field(default_factory=utc_now)
    ts_exchange: datetime | None = None
    needs_resync: bool = False


class BreakoutTopBookCache:
    def __init__(self) -> None:
        self._books: dict[str, BreakoutTopBook] = {}

    def get(self, token_id: str) -> BreakoutTopBook:
        return self._books[token_id]

    def clear_tokens(self, token_ids: list[str] | set[str] | tuple[str, ...]) -> None:
        for token_id in token_ids:
            self._books.pop(token_id, None)

    def is_stale(self, token_id: str, max_age_ms: int) -> bool:
        snapshot = self._books.get(token_id)
        if snapshot is None:
            return True
        age_ms = (utc_now() - snapshot.ts_local).total_seconds() * 1000.0
        return age_ms > max_age_ms

    def requires_resync(self, token_id: str) -> bool:
        snapshot = self._books.get(token_id)
        return snapshot is None or snapshot.needs_resync

    def seed_payloads(self, payloads: list[dict[str, Any]]) -> None:
        for payload in payloads:
            token_id = str(payload.get("asset_id") or "")
            if not token_id:
                continue
            snapshot = self._snapshot_from_payload(token_id, payload)
            existing_snapshot = self._books.get(token_id)
            if (
                existing_snapshot is not None
                and snapshot.ts_local < existing_snapshot.ts_local
            ):
                continue
            self._books[token_id] = snapshot

    def apply_message(self, message: dict[str, Any]) -> None:
        event_type = self._infer_event_type(message)
        if event_type == "price_change":
            exchange_ts = parse_timestamp(message)
            for change in message.get("price_changes", []):
                if isinstance(change, dict):
                    self._apply_price_change(change, exchange_ts)
            return

        token_id = str(message.get("asset_id") or "")
        if not token_id:
            return
        snapshot = self._books.get(token_id)

        if event_type == "book":
            self._books[token_id] = self._snapshot_from_payload(token_id, message)
            return

        if snapshot is None:
            return

        if event_type == "best_bid_ask":
            next_best_bid = (
                parse_decimal(message.get("best_bid"))
                if message.get("best_bid") is not None
                else snapshot.best_bid
            )
            next_best_ask = (
                parse_decimal(message.get("best_ask"))
                if message.get("best_ask") is not None
                else snapshot.best_ask
            )
            if next_best_bid != snapshot.best_bid or next_best_ask != snapshot.best_ask:
                snapshot.best_bid = next_best_bid
                snapshot.best_ask = next_best_ask
                snapshot.ts_local = utc_now()
                snapshot.ts_exchange = parse_timestamp(message)
                snapshot.needs_resync = True

    def _apply_price_change(self, change: dict[str, Any], exchange_ts: datetime | None) -> None:
        token_id = str(change.get("asset_id") or "")
        snapshot = self._books.get(token_id)
        if snapshot is None:
            return
        price = parse_decimal(change.get("price"))
        size = parse_decimal(change.get("size"))
        side = str(change.get("side") or "").upper()
        if side not in {"BUY", "SELL"}:
            return
        levels = list(snapshot.bid_levels if side == "BUY" else snapshot.ask_levels)
        tracked_index = next(
            (index for index, level in enumerate(levels) if level.price == price),
            None,
        )
        if size <= 0:
            if tracked_index is not None:
                levels.pop(tracked_index)
                snapshot.needs_resync = True
        elif tracked_index is not None:
            levels[tracked_index] = PriceLevel(price=price, quantity=size)
        else:
            candidate = PriceLevel(price=price, quantity=size)
            if len(levels) < _TOP_LEVEL_COUNT or self._beats_tracked_tail(levels, candidate, side=side):
                levels.append(candidate)
        ordered = self._normalize_levels(levels, is_bid=side == "BUY")
        if side == "BUY":
            snapshot.bid_levels = ordered
        else:
            snapshot.ask_levels = ordered
        snapshot.best_bid = snapshot.bid_levels[0].price if snapshot.bid_levels else None
        snapshot.best_ask = snapshot.ask_levels[0].price if snapshot.ask_levels else None
        snapshot.ts_local = utc_now()
        snapshot.ts_exchange = exchange_ts

    @staticmethod
    def _beats_tracked_tail(levels: list[PriceLevel], candidate: PriceLevel, *, side: str) -> bool:
        if not levels:
            return True
        tail = sorted(levels, key=lambda level: level.price, reverse=side == "BUY")[-1]
        if side == "BUY":
            return candidate.price > tail.price
        return candidate.price < tail.price

    @staticmethod
    def _infer_event_type(message: dict[str, Any]) -> str:
        explicit = str(message.get("event_type") or "").lower()
        if explicit:
            return explicit
        if "price_changes" in message:
            return "price_change"
        if "bids" in message or "asks" in message:
            return "book"
        if "best_bid" in message or "best_ask" in message:
            return "best_bid_ask"
        return ""

    @staticmethod
    def _normalize_levels(levels: list[PriceLevel], *, is_bid: bool) -> tuple[PriceLevel, ...]:
        ordered = sorted(levels, key=lambda level: level.price, reverse=is_bid)
        return tuple(
            PriceLevel(price=level.price, quantity=level.quantity)
            for level in ordered[:_TOP_LEVEL_COUNT]
        )

    @classmethod
    def _snapshot_from_payload(cls, token_id: str, payload: dict[str, Any]) -> BreakoutTopBook:
        bid_levels = cls._normalize_payload_levels(payload.get("bids", []), is_bid=True)
        ask_levels = cls._normalize_payload_levels(payload.get("asks", []), is_bid=False)
        local_timestamp = parse_datetime(payload.get("local_timestamp")) or utc_now()
        return BreakoutTopBook(
            token_id=token_id,
            bid_levels=bid_levels,
            ask_levels=ask_levels,
            best_bid=bid_levels[0].price if bid_levels else None,
            best_ask=ask_levels[0].price if ask_levels else None,
            ts_local=local_timestamp,
            ts_exchange=parse_timestamp(payload),
            needs_resync=False,
        )

    @classmethod
    def _normalize_payload_levels(
        cls,
        payload_levels: list[dict[str, Any]],
        *,
        is_bid: bool,
    ) -> tuple[PriceLevel, ...]:
        levels = [
            PriceLevel(
                price=parse_decimal(level.get("price")),
                quantity=parse_decimal(level.get("size")),
            )
            for level in payload_levels
            if isinstance(level, dict)
        ]
        return cls._normalize_levels(levels, is_bid=is_bid)
