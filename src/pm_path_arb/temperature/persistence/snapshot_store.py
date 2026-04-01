from __future__ import annotations

from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from pm_path_arb.temperature.alpha import AlphaAuditRecord, CorrectedTemperatureDistribution
from pm_path_arb.temperature.models import (
    CycleSummaryRecord,
    ForecastSnapshot,
    PricingSnapshot,
    TemperatureDistribution,
)

ModelT = TypeVar("ModelT", bound=BaseModel)


class FileTemperatureSnapshotStore:
    def __init__(self, root_dir: str | Path) -> None:
        self._root_dir = Path(root_dir)

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    def save_forecast_snapshot(self, snapshot: ForecastSnapshot) -> Path:
        return self._write_model("forecasts", snapshot.forecast_snapshot_id, snapshot)

    def load_forecast_snapshot(self, snapshot_id: str) -> ForecastSnapshot | None:
        return self._load_model("forecasts", snapshot_id, ForecastSnapshot)

    def save_distribution(self, distribution: TemperatureDistribution) -> Path:
        return self._write_model("distributions", distribution.distribution_id, distribution)

    def load_distribution(self, distribution_id: str) -> TemperatureDistribution | None:
        return self._load_model("distributions", distribution_id, TemperatureDistribution)

    def save_corrected_distribution(self, distribution: CorrectedTemperatureDistribution) -> Path:
        return self._write_model("alpha_distributions", distribution.distribution_id, distribution)

    def load_corrected_distribution(
        self,
        distribution_id: str,
    ) -> CorrectedTemperatureDistribution | None:
        return self._load_model(
            "alpha_distributions",
            distribution_id,
            CorrectedTemperatureDistribution,
        )

    def save_pricing_snapshot(self, snapshot: PricingSnapshot) -> Path:
        return self._write_model("pricing", snapshot.snapshot_id, snapshot)

    def load_pricing_snapshot(self, snapshot_id: str) -> PricingSnapshot | None:
        return self._load_model("pricing", snapshot_id, PricingSnapshot)

    def save_cycle_summary(self, summary: CycleSummaryRecord) -> Path:
        return self._write_model("cycles", summary.summary_id, summary)

    def load_cycle_summary(self, summary_id: str) -> CycleSummaryRecord | None:
        return self._load_model("cycles", summary_id, CycleSummaryRecord)

    def save_alpha_audit(self, audit: AlphaAuditRecord) -> Path:
        return self._write_model("alpha_audits", audit.audit_id, audit)

    def load_alpha_audit(self, audit_id: str) -> AlphaAuditRecord | None:
        return self._load_model("alpha_audits", audit_id, AlphaAuditRecord)

    def _write_model(self, category: str, identifier: str, model: BaseModel) -> Path:
        path = self._root_dir / category / f"{identifier}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(model.model_dump_json(indent=2), encoding="utf-8")
        return path

    def _load_model(self, category: str, identifier: str, model_type: type[ModelT]) -> ModelT | None:
        path = self._root_dir / category / f"{identifier}.json"
        if not path.exists():
            return None
        return model_type.model_validate_json(path.read_text(encoding="utf-8"))
