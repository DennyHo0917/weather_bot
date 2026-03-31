from __future__ import annotations

from collections.abc import Iterable
from enum import Enum
from typing import Any

from pm_path_arb.common.errors import IllegalStateTransitionError
from pm_path_arb.common.time import utc_now
from pm_path_arb.state_machines.transition_models import StateTransitionRecord


class BaseStateMachine:
    entity_type: str
    id_field: str
    state_field: str = "status"
    allowed_transitions: dict[str, set[str]]
    terminal_state_values: set[str]

    def can_transition(self, from_state: str | Enum, to_state: str | Enum) -> bool:
        return self._normalize(to_state) in self.allowed_transitions.get(self._normalize(from_state), set())

    def terminal_states(self) -> set[str]:
        return set(self.terminal_state_values)

    def transition(
        self,
        entity: Any,
        to_state: str | Enum,
        trigger: str,
        *,
        reason: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> tuple[Any, StateTransitionRecord]:
        from_state = self._normalize(getattr(entity, self.state_field))
        normalized_to = self._normalize(to_state)
        if not self.can_transition(from_state, normalized_to):
            raise IllegalStateTransitionError(
                f"illegal transition for {self.entity_type}: {from_state} -> {normalized_to}"
            )

        update_payload: dict[str, Any] = {self.state_field: normalized_to}
        if hasattr(entity, "updated_at"):
            update_payload["updated_at"] = utc_now()
        transitioned = entity.__class__.model_validate(
            {
                **entity.model_dump(mode="python"),
                **update_payload,
            }
        )
        record = StateTransitionRecord(
            entity_type=self.entity_type,
            entity_id=str(getattr(entity, self.id_field)),
            from_state=from_state,
            to_state=normalized_to,
            trigger=trigger,
            reason=reason,
            payload=payload,
            ts_utc=utc_now(),
        )
        return transitioned, record

    @staticmethod
    def _normalize(value: str | Enum) -> str:
        if isinstance(value, Enum):
            return str(value.value)
        return str(value)

    @staticmethod
    def _terminal(values: Iterable[str]) -> set[str]:
        return {str(value) for value in values}
