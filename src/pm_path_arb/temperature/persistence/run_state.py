from __future__ import annotations

import json
from pathlib import Path

from pm_path_arb.infra.storage import JsonlModelStore
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.models import (
    TemperatureNextDayNoAnchorState,
    TemperatureRun,
    TemperatureSameDayNoAnchorState,
)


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

    @property
    def next_day_no_anchor_state_path(self) -> Path:
        return self._root_dir / "next_day_no_anchor_states.json"

    @property
    def same_day_no_anchor_state_path(self) -> Path:
        return self._root_dir / "same_day_no_anchor_states.json"

    @property
    def live_maintenance_state_path(self) -> Path:
        return self._root_dir / "live_maintenance_state.json"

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

    def save_next_day_no_anchor_states(
        self,
        states: dict[str, TemperatureNextDayNoAnchorState],
    ) -> Path:
        path = self.next_day_no_anchor_state_path
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            market_event_id: state.model_dump(mode="json")
            for market_event_id, state in sorted(states.items())
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path

    def load_next_day_no_anchor_states(self) -> dict[str, TemperatureNextDayNoAnchorState]:
        path = self.next_day_no_anchor_state_path
        if not path.exists():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return {}
        return {
            str(market_event_id): TemperatureNextDayNoAnchorState.model_validate(raw_state)
            for market_event_id, raw_state in payload.items()
        }

    def save_same_day_no_anchor_states(
        self,
        states: dict[str, TemperatureSameDayNoAnchorState],
    ) -> Path:
        path = self.same_day_no_anchor_state_path
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            market_event_id: state.model_dump(mode="json")
            for market_event_id, state in sorted(states.items())
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path

    def load_same_day_no_anchor_states(self) -> dict[str, TemperatureSameDayNoAnchorState]:
        path = self.same_day_no_anchor_state_path
        if not path.exists():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return {}
        return {
            str(market_event_id): TemperatureSameDayNoAnchorState.model_validate(raw_state)
            for market_event_id, raw_state in payload.items()
        }

    def save_live_maintenance_state(self, payload: dict[str, object]) -> Path:
        path = self.live_maintenance_state_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path

    def load_live_maintenance_state(self) -> dict[str, object]:
        path = self.live_maintenance_state_path
        if not path.exists():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return {}
        return payload
