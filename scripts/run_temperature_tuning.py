from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pm_path_arb.app.bootstrap import bootstrap
from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.temperature import load_temperature_strategy_config
from pm_path_arb.temperature.backtest import (
    TemperatureBacktestTuner,
    TemperatureTuningCandidate,
)
from pm_path_arb.temperature.replay import FileTemperatureReplayDataset


def _default_candidates(entry_ev_threshold: Decimal) -> list[TemperatureTuningCandidate]:
    loose_threshold = entry_ev_threshold - Decimal("0.02")
    if loose_threshold < 0:
        loose_threshold = Decimal("0")
    return [
        TemperatureTuningCandidate(label="baseline"),
        TemperatureTuningCandidate(label="loose_entry", entry_ev_threshold=loose_threshold),
        TemperatureTuningCandidate(
            label="strict_entry",
            entry_ev_threshold=entry_ev_threshold + Decimal("0.02"),
        ),
    ]


def _load_datasets(dataset_store: FileTemperatureReplayDataset) -> list:
    root = dataset_store.root_dir
    if not root.exists():
        raise ConfigurationError(f"temperature replay dataset root does not exist: {root}")
    bundles = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        bundles.append(dataset_store.load(run_id=child.name))
    if not bundles:
        raise ConfigurationError(f"temperature replay dataset root is empty: {root}")
    return bundles


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run temperature replay/backtest tuning")
    parser.add_argument(
        "--write-calibration",
        dest="write_calibration",
        default=None,
        help="Optional path to write a suggested calibration table JSON",
    )
    args = parser.parse_args(argv)

    context = bootstrap(Path(__file__).resolve().parents[1] / "configs")
    strategy_config = load_temperature_strategy_config(env_settings=context.env_settings)
    replay_root = strategy_config.runtime.replay_dataset_dir
    if replay_root is None:
        raise ConfigurationError(
            "POLYMARKET_TEMPERATURE_REPLAY_DATASET_DIR is required for temperature tuning"
        )

    dataset_store = FileTemperatureReplayDataset(replay_root)
    datasets = _load_datasets(dataset_store)
    tuner = TemperatureBacktestTuner()
    tuning_result = tuner.grid_search(
        strategy_config=strategy_config,
        datasets=datasets,
        candidates=_default_candidates(strategy_config.pricing.entry_ev_threshold),
    )
    calibration_suggestion = tuner.suggest_calibration_table(datasets=datasets)

    written_path = None
    if args.write_calibration:
        written_path = str(
            tuner.write_calibration_table(
                path=args.write_calibration,
                suggestion=calibration_suggestion,
            )
        )

    payload = {
        "dataset_count": len(datasets),
        "evaluations": [item.model_dump(mode="json") for item in tuning_result.evaluations],
        "calibration_suggestion": calibration_suggestion.model_dump(mode="json"),
        "written_calibration_path": written_path,
    }
    print(json.dumps(payload, indent=2, default=str))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
