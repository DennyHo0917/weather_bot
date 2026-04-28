from __future__ import annotations

import csv
import json
from pathlib import Path

from pm_path_arb.temperature.review import build_temperature_trade_review


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(record, separators=(",", ":")) for record in records) + "\n",
        encoding="utf-8",
    )


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_build_temperature_trade_review_outputs_lifecycle_and_city_summary(tmp_path) -> None:
    runtime_root = tmp_path / ".runtime"
    execution_root = runtime_root / "temperature" / "execution"

    _write_jsonl(
        execution_root / "fill_journal.jsonl",
        [
            {
                "fill_id": "fill-1",
                "order_id": "Tokyo:1:token-sell:create",
                "token_id": "token-sell",
                "side": "BUY",
                "position_id": "pos:token-sell",
                "fill_role": "entry",
                "price": "0.50",
                "size": "10",
                "created_at": "2026-04-20T01:00:00Z",
            },
            {
                "fill_id": "fill-2",
                "order_id": "pos:token-sell:exit",
                "token_id": "token-sell",
                "side": "SELL",
                "position_id": "pos:token-sell",
                "fill_role": "exit",
                "price": "0.99",
                "size": "10",
                "created_at": "2026-04-20T02:00:00Z",
            },
            {
                "fill_id": "fill-3",
                "order_id": "0x" + "a" * 64,
                "token_id": "token-redeem",
                "side": "BUY",
                "position_id": "pos:token-redeem",
                "fill_role": "entry",
                "price": "0.80",
                "size": "5",
                "created_at": "2026-04-21T01:00:00Z",
            },
            {
                "fill_id": "fill-4",
                "order_id": "Madrid:1:token-loss:create",
                "token_id": "token-loss",
                "side": "BUY",
                "position_id": "pos:token-loss",
                "fill_role": "entry",
                "price": "0.80",
                "size": "3",
                "created_at": "2026-04-22T01:00:00Z",
            },
            {
                "fill_id": "fill-5",
                "order_id": "Berlin:1:token-resolution-loss:create",
                "token_id": "token-resolution-loss",
                "side": "BUY",
                "position_id": "pos:token-resolution-loss",
                "fill_role": "entry",
                "price": "0.80",
                "size": "3",
                "created_at": "2026-04-23T01:00:00Z",
            },
            {
                "fill_id": "fill-6",
                "order_id": "0x" + "b" * 64,
                "token_id": "token-unmapped",
                "side": "BUY",
                "position_id": "pos:token-unmapped",
                "fill_role": "entry",
                "price": "0.80",
                "size": "3",
                "created_at": "2026-04-24T01:00:00Z",
            },
        ],
    )
    _write_jsonl(
        execution_root / "order_journal.jsonl",
        [
            {
                "journal_id": "order-1",
                "order_id": "Tokyo:1:token-sell:create",
                "token_id": "token-sell",
                "side": "BUY",
                "status": "filled",
                "candidate_id": "candidate-token-sell",
                "price": "0.50",
                "original_size": "10",
                "open_size": "0",
                "trigger": "fill_complete",
                "from_state": "resting",
                "to_state": "filled",
                "created_at": "2026-04-20T01:01:00Z",
            }
        ],
    )
    _write_jsonl(
        execution_root / "resolution_journal.jsonl",
        [
            {
                "journal_id": "res-1",
                "source": "official_observation",
                "token_id": "token-resolution-loss",
                "position_id": "pos:token-resolution-loss",
                "event_slug": "highest-temperature-in-berlin-on-april-23-2026",
                "city_key": "Berlin",
                "target_date": "2026-04-23",
                "outcome": "lost",
                "resolution_state": "resolved_no",
                "created_at": "2026-04-24T03:00:00Z",
            }
        ],
    )
    _write_jsonl(
        execution_root / "performance_journal.jsonl",
        [
            {
                "snapshot_id": "portfolio-1",
                "generated_at": "2026-04-25T01:00:00Z",
                "current_positions": [
                    {
                        "token_id": "token-performance-only",
                        "event_slug": "highest-temperature-in-rome-on-april-25-2026",
                        "title": "Will the highest temperature in Rome be 20C?",
                        "size": "2",
                        "cur_price": "0.40",
                    }
                ],
                "closed_positions": [],
            }
        ],
    )
    (runtime_root / "redemption_ledger.json").write_text(
        json.dumps(
            {
                "redeem-1": {
                    "action_type": "REDEEM",
                    "status": "SUCCEEDED",
                    "asset": "token-redeem",
                    "event_slug": "highest-temperature-in-paris-on-april-21-2026",
                    "created_at": "2026-04-22T01:00:00Z",
                }
            }
        ),
        encoding="utf-8",
    )

    result = build_temperature_trade_review(runtime_root=runtime_root)

    assert result["position_count"] == 6
    assert result["mapped_position_count"] == 5
    assert result["unmapped_position_count"] == 1

    output_dir = runtime_root / "temperature" / "review"
    lifecycle = {row["token_id"]: row for row in _read_csv(output_dir / "position_lifecycle.csv")}
    assert lifecycle["token-sell"]["final_outcome"] == "won"
    assert lifecycle["token-sell"]["win_evidence"] == "sell_at_or_above_threshold"
    assert lifecycle["token-sell"]["lifecycle_status"] == "terminal_won"
    assert lifecycle["token-sell"]["terminal_evidence_source"] == "fill_journal"
    assert lifecycle["token-redeem"]["city"] == "Paris"
    assert lifecycle["token-redeem"]["final_outcome"] == "won"
    assert lifecycle["token-loss"]["final_outcome"] == "lost_by_policy"
    assert lifecycle["token-loss"]["lifecycle_status"] == "policy_loss_unresolved"
    assert lifecycle["token-loss"]["terminal_evidence_source"] == "policy"
    assert lifecycle["token-resolution-loss"]["final_outcome"] == "lost"
    assert lifecycle["token-resolution-loss"]["terminal_evidence_source"] == "resolution_journal"
    assert lifecycle["token-performance-only"]["data_quality_flags"] == (
        "missing_buy_fill|no_fill_record|no_win_evidence_marked_loss"
    )

    city_summary = {row["city"]: row for row in _read_csv(output_dir / "city_summary.csv")}
    assert city_summary["Tokyo"]["win_rate"] == "100.00"
    assert city_summary["Paris"]["redeem_wins"] == "1"
    assert city_summary["Madrid"]["losses"] == "1"
    assert city_summary["Berlin"]["losses"] == "1"
    assert city_summary["Rome"]["no_fill_record_count"] == "1"

    unmapped = _read_csv(output_dir / "unmapped_tokens.csv")
    assert [row["token_id"] for row in unmapped] == ["token-unmapped"]

    events = _read_csv(output_dir / "lifecycle_events.csv")
    event_keys = {(row["token_id"], row["event_type"], row["source"]) for row in events}
    assert ("token-sell", "order_transition", "order_journal") in event_keys
    assert ("token-sell", "entry_fill", "fill_journal") in event_keys
    assert ("token-sell", "exit_fill", "fill_journal") in event_keys
    assert ("token-sell", "final_outcome", "fill_journal") in event_keys
    assert ("token-redeem", "redeem_succeeded", "redemption_ledger") in event_keys
    assert ("token-resolution-loss", "resolution:lost", "resolution_journal") in event_keys
    token_sell_final = next(
        row for row in events if row["token_id"] == "token-sell" and row["event_type"] == "final_outcome"
    )
    assert token_sell_final["final_outcome"] == "won"
    assert token_sell_final["final_reason"] == "sell_at_or_above_threshold"
