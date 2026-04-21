import json
from datetime import date

from pm_path_arb.temperature.history.models.schema import HistoryMarketInput
from pm_path_arb.temperature.history.utils.station_matcher import StationMatcher


def test_station_matcher_prefers_icao() -> None:
    matcher = StationMatcher()

    record = matcher.match_market(
        HistoryMarketInput(
            city="Chicago",
            station_name="Chicago O'Hare Intl Airport",
            icao="KORD",
            timezone="America/Chicago",
            target_date=date(2026, 4, 21),
        )
    )

    assert record.icao == "KORD"
    assert record.match_confidence == 1.0
    assert record.matched_by == "icao"


def test_station_matcher_supports_manual_override(tmp_path) -> None:
    override_path = tmp_path / "overrides.json"
    override_path.write_text(
        json.dumps(
            [
                {
                    "city": "Chicago",
                    "station_name": "Midway",
                    "icao": "KMDW",
                    "timezone": "America/Chicago",
                    "country": "US",
                }
            ]
        ),
        encoding="utf-8",
    )
    matcher = StationMatcher(manual_overrides_path=override_path)

    record = matcher.match_market(
        HistoryMarketInput(
            city="Chicago",
            station_name="Midway",
            timezone="America/Chicago",
            target_date=date(2026, 4, 21),
        )
    )

    assert record.icao == "KMDW"
    assert record.matched_by == "manual_override"
