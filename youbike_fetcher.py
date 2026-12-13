#!/usr/bin/env python3
"""定時下載縣市政府公開的 YouBike 即時站點資料。"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


TAIWAN_TZ = timezone(timedelta(hours=8))

# 皆為縣市政府提供的公開資料資源；若來源網址日後變更，可用 --url 覆寫。
SOURCES = {
    "Taipei": {
        "name": "臺北市",
        "url": "https://tcgbusfs.blob.core.windows.net/dotapp/youbike/v2/youbike_immediate.json",
        "interval": 60,
    },
    "NewTaipei": {
        "name": "新北市",
        "url": "https://data.ntpc.gov.tw/api/datasets/010e5b15-3823-4b20-b401-b1cf000550c5/csv/file",
        "interval": 300,
    },
    "Taoyuan": {
        "name": "桃園市",
        "url": "https://opendata.tycg.gov.tw/api/dataset/5ca2bfc7-9ace-4719-88ae-4034b9a5a55c/resource/08274d61-edbe-419d-8fcc-7a643831283d/download",
        "interval": 300,
    },
    "Taichung": {
        "name": "臺中市",
        "url": "https://newdatacenter.taichung.gov.tw/api/v1/no-auth/resource.download?rid=bf0fee92-9980-418c-a095-2eacf2eb49f6",
        "interval": 600,
    },
    "Kaohsiung": {
        "name": "高雄市",
        "url": "https://openapi.kcg.gov.tw/Api/Service/Get/b4dd9c40-9027-4125-8666-06bef1756092",
        "interval": 300,
    },
}

CSV_FIELDS = [
    "captured_at",
    "city",
    "station_id",
    "station_name",
    "district",
    "address",
    "bikes_available",
    "ebikes_available",
    "docks_available",
    "total_docks",
    "is_active",
    "updated_at",
    "latitude",
    "longitude",
]

ALIASES = {
    "station_id": ("sno", "station_no", "station_id", "StationID", "id"),
    "station_name": ("sna", "station_name", "StationName", "name"),
    "district": ("sarea", "district", "District", "area"),
    "address": ("ar", "address", "Address"),
    "bikes_available": (
        "available_rent_bikes",
        "sbi_quantity",
        "sbi",
        "available_bikes",
        "AvailableRentBikes",
    ),
    "docks_available": (
        "available_return_bikes",
        "bemp",
        "available_docks",
        "AvailableReturnBikes",
    ),
    "total_docks": ("quantity", "tot_quantity", "tot", "total_docks", "Quantity"),
    "is_active": ("act", "status", "Status", "is_active"),
    "updated_at": ("mday", "infoTime", "srcUpdateTime", "updateTime", "updated_at"),
    "latitude": ("lat", "latitude", "Latitude"),
    "longitude": ("lng", "longitude", "Longitude"),
}


def now_taipei() -> datetime:
    return datetime.now(TAIWAN_TZ)


def find_value(record: dict[str, Any], names: tuple[str, ...]) -> Any:
    for name in names:
        if name in record and record[name] not in (None, ""):
            return record[name]
    return ""


def parse_records(payload: Any) -> list[dict[str, Any]]:
    """支援 JSON 陣列、常見 JSON 包裝格式與以站點代碼為鍵的物件。"""
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        if "retVal" in payload:
            return parse_records(payload["retVal"])
        for key in ("data", "result", "records", "stations"):
            if key in payload:
                return parse_records(payload[key])
        rows = list(payload.values())
    else:
        raise ValueError("資料格式不是 JSON 陣列或站點物件")

    records = [row for row in rows if isinstance(row, dict)]
    if not records:
        raise ValueError("來源沒有回傳站點資料，為避免覆蓋舊檔已停止儲存")
    return records


def download(url: str) -> tuple[list[dict[str, Any]], Any]:
    request = Request(
        url,
        headers={
            "User-Agent": "YouBike-Open-Data-Fetcher/1.0",
            "Accept": "application/json,text/csv,*/*",
        },
    )
    with urlopen(request, timeout=30) as response:
        raw = response.read()
        charset = response.headers.get_content_charset() or "utf-8"
        content_type = response.headers.get("Content-Type", "").lower()

    text = raw.decode(charset, errors="replace").lstrip("\ufeff").strip()
    if "json" in content_type or text.startswith(("[", "{")):
        payload = json.loads(text)
        return parse_records(payload), payload
    if "csv" in content_type or "," in text.partition("\n")[0]:
        records = list(csv.DictReader(io.StringIO(text)))
        if not records:
            raise ValueError("CSV 來源沒有回傳站點資料")
        return records, records
    raise ValueError(f"無法辨認來源資料格式（Content-Type: {content_type or '未知'}）")


def normalize(record: dict[str, Any], city: str, captured_at: str) -> dict[str, Any]:
    details = record.get("sbi_detail", record.get("available_spaces_detail", {}))
    if isinstance(details, str):
        try:
            details = json.loads(details)
        except json.JSONDecodeError:
            details = {}
    ebikes = find_value(record, ("eyb_quantity", "available_ebikes", "ebikes_available"))
    if isinstance(details, dict):
        nested_count = find_value(details, ("eyb", "ebike"))
        if nested_count != "":
            ebikes = nested_count

    row = {field: "" for field in CSV_FIELDS}
    row.update(captured_at=captured_at, city=city)
    for field, names in ALIASES.items():
        row[field] = find_value(record, names)
    row["ebikes_available"] = ebikes
    return row


def write_latest(output_dir: Path, city: str, url: str, captured_at: str,
                 records: list[dict[str, Any]], payload: Any) -> list[dict[str, Any]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    normalized = [normalize(record, city, captured_at) for record in records]

    snapshot = {
        "captured_at": captured_at,
        "city": city,
        "source_url": url,
        "station_count": len(records),
        "data": payload,
    }
    json_path = output_dir / "latest.json"
    json_tmp = output_dir / "latest.json.tmp"
    json_tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    json_tmp.replace(json_path)

    csv_path = output_dir / "latest.csv"
    csv_tmp = output_dir / "latest.csv.tmp"
    with csv_tmp.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(normalized)
    csv_tmp.replace(csv_path)
    return normalized


def append_history(output_dir: Path, captured_at: str, normalized: list[dict[str, Any]]) -> Path:
    date = captured_at[:10].replace("-", "")
    path = output_dir / f"history_{date}.csv"
    needs_header = not path.exists() or path.stat().st_size == 0
    encoding = "utf-8-sig" if needs_header else "utf-8"
    with path.open("a", newline="", encoding=encoding) as file:
        writer = csv.DictWriter(file, fieldnames=CSV_FIELDS, extrasaction="ignore")
        if needs_header:
            writer.writeheader()
        writer.writerows(normalized)
    return path


def main() -> int:
    parser = argparse.ArgumentParser(
        description="下載 YouBike 即時資料，更新最新 JSON/CSV 並累積每日歷史 CSV。"
    )
    parser.add_argument(
        "--city",
        default="Taipei",
        help="城市代碼：Taipei、NewTaipei、Taoyuan、Taichung、Kaohsiung；自訂來源時可填其他名稱",
    )
    parser.add_argument("--url", help="覆寫資料來源網址（可用於其他縣市的官方開放資料）")
    parser.add_argument("--interval", type=int, help="抓取間隔秒數；預設依城市資料更新頻率")
    parser.add_argument("--once", action="store_true", help="只抓取一次後結束")
    parser.add_argument("--output", type=Path, default=Path("data"), help="輸出資料夾（預設：data）")
    args = parser.parse_args()

    source = SOURCES.get(args.city)
    if source is None and not args.url:
        parser.error("未知城市請同時提供 --url；內建城市請用 Taipei、NewTaipei、Taoyuan、Taichung 或 Kaohsiung")
    city_name = source["name"] if source else args.city
    url = args.url or source["url"]
    interval = args.interval if args.interval is not None else (source["interval"] if source else 300)
    if interval < 1:
        parser.error("--interval 必須大於 0 秒")

    print(f"資料區域：{city_name}\n資料來源：{url}\n輸出資料夾：{args.output.resolve()}")
    while True:
        started = time.monotonic()
        try:
            captured_at = now_taipei().isoformat(timespec="seconds")
            records, payload = download(url)
            normalized = write_latest(args.output, city_name, url, captured_at, records, payload)
            history = append_history(args.output, captured_at, normalized)
            print(f"[{captured_at}] 已儲存 {len(records)} 個站點；歷史檔：{history}", flush=True)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as error:
            print(f"抓取失敗：{error}", file=sys.stderr, flush=True)
            if args.once:
                return 1

        if args.once:
            return 0
        try:
            time.sleep(max(1, interval - (time.monotonic() - started)))
        except KeyboardInterrupt:
            print("\n已停止抓取。")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
