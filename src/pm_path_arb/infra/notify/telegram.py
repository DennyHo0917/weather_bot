from __future__ import annotations

from html import escape
from typing import Any

import httpx


class TelegramNotifier:
    def __init__(
        self,
        *,
        bot_token: str,
        chat_id: str | None = None,
        api_host: str = "https://api.telegram.org",
        client: httpx.Client | None = None,
        logger=None,
    ) -> None:
        self._bot_token = bot_token
        self._chat_id = chat_id.strip() if chat_id is not None and chat_id.strip() else None
        self._api_host = api_host.rstrip("/")
        self._client = client or httpx.Client(timeout=15.0)
        self._logger = logger

    def send_cycle_update(self, *, summary: str, table: str | None = None) -> None:
        chat_id = self._resolve_chat_id()
        if chat_id is None:
            return
        self._send_plain_text(chat_id, summary)
        if table:
            for chunk in self._chunk_preformatted(table):
                self._send_html(chat_id, f"<pre>{escape(chunk)}</pre>")

    def _resolve_chat_id(self) -> str | None:
        if self._chat_id:
            return self._chat_id
        try:
            payload = self._request("getUpdates")
        except Exception as exc:  # pragma: no cover - network dependent
            if self._logger is not None:
                self._logger.warning("telegram chat id 自动发现失败：%s", exc)
            return None
        updates = payload.get("result")
        if not isinstance(updates, list):
            return None
        for update in reversed(updates):
            chat_id = self._extract_chat_id(update)
            if chat_id is not None:
                self._chat_id = chat_id
                return chat_id
        if self._logger is not None:
            self._logger.warning("telegram 未找到可用 chat_id，请先给机器人发送一条消息")
        return None

    def _send_plain_text(self, chat_id: str, text: str) -> None:
        self._request(
            "sendMessage",
            payload={
                "chat_id": chat_id,
                "text": text,
                "disable_web_page_preview": True,
            },
        )

    def _send_html(self, chat_id: str, html_text: str) -> None:
        self._request(
            "sendMessage",
            payload={
                "chat_id": chat_id,
                "text": html_text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )

    def _request(self, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self._client.post(
            f"{self._api_host}/bot{self._bot_token}/{method}",
            json=payload or {},
        )
        response.raise_for_status()
        body = response.json()
        if not body.get("ok", False):
            raise RuntimeError(f"telegram api error: {body}")
        return body

    @staticmethod
    def _extract_chat_id(update: dict[str, Any]) -> str | None:
        for key in ("message", "edited_message", "channel_post", "edited_channel_post", "my_chat_member"):
            node = update.get(key)
            if not isinstance(node, dict):
                continue
            chat = node.get("chat")
            if isinstance(chat, dict) and chat.get("id") is not None:
                return str(chat["id"])
        return None

    @staticmethod
    def _chunk_preformatted(text: str, *, max_length: int = 3800) -> list[str]:
        if len(text) <= max_length:
            return [text]
        chunks: list[str] = []
        current: list[str] = []
        current_length = 0
        for line in text.splitlines():
            addition = len(line) + (1 if current else 0)
            if current and current_length + addition > max_length:
                chunks.append("\n".join(current))
                current = [line]
                current_length = len(line)
                continue
            current.append(line)
            current_length += addition
        if current:
            chunks.append("\n".join(current))
        return chunks


def build_env_telegram_notifier(env_settings, *, logger=None) -> TelegramNotifier | None:
    if not env_settings.polymarket_telegram_enabled:
        return None
    token_secret = env_settings.polymarket_telegram_bot_token
    if token_secret is None:
        if logger is not None:
            logger.warning("telegram 已启用，但未配置 POLYMARKET_TELEGRAM_BOT_TOKEN")
        return None
    token = token_secret.get_secret_value().strip()
    if not token:
        if logger is not None:
            logger.warning("telegram 已启用，但 BOT TOKEN 为空")
        return None
    return TelegramNotifier(
        bot_token=token,
        chat_id=env_settings.polymarket_telegram_chat_id,
        api_host=env_settings.polymarket_telegram_api_host,
        logger=logger,
    )
