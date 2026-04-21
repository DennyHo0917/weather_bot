from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pm_path_arb.temperature.history.exporter import HistoryDatasetExporter
from pm_path_arb.temperature.history.models.schema import (
    BackfillManifest,
    ForecastFetchRequest,
    ForecastRawRecord,
    HistoryMarketInput,
    ObservationFetchRequest,
    ObservationRawRecord,
    StationMappingRecord,
)
from pm_path_arb.temperature.history.providers import (
    IemMetarProvider,
    IemTafProvider,
    NoaaAsosFiveMinuteProvider,
    NoaaIsdProvider,
    OgimetMetarProvider,
    OpenMeteoHistoricalForecastProvider,
)
from pm_path_arb.temperature.history.service import TemperatureHistoryBackfillService
from pm_path_arb.temperature.history.utils.cache import FileCache
from pm_path_arb.temperature.history.utils.retry import RateLimitPolicy, ResilientHttpClient, RetryPolicy
from pm_path_arb.temperature.history.utils.station_matcher import StationMatcher


class HistoryBackfillJob:
    def run(
        self,
        *,
        markets_path: str | Path,
        output_dir: str | Path,
        history_days: int = 100,
        manual_overrides_path: str | Path | None = None,
        max_workers: int = 4,
        source_models: tuple[str, ...] = ("best_match",),
    ) -> dict[str, Path]:
        output_root = Path(output_dir)
        output_root.mkdir(parents=True, exist_ok=True)
        markets = self._load_markets(markets_path)
        station_matcher = StationMatcher(manual_overrides_path=manual_overrides_path)
        station_mappings = station_matcher.match_markets(markets)
        station_windows = self._merge_station_windows(station_mappings, markets, history_days)
        exporter = HistoryDatasetExporter(output_root)
        exporter.export_station_mapping(station_mappings)

        manifest_path = output_root / "manifest.json"
        manifest = self._load_manifest(manifest_path, history_days=history_days)
        manifest.station_mapping_complete = True
        self._persist_manifest(manifest_path, manifest)

        checkpoints_dir = output_root / ".checkpoints"
        observation_dir = checkpoints_dir / "observations"
        forecast_dir = checkpoints_dir / "forecasts"
        observation_dir.mkdir(parents=True, exist_ok=True)
        forecast_dir.mkdir(parents=True, exist_ok=True)

        service = self._build_service(output_root / ".cache")

        observation_results = self._run_observation_backfill(
            service=service,
            station_windows=station_windows,
            output_dir=observation_dir,
            manifest=manifest,
            manifest_path=manifest_path,
            max_workers=max_workers,
        )
        forecast_results = self._run_forecast_backfill(
            service=service,
            station_windows=station_windows,
            output_dir=forecast_dir,
            manifest=manifest,
            manifest_path=manifest_path,
            max_workers=max_workers,
            source_models=source_models,
        )

        station_timezones = {mapping.station_id: mapping.timezone for mapping in station_mappings}
        outputs = {}
        outputs.update(exporter.export_observations(observation_results, station_timezones))
        outputs.update(exporter.export_forecasts(forecast_results, station_timezones))
        outputs["manifest"] = manifest_path
        return outputs

    def _build_service(self, cache_dir: Path) -> TemperatureHistoryBackfillService:
        cache = FileCache(cache_dir)
        return TemperatureHistoryBackfillService(
            iem_metar_provider=IemMetarProvider(
                requester=ResilientHttpClient(
                    namespace="iem_metar",
                    cache=cache,
                    retry_policy=RetryPolicy(max_attempts=3, backoff_seconds=1.0),
                    rate_limit_policy=RateLimitPolicy(min_interval_seconds=0.25),
                )
            ),
            ogimet_metar_provider=OgimetMetarProvider(
                requester=ResilientHttpClient(
                    namespace="ogimet_metar",
                    cache=cache,
                    retry_policy=RetryPolicy(max_attempts=3, backoff_seconds=1.5),
                    rate_limit_policy=RateLimitPolicy(min_interval_seconds=1.0),
                )
            ),
            noaa_isd_provider=NoaaIsdProvider(
                requester=ResilientHttpClient(
                    namespace="noaa_isd",
                    cache=cache,
                    retry_policy=RetryPolicy(max_attempts=2, backoff_seconds=2.0),
                    rate_limit_policy=RateLimitPolicy(min_interval_seconds=1.0),
                )
            ),
            noaa_asos_5min_provider=NoaaAsosFiveMinuteProvider(
                requester=ResilientHttpClient(
                    namespace="noaa_asos_5min",
                    cache=cache,
                    retry_policy=RetryPolicy(max_attempts=2, backoff_seconds=1.0),
                    rate_limit_policy=RateLimitPolicy(min_interval_seconds=0.5),
                )
            ),
            openmeteo_provider=OpenMeteoHistoricalForecastProvider(
                requester=ResilientHttpClient(
                    namespace="openmeteo_historical_forecast",
                    cache=cache,
                    retry_policy=RetryPolicy(max_attempts=3, backoff_seconds=1.0),
                    rate_limit_policy=RateLimitPolicy(min_interval_seconds=0.3),
                )
            ),
            iem_taf_provider=IemTafProvider(
                requester=ResilientHttpClient(
                    namespace="iem_taf",
                    cache=cache,
                    retry_policy=RetryPolicy(max_attempts=3, backoff_seconds=1.0),
                    rate_limit_policy=RateLimitPolicy(min_interval_seconds=0.25),
                )
            ),
        )

    def _run_observation_backfill(
        self,
        *,
        service: TemperatureHistoryBackfillService,
        station_windows: dict[str, tuple[StationMappingRecord, object, object]],
        output_dir: Path,
        manifest: BackfillManifest,
        manifest_path: Path,
        max_workers: int,
    ) -> list[ObservationRawRecord]:
        futures = {}
        results: list[ObservationRawRecord] = []
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            for station_id, (station, start_date, end_date) in station_windows.items():
                checkpoint_path = output_dir / f"{station_id}.json"
                if station_id in manifest.obs_completed_station_ids and checkpoint_path.exists():
                    results.extend(self._load_observation_checkpoint(checkpoint_path))
                    continue
                futures[executor.submit(service.fetch_observations, ObservationFetchRequest(station=station, start_date=start_date, end_date=end_date))] = (
                    station_id,
                    checkpoint_path,
                )

            for future in as_completed(futures):
                station_id, checkpoint_path = futures[future]
                records = future.result()
                self._persist_checkpoint(checkpoint_path, [record.model_dump(mode="json") for record in records])
                results.extend(records)
                if station_id not in manifest.obs_completed_station_ids:
                    manifest.obs_completed_station_ids.append(station_id)
                    self._persist_manifest(manifest_path, manifest)
        return results

    def _run_forecast_backfill(
        self,
        *,
        service: TemperatureHistoryBackfillService,
        station_windows: dict[str, tuple[StationMappingRecord, object, object]],
        output_dir: Path,
        manifest: BackfillManifest,
        manifest_path: Path,
        max_workers: int,
        source_models: tuple[str, ...],
    ) -> list[ForecastRawRecord]:
        futures = {}
        results: list[ForecastRawRecord] = []
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            for station_id, (station, start_date, end_date) in station_windows.items():
                checkpoint_path = output_dir / f"{station_id}.json"
                if station_id in manifest.forecast_completed_station_ids and checkpoint_path.exists():
                    results.extend(self._load_forecast_checkpoint(checkpoint_path))
                    continue
                futures[executor.submit(service.fetch_forecasts, ForecastFetchRequest(station=station, start_date=start_date, end_date=end_date, source_models=source_models))] = (
                    station_id,
                    checkpoint_path,
                )

            for future in as_completed(futures):
                station_id, checkpoint_path = futures[future]
                records = future.result()
                self._persist_checkpoint(checkpoint_path, [record.model_dump(mode="json") for record in records])
                results.extend(records)
                if station_id not in manifest.forecast_completed_station_ids:
                    manifest.forecast_completed_station_ids.append(station_id)
                    self._persist_manifest(manifest_path, manifest)
        return results

    @staticmethod
    def _load_markets(markets_path: str | Path) -> list[HistoryMarketInput]:
        payload = json.loads(Path(markets_path).read_text(encoding="utf-8"))
        rows = payload["markets"] if isinstance(payload, dict) and "markets" in payload else payload
        return [HistoryMarketInput.model_validate(row) for row in rows]

    @staticmethod
    def _merge_station_windows(
        station_mappings: list[StationMappingRecord],
        markets: list[HistoryMarketInput],
        history_days: int,
    ) -> dict[str, tuple[StationMappingRecord, object, object]]:
        windows: dict[str, tuple[StationMappingRecord, object, object]] = {}
        for station, market in zip(station_mappings, markets, strict=True):
            start_date = market.target_date - timedelta(days=history_days - 1)
            end_date = market.target_date
            existing = windows.get(station.station_id)
            if existing is None:
                windows[station.station_id] = (station, start_date, end_date)
                continue
            current_station, current_start, current_end = existing
            merged_note_parts = []
            for value in (current_station.notes, station.notes):
                if value and value not in merged_note_parts:
                    merged_note_parts.append(value)
            merged_notes = ", ".join(merged_note_parts) or None
            windows[station.station_id] = (
                current_station.model_copy(update={"notes": merged_notes}),
                min(current_start, start_date),
                max(current_end, end_date),
            )
        return windows

    @staticmethod
    def _load_manifest(path: Path, *, history_days: int) -> BackfillManifest:
        if not path.exists():
            return BackfillManifest(generated_at=datetime.now(UTC), history_days=history_days)
        return BackfillManifest.model_validate_json(path.read_text(encoding="utf-8"))

    @staticmethod
    def _persist_manifest(path: Path, manifest: BackfillManifest) -> None:
        path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    @staticmethod
    def _persist_checkpoint(path: Path, rows: list[dict]) -> None:
        path.write_text(json.dumps(rows, ensure_ascii=True, sort_keys=True), encoding="utf-8")

    @staticmethod
    def _load_observation_checkpoint(path: Path) -> list[ObservationRawRecord]:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return [ObservationRawRecord.model_validate(row) for row in payload]

    @staticmethod
    def _load_forecast_checkpoint(path: Path) -> list[ForecastRawRecord]:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return [ForecastRawRecord.model_validate(row) for row in payload]
