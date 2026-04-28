from __future__ import annotations

import csv
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


_CITY_SLUG_PATTERN = re.compile(
    r"(?:highest|lowest)-temperature-in-(?P<city>.+?)-on-",
    re.IGNORECASE,
)
_DATE_SLUG_PATTERN = re.compile(r"-on-(?P<month>[a-z]+)-(?P<day>\d{1,2})-(?P<year>\d{4})", re.IGNORECASE)
_HEX_ORDER_ID_PATTERN = re.compile(r"^0x[a-fA-F0-9]{64}$")
_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        payload = json.loads(line)
        if isinstance(payload, dict):
            records.append(payload)
    return records


def _read_json_mapping_values(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    values = payload.values() if isinstance(payload, dict) else payload
    if not isinstance(values, list) and not hasattr(values, "__iter__"):
        return []
    return [item for item in values if isinstance(item, dict)]


def _decimal_or_zero(value: Any) -> Decimal:
    parsed = _decimal_or_none(value)
    return parsed if parsed is not None else Decimal("0")


def _decimal_or_none(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _date_or_none(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _normalize_city(value: Any) -> str | None:
    if value in (None, ""):
        return None
    normalized = " ".join(str(value).replace("-", " ").split())
    if not normalized:
        return None
    if normalized.casefold() == "nyc":
        return "NYC"
    return normalized.title()


def _city_from_slug(slug: Any) -> str | None:
    if not slug:
        return None
    match = _CITY_SLUG_PATTERN.search(str(slug))
    if match is None:
        return None
    return _normalize_city(match.group("city"))


def _target_date_from_slug(slug: Any) -> str | None:
    if not slug:
        return None
    match = _DATE_SLUG_PATTERN.search(str(slug))
    if match is None:
        return None
    month = _MONTHS.get(match.group("month").casefold())
    if month is None:
        return None
    try:
        return date(int(match.group("year")), month, int(match.group("day"))).isoformat()
    except ValueError:
        return None


def _sorted_join(values: set[str]) -> str:
    return "|".join(sorted(value for value in values if value))


def _decimal_text(value: Decimal | None) -> str:
    return "" if value is None else format(value, "f")


def _compact_json(value: dict[str, Any]) -> str:
    compacted = {
        key: item
        for key, item in value.items()
        if item not in (None, "", [], {}, ())
    }
    if not compacted:
        return ""
    return json.dumps(compacted, sort_keys=True, separators=(",", ":"), default=str)


_POSITION_LIFECYCLE_FIELDS = [
    "token_id",
    "position_ids",
    "city",
    "city_source",
    "event_slug",
    "event_slug_source",
    "target_date",
    "target_date_source",
    "title",
    "title_source",
    "first_seen_at",
    "last_seen_at",
    "first_entry_at",
    "last_exit_at",
    "fill_count",
    "entry_fill_count",
    "exit_fill_count",
    "order_ids",
    "candidate_ids",
    "entry_sources",
    "buy_size",
    "buy_cost",
    "avg_buy_price",
    "sell_size",
    "sell_proceeds",
    "avg_sell_price",
    "max_sell_price",
    "remaining_size_from_fills",
    "net_cash_from_fills",
    "latest_performance_bucket",
    "latest_performance_generated_at",
    "latest_portfolio_size",
    "latest_realized_pnl",
    "latest_cash_pnl",
    "latest_cur_price",
    "resolution_outcomes",
    "resolution_states",
    "redeem_statuses",
    "win_evidence",
    "loss_evidence",
    "final_outcome",
    "final_reason",
    "lifecycle_status",
    "terminal_evidence",
    "terminal_evidence_source",
    "terminal_evidence_at",
    "data_sources",
    "data_quality_flags",
]

_CITY_SUMMARY_FIELDS = [
    "city",
    "win_rate",
    "wins",
    "losses",
    "unknown",
    "position_count",
    "no_fill_record_count",
    "sell_threshold_wins",
    "redeem_wins",
    "resolution_wins",
]

_MARKET_MAP_FIELDS = [
    "token_id",
    "city",
    "city_source",
    "event_slug",
    "event_slug_source",
    "target_date",
    "target_date_source",
    "title",
    "title_source",
    "data_sources",
    "data_quality_flags",
]

_LIFECYCLE_EVENT_FIELDS = [
    "token_id",
    "position_id",
    "event_time",
    "event_type",
    "source",
    "city",
    "target_date",
    "event_slug",
    "title",
    "order_id",
    "side",
    "price",
    "size",
    "fill_role",
    "order_status",
    "resolution_outcome",
    "resolution_state",
    "redeem_status",
    "final_outcome",
    "final_reason",
    "details",
]


@dataclass
class _TokenReviewBuilder:
    token_id: str
    position_ids: set[str] = field(default_factory=set)
    order_ids: set[str] = field(default_factory=set)
    candidate_ids: set[str] = field(default_factory=set)
    entry_sources: set[str] = field(default_factory=set)
    city_candidates: list[tuple[int, str, str]] = field(default_factory=list)
    event_slug_candidates: list[tuple[int, str, str]] = field(default_factory=list)
    target_date_candidates: list[tuple[int, str, str]] = field(default_factory=list)
    title_candidates: list[tuple[int, str, str]] = field(default_factory=list)
    first_seen_at: str | None = None
    last_seen_at: str | None = None
    first_entry_at: str | None = None
    last_exit_at: str | None = None
    fill_count: int = 0
    entry_fill_count: int = 0
    exit_fill_count: int = 0
    buy_size: Decimal = Decimal("0")
    buy_cost: Decimal = Decimal("0")
    sell_size: Decimal = Decimal("0")
    sell_proceeds: Decimal = Decimal("0")
    max_sell_price: Decimal | None = None
    latest_performance_bucket: str | None = None
    latest_performance_generated_at: str | None = None
    latest_realized_pnl: Decimal | None = None
    latest_cash_pnl: Decimal | None = None
    latest_cur_price: Decimal | None = None
    latest_portfolio_size: Decimal | None = None
    redeem_statuses: set[str] = field(default_factory=set)
    resolution_outcomes: set[str] = field(default_factory=set)
    resolution_states: set[str] = field(default_factory=set)
    win_evidence: set[str] = field(default_factory=set)
    loss_evidence: set[str] = field(default_factory=set)
    win_evidence_events: list[tuple[str, str, str]] = field(default_factory=list)
    loss_evidence_events: list[tuple[str, str, str]] = field(default_factory=list)
    data_sources: set[str] = field(default_factory=set)
    data_quality_flags: set[str] = field(default_factory=set)

    def touch(self, timestamp: Any) -> None:
        if timestamp in (None, ""):
            return
        text = str(timestamp)
        self.first_seen_at = text if self.first_seen_at is None or text < self.first_seen_at else self.first_seen_at
        self.last_seen_at = text if self.last_seen_at is None or text > self.last_seen_at else self.last_seen_at

    def add_city(self, value: Any, *, source: str, priority: int) -> None:
        city = _normalize_city(value)
        if city is not None:
            self.city_candidates.append((priority, source, city))

    def add_event_slug(self, value: Any, *, source: str, priority: int) -> None:
        if value in (None, ""):
            return
        slug = str(value).strip()
        if not slug:
            return
        self.event_slug_candidates.append((priority, source, slug))
        self.add_city(_city_from_slug(slug), source=source, priority=priority)
        self.add_target_date(_target_date_from_slug(slug), source=source, priority=priority)

    def add_target_date(self, value: Any, *, source: str, priority: int) -> None:
        target_date = _date_or_none(value)
        if target_date is not None:
            self.target_date_candidates.append((priority, source, target_date))

    def add_title(self, value: Any, *, source: str, priority: int) -> None:
        if value in (None, ""):
            return
        title = str(value).strip()
        if title:
            self.title_candidates.append((priority, source, title))

    def add_win_evidence(self, evidence: str, *, source: str, timestamp: Any) -> None:
        self.win_evidence.add(evidence)
        self.win_evidence_events.append((evidence, source, "" if timestamp in (None, "") else str(timestamp)))

    def add_loss_evidence(self, evidence: str, *, source: str, timestamp: Any) -> None:
        self.loss_evidence.add(evidence)
        self.loss_evidence_events.append((evidence, source, "" if timestamp in (None, "") else str(timestamp)))

    @staticmethod
    def _select_candidate(candidates: list[tuple[int, str, str]]) -> tuple[str | None, str]:
        if not candidates:
            return None, ""
        selected = sorted(candidates, key=lambda item: (item[0], item[1], item[2]))[0]
        sources = sorted({source for _, source, value in candidates if value == selected[2]})
        return selected[2], "|".join(sources)

    @staticmethod
    def _select_evidence_event(
        events: list[tuple[str, str, str]],
        evidence: set[str],
    ) -> tuple[str, str, str]:
        filtered = [event for event in events if event[0] in evidence]
        if not filtered:
            return "", "", ""
        evidence_name, source, timestamp = sorted(
            filtered,
            key=lambda event: (event[2] or "9999", event[1], event[0]),
        )[0]
        return evidence_name, source, timestamp

    def to_row(self, *, unresolved_policy: str) -> dict[str, Any]:
        city, city_source = self._select_candidate(self.city_candidates)
        event_slug, event_slug_source = self._select_candidate(self.event_slug_candidates)
        target_date, target_date_source = self._select_candidate(self.target_date_candidates)
        title, title_source = self._select_candidate(self.title_candidates)

        if self.fill_count == 0:
            self.data_quality_flags.add("no_fill_record")
        if city is None:
            self.data_quality_flags.add("missing_city")
        if self.buy_size <= 0:
            self.data_quality_flags.add("missing_buy_fill")
        if self.sell_size > self.buy_size and self.buy_size > 0:
            self.data_quality_flags.add("sell_size_exceeds_buy_size")
        if self.win_evidence and self.loss_evidence:
            self.data_quality_flags.add("conflicting_win_loss_evidence")

        if self.win_evidence:
            final_outcome = "won"
            final_reason = _sorted_join(self.win_evidence)
            lifecycle_status = "terminal_won"
            terminal_evidence, terminal_source, terminal_at = self._select_evidence_event(
                self.win_evidence_events,
                self.win_evidence,
            )
        elif "resolution_lost" in self.loss_evidence:
            final_outcome = "lost"
            final_reason = "resolution_lost"
            lifecycle_status = "terminal_lost"
            terminal_evidence, terminal_source, terminal_at = self._select_evidence_event(
                self.loss_evidence_events,
                {"resolution_lost"},
            )
        elif unresolved_policy == "loss":
            final_outcome = "lost_by_policy"
            final_reason = "no_win_evidence"
            lifecycle_status = "policy_loss_unresolved"
            terminal_evidence = "no_win_evidence"
            terminal_source = "policy"
            terminal_at = self.last_seen_at or ""
            self.data_quality_flags.add("no_win_evidence_marked_loss")
        else:
            final_outcome = "unknown"
            final_reason = "no_win_evidence"
            lifecycle_status = "unknown_unresolved"
            terminal_evidence = ""
            terminal_source = ""
            terminal_at = ""
            self.data_quality_flags.add("unresolved_outcome")
        if self.win_evidence and self.loss_evidence:
            lifecycle_status = f"{lifecycle_status}_conflicted"

        remaining_size_from_fills = self.buy_size - self.sell_size
        avg_buy_price = self.buy_cost / self.buy_size if self.buy_size > 0 else None
        avg_sell_price = self.sell_proceeds / self.sell_size if self.sell_size > 0 else None
        net_cash_from_fills = self.sell_proceeds - self.buy_cost

        return {
            "token_id": self.token_id,
            "position_ids": _sorted_join(self.position_ids),
            "city": city or "",
            "city_source": city_source,
            "event_slug": event_slug or "",
            "event_slug_source": event_slug_source,
            "target_date": target_date or "",
            "target_date_source": target_date_source,
            "title": title or "",
            "title_source": title_source,
            "first_seen_at": self.first_seen_at or "",
            "last_seen_at": self.last_seen_at or "",
            "first_entry_at": self.first_entry_at or "",
            "last_exit_at": self.last_exit_at or "",
            "fill_count": self.fill_count,
            "entry_fill_count": self.entry_fill_count,
            "exit_fill_count": self.exit_fill_count,
            "order_ids": _sorted_join(self.order_ids),
            "candidate_ids": _sorted_join(self.candidate_ids),
            "entry_sources": _sorted_join(self.entry_sources),
            "buy_size": _decimal_text(self.buy_size),
            "buy_cost": _decimal_text(self.buy_cost),
            "avg_buy_price": _decimal_text(avg_buy_price),
            "sell_size": _decimal_text(self.sell_size),
            "sell_proceeds": _decimal_text(self.sell_proceeds),
            "avg_sell_price": _decimal_text(avg_sell_price),
            "max_sell_price": _decimal_text(self.max_sell_price),
            "remaining_size_from_fills": _decimal_text(remaining_size_from_fills),
            "net_cash_from_fills": _decimal_text(net_cash_from_fills),
            "latest_performance_bucket": self.latest_performance_bucket or "",
            "latest_performance_generated_at": self.latest_performance_generated_at or "",
            "latest_portfolio_size": _decimal_text(self.latest_portfolio_size),
            "latest_realized_pnl": _decimal_text(self.latest_realized_pnl),
            "latest_cash_pnl": _decimal_text(self.latest_cash_pnl),
            "latest_cur_price": _decimal_text(self.latest_cur_price),
            "resolution_outcomes": _sorted_join(self.resolution_outcomes),
            "resolution_states": _sorted_join(self.resolution_states),
            "redeem_statuses": _sorted_join(self.redeem_statuses),
            "win_evidence": _sorted_join(self.win_evidence),
            "loss_evidence": _sorted_join(self.loss_evidence),
            "final_outcome": final_outcome,
            "final_reason": final_reason,
            "lifecycle_status": lifecycle_status,
            "terminal_evidence": terminal_evidence,
            "terminal_evidence_source": terminal_source,
            "terminal_evidence_at": terminal_at,
            "data_sources": _sorted_join(self.data_sources),
            "data_quality_flags": _sorted_join(self.data_quality_flags),
        }


@dataclass(frozen=True)
class TemperatureReviewPaths:
    runtime_root: Path
    output_dir: Path

    @property
    def temperature_root(self) -> Path:
        return self.runtime_root / "temperature"

    @property
    def execution_root(self) -> Path:
        return self.temperature_root / "execution"

    @property
    def fill_journal(self) -> Path:
        return self.execution_root / "fill_journal.jsonl"

    @property
    def order_journal(self) -> Path:
        return self.execution_root / "order_journal.jsonl"

    @property
    def resolution_journal(self) -> Path:
        return self.execution_root / "resolution_journal.jsonl"

    @property
    def performance_journal(self) -> Path:
        return self.execution_root / "performance_journal.jsonl"

    @property
    def decision_log(self) -> Path:
        return self.temperature_root / "decision_log.jsonl"

    @property
    def redemption_ledger(self) -> Path:
        return self.runtime_root / "redemption_ledger.json"


def build_temperature_trade_review(
    *,
    runtime_root: str | Path = ".runtime",
    output_dir: str | Path | None = None,
    sell_win_price: Decimal = Decimal("0.99"),
    unresolved_policy: str = "loss",
) -> dict[str, Any]:
    if unresolved_policy not in {"loss", "unknown"}:
        raise ValueError("unresolved_policy must be 'loss' or 'unknown'")

    runtime_path = Path(runtime_root)
    output_path = Path(output_dir) if output_dir is not None else runtime_path / "temperature" / "review"
    paths = TemperatureReviewPaths(runtime_root=runtime_path, output_dir=output_path)

    tokens: dict[str, _TokenReviewBuilder] = {}

    def token_builder(token_id: Any) -> _TokenReviewBuilder | None:
        if token_id in (None, ""):
            return None
        token_text = str(token_id)
        return tokens.setdefault(token_text, _TokenReviewBuilder(token_id=token_text))

    order_records = _read_jsonl(paths.order_journal)
    order_lookup = _latest_order_records_by_id(order_records)
    decision_records = _read_jsonl(paths.decision_log)
    decision_lookup = _decision_context_by_token(decision_records)

    fill_records = _read_jsonl(paths.fill_journal)
    for record in fill_records:
        token = token_builder(record.get("token_id"))
        if token is None:
            continue
        token.data_sources.add("fill_journal")
        token.touch(record.get("created_at"))
        token.fill_count += 1

        order_id = str(record.get("order_id") or "")
        if order_id:
            token.order_ids.add(order_id)
            _apply_order_context(
                token=token,
                order_id=order_id,
                order_record=order_lookup.get(order_id),
                decision_lookup=decision_lookup,
            )

        position_id = record.get("position_id")
        if position_id:
            token.position_ids.add(str(position_id))

        price = _decimal_or_zero(record.get("price"))
        size = _decimal_or_zero(record.get("size"))
        side = str(record.get("side") or "").upper()
        fill_role = str(record.get("fill_role") or "").lower()
        if side == "BUY":
            token.entry_fill_count += 1
            token.buy_size += size
            token.buy_cost += price * size
            if token.first_entry_at is None or str(record.get("created_at")) < token.first_entry_at:
                token.first_entry_at = str(record.get("created_at") or "")
        elif side == "SELL":
            token.exit_fill_count += 1
            token.sell_size += size
            token.sell_proceeds += price * size
            token.max_sell_price = price if token.max_sell_price is None else max(token.max_sell_price, price)
            if price >= sell_win_price:
                token.add_win_evidence(
                    "sell_at_or_above_threshold",
                    source="fill_journal",
                    timestamp=record.get("created_at"),
                )
            if token.last_exit_at is None or str(record.get("created_at")) > token.last_exit_at:
                token.last_exit_at = str(record.get("created_at") or "")
        elif fill_role == "entry":
            token.entry_fill_count += 1
        elif fill_role == "exit":
            token.exit_fill_count += 1

    resolution_records = _read_jsonl(paths.resolution_journal)
    for record in resolution_records:
        token = token_builder(record.get("token_id"))
        if token is None:
            continue
        token.data_sources.add("resolution_journal")
        token.touch(record.get("created_at"))
        token.add_city(record.get("city_key"), source="resolution_journal", priority=10)
        token.add_event_slug(record.get("event_slug"), source="resolution_journal", priority=10)
        token.add_target_date(record.get("target_date"), source="resolution_journal", priority=10)
        token.add_title(record.get("title"), source="resolution_journal", priority=10)
        outcome = str(record.get("outcome") or "")
        state = str(record.get("resolution_state") or "")
        if outcome:
            token.resolution_outcomes.add(outcome)
        if state:
            token.resolution_states.add(state)
        if outcome == "won":
            token.add_win_evidence("resolution_won", source="resolution_journal", timestamp=record.get("created_at"))
        elif outcome == "lost":
            token.add_loss_evidence("resolution_lost", source="resolution_journal", timestamp=record.get("created_at"))

    redemption_records = _read_json_mapping_values(paths.redemption_ledger)
    for record in redemption_records:
        city = _city_from_slug(record.get("event_slug"))
        token_id = record.get("asset")
        if city is None or token_id in (None, ""):
            continue
        token = token_builder(token_id)
        if token is None:
            continue
        token.data_sources.add("redemption_ledger")
        token.touch(record.get("created_at"))
        token.add_city(city, source="redemption_ledger", priority=30)
        token.add_event_slug(record.get("event_slug"), source="redemption_ledger", priority=30)
        status = str(record.get("status") or "")
        action = str(record.get("action_type") or "")
        if status:
            token.redeem_statuses.add(status)
        if action == "REDEEM" and status == "SUCCEEDED":
            token.add_win_evidence("redeem_succeeded", source="redemption_ledger", timestamp=record.get("created_at"))

    performance_records = _read_jsonl(paths.performance_journal)
    _apply_latest_performance_records(tokens=tokens, records=performance_records)

    for token_id, context in decision_lookup.items():
        token = tokens.get(token_id)
        if token is None:
            continue
        token.data_sources.add("decision_log")
        token.add_city(context.get("city_key"), source="decision_log", priority=40)
        token.add_target_date(context.get("target_date"), source="decision_log", priority=40)

    position_rows = [
        token.to_row(unresolved_policy=unresolved_policy)
        for token in sorted(tokens.values(), key=lambda item: item.token_id)
    ]
    lifecycle_event_rows = _build_lifecycle_events(
        decision_records=decision_records,
        order_records=order_records,
        fill_records=fill_records,
        resolution_records=resolution_records,
        redemption_records=redemption_records,
        performance_records=performance_records,
        position_rows=position_rows,
    )
    city_rows = _build_city_summary(position_rows)
    market_map_rows = _build_market_map(position_rows)
    quality_report = _build_quality_report(
        position_rows=position_rows,
        lifecycle_event_rows=lifecycle_event_rows,
        city_rows=city_rows,
        source_counts={
            "decision_log_records": len(decision_records),
            "order_journal_records": len(order_records),
            "fill_journal_records": len(fill_records),
            "resolution_journal_records": len(resolution_records),
            "performance_journal_records": len(performance_records),
            "redemption_ledger_records": len(redemption_records),
        },
        sell_win_price=sell_win_price,
        unresolved_policy=unresolved_policy,
    )

    output_path.mkdir(parents=True, exist_ok=True)
    _write_csv(output_path / "position_lifecycle.csv", position_rows, fieldnames=_POSITION_LIFECYCLE_FIELDS)
    _write_csv(output_path / "lifecycle_events.csv", lifecycle_event_rows, fieldnames=_LIFECYCLE_EVENT_FIELDS)
    _write_csv(output_path / "city_summary.csv", city_rows, fieldnames=_CITY_SUMMARY_FIELDS)
    _write_csv(output_path / "token_market_map.csv", market_map_rows, fieldnames=_MARKET_MAP_FIELDS)
    _write_csv(
        output_path / "unmapped_tokens.csv",
        [row for row in position_rows if not row["city"]],
        fieldnames=_POSITION_LIFECYCLE_FIELDS,
    )
    (output_path / "data_quality_report.json").write_text(
        json.dumps(quality_report, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    return {
        "output_dir": str(output_path),
        "position_count": len(position_rows),
        "lifecycle_event_count": len(lifecycle_event_rows),
        "mapped_position_count": sum(1 for row in position_rows if row["city"]),
        "unmapped_position_count": sum(1 for row in position_rows if not row["city"]),
        "city_count": len(city_rows),
        "quality_report": quality_report,
    }


def _latest_order_records_by_id(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for record in sorted(records, key=lambda item: (str(item.get("created_at") or ""), str(item.get("journal_id") or ""))):
        order_id = record.get("order_id")
        if order_id not in (None, ""):
            latest[str(order_id)] = record
    return latest


def _decision_context_by_token(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for record in sorted(records, key=lambda item: str(item.get("created_at") or "")):
        token_id = record.get("token_id")
        if token_id in (None, ""):
            continue
        latest[str(token_id)] = {
            "city_key": record.get("city_key"),
            "target_date": record.get("target_date"),
        }
    return latest


def _apply_order_context(
    *,
    token: _TokenReviewBuilder,
    order_id: str,
    order_record: dict[str, Any] | None,
    decision_lookup: dict[str, dict[str, Any]],
) -> None:
    if order_record is not None:
        candidate_id = order_record.get("candidate_id")
        if candidate_id:
            token.candidate_ids.add(str(candidate_id))
        position_id = order_record.get("position_id")
        if position_id:
            token.position_ids.add(str(position_id))
        entry_source = order_record.get("entry_source")
        if entry_source:
            token.entry_sources.add(str(entry_source))
        decision_context = decision_lookup.get(token.token_id)
        if decision_context is not None:
            token.add_city(decision_context.get("city_key"), source="decision_log", priority=40)
            token.add_target_date(decision_context.get("target_date"), source="decision_log", priority=40)

    prefix = order_id.split(":", 1)[0] if ":" in order_id else ""
    if prefix and prefix != "pos" and _HEX_ORDER_ID_PATTERN.match(prefix) is None:
        token.add_city(prefix, source="structured_order_id", priority=50)


def _apply_latest_performance_records(
    *,
    tokens: dict[str, _TokenReviewBuilder],
    records: list[dict[str, Any]],
) -> None:
    latest_by_token: dict[str, tuple[str, dict[str, Any], str]] = {}
    for record in records:
        generated_at = str(record.get("generated_at") or "")
        for bucket in ("current_positions", "closed_positions"):
            for position in record.get(bucket) or []:
                if not isinstance(position, dict):
                    continue
                token_id = position.get("token_id")
                if token_id in (None, ""):
                    continue
                event_slug = position.get("event_slug") or position.get("slug")
                is_temperature_position = _city_from_slug(event_slug) is not None
                token_text = str(token_id)
                if token_text not in tokens and not is_temperature_position:
                    continue
                previous = latest_by_token.get(token_text)
                if previous is None or generated_at >= previous[0]:
                    latest_by_token[token_text] = (generated_at, position, bucket)

    for token_id, (generated_at, position, bucket) in latest_by_token.items():
        token = tokens.setdefault(token_id, _TokenReviewBuilder(token_id=token_id))
        token.data_sources.add("performance_journal")
        token.touch(generated_at)
        token.latest_performance_bucket = bucket.removesuffix("_positions")
        token.latest_performance_generated_at = generated_at
        token.latest_realized_pnl = _decimal_or_none(position.get("realized_pnl"))
        token.latest_cash_pnl = _decimal_or_none(position.get("cash_pnl"))
        token.latest_cur_price = _decimal_or_none(position.get("cur_price"))
        token.latest_portfolio_size = _decimal_or_none(position.get("size"))
        token.add_event_slug(
            position.get("event_slug") or position.get("slug"),
            source="performance_journal",
            priority=20,
        )
        token.add_title(position.get("title"), source="performance_journal", priority=20)
        token.add_target_date(position.get("end_time"), source="performance_journal", priority=60)


def _build_lifecycle_events(
    *,
    decision_records: list[dict[str, Any]],
    order_records: list[dict[str, Any]],
    fill_records: list[dict[str, Any]],
    resolution_records: list[dict[str, Any]],
    redemption_records: list[dict[str, Any]],
    performance_records: list[dict[str, Any]],
    position_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    review_by_token = {str(row["token_id"]): row for row in position_rows}
    rows: list[dict[str, Any]] = []

    def append_event(
        *,
        token_id: Any,
        event_time: Any,
        event_type: str,
        source: str,
        position_id: Any = None,
        city: Any = None,
        target_date: Any = None,
        event_slug: Any = None,
        title: Any = None,
        order_id: Any = None,
        side: Any = None,
        price: Any = None,
        size: Any = None,
        fill_role: Any = None,
        order_status: Any = None,
        resolution_outcome: Any = None,
        resolution_state: Any = None,
        redeem_status: Any = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        if token_id in (None, ""):
            return
        token_text = str(token_id)
        review = review_by_token.get(token_text, {})
        rows.append(
            {
                "token_id": token_text,
                "position_id": "" if position_id in (None, "") else str(position_id),
                "event_time": "" if event_time in (None, "") else str(event_time),
                "event_type": event_type,
                "source": source,
                "city": str(city or review.get("city") or ""),
                "target_date": str(target_date or review.get("target_date") or ""),
                "event_slug": str(event_slug or review.get("event_slug") or ""),
                "title": str(title or review.get("title") or ""),
                "order_id": "" if order_id in (None, "") else str(order_id),
                "side": "" if side in (None, "") else str(side),
                "price": _decimal_text(_decimal_or_none(price)),
                "size": _decimal_text(_decimal_or_none(size)),
                "fill_role": "" if fill_role in (None, "") else str(fill_role),
                "order_status": "" if order_status in (None, "") else str(order_status),
                "resolution_outcome": "" if resolution_outcome in (None, "") else str(resolution_outcome),
                "resolution_state": "" if resolution_state in (None, "") else str(resolution_state),
                "redeem_status": "" if redeem_status in (None, "") else str(redeem_status),
                "final_outcome": str(review.get("final_outcome") or ""),
                "final_reason": str(review.get("final_reason") or ""),
                "details": _compact_json(details or {}),
            }
        )

    for record in decision_records:
        payload = record.get("decision_payload") or {}
        inputs = payload.get("inputs") if isinstance(payload, dict) else {}
        outputs = payload.get("outputs") if isinstance(payload, dict) else {}
        reasons = payload.get("reasons") if isinstance(payload, dict) else []
        append_event(
            token_id=record.get("token_id"),
            event_time=record.get("created_at"),
            event_type=f"decision:{record.get('decision_type') or 'unknown'}",
            source="decision_log",
            city=record.get("city_key"),
            target_date=record.get("target_date"),
            details={
                "entity_type": record.get("entity_type"),
                "entity_id": record.get("entity_id"),
                "forecast_snapshot_id": inputs.get("forecast_snapshot_id") if isinstance(inputs, dict) else None,
                "distribution_id": inputs.get("distribution_id") if isinstance(inputs, dict) else None,
                "pricing_snapshot_id": inputs.get("pricing_snapshot_id") if isinstance(inputs, dict) else None,
                "market_price": inputs.get("market_price") if isinstance(inputs, dict) else None,
                "fair_value": inputs.get("fair_value") if isinstance(inputs, dict) else None,
                "ev_net": inputs.get("ev_net") if isinstance(inputs, dict) else None,
                "intent_action": outputs.get("intent_action") if isinstance(outputs, dict) else None,
                "intent_reason": outputs.get("intent_reason") if isinstance(outputs, dict) else None,
                "intent_price": outputs.get("intent_price") if isinstance(outputs, dict) else None,
                "intent_size": outputs.get("intent_size") if isinstance(outputs, dict) else None,
                "reasons": reasons,
            },
        )

    for record in order_records:
        append_event(
            token_id=record.get("token_id"),
            position_id=record.get("position_id"),
            event_time=record.get("created_at"),
            event_type="order_transition" if record.get("trigger") else "order_snapshot",
            source="order_journal",
            order_id=record.get("order_id"),
            side=record.get("side"),
            price=record.get("price"),
            size=record.get("original_size"),
            order_status=record.get("status"),
            details={
                "journal_id": record.get("journal_id"),
                "intent_id": record.get("intent_id"),
                "candidate_id": record.get("candidate_id"),
                "pricing_id": record.get("pricing_id"),
                "entry_source": record.get("entry_source"),
                "rationale": record.get("rationale"),
                "open_size": record.get("open_size"),
                "repricing_count": record.get("repricing_count"),
                "trigger": record.get("trigger"),
                "from_state": record.get("from_state"),
                "to_state": record.get("to_state"),
                "reason": record.get("reason"),
                "payload": record.get("payload"),
            },
        )

    for record in fill_records:
        side = str(record.get("side") or "").upper()
        fill_role = str(record.get("fill_role") or "").lower()
        if side == "BUY" or fill_role == "entry":
            event_type = "entry_fill"
        elif side == "SELL" or fill_role == "exit":
            event_type = "exit_fill"
        else:
            event_type = "fill"
        append_event(
            token_id=record.get("token_id"),
            position_id=record.get("position_id"),
            event_time=record.get("created_at"),
            event_type=event_type,
            source="fill_journal",
            order_id=record.get("order_id"),
            side=record.get("side"),
            price=record.get("price"),
            size=record.get("size"),
            fill_role=record.get("fill_role"),
            details={
                "fill_id": record.get("fill_id"),
                "remaining_order_size": record.get("remaining_order_size"),
                "resulting_position_size": record.get("resulting_position_size"),
            },
        )

    for record in resolution_records:
        outcome = str(record.get("outcome") or "")
        append_event(
            token_id=record.get("token_id"),
            position_id=record.get("position_id"),
            event_time=record.get("created_at"),
            event_type=f"resolution:{outcome or 'unknown'}",
            source="resolution_journal",
            city=record.get("city_key"),
            target_date=record.get("target_date"),
            event_slug=record.get("event_slug"),
            title=record.get("title"),
            resolution_outcome=record.get("outcome"),
            resolution_state=record.get("resolution_state"),
            details={
                "journal_id": record.get("journal_id"),
                "record_source": record.get("source"),
                "market_event_id": record.get("market_event_id"),
                "event_id": record.get("event_id"),
                "payout_per_share": record.get("payout_per_share"),
                "observation_id": record.get("observation_id"),
                "observed_high_bucket": record.get("observed_high_bucket"),
                "reference_unit": record.get("reference_unit"),
                "payload": record.get("payload"),
            },
        )

    for record in redemption_records:
        token_id = record.get("asset")
        action = str(record.get("action_type") or "").lower()
        status = str(record.get("status") or "").lower()
        append_event(
            token_id=token_id,
            event_time=record.get("created_at"),
            event_type="redeem_succeeded" if action == "redeem" and status == "succeeded" else f"{action}:{status}",
            source="redemption_ledger",
            event_slug=record.get("event_slug"),
            redeem_status=record.get("status"),
            details={
                "action_type": record.get("action_type"),
                "condition_id": record.get("condition_id"),
                "task_key": record.get("task_key"),
            },
        )

    for record in performance_records:
        generated_at = record.get("generated_at")
        for bucket in ("current_positions", "closed_positions"):
            for position in record.get(bucket) or []:
                if not isinstance(position, dict):
                    continue
                token_id = position.get("token_id")
                event_slug = position.get("event_slug") or position.get("slug")
                if token_id in (None, ""):
                    continue
                if str(token_id) not in review_by_token and _city_from_slug(event_slug) is None:
                    continue
                append_event(
                    token_id=token_id,
                    event_time=generated_at,
                    event_type=f"portfolio:{bucket.removesuffix('_positions')}",
                    source="performance_journal",
                    event_slug=event_slug,
                    title=position.get("title"),
                    price=position.get("cur_price"),
                    size=position.get("size"),
                    details={
                        "portfolio_bucket": position.get("portfolio_bucket") or bucket,
                        "avg_price": position.get("avg_price"),
                        "initial_value": position.get("initial_value"),
                        "current_value": position.get("current_value"),
                        "cash_pnl": position.get("cash_pnl"),
                        "realized_pnl": position.get("realized_pnl"),
                        "redeemable": position.get("redeemable"),
                        "mergeable": position.get("mergeable"),
                        "end_time": position.get("end_time"),
                    },
                )

    for review in position_rows:
        append_event(
            token_id=review["token_id"],
            position_id=review.get("position_ids"),
            event_time=review.get("terminal_evidence_at") or review.get("last_seen_at") or review.get("first_seen_at"),
            event_type="final_outcome",
            source=review.get("terminal_evidence_source") or "review",
            city=review.get("city"),
            target_date=review.get("target_date"),
            event_slug=review.get("event_slug"),
            title=review.get("title"),
            resolution_outcome=review.get("final_outcome"),
            details={
                "final_reason": review.get("final_reason"),
                "lifecycle_status": review.get("lifecycle_status"),
                "terminal_evidence": review.get("terminal_evidence"),
                "terminal_evidence_source": review.get("terminal_evidence_source"),
                "buy_size": review.get("buy_size"),
                "sell_size": review.get("sell_size"),
                "net_cash_from_fills": review.get("net_cash_from_fills"),
                "data_quality_flags": review.get("data_quality_flags"),
            },
        )

    return sorted(
        rows,
        key=lambda row: (
            str(row["token_id"]),
            str(row["event_time"]),
            str(row["event_type"]),
            str(row["source"]),
            str(row["order_id"]),
        ),
    )


def _build_city_summary(position_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, Counter[str]] = {}
    for row in position_rows:
        city = row["city"]
        if not city:
            continue
        bucket = grouped.setdefault(city, Counter())
        bucket["position_count"] += 1
        if row["final_outcome"] == "won":
            bucket["wins"] += 1
        elif row["final_outcome"] in {"lost", "lost_by_policy"}:
            bucket["losses"] += 1
        else:
            bucket["unknown"] += 1
        if "no_fill_record" in str(row["data_quality_flags"]).split("|"):
            bucket["no_fill_record_count"] += 1
        if row["win_evidence"]:
            for evidence in str(row["win_evidence"]).split("|"):
                bucket[f"win_evidence:{evidence}"] += 1

    rows: list[dict[str, Any]] = []
    for city, counts in grouped.items():
        total = counts["position_count"]
        wins = counts["wins"]
        losses = counts["losses"]
        rows.append(
            {
                "city": city,
                "win_rate": f"{(Decimal(wins) / Decimal(total) * Decimal('100')):.2f}" if total else "0.00",
                "wins": wins,
                "losses": losses,
                "unknown": counts["unknown"],
                "position_count": total,
                "no_fill_record_count": counts["no_fill_record_count"],
                "sell_threshold_wins": counts["win_evidence:sell_at_or_above_threshold"],
                "redeem_wins": counts["win_evidence:redeem_succeeded"],
                "resolution_wins": counts["win_evidence:resolution_won"],
            }
        )
    return sorted(
        rows,
        key=lambda row: (
            -Decimal(str(row["win_rate"])),
            -int(row["position_count"]),
            str(row["city"]).casefold(),
        ),
    )


def _build_market_map(position_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "token_id": row["token_id"],
            "city": row["city"],
            "city_source": row["city_source"],
            "event_slug": row["event_slug"],
            "event_slug_source": row["event_slug_source"],
            "target_date": row["target_date"],
            "target_date_source": row["target_date_source"],
            "title": row["title"],
            "title_source": row["title_source"],
            "data_sources": row["data_sources"],
            "data_quality_flags": row["data_quality_flags"],
        }
        for row in position_rows
    ]


def _build_quality_report(
    *,
    position_rows: list[dict[str, Any]],
    lifecycle_event_rows: list[dict[str, Any]],
    city_rows: list[dict[str, Any]],
    source_counts: dict[str, int],
    sell_win_price: Decimal,
    unresolved_policy: str,
) -> dict[str, Any]:
    flag_counts: Counter[str] = Counter()
    source_presence: Counter[str] = Counter()
    outcome_counts: Counter[str] = Counter()
    for row in position_rows:
        outcome_counts[str(row["final_outcome"])] += 1
        for flag in str(row["data_quality_flags"]).split("|"):
            if flag:
                flag_counts[flag] += 1
        for source in str(row["data_sources"]).split("|"):
            if source:
                source_presence[source] += 1
    return {
        "sell_win_price": format(sell_win_price, "f"),
        "unresolved_policy": unresolved_policy,
        "position_count": len(position_rows),
        "lifecycle_event_count": len(lifecycle_event_rows),
        "mapped_position_count": sum(1 for row in position_rows if row["city"]),
        "unmapped_position_count": sum(1 for row in position_rows if not row["city"]),
        "city_count": len(city_rows),
        "outcome_counts": dict(sorted(outcome_counts.items())),
        "data_quality_flag_counts": dict(sorted(flag_counts.items())),
        "source_presence_counts": dict(sorted(source_presence.items())),
        "source_record_counts": dict(sorted(source_counts.items())),
    }


def _write_csv(path: Path, rows: list[dict[str, Any]], *, fieldnames: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if fieldnames is None and not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames or list(rows[0]), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
