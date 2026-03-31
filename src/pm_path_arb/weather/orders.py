from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR
from typing import Any

from pm_path_arb.config.models import TradingConfig
from pm_path_arb.domain.entities.live_portfolio import LivePortfolioSnapshot
from pm_path_arb.marketdata.orderbooks import LocalOrderBookCache
from pm_path_arb.weather.models import ResolvedCity, TemperatureBucket, WeatherMarketSpec, WeatherOrderAction, WeatherSignal

_ZERO = Decimal("0")
_PAIR_MIN_PROFIT = Decimal("0.20")
_PAIR_ENTRY_COST_CAP = Decimal("1.00") - _PAIR_MIN_PROFIT


def _normalize_open_orders(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
    return []


def _string_or_none(value: Any) -> str | None:
    if value in {None, ""}:
        return None
    text = str(value).strip()
    return text or None


def _decimal_or_none(value: Any) -> Decimal | None:
    if value in {None, ""}:
        return None
    return Decimal(str(value))


def _order_id(order: dict[str, Any]) -> str | None:
    return _string_or_none(order.get("id")) or _string_or_none(order.get("orderID"))


def _order_asset(order: dict[str, Any]) -> str | None:
    return (
        _string_or_none(order.get("asset_id"))
        or _string_or_none(order.get("assetId"))
        or _string_or_none(order.get("asset"))
    )


def _order_side(order: dict[str, Any]) -> str | None:
    return _string_or_none(order.get("side"))


def _order_price(order: dict[str, Any]) -> Decimal | None:
    return _decimal_or_none(order.get("price"))


def _order_size(order: dict[str, Any]) -> Decimal:
    for key in ("size", "remaining_size", "remainingSize", "size_matched"):
        value = _decimal_or_none(order.get(key))
        if value is not None:
            return value
    return _ZERO


def _order_notional(price: Decimal | None, size: Decimal | None) -> Decimal | None:
    if price is None or size is None:
        return None
    return price * size


def _order_reserves_collateral(order: dict[str, Any]) -> bool:
    side = _order_side(order)
    if side is None:
        return True
    return side.casefold() != "sell"


def _reserve_open_order_notional(
    available_balance_usd: Decimal | None,
    open_orders: list[dict[str, Any]],
) -> Decimal | None:
    if available_balance_usd is None:
        return None
    remaining = available_balance_usd
    for order in open_orders:
        if not _order_reserves_collateral(order):
            continue
        notional = _order_notional(_order_price(order), _order_size(order))
        if notional is None:
            continue
        remaining = max(remaining - notional, _ZERO)
    return remaining


def _tick_distance(left: Decimal, right: Decimal, tick_size: Decimal) -> int:
    if tick_size <= 0:
        return 0
    return int(((left - right).copy_abs() / tick_size).to_integral_value(rounding=ROUND_FLOOR))


def _quantize_to_tick(value: Decimal, tick_size: Decimal) -> Decimal:
    if tick_size <= 0:
        return value
    steps = (value / tick_size).to_integral_value(rounding=ROUND_FLOOR)
    return steps * tick_size


def _passive_buy_price(
    *,
    best_bid: Decimal | None,
    best_ask: Decimal | None,
    tick_size: Decimal,
    tick_improvement: int,
) -> Decimal | None:
    if best_bid is None or best_ask is None or tick_size <= 0:
        return None
    improved = best_bid + (tick_size * max(tick_improvement, 1))
    passive_ceiling = best_ask - tick_size
    if passive_ceiling <= _ZERO or improved >= best_ask:
        return None
    candidate = min(improved, passive_ceiling)
    if candidate <= _ZERO or candidate >= best_ask:
        return None
    return _quantize_to_tick(candidate, tick_size)


@dataclass(slots=True)
class PricingDebugContext:
    best_bid: Decimal | None
    best_ask: Decimal | None
    tick_size: Decimal
    target_price: Decimal | None


def _pricing_debug_context(*, book: Any, tick_improvement: int) -> PricingDebugContext:
    return PricingDebugContext(
        best_bid=book.best_bid,
        best_ask=book.best_ask,
        tick_size=book.tick_size,
        target_price=_passive_buy_price(
            best_bid=book.best_bid,
            best_ask=book.best_ask,
            tick_size=book.tick_size,
            tick_improvement=tick_improvement,
        ),
    )


def _pricing_debug_fields(
    context: PricingDebugContext | None,
    *,
    paired_combo_total_price: Decimal | None = None,
) -> dict[str, Decimal | None]:
    if context is None:
        return {
            "best_bid": None,
            "best_ask": None,
            "tick_size": None,
            "computed_target_price": None,
            "paired_combo_total_price": paired_combo_total_price,
            "paired_entry_cost_cap": _PAIR_ENTRY_COST_CAP if paired_combo_total_price is not None else None,
        }
    return {
        "best_bid": context.best_bid,
        "best_ask": context.best_ask,
        "tick_size": context.tick_size,
        "computed_target_price": context.target_price,
        "paired_combo_total_price": paired_combo_total_price,
        "paired_entry_cost_cap": _PAIR_ENTRY_COST_CAP if paired_combo_total_price is not None else None,
    }


class PassiveBuyOrderManager:
    def __init__(self, *, trading_client, public_client, logger=None) -> None:
        self._trading_client = trading_client
        self._orderbooks = LocalOrderBookCache(public_client)
        self._logger = logger

    def execute(
        self,
        *,
        city: ResolvedCity,
        spec: WeatherMarketSpec,
        signal: WeatherSignal,
        snapshot: LivePortfolioSnapshot,
        trading_config: TradingConfig,
        order_check_due: bool,
        mode: str,
        available_balance_usd: Decimal | None = None,
    ) -> list[WeatherOrderAction]:
        actions: list[WeatherOrderAction] = []
        open_orders = _normalize_open_orders(snapshot.open_orders)
        remaining_available_balance = _reserve_open_order_notional(
            available_balance_usd,
            open_orders,
        )
        open_orders_by_asset: dict[str, list[dict[str, Any]]] = {}
        for order in open_orders:
            asset = _order_asset(order)
            if asset is None:
                continue
            open_orders_by_asset.setdefault(asset, []).append(order)
        positions_by_asset: dict[str, Decimal] = {}
        for position in snapshot.current_positions:
            asset = _string_or_none(position.asset)
            if asset is None:
                continue
            positions_by_asset[asset] = positions_by_asset.get(asset, _ZERO) + abs(position.size)

        resolved_targets: list[tuple[int, TemperatureBucket]] = []
        matched_assets: set[str] = set()
        unresolved_targets: list[int] = []
        for target_value in signal.target_bucket_values:
            bucket = next((item for item in spec.buckets if item.matches(target_value)), None)
            if bucket is None:
                unresolved_targets.append(target_value)
                continue
            if bucket.token_id in matched_assets:
                continue
            matched_assets.add(bucket.token_id)
            resolved_targets.append((target_value, bucket))
        managed_assets = {bucket.token_id for bucket in spec.buckets}
        targeted_assets = {bucket.token_id for _, bucket in resolved_targets}

        for asset, orders in open_orders_by_asset.items():
            if asset not in managed_assets:
                continue
            bucket = next((item for item in spec.buckets if item.token_id == asset), None)
            if bucket is None:
                continue
            if asset not in targeted_assets:
                for order in orders:
                    cancel_actions = self._cancel_order(
                        city_key=city.city_key,
                        condition_id=bucket.condition_id,
                        token_id=asset,
                        order=order,
                        reason="bucket_no_longer_targeted",
                        mode=mode,
                    )
                    actions.extend(cancel_actions)
                    remaining_available_balance = self._apply_actions_to_available_balance(
                        remaining_available_balance,
                        cancel_actions,
                    )

        for target_value in unresolved_targets:
            actions.append(
                WeatherOrderAction(
                    action="skip_missing_bucket",
                    city_key=city.city_key,
                    token_id="",
                    condition_id="",
                    target_bucket_value=target_value,
                    reason="target_bucket_not_found",
                )
            )

        combo_contexts = self._target_prices_by_token(
            resolved_targets=resolved_targets,
            trading_config=trading_config,
        )
        if combo_contexts is not None:
            combo_total = sum(
                context.target_price for context in combo_contexts.values() if context.target_price is not None
            )
            if combo_total > _PAIR_ENTRY_COST_CAP:
                for target_value, bucket in resolved_targets:
                    context = combo_contexts.get(bucket.token_id)
                    for order in open_orders_by_asset.get(bucket.token_id, []):
                        actions.extend(
                            self._cancel_order(
                                city_key=city.city_key,
                                condition_id=bucket.condition_id,
                                token_id=bucket.token_id,
                                order=order,
                                reason="market_combo_price_above_cap",
                                mode=mode,
                            )
                        )
                    actions.append(
                        WeatherOrderAction(
                            action="skip_market_combo_price",
                            city_key=city.city_key,
                            token_id=bucket.token_id,
                            condition_id=bucket.condition_id,
                            target_bucket_value=target_value,
                            price=context.target_price if context is not None else None,
                            reason=(
                                f"paired_entry_cost_above_cap:"
                                f" total={combo_total}"
                                f" cap={_PAIR_ENTRY_COST_CAP}"
                                f" min_profit={_PAIR_MIN_PROFIT}"
                            ),
                            **_pricing_debug_fields(
                                context,
                                paired_combo_total_price=combo_total,
                            ),
                        )
                    )
                return actions

        for target_value, bucket in resolved_targets:
            bucket_actions = self._manage_bucket(
                city=city,
                bucket=bucket,
                target_value=target_value,
                desired_size=signal.shares_per_bucket,
                current_position_size=positions_by_asset.get(bucket.token_id, _ZERO),
                open_orders=open_orders_by_asset.get(bucket.token_id, []),
                trading_config=trading_config,
                order_check_due=order_check_due,
                mode=mode,
                available_balance_usd=remaining_available_balance,
            )
            actions.extend(bucket_actions)
            remaining_available_balance = self._apply_actions_to_available_balance(
                remaining_available_balance,
                bucket_actions,
            )
        return actions

    def _manage_bucket(
        self,
        *,
        city: ResolvedCity,
        bucket: TemperatureBucket,
        target_value: int,
        desired_size: Decimal,
        current_position_size: Decimal,
        open_orders: list[dict[str, Any]],
        trading_config: TradingConfig,
        order_check_due: bool,
        mode: str,
        available_balance_usd: Decimal | None,
    ) -> list[WeatherOrderAction]:
        actions: list[WeatherOrderAction] = []
        remaining_available_balance = available_balance_usd
        if len(open_orders) > 1:
            for extra_order in open_orders[1:]:
                cancel_actions = self._cancel_order(
                    city_key=city.city_key,
                    condition_id=bucket.condition_id,
                    token_id=bucket.token_id,
                    order=extra_order,
                    reason="duplicate_open_order",
                    mode=mode,
                )
                actions.extend(cancel_actions)
                remaining_available_balance = self._apply_actions_to_available_balance(
                    remaining_available_balance,
                    cancel_actions,
                )
            open_orders = open_orders[:1]

        desired_open_size = max(desired_size - current_position_size, _ZERO)
        active_order = open_orders[0] if open_orders else None
        if active_order is not None and desired_open_size <= _ZERO:
            return self._cancel_order(
                city_key=city.city_key,
                condition_id=bucket.condition_id,
                token_id=bucket.token_id,
                order=active_order,
                reason="target_already_filled",
                mode=mode,
            )
        if desired_open_size <= _ZERO:
            actions.append(
                WeatherOrderAction(
                    action="skip_target_filled",
                    city_key=city.city_key,
                    token_id=bucket.token_id,
                    condition_id=bucket.condition_id,
                    target_bucket_value=target_value,
                    reason="position_meets_target",
                )
            )
            return actions

        try:
            book = self._orderbooks.get(bucket.token_id, refresh=True)
        except Exception as exc:
            if mode == "dry_run":
                return [
                    self._create_order(
                        city_key=city.city_key,
                        bucket=bucket,
                        target_bucket_value=target_value,
                        price=_quantize_to_tick(_PAIR_ENTRY_COST_CAP, bucket.tick_size),
                        size=desired_open_size,
                        tick_size=bucket.tick_size,
                        order_type=trading_config.order_type,
                        mode=mode,
                        reason=f"dry_run_fallback_orderbook_unavailable: {type(exc).__name__}: {exc}",
                    )
                ]
            actions.append(
                WeatherOrderAction(
                    action="skip_orderbook_unavailable",
                    city_key=city.city_key,
                    token_id=bucket.token_id,
                    condition_id=bucket.condition_id,
                    target_bucket_value=target_value,
                    reason=f"{type(exc).__name__}: {exc}",
                )
            )
            return actions
        price_context = _pricing_debug_context(
            book=book,
            tick_improvement=trading_config.tick_improvement,
        )
        target_price = price_context.target_price
        if target_price is None:
            if mode == "dry_run":
                return [
                    self._create_order(
                        city_key=city.city_key,
                        bucket=bucket,
                        target_bucket_value=target_value,
                        price=_quantize_to_tick(_PAIR_ENTRY_COST_CAP, book.tick_size),
                        size=desired_open_size,
                        tick_size=book.tick_size,
                        order_type=trading_config.order_type,
                        mode=mode,
                        reason="dry_run_fallback_no_passive_price",
                        pricing_context=price_context,
                    )
                ]
            actions.append(
                WeatherOrderAction(
                    action="skip_no_passive_price",
                    city_key=city.city_key,
                    token_id=bucket.token_id,
                    condition_id=bucket.condition_id,
                    target_bucket_value=target_value,
                    reason="no_passive_price_available",
                    **_pricing_debug_fields(price_context),
                )
            )
            return actions
        if desired_open_size < book.min_order_size:
            actions.append(
                WeatherOrderAction(
                    action="skip_below_min_order_size",
                    city_key=city.city_key,
                    token_id=bucket.token_id,
                    condition_id=bucket.condition_id,
                    target_bucket_value=target_value,
                    size=desired_open_size,
                    reason="desired_size_below_min_order_size",
                    **_pricing_debug_fields(price_context),
                )
            )
            return actions

        if active_order is None:
            if not self._has_sufficient_available_balance(
                available_balance_usd=remaining_available_balance,
                price=target_price,
                size=desired_open_size,
            ):
                return [
                    WeatherOrderAction(
                        action="skip_insufficient_available_balance",
                        city_key=city.city_key,
                        token_id=bucket.token_id,
                        condition_id=bucket.condition_id,
                        target_bucket_value=target_value,
                        price=target_price,
                        size=desired_open_size,
                        reason="insufficient_available_balance",
                        **_pricing_debug_fields(price_context),
                    )
                ]
            return [
                self._create_order(
                    city_key=city.city_key,
                    bucket=bucket,
                    target_bucket_value=target_value,
                    price=target_price,
                    size=desired_open_size,
                    tick_size=book.tick_size,
                    order_type=trading_config.order_type,
                    mode=mode,
                    pricing_context=price_context,
                )
            ]

        current_price = _order_price(active_order)
        if current_price is None:
            return self._cancel_order(
                city_key=city.city_key,
                condition_id=bucket.condition_id,
                token_id=bucket.token_id,
                order=active_order,
                reason="open_order_missing_price",
                mode=mode,
            )
        if not order_check_due:
            actions.append(
                WeatherOrderAction(
                    action="keep_open_order",
                    city_key=city.city_key,
                    token_id=bucket.token_id,
                    condition_id=bucket.condition_id,
                    target_bucket_value=target_value,
                    order_id=_order_id(active_order),
                    price=current_price,
                    size=_order_size(active_order),
                    reason="order_check_not_due",
                    **_pricing_debug_fields(price_context),
                )
            )
            return actions

        drift_ticks = _tick_distance(target_price, current_price, book.tick_size)
        if drift_ticks < trading_config.reprice_drift_ticks:
            actions.append(
                WeatherOrderAction(
                    action="keep_open_order",
                    city_key=city.city_key,
                    token_id=bucket.token_id,
                    condition_id=bucket.condition_id,
                    target_bucket_value=target_value,
                    order_id=_order_id(active_order),
                    price=current_price,
                    size=_order_size(active_order),
                    reason="drift_below_threshold",
                    **_pricing_debug_fields(price_context),
                )
            )
            return actions

        next_price = target_price
        if target_price > current_price:
            max_up = book.tick_size * trading_config.max_reprices_per_run
            next_price = min(target_price, current_price + max_up)
            next_price = _quantize_to_tick(next_price, book.tick_size)

        available_after_cancel = remaining_available_balance
        active_order_notional = _order_notional(current_price, _order_size(active_order))
        if available_after_cancel is not None and active_order_notional is not None:
            available_after_cancel += active_order_notional
        if not self._has_sufficient_available_balance(
            available_balance_usd=available_after_cancel,
            price=next_price,
            size=desired_open_size,
        ):
            actions.append(
                WeatherOrderAction(
                    action="keep_open_order",
                    city_key=city.city_key,
                    token_id=bucket.token_id,
                    condition_id=bucket.condition_id,
                    target_bucket_value=target_value,
                    order_id=_order_id(active_order),
                    price=current_price,
                    size=_order_size(active_order),
                    reason="insufficient_available_balance_for_reprice",
                    **_pricing_debug_fields(price_context),
                )
            )
            return actions

        actions.extend(
            self._cancel_order(
                city_key=city.city_key,
                condition_id=bucket.condition_id,
                token_id=bucket.token_id,
                order=active_order,
                reason="reprice",
                mode=mode,
            )
        )
        create_action = self._create_order(
            city_key=city.city_key,
            bucket=bucket,
            target_bucket_value=target_value,
            price=next_price,
            size=desired_open_size,
            tick_size=book.tick_size,
            order_type=trading_config.order_type,
            mode=mode,
            pricing_context=price_context,
        )
        create_action.action = "reprice_order" if mode == "live_execute" else "would_reprice_order"
        actions.append(create_action)
        return actions

    @staticmethod
    def _has_sufficient_available_balance(
        *,
        available_balance_usd: Decimal | None,
        price: Decimal | None,
        size: Decimal | None,
    ) -> bool:
        if available_balance_usd is None:
            return True
        notional = _order_notional(price, size)
        if notional is None:
            return True
        return available_balance_usd >= notional

    @staticmethod
    def _apply_actions_to_available_balance(
        available_balance_usd: Decimal | None,
        actions: list[WeatherOrderAction],
    ) -> Decimal | None:
        if available_balance_usd is None:
            return None
        remaining = available_balance_usd
        for action in actions:
            notional = _order_notional(action.price, action.size)
            if notional is None:
                continue
            if action.action in {"cancel_order", "would_cancel_order"}:
                remaining += notional
            elif action.action in {"create_order", "would_create_order", "reprice_order", "would_reprice_order"}:
                remaining = max(remaining - notional, _ZERO)
        return remaining

    def _target_prices_by_token(
        self,
        *,
        resolved_targets: list[tuple[int, TemperatureBucket]],
        trading_config: TradingConfig,
    ) -> dict[str, PricingDebugContext] | None:
        if not resolved_targets:
            return {}

        target_prices: dict[str, PricingDebugContext] = {}
        for _, bucket in resolved_targets:
            try:
                book = self._orderbooks.get(bucket.token_id, refresh=True)
            except Exception:
                return None
            context = _pricing_debug_context(
                book=book,
                tick_improvement=trading_config.tick_improvement,
            )
            if context.target_price is None:
                return None
            target_prices[bucket.token_id] = context
        return target_prices

    def _cancel_order(
        self,
        *,
        city_key: str,
        condition_id: str,
        token_id: str,
        order: dict[str, Any],
        reason: str,
        mode: str,
    ) -> list[WeatherOrderAction]:
        order_id = _order_id(order)
        if order_id is None:
            return []
        action_name = "cancel_order" if mode == "live_execute" else "would_cancel_order"
        if mode == "live_execute":
            self._trading_client.cancel_order(order_id)
        return [
            WeatherOrderAction(
                action=action_name,
                city_key=city_key,
                token_id=token_id,
                condition_id=condition_id,
                order_id=order_id,
                price=_order_price(order),
                size=_order_size(order),
                reason=reason,
            )
        ]

    def _create_order(
        self,
        *,
        city_key: str,
        bucket: TemperatureBucket,
        target_bucket_value: int,
        price: Decimal,
        size: Decimal,
        tick_size: Decimal,
        order_type: str,
        mode: str,
        reason: str | None = None,
        pricing_context: PricingDebugContext | None = None,
    ) -> WeatherOrderAction:
        action_name = "create_order" if mode == "live_execute" else "would_create_order"
        order_id = None
        if mode == "live_execute":
            payload = self._trading_client.create_and_submit_order(
                {
                    "token_id": bucket.token_id,
                    "price": str(price),
                    "size": str(size),
                    "side": "BUY",
                },
                options={"tick_size": str(tick_size)},
                order_type=order_type,
            )
            order_id = _string_or_none(payload.get("orderID")) or _string_or_none(payload.get("id"))
        return WeatherOrderAction(
            action=action_name,
            city_key=city_key,
            token_id=bucket.token_id,
            condition_id=bucket.condition_id,
            target_bucket_value=target_bucket_value,
            order_id=order_id,
            price=price,
            size=size,
            reason=reason,
            **_pricing_debug_fields(pricing_context),
        )
