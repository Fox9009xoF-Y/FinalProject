"""雙北站點步行時間矩陣，可依直線距離篩選。時間單位為秒。"""

import argparse
import asyncio
from tempfile import NamedTemporaryFile
from . import fetcher
from .walk_policy import pedestrian_location, pedestrian_options
from .trip import metres, LON_M_PER_DEGREE, LAT_M_PER_DEGREE
import csv
import hashlib
import json
import math
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


LEGACY_BOUNDS = (121.40, 24.95, 121.65, 25.15)
BOUNDS = (121.38, 24.95, 121.65, 25.25)
MAX_BATCH_SIZE = 20
KINDS = ("bus", "bike", "mrt")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        return None


LOCAL_HTTP = build_opener(ProxyHandler({}), NoRedirect())


@dataclass(frozen=True)
class Point:
    id: str
    kind: str
    source_id: str
    lon: float
    lat: float


def load_points(path, kind):
    """讀取 id/lon/lat CSV，保留專題雙北 bbox 內的有效 WGS84 點位。"""
    if kind not in KINDS:
        raise ValueError(f"未知站點種類：{kind}")
    points, seen = [], set()
    west, south, east, north = BOUNDS
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        if rows.fieldnames is None or not {"id", "lon", "lat"}.issubset(rows.fieldnames):
            raise ValueError(f"{path} 缺少 id、lon 或 lat 欄位")
        for row in rows:
            source_id = (row.get("id") or "").strip()
            try:
                lon, lat = float(row["lon"]), float(row["lat"])
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError(f"{path} 第 {rows.line_num} 行座標無效") from error
            if (not source_id or source_id in seen or not math.isfinite(lon) or not math.isfinite(lat)
                    or not -180 <= lon <= 180 or not -90 <= lat <= 90):
                raise ValueError(f"{path} 第 {rows.line_num} 行 ID 或 WGS84 座標無效／重複")
            seen.add(source_id)
            if west <= lon <= east and south <= lat <= north:
                points.append(Point(f"{kind}:{source_id}", kind, source_id, lon, lat))
    if not points:
        raise ValueError(f"{path} 在指定雙北路由範圍內沒有站點")
    return points


def load_all_points(bus_path, bike_path, mrt_path):
    """載入公車站、YouBike 站及捷運出口；每個出口都是獨立節點。"""
    points = []
    for kind, path in zip(KINDS, (bus_path, bike_path, mrt_path)):
        points.extend(load_points(path, kind))
    return points


def require_cities(points):
    cities = {p.source_id.partition(":")[0].lower().replace("_", "")
              for p in points if p.kind == "bike"}
    for city, name in (("taipei", "臺北"), ("newtaipei", "新北")):
        if city not in cities:
            raise ValueError(f"路由範圍內缺少{name}市 YouBike 站點，停止建置")


async def export_bikes(path, fetch=fetcher.fetch_bytes):
    taipei, ntpc = await asyncio.gather(
        fetch(fetcher.TAIPEI_BIKES), fetcher.new_taipei_bikes(fetch))
    features = fetcher.normalize_bikes(taipei, "taipei") + ntpc
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="",
                            dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            writer = csv.writer(stream)
            writer.writerow(("id", "lon", "lat"))
            for feature in sorted(features, key=lambda f: f["id"]):
                writer.writerow((feature["id"], *feature["geometry"]["coordinates"]))
            stream.close()
            points = load_points(temporary, "bike")
            require_cities(points)
            temporary.replace(path)
            return points
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


def chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


class ValhallaPedestrianMatrix:
    def __init__(self, base_url="http://127.0.0.1:8002", *, timeout=120, batch_size=20):
        parsed = urlsplit(base_url)
        if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
                or parsed.path not in {"", "/"} or parsed.username is not None
                or parsed.query or parsed.fragment):
            raise ValueError("步行 Valhalla 須使用本機 HTTP 位址")
        if type(batch_size) is not int or not 1 <= batch_size <= MAX_BATCH_SIZE:
            raise ValueError(f"批次大小必須介於 1 到 {MAX_BATCH_SIZE}")
        self.url = base_url.rstrip("/") + "/sources_to_targets"
        self.timeout = timeout
        self.batch_size = batch_size

    def __call__(self, sources, targets):
        if not sources or not targets or len(sources) > self.batch_size or len(targets) > self.batch_size:
            raise ValueError("Valhalla 來源及目的地批次須各有 1 至批次大小筆")
        payload = {
            "sources": [pedestrian_location(point.lon, point.lat) for point in sources],
            "targets": [pedestrian_location(point.lon, point.lat) for point in targets],
            "costing": "pedestrian",
            "costing_options": pedestrian_options(),
            "units": "kilometers",
            "verbose": False,
        }
        request = Request(self.url, data=json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
        try:
            with LOCAL_HTTP.open(request, timeout=self.timeout) as response:
                body = json.load(response)
        except HTTPError as error:
            raise RuntimeError(f"Valhalla 步行矩陣 API HTTP {error.code}") from error
        except (OSError, URLError, ValueError) as error:
            raise RuntimeError("Valhalla 步行矩陣 API 無法連線或回應無效") from error
        return validate_durations(body, len(sources), len(targets))


def validate_durations(body, source_count, target_count):
    try:
        durations = body["sources_to_targets"]["durations"]
        if not isinstance(durations, list) or len(durations) != source_count:
            raise ValueError
        matrix = []
        for row in durations:
            if not isinstance(row, list) or len(row) != target_count:
                raise ValueError
            parsed = []
            for seconds in row:
                if seconds is not None and (type(seconds) not in (int, float)
                                            or not math.isfinite(seconds) or seconds < 0):
                    raise ValueError
                parsed.append(seconds)
            matrix.append(parsed)
        return matrix
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError("Valhalla 回傳的步行矩陣格式或秒數無效") from error


def input_signature(points, batch_size):
    canonical = {
        "batch_size": batch_size,
        "points": [[point.id, point.kind, point.source_id, point.lon, point.lat] for point in points],
    }
    encoded = json.dumps(canonical, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def sparse_batches(points, radius, batch_size):
    # 對每個來源只送出半徑內的目的地，避免矩形批次混入過遠配對。
    limit = radius + 1e-8
    def cell(p):
        return (math.floor(p.lon * LON_M_PER_DEGREE / limit),
                math.floor(p.lat * LAT_M_PER_DEGREE / limit))

    grid = {}
    for p in points:
        grid.setdefault(cell(p), []).append(p)
    for p in points:
        x, y = cell(p)
        targets = [q for i in range(x-1, x+2) for j in range(y-1, y+2)
                   for q in grid.get((i, j), ())
                   if metres((p.lon, p.lat), (q.lon, q.lat)) <= limit]
        yield [p], list(chunks(targets, batch_size))


def create_database(connection, points, signature, batch_size, radius=None):
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS build_info (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS points (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            source_id TEXT NOT NULL,
            lon REAL NOT NULL,
            lat REAL NOT NULL,
            point_index INTEGER NOT NULL UNIQUE
        );
        CREATE TABLE IF NOT EXISTS walking_times (
            origin_id TEXT NOT NULL REFERENCES points(id),
            destination_id TEXT NOT NULL REFERENCES points(id),
            duration_seconds REAL,
            PRIMARY KEY (origin_id, destination_id)
        );
        CREATE TABLE IF NOT EXISTS completed_batches (
            source_block INTEGER NOT NULL,
            target_block INTEGER NOT NULL,
            PRIMARY KEY (source_block, target_block)
        );
    """)
    stored_signature = connection.execute(
        "SELECT value FROM build_info WHERE key = 'input_signature'").fetchone()
    if stored_signature is not None:
        if stored_signature[0] != signature:
            raise ValueError("輸入資料或批次設定不同，或半徑不同；請使用新的輸出資料庫")
        return
    has_data = any(connection.execute(f"SELECT EXISTS(SELECT 1 FROM {table})").fetchone()[0]
                   for table in ("points", "walking_times", "completed_batches"))
    if has_data:
        raise ValueError("輸出資料庫已有未識別資料；請使用新的輸出資料庫")
    connection.executemany("INSERT INTO points VALUES (?, ?, ?, ?, ?, ?)", (
        (point.id, point.kind, point.source_id, point.lon, point.lat, index)
        for index, point in enumerate(points)
    ))
    connection.executemany("INSERT INTO build_info(key, value) VALUES (?, ?)", (
        ("schema_version", "1"), ("input_signature", signature),
        ("batch_size", str(batch_size)), ("complete", "false"),
        ("costing", "pedestrian"), ("pedestrian_type", "foot"),
    ))
    if radius is not None:
        connection.execute("INSERT INTO build_info VALUES ('radius_m', ?)", (str(radius),))
    connection.commit()


def build(bus_path, bike_path, mrt_path, output, router, *, batch_size=None, progress=None, formal=False, radius=None):
    """建立或續跑全配對或指定半徑內的有向配對。"""
    if radius is not None and (not math.isfinite(radius) or radius <= 0):
        raise ValueError("半徑必須是正數，單位為公尺")
    if batch_size is None:
        batch_size = getattr(router, "batch_size", MAX_BATCH_SIZE)
    if type(batch_size) is not int or not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise ValueError(f"批次大小必須介於 1 到 {MAX_BATCH_SIZE}")
    points = load_all_points(bus_path, bike_path, mrt_path)
    if formal or any(p.kind == "bike" and ":" in p.source_id for p in points):
        require_cities(points)
        if any(p.kind == "bike" and not p.source_id.startswith(("taipei:", "new_taipei:"))
               for p in points):
            raise ValueError("請使用網站格式的 YouBike ID，先執行 --export-bikes")
    signature = input_signature(points, batch_size)
    if radius is not None:
        signature = f"sparse-v1:{float(radius)}:{signature}"
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(output)
    try:
        create_database(connection, points, signature, batch_size, radius)
        if radius is None:
            blocks = list(chunks(points, batch_size))
            schedule = [(block, blocks) for block in blocks]
        else:
            schedule = list(sparse_batches(points, radius, batch_size))
        total_batches = sum(len(targets) for _, targets in schedule)
        processed_batches = 0
        for source_index, (sources, target_blocks) in enumerate(schedule):
            for target_index, targets in enumerate(target_blocks):
                done = connection.execute(
                    "SELECT 1 FROM completed_batches WHERE source_block=? AND target_block=?",
                    (source_index, target_index),
                ).fetchone()
                if done:
                    processed_batches += 1
                    continue
                durations = router(sources, targets)
                if not isinstance(durations, list) or len(durations) != len(sources):
                    raise RuntimeError("步行矩陣缺少來源列")
                rows = []
                for source, row in zip(sources, durations):
                    if not isinstance(row, list) or len(row) != len(targets):
                        raise RuntimeError("步行矩陣缺少目的地欄")
                    for target, seconds in zip(targets, row):
                        if seconds is not None and (type(seconds) not in (int, float)
                                                    or not math.isfinite(seconds) or seconds < 0):
                            raise RuntimeError("步行矩陣含無效秒數")
                        rows.append((source.id, target.id, seconds))
                with connection:
                    connection.executemany("""INSERT OR REPLACE INTO walking_times
                        (origin_id, destination_id, duration_seconds) VALUES (?, ?, ?)""", rows)
                    connection.execute("INSERT INTO completed_batches VALUES (?, ?)",
                                       (source_index, target_index))
                processed_batches += 1
                if progress is not None and (processed_batches % 100 == 0
                                              or processed_batches == total_batches):
                    progress(processed_batches, total_batches)
        with connection:
            connection.execute("UPDATE build_info SET value='true' WHERE key='complete'")
        pair_count = connection.execute("SELECT COUNT(*) FROM walking_times").fetchone()[0]
        unreachable = connection.execute(
            "SELECT COUNT(*) FROM walking_times WHERE duration_seconds IS NULL").fetchone()[0]
        return {"point_count": len(points), "pair_count": pair_count,
                "unreachable_pairs": unreachable, "complete": True}
    finally:
        connection.close()


class WalkingTimeMatrix:
    def __init__(self, path):
        self.path = Path(path)

    def lookup(self, origin_id, destination_id):
        if not self.path.is_file():
            raise FileNotFoundError(self.path)
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            complete = connection.execute(
                "SELECT value FROM build_info WHERE key='complete'").fetchone()
            if complete is None or complete[0] != "true":
                raise WalkingMatrixNotReadyError("步行時間矩陣尚未完成")
            row = connection.execute(
                "SELECT duration_seconds FROM walking_times WHERE origin_id=? AND destination_id=?",
                (origin_id, destination_id),
            ).fetchone()
        if row is None:
            return None
        if row[0] is None:
            return {"status": "unreachable", "duration_seconds": None}
        return {"status": "ok", "duration_seconds": row[0]}


class WalkingMatrixNotReadyError(RuntimeError):
    """步行時間矩陣仍在建置，尚不能提供查詢。"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-bikes", action="store_true", help="只下載並驗證雙北站點")
    parser.add_argument("--bus", type=Path, help="公車站點 id,lon,lat CSV")
    parser.add_argument("--bike", type=Path, default=Path("data/matrix-bike.csv"), help="網站雙北站點 CSV")
    parser.add_argument("--mrt", type=Path, help="捷運出口 CSV，需含 id,lon,lat")
    parser.add_argument("--output", type=Path, help="輸出 SQLite 檔案")
    parser.add_argument("--radius", type=float, help="站間直線距離上限（公尺），省略時為全配對")
    parser.add_argument("--valhalla", default="http://127.0.0.1:8002", help="本機 Valhalla HTTP 位址")
    parser.add_argument("--batch-size", type=int, default=MAX_BATCH_SIZE,
                        help=f"每批來源及目的地數（1–{MAX_BATCH_SIZE}）")
    args = parser.parse_args(argv)
    try:
        if args.export_bikes:
            points = asyncio.run(export_bikes(args.bike))
            taipei = sum(p.source_id.startswith("taipei:") for p in points)
            print(f"{args.bike} 範圍內臺北 {taipei} 站，新北 {len(points)-taipei} 站")
            return 0
        if not all((args.bus, args.mrt, args.output)):
            parser.error("建置需要 --bus、--mrt 和 --output")
        router = ValhallaPedestrianMatrix(args.valhalla, batch_size=args.batch_size)
        stats = build(args.bus, args.bike, args.mrt, args.output, router, formal=True, radius=args.radius,
                      progress=lambda done, total: print(f"已完成路由批次 {done}/{total} ({done/total:.2%})", flush=True))
    except (OSError, ValueError, RuntimeError, sqlite3.Error, KeyError, TypeError, EOFError) as error:
        print(f"步行矩陣建置失敗：{error}", file=sys.stderr)
        return 1
    print(f"{args.output}：{stats['point_count']} 個點位，{stats['pair_count']} 組有向配對，"
          f"{stats['unreachable_pairs']} 組無路徑。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
