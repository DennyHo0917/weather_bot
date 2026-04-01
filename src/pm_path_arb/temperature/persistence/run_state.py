from __future__ import annotations

from pathlib import Path

from pm_path_arb.infra.storage import JsonlModelStore
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.models import TemperatureRun


class FileTemperatureRunStateStore:
    def __init__(self, root_dir: str | Path) -> None:
        self._root_dir = Path(root_dir)
        self._transition_store = JsonlModelStore(
            self._root_dir / "run_transitions.jsonl",
            StateTransitionRecord,
        )

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    @property
    def run_state_path(self) -> Path:
        return self._root_dir / "run_state.json"

    @property
    def transition_path(self) -> Path:
        return self._transition_store.path

    def save_run(self, run: TemperatureRun) -> Path:
        path = self.run_state_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(run.model_dump_json(indent=2), encoding="utf-8")
        return path

    def load_run(self) -> TemperatureRun | None:
        path = self.run_state_path
        if not path.exists():
            return None
        return TemperatureRun.model_validate_json(path.read_text(encoding="utf-8"))

    def append_transition(self, record: StateTransitionRecord) -> None:
        self._transition_store.append(record)

    def load_transitions(self) -> list[StateTransitionRecord]:
        return self._transition_store.load_all()
