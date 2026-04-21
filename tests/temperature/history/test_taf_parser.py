from pm_path_arb.temperature.history.parsers.taf_parser import parse_iem_taf_rows


def test_parse_iem_taf_rows_groups_products() -> None:
    payload = """station,valid,fx_valid,raw,is_tempo,fx_valid_end,sknt,drct,gust,visibility,presentwx,skyc,skyl,ws_level,ws_drct,ws_sknt,product_id,ftype,is_amendment
KDSM,2024-08-01 05:35,2024-08-01 05:35,17007KT P6SM BKN200,False,,7.0,170.0,0.0,6.01,[],['BKN'],[20000],,,,202408010535-KDMX-FTUS43-TAFDSM,Observation,False
KDSM,2024-08-01 05:35,2024-08-01 07:00,FM010700 32012G20KT P6SM BKN200,False,,12.0,320.0,20.0,6.01,[],['BKN'],[20000],,,,202408010535-KDMX-FTUS43-TAFDSM,Forecast,False
"""

    products = parse_iem_taf_rows(payload)

    assert len(products) == 1
    assert products[0].issue_time_utc.isoformat() == "2024-08-01T05:35:00+00:00"
    assert products[0].valid_from_utc.isoformat() == "2024-08-01T05:35:00+00:00"
    assert "FM010700" in products[0].raw_taf
