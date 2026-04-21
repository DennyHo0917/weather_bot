from datetime import UTC, datetime

from pm_path_arb.temperature.history.parsers.metar_parser import parse_metar


def test_parse_metar_extracts_core_fields() -> None:
    parsed = parse_metar(
        "METAR KORD 211751Z 22012KT FEW030 SCT250 26/17 A2992 RMK AO2",
        fallback_obs_time_utc=datetime(2026, 4, 21, 17, 51, tzinfo=UTC),
    )

    assert parsed.obs_time_utc == datetime(2026, 4, 21, 17, 51, tzinfo=UTC)
    assert parsed.temperature_c == 26.0
    assert parsed.dewpoint_c == 17.0
    assert parsed.wind_dir_deg == 220
    assert parsed.wind_speed_mps == 6.173
    assert parsed.cloud_cover_text == "FEW SCT"
