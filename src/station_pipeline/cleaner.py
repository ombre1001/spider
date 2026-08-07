from __future__ import annotations

import csv
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from pypinyin import Style, lazy_pinyin

from .models import CleanStation, RawStation

CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
SPACE_RE = re.compile(r"\s+")
PHONE_RE = re.compile(r"^[0-9+\-() ]{5,32}$")

PROVINCE_PATTERN = re.compile(
    r"^(北京市|天津市|上海市|重庆市|"
    r"内蒙古自治区|广西壮族自治区|西藏自治区|宁夏回族自治区|新疆维吾尔自治区|"
    r"香港特别行政区|澳门特别行政区|台湾省|"
    r"[^省市]{2,8}省)"
)
CITY_PATTERN = re.compile(
    r"(?:省|自治区|特别行政区)(.{1,12}?)(?:市|自治州|地区|盟)"
)
MUNICIPALITIES = {"北京市": "北京", "天津市": "天津", "上海市": "上海", "重庆市": "重庆"}
DISTRICT_PATTERN = re.compile(r"([^省市县区旗盟州]{1,10}(?:区|县|旗))")


@dataclass(slots=True)
class CleanReport:
    input_count: int
    output_count: int
    duplicate_count: int
    rejected_count: int
    rejected: list[dict[str, str]]

    def to_dict(self) -> dict:
        return {
            "input_count": self.input_count,
            "output_count": self.output_count,
            "duplicate_count": self.duplicate_count,
            "rejected_count": self.rejected_count,
            "rejected": self.rejected,
        }


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "")
    value = CONTROL_RE.sub(" ", value)
    return SPACE_RE.sub(" ", value).strip()


def normalized_station_name(value: str) -> str:
    return normalize_text(value).replace(" ", "")


def service_flag(value: str) -> int:
    value = normalize_text(str(value)).upper()
    return int(value in {"1", "Y", "YES", "TRUE", "是", "有", "√", "办理"})


def administrative_parts(address: str) -> tuple[str, str, str]:
    province_match = PROVINCE_PATTERN.search(address)
    province = province_match.group(1) if province_match else ""
    if province in MUNICIPALITIES:
        city = MUNICIPALITIES[province]
    else:
        city_match = CITY_PATTERN.search(address)
        city = city_match.group(1) if city_match else ""
    district_match = DISTRICT_PATTERN.search(address)
    district = district_match.group(1) if district_match else ""
    return province, city, district


def _pinyin(value: str) -> tuple[str, str]:
    syllables = lazy_pinyin(value, style=Style.NORMAL, errors="ignore")
    initials = lazy_pinyin(value, style=Style.FIRST_LETTER, errors="ignore")
    return "".join(syllables).lower(), "".join(initials).lower()


def clean_record(raw: RawStation) -> CleanStation:
    name = normalize_text(raw.name)
    address = normalize_text(raw.address)
    bureau = normalize_text(raw.railway_bureau)
    phone = normalize_text(raw.phone)
    if not name or len(name) > 80:
        raise ValueError("station name is empty or too long")
    if not address or len(address) > 255:
        raise ValueError("station address is empty or too long")
    if phone and not PHONE_RE.fullmatch(phone):
        phone = ""
    normalized_name = normalized_station_name(name)
    identity_material = f"{normalized_name}|{address}"
    identity_key = hashlib.sha256(identity_material.encode("utf-8")).hexdigest()
    station_code = f"LOCAL-{identity_key[:12].upper()}"
    pinyin, initials = _pinyin(normalized_name)
    province, city, district = administrative_parts(address)
    return CleanStation(
        identity_key=identity_key,
        station_code=station_code,
        name=name,
        normalized_name=normalized_name,
        pinyin=pinyin,
        pinyin_initial=initials,
        province=province,
        city=city,
        district=district,
        address=address,
        railway_bureau=bureau,
        station_category=raw.category if raw.category in {"STATION", "HALT_POINT"} else "STATION",
        passenger_service=service_flag(raw.passenger_service_raw),
        luggage_service=service_flag(raw.luggage_service_raw),
        parcel_service=service_flag(raw.parcel_service_raw),
        phone=phone,
        source_url=normalize_text(raw.source_url),
        source_hash=normalize_text(raw.source_hash),
        source_fetched_at=normalize_text(raw.source_fetched_at),
    )


def _richness(record: CleanStation) -> tuple[int, int]:
    populated = sum(
        bool(value)
        for value in (
            record.province,
            record.city,
            record.district,
            record.railway_bureau,
            record.phone,
        )
    )
    services = record.passenger_service + record.luggage_service + record.parcel_service
    return populated, services


def clean_records(raw_records: list[RawStation]) -> tuple[list[CleanStation], CleanReport]:
    unique: dict[str, CleanStation] = {}
    rejected: list[dict[str, str]] = []
    duplicate_count = 0
    for index, raw in enumerate(raw_records, start=1):
        try:
            clean = clean_record(raw)
        except ValueError as exc:
            rejected.append({"row": str(index), "name": raw.name, "reason": str(exc)})
            continue
        existing = unique.get(clean.identity_key)
        if existing:
            duplicate_count += 1
            if _richness(clean) > _richness(existing):
                unique[clean.identity_key] = clean
        else:
            unique[clean.identity_key] = clean
    output = sorted(unique.values(), key=lambda item: (item.pinyin, item.name, item.address))
    report = CleanReport(
        input_count=len(raw_records),
        output_count=len(output),
        duplicate_count=duplicate_count,
        rejected_count=len(rejected),
        rejected=rejected,
    )
    return output, report


def read_jsonl(path: Path) -> list[RawStation]:
    records: list[RawStation] = []
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                records.append(RawStation.from_dict(json.loads(line)))
            except (json.JSONDecodeError, TypeError) as exc:
                raise ValueError(f"invalid JSONL at line {line_number}: {exc}") from exc
    return records


def write_clean_csv(records: list[CleanStation], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=CleanStation.csv_fields())
        writer.writeheader()
        writer.writerows(record.to_dict() for record in records)


def write_rejected_csv(report: CleanReport, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["row", "name", "reason"])
        writer.writeheader()
        writer.writerows(report.rejected)


def read_clean_csv(path: Path) -> list[CleanStation]:
    records: list[CleanStation] = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            for field in ("passenger_service", "luggage_service", "parcel_service"):
                row[field] = int(row[field])
            records.append(CleanStation(**row))
    return records
