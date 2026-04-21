from __future__ import annotations

from pm_path_arb.temperature.history.models.schema import (
    ForecastFetchRequest,
    ForecastRawRecord,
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


class TemperatureHistoryBackfillService:
    def __init__(
        self,
        *,
        iem_metar_provider: IemMetarProvider,
        ogimet_metar_provider: OgimetMetarProvider,
        noaa_isd_provider: NoaaIsdProvider,
        noaa_asos_5min_provider: NoaaAsosFiveMinuteProvider,
        openmeteo_provider: OpenMeteoHistoricalForecastProvider,
        iem_taf_provider: IemTafProvider,
        enable_noaa_asos_5min: bool = True,
    ) -> None:
        self._iem_metar_provider = iem_metar_provider
        self._ogimet_metar_provider = ogimet_metar_provider
        self._noaa_isd_provider = noaa_isd_provider
        self._noaa_asos_5min_provider = noaa_asos_5min_provider
        self._openmeteo_provider = openmeteo_provider
        self._iem_taf_provider = iem_taf_provider
        self._enable_noaa_asos_5min = enable_noaa_asos_5min

    def fetch_observations(self, request: ObservationFetchRequest) -> list[ObservationRawRecord]:
        records = self._iem_metar_provider.fetch(request)
        if not records:
            records.extend(self._ogimet_metar_provider.fetch(request))

        if self._enable_noaa_asos_5min and request.station.icao and request.station.icao.startswith("K"):
            records.extend(self._noaa_asos_5min_provider.fetch(request))

        records.extend(self._noaa_isd_provider.fetch(request))
        return sorted(records, key=lambda item: (item.obs_time_utc, item.source, item.raw_text or ""))

    def fetch_forecasts(self, request: ForecastFetchRequest) -> list[ForecastRawRecord]:
        records = self._openmeteo_provider.fetch(request)
        records.extend(self._iem_taf_provider.fetch(request))
        return sorted(
            records,
            key=lambda item: (
                item.target_time_utc or item.issue_time_utc,
                item.source,
                item.record_type,
            ),
        )
