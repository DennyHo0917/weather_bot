from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.infra.notify.telegram import build_env_telegram_notifier
from pm_path_arb.infra.polymarket.data_api import PolymarketDataApiClientAdapter

_ADDRESS_PATTERN = re.compile(r"^0x[a-fA-F0-9]{40}$")


@dataclass(slots=True)
class PolymarketUserTradeWatchConfig:
    target_address: str
    poll_interval_seconds: float
    trades_limit: int
    state_path: Path


@dataclass(slots=True)
class UserTradeWatchState:
    latest_timestamp: int | None = None
    latest_trade_keys: tuple[str, ...] = ()


def load_user_trade_watch_state(path: Path, *, logger=None) -> tuple[UserTradeWatchState, bool]:
    if not path.exists():
        return UserTradeWatchState(), False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        if logger is not None:
            logger.warning("user trade watch 状态文件读取失败，将重建基线：%s", exc)
        return UserTradeWatchState(), False
    if not isinstance(payload, dict):
        if logger is not None:
            logger.warning("user trade watch 状态文件格式错误，将重建基线")
        return UserTradeWatchState(), False
    latest_timestamp = payload.get("latest_timestamp")
    latest_trade_keys = payload.get("latest_trade_keys")
    if latest_timestamp is not None and not isinstance(latest_timestamp, int):
        latest_timestamp = None
    if not isinstance(latest_trade_keys, list):
        latest_trade_keys = []
    normalized_keys = tuple(str(item) for item in latest_trade_keys if str(item).strip())
    return (
        UserTradeWatchState(
            latest_timestamp=latest_timestamp,
            latest_trade_keys=normalized_keys,
        ),
        True,
    )


def save_user_trade_watch_state(path: Path, state: UserTradeWatchState) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "latest_timestamp": state.latest_timestamp,
        "latest_trade_keys": list(state.latest_trade_keys),
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def build_watch_state_from_trades(trades: list[dict[str, Any]]) -> UserTradeWatchState:
    latest_timestamp: int | None = None
    latest_trade_keys: set[str] = set()
    for trade in trades:
        timestamp = _trade_timestamp(trade)
        if timestamp is None:
            continue
        trade_key = _trade_key(trade)
        if latest_timestamp is None or timestamp > latest_timestamp:
            latest_timestamp = timestamp
            latest_trade_keys = {trade_key}
            continue
        if timestamp == latest_timestamp:
            latest_trade_keys.add(trade_key)
    if latest_timestamp is None:
        return UserTradeWatchState()
    return UserTradeWatchState(
        latest_timestamp=latest_timestamp,
        latest_trade_keys=tuple(sorted(latest_trade_keys)),
    )


def advance_watch_state(
    current_state: UserTradeWatchState,
    trades: list[dict[str, Any]],
) -> UserTradeWatchState:
    observed_state = build_watch_state_from_trades(trades)
    if observed_state.latest_timestamp is None:
        return current_state
    if current_state.latest_timestamp is None:
        return observed_state
    if observed_state.latest_timestamp > current_state.latest_timestamp:
        return observed_state
    if observed_state.latest_timestamp < current_state.latest_timestamp:
        return current_state
    merged_keys = set(current_state.latest_trade_keys)
    merged_keys.update(observed_state.latest_trade_keys)
    return UserTradeWatchState(
        latest_timestamp=current_state.latest_timestamp,
        latest_trade_keys=tuple(sorted(merged_keys)),
    )


def select_new_trades(
    trades: list[dict[str, Any]],
    state: UserTradeWatchState,
) -> list[dict[str, Any]]:
    if state.latest_timestamp is None:
        return []
    latest_trade_keys = set(state.latest_trade_keys)
    fresh: list[dict[str, Any]] = []
    for trade in trades:
        timestamp = _trade_timestamp(trade)
        if timestamp is None:
            continue
        trade_key = _trade_key(trade)
        if timestamp > state.latest_timestamp:
            fresh.append(trade)
            continue
        if timestamp == state.latest_timestamp and trade_key not in latest_trade_keys:
            fresh.append(trade)
    return sorted(
        fresh,
        key=lambda trade: ((_trade_timestamp(trade) or 0), _trade_key(trade)),
    )


def format_trade_notification(*, target_address: str, trade: dict[str, Any]) -> str:
    trader_name = _trade_trader_name(trade, target_address)
    event_text = _format_event_text(trade)
    bucket_text = _format_bucket_text(trade)
    shares_text = _format_shares(trade.get("size"))
    return "\n".join(
        [
            f"监控到 {trader_name} 新买入成交",
            f"事件：{event_text}",
            f"Bucket：{bucket_text}",
            f"买入份额：{shares_text} shares",
        ]
    )


class PolymarketUserTradeWatchService:
    def __init__(
        self,
        *,
        config: PolymarketUserTradeWatchConfig,
        data_api_client: PolymarketDataApiClientAdapter,
        telegram_notifier,
        logger=None,
        state: UserTradeWatchState | None = None,
        hydrated: bool = False,
    ) -> None:
        self._config = config
        self._data_api_client = data_api_client
        self._telegram_notifier = telegram_notifier
        self._logger = logger
        self._state = state or UserTradeWatchState()
        self._hydrated = hydrated
        self._stop_requested = False
        self._stop_reason: str | None = None

    def request_stop(self, reason: str) -> None:
        self._stop_requested = True
        self._stop_reason = reason
        if self._logger is not None:
            self._logger.info("user trade watch 收到停止请求：%s", reason)

    def poll_once(self) -> int:
        trades = self._data_api_client.get_trades(
            user=self._config.target_address,
            side="BUY",
            limit=self._config.trades_limit,
        )
        original_state = self._state
        if not self._hydrated:
            self._state = advance_watch_state(self._state, trades)
            self._hydrated = True
            save_user_trade_watch_state(self._config.state_path, self._state)
            if self._logger is not None:
                self._logger.info(
                    "user trade watch 已建立启动基线：address=%s latest_timestamp=%s observed=%s",
                    self._config.target_address,
                    self._state.latest_timestamp,
                    len(trades),
                )
            return 0

        fresh = select_new_trades(trades, self._state)
        for trade in fresh:
            summary = format_trade_notification(
                target_address=self._config.target_address,
                trade=trade,
            )
            self._telegram_notifier.send_cycle_update(summary=summary)
        self._state = advance_watch_state(self._state, trades)
        if self._state != original_state or fresh:
            save_user_trade_watch_state(self._config.state_path, self._state)
        if fresh and self._logger is not None:
            self._logger.info(
                "user trade watch 检测到新买入成交：address=%s count=%s",
                self._config.target_address,
                len(fresh),
            )
        return len(fresh)

    def run_forever(self) -> None:
        if self._logger is not None:
            self._logger.info(
                "user trade watch 启动：address=%s poll_interval=%.3fs limit=%s",
                self._config.target_address,
                self._config.poll_interval_seconds,
                self._config.trades_limit,
            )
        while not self._stop_requested:
            try:
                self.poll_once()
            except Exception as exc:  # pragma: no cover - network dependent
                if self._logger is not None:
                    self._logger.warning("user trade watch 轮询失败：%s", exc)
            if self._stop_requested:
                break
            time.sleep(self._config.poll_interval_seconds)
        if self._logger is not None:
            self._logger.info(
                "user trade watch 已停止：address=%s reason=%s",
                self._config.target_address,
                self._stop_reason or "normal-exit",
            )


def build_env_polymarket_user_trade_watch(
    env_settings,
    *,
    logger=None,
) -> PolymarketUserTradeWatchService:
    target_address = (env_settings.polymarket_user_watch_address or "").strip()
    if not target_address:
        raise ConfigurationError("POLYMARKET_USER_WATCH_ADDRESS is required")
    if _ADDRESS_PATTERN.match(target_address) is None:
        raise ConfigurationError(
            "POLYMARKET_USER_WATCH_ADDRESS must be a 0x-prefixed 40-hex address"
        )
    poll_interval = float(env_settings.polymarket_user_watch_poll_interval_seconds)
    if poll_interval <= 0:
        raise ConfigurationError("POLYMARKET_USER_WATCH_POLL_INTERVAL_SECONDS must be > 0")
    trades_limit = int(env_settings.polymarket_user_watch_trades_limit)
    if trades_limit <= 0:
        raise ConfigurationError("POLYMARKET_USER_WATCH_TRADES_LIMIT must be > 0")

    notifier = build_env_telegram_notifier(env_settings, logger=logger)
    if notifier is None:
        raise ConfigurationError(
            "Telegram notifier is required; enable POLYMARKET_TELEGRAM_* settings first"
        )

    state_path = env_settings.polymarket_user_watch_state_path
    if state_path is None:
        raise ConfigurationError("POLYMARKET_USER_WATCH_STATE_JSON must not be empty")

    state, hydrated = load_user_trade_watch_state(state_path, logger=logger)
    data_api_client = PolymarketDataApiClientAdapter(env_settings.polymarket_data_api_host)
    config = PolymarketUserTradeWatchConfig(
        target_address=target_address,
        poll_interval_seconds=poll_interval,
        trades_limit=trades_limit,
        state_path=state_path,
    )
    return PolymarketUserTradeWatchService(
        config=config,
        data_api_client=data_api_client,
        telegram_notifier=notifier,
        logger=logger,
        state=state,
        hydrated=hydrated,
    )


def _format_event_text(trade: dict[str, Any]) -> str:
    event_slug = str(trade.get("eventSlug") or "").strip()
    if event_slug:
        return event_slug.replace("-", " ")
    title = str(trade.get("title") or "").strip()
    if title:
        return title
    slug = str(trade.get("slug") or "").strip()
    if slug:
        return slug.replace("-", " ")
    return "未知事件"


def _format_bucket_text(trade: dict[str, Any]) -> str:
    title = str(trade.get("title") or "").strip()
    if not title:
        title = str(trade.get("slug") or "").strip() or "未知 bucket"
    outcome = str(trade.get("outcome") or "").strip()
    if outcome:
        return f"{title}（{outcome}）"
    return title


def _format_shares(value: Any) -> str:
    raw = str(value).strip()
    if not raw:
        return "0"
    if "." in raw:
        raw = raw.rstrip("0").rstrip(".")
    return raw or "0"


def _trade_trader_name(trade: dict[str, Any], target_address: str) -> str:
    for key in ("name", "pseudonym"):
        value = str(trade.get(key) or "").strip()
        if value:
            return value
    return _short_address(target_address)


def _trade_timestamp(trade: dict[str, Any]) -> int | None:
    value = trade.get("timestamp")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _trade_key(trade: dict[str, Any]) -> str:
    parts = (
        str(trade.get("transactionHash") or ""),
        str(trade.get("timestamp") or ""),
        str(trade.get("asset") or ""),
        str(trade.get("side") or ""),
        str(trade.get("size") or ""),
        str(trade.get("price") or ""),
    )
    return "|".join(parts)


def _short_address(address: str) -> str:
    if len(address) < 10:
        return address
    return f"{address[:6]}...{address[-4:]}"
