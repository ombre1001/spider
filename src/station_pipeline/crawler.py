from __future__ import annotations

import hashlib
import json
import random
import re
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .models import RawStation

DEFAULT_INDEX_URL = "https://kyfw.12306.cn/mormhweb/kyyyz/"
ALLOWED_HOSTS = {"kyfw.12306.cn", "www.12306.cn"}

BUREAU_BY_SLUG = {
    "ky_heb": "哈尔滨局集团公司",
    "haerbin": "哈尔滨局集团公司",
    "shenyang": "沈阳局集团公司",
    "beijing": "北京局集团公司",
    "taiyuan": "太原局集团公司",
    "huhehaote": "呼和浩特局集团公司",
    "heht": "呼和浩特局集团公司",
    "zhengzhou": "郑州局集团公司",
    "wuhan": "武汉局集团公司",
    "xian": "西安局集团公司",
    "jinan": "济南局集团公司",
    "shanghai": "上海局集团公司",
    "nanchang": "南昌局集团公司",
    "guangtie": "广州局集团公司",
    "nanning": "南宁局集团公司",
    "chengdu": "成都局集团公司",
    "kunming": "昆明局集团公司",
    "lanzhou": "兰州局集团公司",
    "wlmq": "乌鲁木齐局集团公司",
    "qinzang": "青藏集团公司",
}


@dataclass(slots=True)
class CrawlResult:
    records: list[RawStation]
    visited_urls: list[str]
    response_hashes: list[str]
    errors: list[dict[str, str]]


def _canonical_url(url: str) -> str:
    parsed = urlparse(url)
    scheme = "https"
    host = parsed.netloc.lower()
    path = parsed.path.replace("//", "/")
    return urlunparse((scheme, host, path, "", "", ""))


def _page_bureau(url: str) -> str:
    parts = [part for part in urlparse(url).path.lower().split("/") if part]
    for part in parts:
        if part in BUREAU_BY_SLUG:
            return BUREAU_BY_SLUG[part]
    return ""


def _page_category(url: str, soup: BeautifulSoup) -> str:
    text = " ".join(
        item for item in [soup.title.get_text(" ", strip=True) if soup.title else "", url] if item
    )
    if "乘降所" in text:
        return "HALT_POINT"
    match = re.search(r"t20100124_(\d+)\.html", url)
    if match:
        page_id = int(match.group(1))
        if page_id == 1161:
            return "STATION"
        if 1162 <= page_id <= 1196:
            return "STATION" if page_id % 2 == 0 else "HALT_POINT"
    return "STATION"


def _cell_texts(row) -> list[str]:
    return [" ".join(cell.stripped_strings) for cell in row.find_all(["td", "th"])]


def _is_service(value: str) -> int:
    compact = value.replace(" ", "")
    return int(any(mark in compact for mark in ("√", "是", "办理", "有", "Y", "1")))


def parse_station_page(
    html: bytes,
    source_url: str,
    fetched_at: str | None = None,
) -> list[RawStation]:
    source_hash = hashlib.sha256(html).hexdigest()
    soup = BeautifulSoup(html, "lxml")
    bureau = _page_bureau(source_url)
    category = _page_category(source_url, soup)
    fetched_at = fetched_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    records: list[RawStation] = []

    candidate_tables = [
        table
        for table in soup.find_all("table")
        if "站名" in table.get_text(" ", strip=True)
        and ("地址" in table.get_text(" ", strip=True) or "车站地址" in table.get_text(" ", strip=True))
    ]
    candidate_ids = {id(table) for table in candidate_tables}
    leaf_tables = [
        table
        for table in candidate_tables
        if not any(id(descendant) in candidate_ids for descendant in table.find_all("table"))
    ]
    for table in leaf_tables:
        table_text = table.get_text(" ", strip=True)
        for row in table.find_all("tr"):
            cells = _cell_texts(row)
            if len(cells) < 2 or "站名" in "".join(cells[:2]):
                continue

            row_bureau = bureau
            phone = ""
            if len(cells) >= 7:
                row_bureau = cells[0] or bureau
                name, address, phone = cells[1], cells[2], cells[3]
                passenger, luggage, parcel = cells[-3:]
            elif len(cells) >= 5:
                name, address = cells[0], cells[1]
                passenger, luggage, parcel = cells[-3:]
            else:
                continue

            name = name.strip()
            address = address.strip()
            if not name or name in {"铁路局", "车站"} or not address:
                continue
            records.append(
                RawStation(
                    name=name,
                    address=address,
                    railway_bureau=row_bureau,
                    category=category,
                    passenger_service_raw=str(_is_service(passenger)),
                    luggage_service_raw=str(_is_service(luggage)),
                    parcel_service_raw=str(_is_service(parcel)),
                    phone=phone.strip(),
                    source_url=source_url,
                    source_hash=source_hash,
                    source_fetched_at=fetched_at,
                )
            )
    return records


def discover_links(html: bytes, base_url: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    links: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        candidate = _canonical_url(urljoin(base_url, anchor["href"]))
        parsed = urlparse(candidate)
        if parsed.netloc not in ALLOWED_HOSTS:
            continue
        if "/mormhweb/kyyyz/" not in parsed.path:
            continue
        if parsed.path.endswith((".jpg", ".jpeg", ".png", ".gif", ".css", ".js")):
            continue
        links.add(candidate)
    return sorted(links)


def build_session(user_agent: str) -> requests.Session:
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
    )
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
    )
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def crawl(
    index_url: str,
    snapshot_dir: Path,
    delay_min: float,
    delay_max: float,
    max_pages: int,
    timeout: float,
    user_agent: str,
) -> CrawlResult:
    if delay_min < 0 or delay_max < delay_min:
        raise ValueError("delay range is invalid")
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    session = build_session(user_agent)
    queue = deque([_canonical_url(index_url)])
    queued = set(queue)
    visited: list[str] = []
    response_hashes: list[str] = []
    errors: list[dict[str, str]] = []
    records: list[RawStation] = []

    while queue and len(visited) < max_pages:
        url = queue.popleft()
        try:
            response = session.get(url, timeout=(5, timeout))
            response.raise_for_status()
            content = response.content
            if len(content) < 100:
                raise ValueError("response body is unexpectedly short")
            digest = hashlib.sha256(content).hexdigest()
            response_hashes.append(digest)
            visited.append(url)
            snapshot_path = snapshot_dir / f"{len(visited):03d}_{digest[:12]}.html"
            snapshot_path.write_bytes(content)
            records.extend(parse_station_page(content, url))
            for link in discover_links(content, url):
                if link not in queued:
                    queued.add(link)
                    queue.append(link)
        except Exception as exc:  # keep the rest of the low-frequency crawl usable
            errors.append({"url": url, "error": f"{type(exc).__name__}: {exc}"})
        if queue:
            time.sleep(random.uniform(delay_min, delay_max))

    manifest = {
        "index_url": index_url,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "visited_urls": visited,
        "response_hashes": response_hashes,
        "errors": errors,
        "record_count": len(records),
    }
    (snapshot_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return CrawlResult(records, visited, response_hashes, errors)


def parse_snapshot_directory(snapshot_dir: Path) -> CrawlResult:
    manifest_path = snapshot_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    html_files = sorted(snapshot_dir.glob("*.html"))
    visited_urls = manifest.get("visited_urls", [])
    records: list[RawStation] = []
    hashes: list[str] = []
    errors: list[dict[str, str]] = []
    for index, html_path in enumerate(html_files):
        url = visited_urls[index] if index < len(visited_urls) else html_path.as_uri()
        try:
            content = html_path.read_bytes()
            hashes.append(hashlib.sha256(content).hexdigest())
            records.extend(parse_station_page(content, url))
        except Exception as exc:
            errors.append({"url": url, "error": f"{type(exc).__name__}: {exc}"})
    return CrawlResult(records, list(visited_urls), hashes, errors)


def write_jsonl(records: list[RawStation], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as stream:
        for record in records:
            stream.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")
