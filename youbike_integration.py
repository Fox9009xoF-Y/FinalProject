"""Publish dual-city YouBike snapshots for the map and the offline matrix."""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from youbike_fetcher import (
    SOURCES, TAIWAN_TZ, append_history, download, normalize, now_taipei,
    parse_records, write_latest,
)

CITIES = ("Taipei", "NewTaipei")
OUTPUT = Path("data/youbike-runtime")
MAX_AGE_SECONDS = 600
NEARBY_METERS = 300


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        try:
            parsed = datetime.strptime(value, "%Y%m%d%H%M%S")
        except (TypeError, ValueError):
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=TAIWAN_TZ)


def inventory(value):
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def station_features(city, records, captured_at):
    features = {}
    for record in records:
        row = normalize(record, SOURCES[city]["name"], captured_at.isoformat())
        station_id = str(row["station_id"]).strip()
        try:
            lon, lat = float(row["longitude"]), float(row["latitude"])
        except (TypeError, ValueError):
            continue
        if not station_id or not (120 <= lon <= 123 and 24 <= lat <= 26):
            continue
        key = f"{city}:{station_id}"
        if key in features:
            raise ValueError(f"{city} 重複站號 {station_id}")
        updated = timestamp(row["updated_at"])
        active = str(row["is_active"]).strip().lower()
        features[key] = {
            "type": "Feature", "id": key,
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": {
                "city": row["city"], "station_id": station_id,
                "station_name": row["station_name"], "address": row["address"],
                "captured_at": captured_at.isoformat(),
                "source_updated_at": updated.isoformat() if updated else None,
                "is_active": {"1": True, "0": False, "true": True, "false": False}.get(active),
                **{field: inventory(row[field]) for field in
                   ("bikes_available", "docks_available", "ebikes_available")},
            },
        }
    if not features:
        raise ValueError(f"{city} 沒有可用的站號和座標")
    return list(features.values())


def refresh_city(root, city, captured_at=None):
    url = SOURCES[city]["url"]
    records, payload = download(url)
    moment = captured_at if captured_at is not None else now_taipei()
    station_features(city, records, moment)
    directory = root / city
    rows = write_latest(directory, SOURCES[city]["name"], url, moment.isoformat(), records, payload)
    append_history(directory, moment.isoformat(), rows)


def atomic_write(path, write):
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                               delete=False) as stream:
            temporary = Path(stream.name)
            write(stream)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def publish(root):
    features = []
    cities = {}
    for city in CITIES:
        source = root / city / "latest.json"
        try:
            snapshot = json.loads(source.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        moment = timestamp(snapshot["captured_at"])
        if moment is None:
            raise ValueError(f"{city} 快照缺少有效的擷取時間")
        stations = station_features(city, parse_records(snapshot["data"]), moment)
        features.extend(stations)
        cities[city] = {"captured_at": moment.isoformat(), "station_count": len(stations)}
    if not features:
        raise ValueError("找不到臺北或新北的站點快照")
    features.sort(key=lambda feature: feature["id"])
    collection = {"type": "FeatureCollection", "features": features, "cities": cities}

    def write_csv(stream):
        writer = csv.writer(stream)
        writer.writerow(("id", "lon", "lat"))
        writer.writerows((f["id"], *f["geometry"]["coordinates"]) for f in features)

    atomic_write(root / "bike.csv", write_csv)
    atomic_write(root / "stations.geojson",
                 lambda stream: json.dump(collection, stream, ensure_ascii=False, allow_nan=False))
    return collection


def distance_m(a, b):
    lon_a, lat_a = map(math.radians, a)
    lon_b, lat_b = map(math.radians, b)
    h = (math.sin((lat_b - lat_a) / 2)**2
         + math.cos(lat_a) * math.cos(lat_b) * math.sin((lon_b - lon_a) / 2)**2)
    return 12_742_000 * math.asin(math.sqrt(min(1, h)))


def station_availability(collection, origin, destination, now):
    def closest(location, field):
        options = []
        for feature in collection["features"]:
            station = feature["properties"]
            if station["is_active"] is not True or not station[field]:
                continue
            times = [timestamp(station.get(name)) for name in ("captured_at", "source_updated_at")]
            if not all(moment and 0 <= (now - moment).total_seconds() <= MAX_AGE_SECONDS
                       for moment in times):
                continue
            distance = distance_m(location, feature["geometry"]["coordinates"])
            if distance <= NEARBY_METERS:
                options.append((distance, feature["id"], station))
        best = min(options, default=None, key=lambda entry: entry[:2])
        if best:
            distance, station_id, station = best
            return {"id": station_id, "name": station["station_name"], field: station[field],
                    "distance_m": round(distance), "updated_at": station["source_updated_at"]}
        return None

    rent = closest(origin, "bikes_available")
    returned = closest(destination, "docks_available") if destination is not None else None
    return {"availability": "available" if rent and returned else "unverified",
            "rent_station": rent, "return_station": returned}


def lookup_availability(origin, destination, now, path=OUTPUT / "stations.geojson"):
    try:
        collection = json.loads(path.read_text(encoding="utf-8"))
        return station_availability(collection, origin, destination, now)
    except (OSError, ValueError, KeyError, TypeError):
        return {"availability": "unverified"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--watch", action="store_true", help="持續更新兩市快照")
    modes.add_argument("--from-snapshots", action="store_true", help="從現有快照重建，無需連網")
    args = parser.parse_args()
    next_due = dict.fromkeys(CITIES, 0)
    while True:
        failed = False
        if not args.from_snapshots:
            for city in CITIES:
                if time.monotonic() < next_due[city]:
                    continue
                try:
                    refresh_city(args.output, city)
                except (OSError, ValueError) as error:
                    failed = True
                    print(f"{city} 更新失敗：{error}", file=sys.stderr, flush=True)
                next_due[city] = time.monotonic() + SOURCES[city]["interval"]
        try:
            collection = publish(args.output)
            print({city: entry["station_count"] for city, entry in collection["cities"].items()}, flush=True)
        except (OSError, ValueError, KeyError, TypeError) as error:
            failed = True
            print(f"發布失敗：{error}", file=sys.stderr, flush=True)
        if not args.watch:
            return int(failed)
        time.sleep(max(1, min(next_due.values()) - time.monotonic()))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
