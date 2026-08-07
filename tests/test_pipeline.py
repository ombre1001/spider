from pathlib import Path

from station_pipeline.cleaner import administrative_parts, clean_records, normalize_text
from station_pipeline.crawler import parse_station_page
from station_pipeline.database import STATION_VALUES, _record_values

FIXTURE = Path(__file__).parent / "fixtures/jinan_station.html"
URL = "https://kyfw.12306.cn/mormhweb/kyyyz/jinan/example.html"


def test_parse_station_table():
    records = parse_station_page(FIXTURE.read_bytes(), URL, "2026-07-27T00:00:00+00:00")
    assert len(records) == 2
    assert records[0].name == "济南"
    assert records[0].railway_bureau == "济南局集团公司"
    assert records[0].passenger_service_raw == "1"
    assert records[1].luggage_service_raw == "0"


def test_clean_and_deduplicate():
    raw = parse_station_page(FIXTURE.read_bytes(), URL, "2026-07-27T00:00:00+00:00")
    clean, report = clean_records([raw[0], raw[0], raw[1]])
    assert report.input_count == 3
    assert report.output_count == 2
    assert report.duplicate_count == 1
    assert clean[0].station_code.startswith("LOCAL-")
    assert {item.pinyin for item in clean} == {"jinan", "jinanxi"}


def test_normalization_and_administrative_parts():
    assert normalize_text("  济南\u3000西\n站  ") == "济南 西 站"
    assert administrative_parts("山东省济南市槐荫区齐鲁大道6号") == (
        "山东省",
        "济南",
        "槐荫区",
    )
    assert administrative_parts("甘肃省兰州市城关区天水路") == (
        "甘肃省",
        "兰州",
        "城关区",
    )


def test_database_mapping_matches_backend_station_table():
    raw = parse_station_page(FIXTURE.read_bytes(), URL, "2026-07-27T00:00:00+00:00")
    clean, _ = clean_records(raw)
    values = _record_values(clean[0])

    assert len(values) == 17
    assert "station_code" in STATION_VALUES
    assert "identity_key" not in STATION_VALUES
    assert "station_category" not in STATION_VALUES
    assert "phone" not in STATION_VALUES
    assert values[13] == "ACTIVE"
