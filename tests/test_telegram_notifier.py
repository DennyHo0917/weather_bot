from __future__ import annotations

import json

import httpx

from pm_path_arb.infra.notify.telegram import TelegramNotifier, build_env_telegram_notifier


def test_telegram_notifier_resolves_chat_id_and_sends_summary_and_table() -> None:
    requests: list[tuple[str, dict]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        requests.append((str(request.url), body))
        if request.url.path.endswith("/getUpdates"):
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
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 99}})

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    notifier = TelegramNotifier(
        bot_token="token",
        client=client,
    )

    notifier.send_cycle_update(
        summary="第 1 轮完成：NO 下单 2 条",
        table="本轮下单意图：\n| 市场 | 价格 |",
    )

    assert requests[0][0].endswith("/getUpdates")
    assert requests[1][0].endswith("/sendMessage")
    assert requests[1][1]["chat_id"] == "123456"
    assert requests[1][1]["text"] == "第 1 轮完成：NO 下单 2 条"
    assert requests[2][0].endswith("/sendMessage")
    assert requests[2][1]["parse_mode"] == "HTML"
    assert "<pre>" in requests[2][1]["text"]


def test_build_env_telegram_notifier_returns_none_when_disabled() -> None:
    class _Settings:
        polymarket_telegram_enabled = False
        polymarket_telegram_bot_token = None
        polymarket_telegram_chat_id = None
        polymarket_telegram_api_host = "https://api.telegram.org"

    assert build_env_telegram_notifier(_Settings()) is None
