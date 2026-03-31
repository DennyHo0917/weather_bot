from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class StateTransitionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    entity_type: str
    entity_id: str
    from_state: str
    to_state: str
    trigger: str
    reason: str | None = None
    payload: dict[str, Any] | None = None
    ts_utc: datetime
