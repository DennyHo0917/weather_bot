from __future__ import annotations

from html import escape
from io import BytesIO
from pathlib import Path
import re
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFont

_FALLBACK_MONO_FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
_CJK_FONT_PATH_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc#7",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc#7",
    "/usr/share/fonts/opentype/noto/NotoSansMonoCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansMonoCJKsc-Regular.otf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc#2",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/opentype/noto/SourceHanMonoSC-Regular.otf",
    "/usr/share/fonts/opentype/noto/SourceHanSansSC-Regular.otf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "/usr/share/fonts/truetype/arphic/ukai.ttc",
)
_FONT_SIZE = 18
_LINE_SPACING = 8
_PADDING_X = 24
_PADDING_Y = 20
_BACKGROUND = "#f7f8fb"
_FOREGROUND = "#111827"
_BORDER = "#d1d5db"
_CJK_TEXT_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


class TelegramNotifier:
    def __init__(
        self,
        *,
        bot_token: str,
        chat_id: str | None = None,
        api_host: str = "https://api.telegram.org",
        font_path: str | None = None,
        client: httpx.Client | None = None,
        logger=None,
    ) -> None:
        self._bot_token = bot_token
        self._chat_id = chat_id.strip() if chat_id is not None and chat_id.strip() else None
        self._api_host = api_host.rstrip("/")
        self._font_path = font_path.strip() if font_path is not None and font_path.strip() else None
        self._client = client or httpx.Client(timeout=15.0)
        self._logger = logger

    def send_cycle_update(self, *, summary: str, table: str | None = None) -> None:
        chat_id = self._resolve_chat_id()
        if chat_id is None:
            return
        self._send_plain_text(chat_id, summary)
        if table:
            for chunk in self._chunk_preformatted(table):
                self._send_photo(chat_id, chunk)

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
                "text": escape(text),
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )

    def _send_photo(self, chat_id: str, text: str) -> None:
        font_path, font_index = self._resolve_image_font(text)
        image_bytes = self._render_text_image(text, font_path=font_path, font_index=font_index)
        response = self._client.post(
            f"{self._api_host}/bot{self._bot_token}/sendPhoto",
            data={"chat_id": chat_id},
            files={"photo": ("temperature-intents.png", image_bytes, "image/png")},
        )
        response.raise_for_status()
        body = response.json()
        if not body.get("ok", False):
            raise RuntimeError(f"telegram api error: {body}")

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

    def _resolve_image_font(self, text: str) -> tuple[str, int]:
        if self._font_path:
            try:
                return _parse_font_spec(self._font_path)
            except FileNotFoundError as exc:
                raise RuntimeError(
                    "telegram 图片渲染字体不存在，请检查 POLYMARKET_TELEGRAM_FONT_PATH"
                ) from exc
        if _contains_cjk(text):
            for candidate in _CJK_FONT_PATH_CANDIDATES:
                try:
                    return _parse_font_spec(candidate)
                except FileNotFoundError:
                    continue
            raise RuntimeError(
                "telegram 图片渲染缺少可用中文字体，请配置 POLYMARKET_TELEGRAM_FONT_PATH"
            )
        fallback = Path(_FALLBACK_MONO_FONT_PATH)
        if fallback.exists():
            return str(fallback), 0
        raise RuntimeError("telegram 图片渲染缺少可用字体")

    @staticmethod
    def _render_text_image(text: str, *, font_path: str, font_index: int = 0) -> bytes:
        font = ImageFont.truetype(font_path, _FONT_SIZE, index=font_index)
        lines = text.splitlines() or [""]
        probe = Image.new("RGB", (1, 1), _BACKGROUND)
        draw = ImageDraw.Draw(probe)

        max_width = 0
        line_heights: list[int] = []
        for line in lines:
            left, top, right, bottom = draw.textbbox((0, 0), line, font=font)
            max_width = max(max_width, right - left)
            line_heights.append(bottom - top)
        content_height = sum(line_heights) + (_LINE_SPACING * max(len(lines) - 1, 0))
        width = max_width + (_PADDING_X * 2)
        height = content_height + (_PADDING_Y * 2)

        image = Image.new("RGB", (max(width, 200), max(height, 80)), _BACKGROUND)
        draw = ImageDraw.Draw(image)
        y = _PADDING_Y
        for line, line_height in zip(lines, line_heights, strict=True):
            draw.text((_PADDING_X, y), line, font=font, fill=_FOREGROUND)
            y += line_height + _LINE_SPACING
        draw.rectangle((0, 0, image.width - 1, image.height - 1), outline=_BORDER, width=1)

        buffer = BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()


def _contains_cjk(text: str) -> bool:
    return _CJK_TEXT_PATTERN.search(text) is not None


def _parse_font_spec(spec: str) -> tuple[str, int]:
    raw = spec.strip()
    if not raw:
        raise FileNotFoundError("empty font path")
    path_text, sep, index_text = raw.rpartition("#")
    if sep and index_text.isdigit():
        path = Path(path_text)
        font_index = int(index_text)
    else:
        path = Path(raw)
        font_index = 0
    if not path.exists():
        raise FileNotFoundError(str(path))
    return str(path), font_index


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
        font_path=env_settings.polymarket_telegram_font_path,
        logger=logger,
    )
