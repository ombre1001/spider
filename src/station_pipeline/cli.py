from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .cleaner import (
    clean_records,
    read_clean_csv,
    read_jsonl,
    write_clean_csv,
    write_rejected_csv,
)
from .crawler import DEFAULT_INDEX_URL, crawl, parse_snapshot_directory, write_jsonl
from .database import DbConfig, apply_schema, connect, import_records, preview


def _print(value: dict) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _add_database_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--env-file",
        type=Path,
        help="optional KEY=VALUE file; existing environment variables take priority",
    )


def _load_env(path: Path | None) -> None:
    if not path:
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="railgo-stations")
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser("fetch", help="low-frequency fetch and parse official public pages")
    fetch.add_argument("--index-url", default=DEFAULT_INDEX_URL)
    fetch.add_argument("--snapshot-dir", type=Path, default=Path("data/raw/snapshots"))
    fetch.add_argument("--output", type=Path, default=Path("data/raw/stations_raw.jsonl"))
    fetch.add_argument("--delay-min", type=float, default=1.0)
    fetch.add_argument("--delay-max", type=float, default=2.0)
    fetch.add_argument("--max-pages", type=int, default=120)
    fetch.add_argument("--timeout", type=float, default=20.0)
    fetch.add_argument(
        "--user-agent",
        default="RailGo-Course-Project/1.0 (low-frequency public-page collector)",
    )

    parse = sub.add_parser("parse-snapshots", help="re-parse saved HTML without network")
    parse.add_argument("--snapshot-dir", type=Path, required=True)
    parse.add_argument("--output", type=Path, default=Path("data/raw/stations_raw.jsonl"))

    clean = sub.add_parser("clean", help="normalize, validate, enrich and deduplicate JSONL")
    clean.add_argument("--input", type=Path, default=Path("data/raw/stations_raw.jsonl"))
    clean.add_argument("--output", type=Path, default=Path("data/processed/stations_clean.csv"))
    clean.add_argument("--rejected", type=Path, default=Path("data/processed/stations_rejected.csv"))
    clean.add_argument("--report", type=Path, default=Path("data/processed/clean_report.json"))

    schema = sub.add_parser("schema", help="create station tables")
    _add_database_arguments(schema)
    schema.add_argument(
        "--sql",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "sql/001_station_schema.sql",
    )

    preview_parser = sub.add_parser("preview", help="read-only database diff")
    _add_database_arguments(preview_parser)
    preview_parser.add_argument("--input", type=Path, default=Path("data/processed/stations_clean.csv"))

    importer = sub.add_parser("import", help="transactionally merge clean CSV into MySQL")
    _add_database_arguments(importer)
    importer.add_argument("--input", type=Path, default=Path("data/processed/stations_clean.csv"))
    importer.add_argument("--source-url", default=DEFAULT_INDEX_URL)
    importer.add_argument("--apply", action="store_true", help="required to write to MySQL")
    importer.add_argument(
        "--deactivate-missing",
        action="store_true",
        help="mark previously imported 12306 rows missing from this full dataset DISABLED",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command == "fetch":
        result = crawl(
            args.index_url, args.snapshot_dir, args.delay_min, args.delay_max,
            args.max_pages, args.timeout, args.user_agent,
        )
        write_jsonl(result.records, args.output)
        _print(
            {
                "records": len(result.records),
                "pages": len(result.visited_urls),
                "errors": result.errors,
                "output": str(args.output),
            }
        )
        return
    if args.command == "parse-snapshots":
        result = parse_snapshot_directory(args.snapshot_dir)
        write_jsonl(result.records, args.output)
        _print({"records": len(result.records), "errors": result.errors, "output": str(args.output)})
        return
    if args.command == "clean":
        records, report = clean_records(read_jsonl(args.input))
        write_clean_csv(records, args.output)
        write_rejected_csv(report, args.rejected)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        _print({**report.to_dict(), "output": str(args.output)})
        return

    _load_env(args.env_file)
    config = DbConfig.from_env()
    if args.command == "schema":
        apply_schema(config, args.sql)
        _print({"status": "ok", "schema": str(args.sql)})
        return

    records = read_clean_csv(args.input)
    connection = connect(config)
    try:
        stats = preview(connection, records)
        if args.command == "preview" or not args.apply:
            _print({**stats, "applied": False})
            return
        result = import_records(connection, records, args.source_url, args.deactivate_missing)
        _print({**result, "applied": True})
    finally:
        connection.close()
