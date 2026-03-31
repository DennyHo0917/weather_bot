from __future__ import annotations

import json
from pathlib import Path

from pm_path_arb.domain.entities.settlement import RedemptionTask


class FileRedemptionTaskStore:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load_all(self) -> dict[str, RedemptionTask]:
        if not self._path.exists():
            return {}
        payload = json.loads(self._path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise TypeError("redemption task store payload must be an object")
        return {
            str(task_key): RedemptionTask.model_validate(task_payload)
            for task_key, task_payload in payload.items()
        }

    def save_all(self, tasks: dict[str, RedemptionTask]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            task_key: task.model_dump(mode="json")
            for task_key, task in sorted(tasks.items())
        }
        self._path.write_text(
            json.dumps(payload, indent=2, sort_keys=True, default=str),
            encoding="utf-8",
        )
