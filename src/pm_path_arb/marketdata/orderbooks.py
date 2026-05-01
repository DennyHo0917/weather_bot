from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from pm_path_arb.common.time import utc_now
from pm_path_arb.common.types import Side
from pm_path_arb.domain.entities.orderbook import OrderBook
from pm_path_arb.domain.value_objects.depth_quote import DepthQuote
from pm_path_arb.domain.value_objects.price_level import PriceLevel, PriceLevelFill
from pm_path_arb.infra.polymarket.clob_public import ClobPublicClientAdapter
from pm_path_arb.infra.polymarket.parsing import parse_datetime, parse_decimal
from pm_path_arb.infra.polymarket.ws_messages import parse_book_message, parse_price_change_level, parse_timestamp

_ORDERBOOK_PREFETCH_BATCH_SIZE = 100
# CLOB base_fee/feeRateBps is the signed base-fee value; EV uses the
# formula fee rate from fee = shares * rate * p * (1 - p).
_CLOB_BASE_FEE_TO_EV_FEE_RATE_DIVISOR = Decimal("2")


def _clob_base_fee_bps_to_ev_fee_rate_bps(base_fee_bps: Decimal) -> Decimal:
    if base_fee_bps <= 0:
        return Decimal("0")
    return base_fee_bps / _CLOB_BASE_FEE_TO_EV_FEE_RATE_DIVISOR


@dataclass(slots=True)
class TokenOrderBook:
    token_id: str
    orderbook: OrderBook
    neg_risk: bool
    min_order_size: Decimal
    tick_size: Decimal
    fee_rate_bps: Decimal | None = None
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None
    last_trade_price: Decimal | None = None
    last_trade_side: str | None = None


class LocalOrderBookCache:
    def __init__(self, client: ClobPublicClientAdapter) -> None:
        self._client = client
        self._books: dict[str, TokenOrderBook] = {}

    def get(self, token_id: str, *, refresh: bool = False) -> TokenOrderBook:
        if refresh or token_id not in self._books:
            payload = self._client.get_orderbook(token_id)
            self._books[token_id] = self._snapshot_from_payload(token_id, payload)
        return self._books[token_id]

    def get_cached(self, token_id: str) -> TokenOrderBook:
        return self._books[token_id]

    def prefetch(
        self,
        token_ids: list[str],
        *,
        refresh: bool = False,
        allow_individual_fallback: bool = True,
    ) -> None:
        targets = sorted({token_id for token_id in token_ids if refresh or token_id not in self._books})
        if not targets:
            return
        for batch_start in range(0, len(targets), _ORDERBOOK_PREFETCH_BATCH_SIZE):
            batch = targets[batch_start : batch_start + _ORDERBOOK_PREFETCH_BATCH_SIZE]
            try:
                payloads = self._client.get_orderbooks(batch)
            except Exception:
                if not allow_individual_fallback:
                    continue
                for token_id in batch:
                    try:
                        self.get(token_id, refresh=True)
                    except Exception:
                        # Some stale/invalid token ids may return 404; skip them so
                        # one failure does not block the entire refresh batch.
                        continue
                continue
            for payload in payloads:
                token_id = str(payload.get("asset_id") or "")
                if not token_id:
                    continue
                self._books[token_id] = self._snapshot_from_payload(token_id, payload)

    def quote(
        self,
        token_id: str,
        side: Side,
        quantity: Decimal,
        *,
        refresh: bool = False,
        max_age_ms: int | None = None,
    ) -> DepthQuote:
        should_refresh = refresh
        if max_age_ms is not None and self.is_stale(token_id, max_age_ms):
            should_refresh = True
        book = self.get(token_id, refresh=should_refresh)
        levels = book.orderbook.asks if side == Side.BUY else book.orderbook.bids
        ordered_levels = sorted(levels, key=lambda level: level.price, reverse=side != Side.BUY)

        remaining = quantity
        executable_qty = Decimal("0")
        gross_cost = Decimal("0")
        fills: list[PriceLevelFill] = []

        for level in ordered_levels:
            if remaining <= 0:
                break
            take_qty = min(level.quantity, remaining)
            notional = level.price * take_qty
            fills.append(PriceLevelFill(price=level.price, quantity=take_qty, notional=notional))
            executable_qty += take_qty
            gross_cost += notional
            remaining -= take_qty

        avg_price = gross_cost / executable_qty if executable_qty > 0 else None
        return DepthQuote(
            market_id=book.orderbook.market_id,
            side=side,
            requested_qty=quantity,
            executable_qty=executable_qty,
            avg_price=avg_price,
            gross_cost=gross_cost,
            fully_fillable=remaining <= 0,
            price_levels_used=fills,
            ts_local=book.orderbook.ts_local,
        )

    def is_stale(self, token_id: str, max_age_ms: int) -> bool:
        snapshot = self._books.get(token_id)
        if snapshot is None:
            return True
        age_ms = (utc_now() - snapshot.orderbook.ts_local).total_seconds() * 1000
        return age_ms > max_age_ms

    def ensure_fee_rate_bps(self, token_id: str) -> Decimal:
        snapshot = self.get(token_id)
        if snapshot.fee_rate_bps is None:
            snapshot.fee_rate_bps = self._fetch_fee_rate_bps(token_id)
        return snapshot.fee_rate_bps

    def export_payloads(self, token_ids: list[str]) -> list[dict[str, Any]]:
        payloads: list[dict[str, Any]] = []
        for token_id in sorted(set(token_ids)):
            snapshot = self._books.get(token_id)
            if snapshot is None:
                continue
            timestamp = snapshot.orderbook.ts_exchange or snapshot.orderbook.ts_local
            payload: dict[str, Any] = {
                "market": str(snapshot.orderbook.market_id),
                "asset_id": token_id,
                "timestamp": str(int(timestamp.timestamp() * 1000)),
                "local_timestamp": snapshot.orderbook.ts_local.isoformat(),
                "min_order_size": str(snapshot.min_order_size),
                "tick_size": str(snapshot.tick_size),
                "neg_risk": snapshot.neg_risk,
                "bids": [
                    {"price": str(level.price), "size": str(level.quantity)}
                    for level in snapshot.orderbook.bids
                ],
                "asks": [
                    {"price": str(level.price), "size": str(level.quantity)}
                    for level in snapshot.orderbook.asks
                ],
            }
            if snapshot.fee_rate_bps is not None:
                payload["fee_rate_bps"] = str(snapshot.fee_rate_bps)
            if snapshot.last_trade_price is not None:
                payload["last_trade_price"] = str(snapshot.last_trade_price)
            if snapshot.last_trade_side is not None:
                payload["last_trade_side"] = snapshot.last_trade_side
            payloads.append(payload)
        return payloads

    def seed_payloads(self, payloads: list[dict[str, Any]]) -> None:
        for payload in payloads:
            token_id = str(payload.get("asset_id") or "")
            if not token_id:
                continue
            snapshot = self._snapshot_from_payload(token_id, payload)
            if payload.get("fee_rate_bps") is not None:
                snapshot.fee_rate_bps = parse_decimal(payload.get("fee_rate_bps"), default="0")
            if payload.get("last_trade_price") is not None:
                snapshot.last_trade_price = parse_decimal(payload.get("last_trade_price"), default="0")
            if payload.get("last_trade_side") is not None:
                snapshot.last_trade_side = str(payload.get("last_trade_side"))
            self._books[token_id] = snapshot

    def apply_message(self, message: dict[str, Any]) -> None:
        event_type = self._infer_event_type(message)
        if event_type == "price_change":
            exchange_ts = parse_timestamp(message)
            for change in message.get("price_changes", []):
                self._apply_price_change(change, exchange_ts)
            return

        token_id = str(message.get("asset_id") or "")
        if not token_id:
            return
        snapshot = self._books.get(token_id)
        if snapshot is None and event_type != "book":
            return

        if event_type == "book":
            bids, asks = parse_book_message(message)
            market_id = str(message.get("market") or token_id)
            exchange_ts = parse_timestamp(message)
            self._books[token_id] = TokenOrderBook(
                token_id=token_id,
                orderbook=OrderBook(
                    market_id=market_id,
                    bids=bids,
                    asks=asks,
                    ts_local=utc_now(),
                    ts_exchange=exchange_ts,
                ),
                neg_risk=snapshot.neg_risk if snapshot else False,
                min_order_size=snapshot.min_order_size if snapshot else Decimal("0"),
                tick_size=snapshot.tick_size if snapshot else Decimal("0.01"),
                fee_rate_bps=snapshot.fee_rate_bps if snapshot else None,
                best_bid=max((level.price for level in bids), default=None),
                best_ask=min((level.price for level in asks), default=None),
                last_trade_price=snapshot.last_trade_price if snapshot else None,
                last_trade_side=snapshot.last_trade_side if snapshot else None,
            )
            return

        if snapshot is None:
            return

        if event_type == "tick_size_change":
            snapshot.tick_size = parse_decimal(message.get("new_tick_size"), default=str(snapshot.tick_size))
            snapshot.orderbook = snapshot.orderbook.model_copy(
                update={"ts_local": utc_now(), "ts_exchange": parse_timestamp(message)}
            )
            return

        if event_type == "last_trade_price":
            snapshot.last_trade_price = parse_decimal(message.get("price"))
            snapshot.last_trade_side = message.get("side")
            return

        if event_type == "best_bid_ask":
            snapshot.best_bid = parse_decimal(message.get("best_bid")) if message.get("best_bid") is not None else None
            snapshot.best_ask = parse_decimal(message.get("best_ask")) if message.get("best_ask") is not None else None

    def _apply_price_change(self, change: dict[str, Any], exchange_ts) -> None:
        token_id = str(change.get("asset_id") or "")
        snapshot = self._books.get(token_id)
        if snapshot is None:
            return
        price, size, side = parse_price_change_level(change)
        book_side = snapshot.orderbook.bids if side == "BUY" else snapshot.orderbook.asks
        updated_side = self._upsert_level(book_side, price, size)
        if side == "BUY":
            snapshot.orderbook = snapshot.orderbook.model_copy(
                update={"bids": updated_side, "ts_local": utc_now(), "ts_exchange": exchange_ts}
            )
            snapshot.best_bid = max((level.price for level in updated_side), default=None)
        else:
            snapshot.orderbook = snapshot.orderbook.model_copy(
                update={"asks": updated_side, "ts_local": utc_now(), "ts_exchange": exchange_ts}
            )
            snapshot.best_ask = min((level.price for level in updated_side), default=None)

    @staticmethod
    def _upsert_level(levels: list[PriceLevel], price: Decimal, size: Decimal) -> list[PriceLevel]:
        next_levels = [level for level in levels if level.price != price]
        if size > 0:
            next_levels.append(PriceLevel(price=price, quantity=size))
        return next_levels

    @staticmethod
    def _infer_event_type(message: dict[str, Any]) -> str:
        explicit = str(message.get("event_type") or "").lower()
        if explicit:
            return explicit
        if "price_changes" in message:
            return "price_change"
        if "bids" in message or "asks" in message:
            return "book"
        if "price" in message and "side" in message:
            return "last_trade_price"
        return ""

    def _fetch_fee_rate_bps(self, token_id: str) -> Decimal:
        try:
            payload = self._client.get_fee_rate(token_id)
        except Exception:
            return Decimal("0")
        if "fee_rate_bps" in payload:
            return _clob_base_fee_bps_to_ev_fee_rate_bps(
                parse_decimal(payload.get("fee_rate_bps"), default="0")
            )
        if "feeRateBps" in payload:
            return _clob_base_fee_bps_to_ev_fee_rate_bps(
                parse_decimal(payload.get("feeRateBps"), default="0")
            )
        if "base_fee" in payload:
            return _clob_base_fee_bps_to_ev_fee_rate_bps(
                parse_decimal(payload.get("base_fee"), default="0")
            )
        return Decimal("0")

    @staticmethod
    def _snapshot_from_payload(token_id: str, payload: dict[str, Any]) -> TokenOrderBook:
        bids = [
            PriceLevel(price=parse_decimal(level["price"]), quantity=parse_decimal(level["size"]))
            for level in payload.get("bids", [])
        ]
        asks = [
            PriceLevel(price=parse_decimal(level["price"]), quantity=parse_decimal(level["size"]))
            for level in payload.get("asks", [])
        ]
        snapshot = TokenOrderBook(
            token_id=token_id,
            orderbook=OrderBook(
                market_id=str(payload.get("market") or token_id),
                bids=bids,
                asks=asks,
                ts_local=utc_now(),
                ts_exchange=parse_datetime(payload.get("timestamp")),
            ),
            neg_risk=bool(payload.get("neg_risk", False)),
            min_order_size=parse_decimal(payload.get("min_order_size"), default="0"),
            tick_size=parse_decimal(payload.get("tick_size"), default="0.01"),
            fee_rate_bps=None,
        )
        if snapshot.orderbook.bids:
            snapshot.best_bid = max(level.price for level in snapshot.orderbook.bids)
        if snapshot.orderbook.asks:
            snapshot.best_ask = min(level.price for level in snapshot.orderbook.asks)
        return snapshot
