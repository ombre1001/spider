from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any


@dataclass(slots=True)
class RawStation:
    name: str
    address: str
    railway_bureau: str
    category: str
    passenger_service_raw: str
    luggage_service_raw: str
    parcel_service_raw: str
    phone: str
    source_url: str
    source_hash: str
    source_fetched_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "RawStation":
        allowed = {field.name for field in fields(cls)}
        return cls(**{key: value.get(key, "") for key in allowed})


@dataclass(slots=True)
class CleanStation:
    identity_key: str
    station_code: str
    name: str
    normalized_name: str
    pinyin: str
    pinyin_initial: str
    province: str
    city: str
    district: str
    address: str
    railway_bureau: str
    station_category: str
    passenger_service: int
    luggage_service: int
    parcel_service: int
    phone: str
    source_url: str
    source_hash: str
    source_fetched_at: str

    @classmethod
    def csv_fields(cls) -> list[str]:
        return [field.name for field in fields(cls)]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

