from __future__ import annotations

from pydantic import ConfigDict

from pm_path_arb.temperature.models.common import TemperatureBaseModel


class TemperatureKillSwitchState(TemperatureBaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    manual_stop: bool = False
    stale_data_stop: bool = False
    daily_loss_stop: bool = False
    execution_failure_stop: bool = False
    churn_stop: bool = False

    @property
    def active(self) -> bool:
        return any(
            (
                self.manual_stop,
                self.stale_data_stop,
                self.daily_loss_stop,
                self.execution_failure_stop,
                self.churn_stop,
            )
        )
