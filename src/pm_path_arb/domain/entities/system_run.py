from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from pm_path_arb.common.types import SystemRunState


class SystemRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: SystemRunState
    started_at: datetime
    updated_at: datetime
