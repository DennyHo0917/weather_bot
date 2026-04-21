from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from pydantic import Field

from pm_path_arb.temperature.models.common import TemperatureBaseModel


class ParsedTafProduct(TemperatureBaseModel):
    issue_time_utc: datetime
    valid_from_utc: datetime | None = None
    valid_to_utc: datetime | None = None
    raw_taf: str
    parsed_taf_json: str


def _parse_optional_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    return datetime.strptime(cleaned, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)


def parse_iem_taf_rows(csv_text: str) -> list[ParsedTafProduct]:
    reader = csv.DictReader(io.StringIO(csv_text))
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in reader:
        grouped[str(row.get("product_id") or "")].append(row)

    products: list[ParsedTafProduct] = []
    for product_id, rows in grouped.items():
        if not product_id:
            continue
        rows = sorted(rows, key=lambda item: (item.get("valid") or "", item.get("fx_valid") or ""))
        issue_time = _parse_optional_utc(rows[0].get("valid"))
        if issue_time is None:
            continue
        valid_starts = [_parse_optional_utc(row.get("fx_valid")) for row in rows]
        valid_ends = [_parse_optional_utc(row.get("fx_valid_end")) for row in rows]
        raw_taf = "\n".join(str(row.get("raw") or "").strip() for row in rows if str(row.get("raw") or "").strip())
        products.append(
            ParsedTafProduct(
                issue_time_utc=issue_time,
                valid_from_utc=min((value for value in valid_starts if value is not None), default=issue_time),
                valid_to_utc=max((value for value in valid_ends if value is not None), default=None),
                raw_taf=raw_taf,
                parsed_taf_json=json.dumps(rows, ensure_ascii=True, sort_keys=True),
            )
        )
    return sorted(products, key=lambda item: item.issue_time_utc)
