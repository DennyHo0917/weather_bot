from __future__ import annotations

from dataclasses import dataclass

from pm_path_arb.temperature.models import TemperatureCityProfile


@dataclass(frozen=True, slots=True)
class StationRegistryRecord:
    canonical_name: str
    latitude: float
    longitude: float
    city_names: tuple[str, ...]
    country_codes: tuple[str, ...] = ()
    station_ids: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StationRegistryMatch:
    record: StationRegistryRecord
    matched_value: str
    matched_field: str


def _record(
    canonical_name: str,
    *,
    latitude: float,
    longitude: float,
    city_names: tuple[str, ...],
    country_codes: tuple[str, ...] = (),
    station_ids: tuple[str, ...] = (),
    aliases: tuple[str, ...] = (),
) -> StationRegistryRecord:
    return StationRegistryRecord(
        canonical_name=canonical_name,
        latitude=latitude,
        longitude=longitude,
        city_names=city_names,
        country_codes=country_codes,
        station_ids=station_ids,
        aliases=aliases,
    )


_STATION_REGISTRY: tuple[StationRegistryRecord, ...] = (
    _record(
        "Heathrow Airport",
        latitude=51.4706,
        longitude=-0.4619,
        city_names=("london",),
        country_codes=("GB",),
        station_ids=("LHR", "EGLL", "03772"),
        aliases=("heathrow", "heathrow airport", "london heathrow", "london heathrow airport"),
    ),
    _record(
        "LaGuardia Airport",
        latitude=40.7769,
        longitude=-73.8740,
        city_names=("new york", "new york city", "nyc"),
        country_codes=("US",),
        station_ids=("LGA", "KLGA"),
        aliases=("laguardia", "laguardia airport", "new york laguardia", "new york laguardia airport"),
    ),
    _record(
        "Toronto Pearson Airport",
        latitude=43.6777,
        longitude=-79.6248,
        city_names=("toronto",),
        country_codes=("CA",),
        station_ids=("YYZ", "CYYZ"),
        aliases=("pearson", "pearson airport", "toronto pearson", "toronto pearson airport"),
    ),
    _record(
        "Vancouver International Airport",
        latitude=49.1951,
        longitude=-123.1779,
        city_names=("vancouver",),
        country_codes=("CA",),
        station_ids=("YVR", "CYVR"),
        aliases=("vancouver airport", "vancouver international", "vancouver international airport"),
    ),
    _record(
        "San Francisco International Airport",
        latitude=37.6213,
        longitude=-122.3790,
        city_names=("san francisco",),
        country_codes=("US",),
        station_ids=("SFO", "KSFO"),
        aliases=("sfo", "san francisco airport", "san francisco international", "san francisco international airport"),
    ),
    _record(
        "Los Angeles International Airport",
        latitude=33.9425,
        longitude=-118.4081,
        city_names=("los angeles",),
        country_codes=("US",),
        station_ids=("LAX", "KLAX"),
        aliases=("lax", "los angeles airport", "los angeles international", "los angeles international airport"),
    ),
    _record(
        "O'Hare International Airport",
        latitude=41.9742,
        longitude=-87.9073,
        city_names=("chicago",),
        country_codes=("US",),
        station_ids=("ORD", "KORD"),
        aliases=("o hare", "ohare", "o'hare", "ohare airport", "o'hare airport", "chicago o'hare"),
    ),
    _record(
        "Boston Logan Airport",
        latitude=42.3656,
        longitude=-71.0096,
        city_names=("boston",),
        country_codes=("US",),
        station_ids=("BOS", "KBOS"),
        aliases=("logan", "logan airport", "boston logan", "boston logan airport"),
    ),
    _record(
        "Miami International Airport",
        latitude=25.7959,
        longitude=-80.2870,
        city_names=("miami",),
        country_codes=("US",),
        station_ids=("MIA", "KMIA"),
        aliases=("mia", "miami airport", "miami international", "miami international airport"),
    ),
    _record(
        "Dallas/Fort Worth International Airport",
        latitude=32.8998,
        longitude=-97.0403,
        city_names=("dallas", "fort worth"),
        country_codes=("US",),
        station_ids=("DFW", "KDFW"),
        aliases=("dfw", "dallas fort worth", "dallas fort worth airport", "dallas/fort worth"),
    ),
    _record(
        "Seattle-Tacoma International Airport",
        latitude=47.4502,
        longitude=-122.3088,
        city_names=("seattle",),
        country_codes=("US",),
        station_ids=("SEA", "KSEA"),
        aliases=("sea", "seatac", "sea tac", "seattle airport", "seattle tacoma"),
    ),
    _record(
        "Hartsfield-Jackson Atlanta International Airport",
        latitude=33.6407,
        longitude=-84.4277,
        city_names=("atlanta",),
        country_codes=("US",),
        station_ids=("ATL", "KATL"),
        aliases=("atl", "atlanta airport", "hartsfield", "hartsfield jackson"),
    ),
    _record(
        "Ronald Reagan Washington National Airport",
        latitude=38.8512,
        longitude=-77.0402,
        city_names=("washington", "washington dc", "washington d c"),
        country_codes=("US",),
        station_ids=("DCA", "KDCA"),
        aliases=("dca", "reagan", "reagan national", "washington national airport"),
    ),
    _record(
        "George Bush Intercontinental Airport",
        latitude=29.9902,
        longitude=-95.3368,
        city_names=("houston",),
        country_codes=("US",),
        station_ids=("IAH", "KIAH"),
        aliases=("iah", "intercontinental", "houston intercontinental", "george bush intercontinental"),
    ),
    _record(
        "Shanghai Hongqiao International Airport",
        latitude=31.1979,
        longitude=121.3363,
        city_names=("shanghai",),
        country_codes=("CN",),
        station_ids=("SHA", "ZSSS"),
        aliases=("hongqiao", "hongqiao airport", "shanghai hongqiao", "shanghai hongqiao airport"),
    ),
    _record(
        "Shanghai Pudong International Airport",
        latitude=31.1443,
        longitude=121.8083,
        city_names=("shanghai",),
        country_codes=("CN",),
        station_ids=("PVG", "ZSPD"),
        aliases=("pudong", "pudong airport", "shanghai pudong", "shanghai pudong airport"),
    ),
    _record(
        "Tokyo Haneda Airport",
        latitude=35.5494,
        longitude=139.7798,
        city_names=("tokyo",),
        country_codes=("JP",),
        station_ids=("HND", "RJTT"),
        aliases=("haneda", "haneda airport", "tokyo haneda", "tokyo haneda airport"),
    ),
    _record(
        "Narita International Airport",
        latitude=35.7720,
        longitude=140.3929,
        city_names=("tokyo",),
        country_codes=("JP",),
        station_ids=("NRT", "RJAA"),
        aliases=("narita", "narita airport", "tokyo narita", "tokyo narita airport"),
    ),
    _record(
        "Hong Kong International Airport",
        latitude=22.3080,
        longitude=113.9185,
        city_names=("hong kong", "hk"),
        country_codes=("HK", "CN"),
        station_ids=("HKG", "VHHH"),
        aliases=("hkg", "hong kong airport", "hong kong international", "hong kong international airport"),
    ),
    _record(
        "Singapore Changi Airport",
        latitude=1.3644,
        longitude=103.9915,
        city_names=("singapore",),
        country_codes=("SG",),
        station_ids=("SIN", "WSSS"),
        aliases=("sin", "changi", "changi airport", "singapore changi", "singapore changi airport"),
    ),
    _record(
        "Amsterdam Airport Schiphol",
        latitude=52.3105,
        longitude=4.7683,
        city_names=("amsterdam",),
        country_codes=("NL",),
        station_ids=("AMS", "EHAM"),
        aliases=("schiphol", "schiphol airport", "amsterdam schiphol", "amsterdam airport"),
    ),
    _record(
        "Paris Charles de Gaulle Airport",
        latitude=49.0097,
        longitude=2.5479,
        city_names=("paris",),
        country_codes=("FR",),
        station_ids=("CDG", "LFPG"),
        aliases=("cdg", "charles de gaulle", "charles de gaulle airport", "paris cdg"),
    ),
    _record(
        "Frankfurt Airport",
        latitude=50.0379,
        longitude=8.5622,
        city_names=("frankfurt",),
        country_codes=("DE",),
        station_ids=("FRA", "EDDF"),
        aliases=("fra", "frankfurt airport"),
    ),
    _record(
        "Adolfo Suarez Madrid-Barajas Airport",
        latitude=40.4983,
        longitude=-3.5676,
        city_names=("madrid",),
        country_codes=("ES",),
        station_ids=("MAD", "LEMD"),
        aliases=("mad", "barajas", "barajas airport", "madrid barajas"),
    ),
    _record(
        "Rome Fiumicino Airport",
        latitude=41.8003,
        longitude=12.2389,
        city_names=("rome",),
        country_codes=("IT",),
        station_ids=("FCO", "LIRF"),
        aliases=("fco", "fiumicino", "fiumicino airport", "rome fiumicino"),
    ),
    _record(
        "Dublin Airport",
        latitude=53.4213,
        longitude=-6.2701,
        city_names=("dublin",),
        country_codes=("IE",),
        station_ids=("DUB", "EIDW"),
        aliases=("dub", "dublin airport"),
    ),
    _record(
        "Berlin Brandenburg Airport",
        latitude=52.3667,
        longitude=13.5033,
        city_names=("berlin",),
        country_codes=("DE",),
        station_ids=("BER", "EDDB"),
        aliases=("ber", "berlin airport", "berlin brandenburg", "berlin brandenburg airport"),
    ),
    _record(
        "Cape Town International Airport",
        latitude=-33.9648,
        longitude=18.6017,
        city_names=("cape town",),
        country_codes=("ZA",),
        station_ids=("CPT", "FACT"),
        aliases=("cpt", "cape town airport", "cape town international", "cape town international airport"),
    ),
    _record(
        "Murtala Muhammed International Airport",
        latitude=6.5774,
        longitude=3.3212,
        city_names=("lagos",),
        country_codes=("NG",),
        station_ids=("LOS", "DNMM"),
        aliases=(
            "los",
            "lagos airport",
            "murtala muhammed",
            "murtala mohammed",
            "murtala muhammed airport",
            "murtala mohammed airport",
            "murtala muhammed international airport",
            "murtala mohammed international airport",
        ),
    ),
    _record(
        "King Abdulaziz International Airport",
        latitude=21.6702,
        longitude=39.1525,
        city_names=("jeddah",),
        country_codes=("SA",),
        station_ids=("JED", "OEJN"),
        aliases=(
            "jed",
            "jeddah airport",
            "king abdulaziz",
            "king abdulaziz airport",
            "king abdulaziz international",
            "king abdulaziz international airport",
            "jeddah king abdulaziz",
        ),
    ),
)


class TemperatureStationRegistry:
    def lookup_by_station_id(
        self,
        *,
        city: TemperatureCityProfile,
        station_id: str,
    ) -> StationRegistryMatch | None:
        normalized_id = _normalize_station_id(station_id)
        if not normalized_id:
            return None
        for record in _STATION_REGISTRY:
            if not _record_matches_city(record=record, city=city):
                continue
            if normalized_id in {_normalize_station_id(value) for value in record.station_ids}:
                return StationRegistryMatch(
                    record=record,
                    matched_value=station_id,
                    matched_field="station_id",
                )
        return None

    def lookup_by_station_name(
        self,
        *,
        city: TemperatureCityProfile,
        station_name: str,
    ) -> StationRegistryMatch | None:
        normalized_name = _normalize_text(station_name)
        if not normalized_name:
            return None
        query_tokens = _meaningful_tokens(normalized_name)
        if not query_tokens:
            return None
        for record in _STATION_REGISTRY:
            if not _record_matches_city(record=record, city=city):
                continue
            for candidate_name in (record.canonical_name, *record.aliases):
                candidate_normalized = _normalize_text(candidate_name)
                candidate_tokens = _meaningful_tokens(candidate_normalized)
                if normalized_name == candidate_normalized or query_tokens.issubset(candidate_tokens):
                    return StationRegistryMatch(
                        record=record,
                        matched_value=station_name,
                        matched_field="station_name",
                    )
        return None


def _record_matches_city(*, record: StationRegistryRecord, city: TemperatureCityProfile) -> bool:
    if record.country_codes and city.country_code and city.country_code.upper() not in record.country_codes:
        return False
    city_candidates = {
        _normalize_text(value)
        for value in (
            city.city_key,
            city.requested_name,
            city.display_name,
            city.country,
            city.admin1,
            *city.market_terms,
        )
        if value
    }
    for city_name in record.city_names:
        normalized_city_name = _normalize_text(city_name)
        if normalized_city_name in city_candidates:
            return True
        if any(normalized_city_name in candidate for candidate in city_candidates):
            return True
    return False


def _meaningful_tokens(value: str) -> set[str]:
    return {
        token
        for token in _normalize_text(value).split()
        if token and token not in {"airport", "station", "weather", "international", "the"}
    }


def _normalize_text(value: str) -> str:
    return " ".join(part for part in "".join(ch if ch.isalnum() else " " for ch in value.casefold()).split() if part)


def _normalize_station_id(value: str) -> str:
    return "".join(ch for ch in value.upper() if ch.isalnum())
