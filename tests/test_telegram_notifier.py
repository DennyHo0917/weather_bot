from __future__ import annotations

import json
from pathlib import Path

import httpx

from pm_path_arb.infra.notify.telegram import TelegramNotifier, build_env_telegram_notifier


def test_telegram_notifier_resolves_chat_id_and_sends_summary_and_table() -> None:
    requests: list[tuple[str, str, bytes]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getUpdates"):
            body = json.loads(request.content.decode("utf-8")) if request.content else {}
            requests.append((str(request.url), request.headers.get("content-type", ""), request.content))
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [
                        {
                            "update_id": 1,
                            "message": {
                                "message_id": 1,
                                "chat": {"id": 123456},
                                "text": "/start",
                            },
                        }
                    ],
                },
            )
        requests.append((str(request.url), request.headers.get("content-type", ""), request.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 99}})

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    notifier = TelegramNotifier(
        bot_token="token",
        client=client,
        font_path="/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    )

    notifier.send_cycle_update(
        summary="第 1 轮完成：NO 下单 2 条",
        table="Intent table:\n| Market | Price |",
    )

    assert requests[0][0].endswith("/getUpdates")
    assert requests[1][0].endswith("/sendMessage")
    message_body = json.loads(requests[1][2].decode("utf-8"))
    assert message_body["chat_id"] == "123456"
    assert message_body["text"] == "第 1 轮完成：NO 下单 2 条"
    assert requests[2][0].endswith("/sendPhoto")
    assert "multipart/form-data" in requests[2][1]
    assert b"temperature-intents.png" in requests[2][2]


def test_telegram_notifier_requires_image_font_when_cjk_text_is_present() -> None:
    requests: list[tuple[str, str, bytes]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests.append((str(request.url), request.headers.get("content-type", ""), request.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 99}})

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    notifier = TelegramNotifier(
        bot_token="token",
        chat_id="123456",
        client=client,
        font_path=str(Path("/missing/cjk-font.ttf")),
    )

    try:
        notifier.send_cycle_update(
            summary="第 1 轮完成：NO 下单 2 条",
            table="本轮下单意图：\n| 市场名称 | 价格 |",
        )
    except RuntimeError as exc:
        assert "POLYMARKET_TELEGRAM_FONT_PATH" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected RuntimeError when CJK font is unavailable")

    assert requests[0][0].endswith("/sendMessage")
    summary_body = json.loads(requests[0][2].decode("utf-8"))
    assert summary_body["parse_mode"] == "HTML"
    assert summary_body["text"] == "第 1 轮完成：NO 下单 2 条"
    assert len(requests) == 1


def test_build_env_telegram_notifier_returns_none_when_disabled() -> None:
    class _Settings:
        polymarket_telegram_enabled = False
        polymarket_telegram_bot_token = None
        polymarket_telegram_chat_id = None
        polymarket_telegram_api_host = "https://api.telegram.org"
        polymarket_telegram_font_path = None

    assert build_env_telegram_notifier(_Settings()) is None
