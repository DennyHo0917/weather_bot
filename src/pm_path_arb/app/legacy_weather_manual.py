from __future__ import annotations

"""Legacy weather manual actions.

This module remains for compatibility with the pre-rewrite weather strategy.
"""

import json
from pathlib import Path
from typing import Any

from pm_path_arb.app.bootstrap import BootstrapContext
from pm_path_arb.app.legacy_weather_stack import build_live_polymarket_stack
from pm_path_arb.common.errors import ConfigurationError

_SUPPORTED_ACTIONS = {
    "preflight",
    "derive_api_creds",
    "show_api_keys",
    "get_order",
    "list_open_orders",
    "get_trades",
    "portfolio_snapshot",
    "reconcile",
    "check_collateral_allowance",
    "check_conditional_allowance",
    "update_collateral_allowance",
    "update_conditional_allowance",
    "create_order",
    "submit_order",
    "cancel_order",
    "cancel_all_orders",
    "cancel_market_orders",
    "redeem_positions",
    "close_negative_risk_position",
    "merge_positions",
    "discover_weather_markets",
    "weather_cycle",
    "settlement_cycle",
}


def _require(value: object, env_name: str, *, action: str) -> str:
    if value in {None, ""}:
        raise ConfigurationError(f"{env_name} must be set when POLYMARKET_LIVE_ACTION={action}")
    return str(value)


def _parse_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def _parse_int_csv(raw: str | None, *, env_name: str) -> list[int]:
    values: list[int] = []
    for item in _parse_csv(raw):
        try:
            values.append(int(item))
        except ValueError as exc:
            raise ConfigurationError(f"{env_name} must contain comma-separated integers") from exc
    return values


def _load_json_arg(raw: str | None, *, env_name: str, action: str) -> dict[str, Any]:
    text = _require(raw, env_name, action=action)
    candidate = Path(text)
    if candidate.exists():
        return json.loads(candidate.read_text(encoding="utf-8"))
    return json.loads(text)


def _model_dump(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def run_env_live_action(context: BootstrapContext) -> dict[str, Any]:
    action = context.env_settings.polymarket_live_action.strip().lower()
    if action not in _SUPPORTED_ACTIONS:
        supported = ", ".join(sorted(_SUPPORTED_ACTIONS))
        raise ConfigurationError(f"POLYMARKET_LIVE_ACTION must be one of: {supported}")

    if action == "preflight":
        if context.wallet_context is None:
            return {
                "wallet_configured": False,
                "api_credentials_loaded": False,
                "relayer_available": False,
                "available_balance_usd": None,
                "effective_available_balance_usd": None,
                "target_cities": context.runtime_config.trading.target_cities,
                "trading": context.runtime_config.trading.model_dump(mode="json"),
                "city_resolution": [],
            }
    stack = build_live_polymarket_stack(context)
    env = context.env_settings

    if action == "preflight":
        return {
            "wallet_configured": context.wallet_context is not None,
            "api_credentials_loaded": stack.trading_client.load_api_credentials() is not None,
            "relayer_available": stack.relayer_client.is_available(),
            "available_balance_usd": _model_dump(stack.weather_service.available_balance_usd()),
            "effective_available_balance_usd": _model_dump(
                stack.weather_service.effective_available_balance_usd()
            ),
            "target_cities": context.runtime_config.trading.target_cities,
            "trading": context.runtime_config.trading.model_dump(mode="json"),
            "city_resolution": stack.weather_service.preflight_summary(),
        }
    if action == "derive_api_creds":
        return _model_dump(stack.trading_client.create_or_derive_api_credentials(nonce=env.polymarket_live_nonce))
    if action == "show_api_keys":
        return stack.trading_client.get_api_keys()
    if action == "get_order":
        return stack.trading_client.get_order(
            _require(env.polymarket_live_order_id, "POLYMARKET_LIVE_ORDER_ID", action=action)
        )
    if action == "list_open_orders":
        return _model_dump(
            stack.trading_client.get_open_orders(
                market_id=env.polymarket_live_market_id,
                asset_id=env.polymarket_live_asset_id,
            )
        )
    if action == "get_trades":
        return _model_dump(
            stack.trading_client.get_trades(
                trade_id=env.polymarket_live_trade_id,
                maker_address=env.polymarket_live_maker_address,
                market_id=env.polymarket_live_market_id,
                asset_id=env.polymarket_live_asset_id,
            )
        )
    if action == "portfolio_snapshot":
        return _model_dump(
            stack.portfolio_service.snapshot(
                include_closed_positions=env.polymarket_live_include_closed_positions,
                include_activity=env.polymarket_live_include_activity,
                market_id=env.polymarket_live_market_id,
                limit=max(env.polymarket_live_portfolio_limit, 1),
                offset=max(env.polymarket_live_portfolio_offset, 0),
                activity_type=env.polymarket_live_activity_type,
            )
        )
    if action == "reconcile":
        return _model_dump(
            stack.portfolio_service.reconcile(
                include_closed_positions=env.polymarket_live_include_closed_positions,
                include_activity=env.polymarket_live_include_activity,
                market_id=env.polymarket_live_market_id,
                limit=max(env.polymarket_live_portfolio_limit, 1),
                offset=max(env.polymarket_live_portfolio_offset, 0),
                activity_type=env.polymarket_live_activity_type,
            )
        )
    if action == "check_collateral_allowance":
        return stack.trading_client.get_balance_allowance(asset_type="COLLATERAL")
    if action == "check_conditional_allowance":
        return [
            stack.trading_client.get_balance_allowance(asset_type="CONDITIONAL", token_id=token_id)
            for token_id in _parse_csv(env.polymarket_live_conditional_allowance_token_ids)
        ]
    if action == "update_collateral_allowance":
        return stack.trading_client.update_balance_allowance(asset_type="COLLATERAL")
    if action == "update_conditional_allowance":
        return [
            stack.trading_client.update_balance_allowance(asset_type="CONDITIONAL", token_id=token_id)
            for token_id in _parse_csv(env.polymarket_live_update_conditional_allowance_token_ids)
        ]
    if action == "create_order":
        payload = _load_json_arg(env.polymarket_live_order_json, env_name="POLYMARKET_LIVE_ORDER_JSON", action=action)
        return _model_dump(
            stack.trading_client.create_order(
                payload.get("order_args", payload),
                options=payload.get("options"),
            )
        )
    if action == "submit_order":
        payload = _load_json_arg(env.polymarket_live_order_json, env_name="POLYMARKET_LIVE_ORDER_JSON", action=action)
        if "signed_order" in payload:
            return stack.trading_client.submit_signed_order(payload)
        return stack.trading_client.create_and_submit_order(
            payload.get("order_args", payload),
            options=payload.get("options"),
            order_type=str(payload.get("order_type", context.runtime_config.trading.order_type)),
        )
    if action == "cancel_order":
        return stack.trading_client.cancel_order(
            _require(env.polymarket_live_cancel_order_id, "POLYMARKET_LIVE_CANCEL_ORDER_ID", action=action)
        )
    if action == "cancel_all_orders":
        return stack.trading_client.cancel_all_orders()
    if action == "cancel_market_orders":
        return stack.trading_client.cancel_market_orders(
            market_id=env.polymarket_live_market_id or "",
            asset_id=env.polymarket_live_asset_id or "",
        )
    if action == "redeem_positions":
        return stack.settlement_ops.redeem_positions(
            condition_id=_require(env.polymarket_live_condition_id, "POLYMARKET_LIVE_CONDITION_ID", action=action),
            index_sets=_parse_int_csv(env.polymarket_live_index_sets, env_name="POLYMARKET_LIVE_INDEX_SETS") or [1, 2],
        )
    if action == "close_negative_risk_position":
        amount_raw = env.polymarket_live_amount_raw
        if amount_raw is None:
            raise ConfigurationError(
                "POLYMARKET_LIVE_AMOUNT_RAW must be set when POLYMARKET_LIVE_ACTION=close_negative_risk_position"
            )
        return stack.settlement_ops.close_negative_risk_position(
            condition_id=_require(env.polymarket_live_condition_id, "POLYMARKET_LIVE_CONDITION_ID", action=action),
            outcome=_require(env.polymarket_live_outcome, "POLYMARKET_LIVE_OUTCOME", action=action),
            amount_raw=amount_raw,
        )
    if action == "merge_positions":
        amount_raw = env.polymarket_live_amount_raw
        if amount_raw is None:
            raise ConfigurationError("POLYMARKET_LIVE_AMOUNT_RAW must be set when POLYMARKET_LIVE_ACTION=merge_positions")
        return stack.settlement_ops.merge_positions(
            condition_id=_require(env.polymarket_live_condition_id, "POLYMARKET_LIVE_CONDITION_ID", action=action),
            partition=_parse_int_csv(env.polymarket_live_partition, env_name="POLYMARKET_LIVE_PARTITION") or [1, 2],
            amount_raw=amount_raw,
        )
    if action == "discover_weather_markets":
        return [
            _model_dump(spec)
            for spec in stack.weather_service.discover_markets()
        ]
    if action == "weather_cycle":
        return _model_dump(
            stack.weather_service.run_cycle(mode=context.env_settings.polymarket_automation_mode.strip().lower())
        )
    if action == "settlement_cycle":
        return _model_dump(stack.settlement_service.run_cycle())
    raise AssertionError(f"unsupported action: {action}")
