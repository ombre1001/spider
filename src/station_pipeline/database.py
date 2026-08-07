from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pymysql
from pymysql.connections import Connection

from .models import CleanStation


@dataclass(slots=True)
class DbConfig:
    host: str
    port: int
    database: str
    user: str
    password: str

    @classmethod
    def from_env(cls) -> "DbConfig":
        required = ["RAILGO_DB_NAME", "RAILGO_DB_USER", "RAILGO_DB_PASSWORD"]
        missing = [name for name in required if not os.getenv(name)]
        if missing:
            raise ValueError(f"missing environment variables: {', '.join(missing)}")
        return cls(
            host=os.getenv("RAILGO_DB_HOST", "127.0.0.1"),
            port=int(os.getenv("RAILGO_DB_PORT", "3306")),
            database=os.environ["RAILGO_DB_NAME"],
            user=os.environ["RAILGO_DB_USER"],
            password=os.environ["RAILGO_DB_PASSWORD"],
        )


def connect(config: DbConfig, database: bool = True) -> Connection:
    return pymysql.connect(
        host=config.host,
        port=config.port,
        user=config.user,
        password=config.password,
        database=config.database if database else None,
        charset="utf8mb4",
        autocommit=False,
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=5,
        read_timeout=30,
        write_timeout=30,
    )


def apply_schema(config: DbConfig, schema_path: Path) -> None:
    sql = schema_path.read_text(encoding="utf-8")
    statements = [statement.strip() for statement in sql.split(";") if statement.strip()]
    connection = connect(config)
    try:
        with connection.cursor() as cursor:
            for statement in statements:
                cursor.execute(statement)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _content_tuple(record: CleanStation) -> tuple[Any, ...]:
    return (
        record.name,
        record.normalized_name,
        record.pinyin,
        record.pinyin_initial,
        record.province,
        record.city,
        record.district,
        record.address,
        record.railway_bureau,
        record.passenger_service,
        record.luggage_service,
        record.parcel_service,
        record.source_url,
        record.source_hash,
    )


def preview(connection: Connection, records: list[CleanStation]) -> dict[str, int]:
    if not records:
        return {"total": 0, "new": 0, "updated": 0, "unchanged": 0}
    existing: dict[str, dict] = {}
    with connection.cursor() as cursor:
        keys = [record.station_code for record in records]
        for offset in range(0, len(keys), 500):
            chunk = keys[offset : offset + 500]
            placeholders = ",".join(["%s"] * len(chunk))
            cursor.execute(
                f"""
                SELECT station_code, name, normalized_name, pinyin, pinyin_initial,
                       province, city, district, address, railway_bureau,
                       passenger_service, luggage_service, parcel_service,
                       source_url, source_hash
                FROM station WHERE station_code IN ({placeholders})
                """,
                chunk,
            )
            for row in cursor.fetchall():
                existing[row["station_code"]] = row
    new_count = updated_count = unchanged_count = 0
    compare_fields = (
        "name", "normalized_name", "pinyin", "pinyin_initial", "province", "city",
        "district", "address", "railway_bureau", "passenger_service",
        "luggage_service", "parcel_service", "source_url", "source_hash",
    )
    for record in records:
        row = existing.get(record.station_code)
        if row is None:
            new_count += 1
        elif tuple(row[field] if row[field] is not None else "" for field in compare_fields) == _content_tuple(record):
            unchanged_count += 1
        else:
            updated_count += 1
    return {
        "total": len(records),
        "new": new_count,
        "updated": updated_count,
        "unchanged": unchanged_count,
    }


STATION_VALUES = """
    station_code, name, normalized_name, pinyin, pinyin_initial,
    province, city, district, address, railway_bureau,
    passenger_service, luggage_service, parcel_service, status,
    source_url, source_hash, source_fetched_at
"""


def _record_values(record: CleanStation) -> tuple[Any, ...]:
    fetched_at: datetime | None = None
    if record.source_fetched_at:
        fetched_at = datetime.fromisoformat(record.source_fetched_at.replace("Z", "+00:00"))
        if fetched_at.tzinfo is not None:
            fetched_at = fetched_at.astimezone(timezone.utc).replace(tzinfo=None)
    return (
        record.station_code, record.name, record.normalized_name,
        record.pinyin or None, record.pinyin_initial or None, record.province or None,
        record.city or None, record.district or None, record.address,
        record.railway_bureau or None,
        record.passenger_service, record.luggage_service, record.parcel_service,
        "ACTIVE", record.source_url or None, record.source_hash or None,
        fetched_at,
    )


def import_records(
    connection: Connection,
    records: list[CleanStation],
    source_url: str,
    deactivate_missing: bool = False,
) -> dict[str, Any]:
    if not records:
        raise ValueError("refusing to import an empty dataset")
    stats = preview(connection, records)
    batch_id = str(uuid.uuid4())
    content_hash = records[0].source_hash if len({r.source_hash for r in records}) == 1 else None

    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO station_sync_log
              (batch_id, source, source_url, started_at, result, total_count,
               new_count, updated_count, unchanged_count, content_hash)
            VALUES (%s, 'OFFICIAL_PASSENGER_STATION_PAGES', %s, %s, 'RUNNING',
                    %s, %s, %s, %s, %s)
            """,
            (
                batch_id, source_url, datetime.now(), stats["total"], stats["new"],
                stats["updated"], stats["unchanged"], content_hash,
            ),
        )
    connection.commit()

    placeholders = ",".join(["%s"] * 17)
    try:
        with connection.cursor() as cursor:
            cursor.executemany(
                f"""
                INSERT INTO station_import_staging_v2
                  (batch_id, {STATION_VALUES})
                VALUES (%s, {placeholders})
                """,
                [(batch_id, *_record_values(record)) for record in records],
            )
            cursor.executemany(
                f"""
                INSERT INTO station ({STATION_VALUES})
                VALUES ({placeholders})
                ON DUPLICATE KEY UPDATE
                  name=VALUES(name),
                  normalized_name=VALUES(normalized_name),
                  pinyin=VALUES(pinyin),
                  pinyin_initial=VALUES(pinyin_initial),
                  province=VALUES(province),
                  city=VALUES(city),
                  district=VALUES(district),
                  address=VALUES(address),
                  railway_bureau=VALUES(railway_bureau),
                  passenger_service=VALUES(passenger_service),
                  luggage_service=VALUES(luggage_service),
                  parcel_service=VALUES(parcel_service),
                  status='ACTIVE',
                  source_url=VALUES(source_url),
                  source_hash=VALUES(source_hash),
                  source_fetched_at=VALUES(source_fetched_at)
                """,
                [_record_values(record) for record in records],
            )
            deactivated = 0
            if deactivate_missing:
                cursor.execute(
                    """
                    UPDATE station s
                    LEFT JOIN station_import_staging_v2 st
                      ON st.batch_id=%s AND st.station_code=s.station_code
                    SET s.status='DISABLED'
                    WHERE s.source_url LIKE '%%12306.cn%%'
                      AND st.station_code IS NULL
                      AND s.status='ACTIVE'
                    """,
                    (batch_id,),
                )
                deactivated = cursor.rowcount
            cursor.execute(
                """
                UPDATE station_sync_log
                SET finished_at=%s, result='SUCCESS', deactivated_count=%s
                WHERE batch_id=%s
                """,
                (datetime.now(), deactivated, batch_id),
            )
        connection.commit()
    except Exception as exc:
        connection.rollback()
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE station_sync_log
                SET finished_at=%s, result='FAILED', failed_count=%s, error_message=%s
                WHERE batch_id=%s
                """,
                (datetime.now(), len(records), str(exc)[:2000], batch_id),
            )
        connection.commit()
        raise
    stats.update({"batch_id": batch_id, "deactivated": deactivated})
    return stats
