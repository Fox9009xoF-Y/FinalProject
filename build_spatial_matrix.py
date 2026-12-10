"""預先建立雙北站點配對與自行車路線查表。"""

import argparse
import csv
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from pyproj import Geod
from shapely import Point, STRtree, box

BOUNDS = (121.40, 24.95, 121.65, 25.15)
WGS84 = Geod(ellps="WGS84")
DISTANCE_TOLERANCE_M = 1e-6
UNROUTABLE = {170, 171, 441, 442}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        return None


LOCAL_HTTP = build_opener(ProxyHandler({}), NoRedirect())


@dataclass(frozen=True)
class Station:
    id: str
    lon: float
    lat: float


def load_points(path):
    """讀取 UTF-8 CSV，驗證資料並保留指定範圍內的站點。"""
    points = []
    seen = set()
    west, south, east, north = BOUNDS
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        if not rows.fieldnames or not {"id", "lon", "lat"} <= set(rows.fieldnames):
            raise ValueError(f"{path} 缺少 id、lon 或 lat 欄位")
        for row in rows:
            try:
                station = Station((row["id"] or "").strip(), float(row["lon"]), float(row["lat"]))
            except (TypeError, ValueError) as error:
                raise ValueError(f"{path} 第 {rows.line_num} 行的座標無效") from error
            if not station.id or station.id in seen:
                raise ValueError(f"{path} 第 {rows.line_num} 行的 ID 空白或重複")
            if not (-180 <= station.lon <= 180 and -90 <= station.lat <= 90):
                raise ValueError(f"{path} 第 {rows.line_num} 行的 WGS84 經緯度無效")
            seen.add(station.id)
            if west <= station.lon <= east and south <= station.lat <= north:
                points.append(station)
    if not points:
        raise ValueError(f"{path} 在指定雙北範圍內沒有站點")
    return points


def match(sources, targets, radius_m):
    """空間索引選候選點，再以橢球距離精確判定半徑。"""
    index = STRtree([Point(target.lon, target.lat) for target in targets])
    # 雙北範圍的一度經緯差均超過 90 km。用較寬的方框篩選，避免漏掉邊界點。
    padding = radius_m / 90_000
    for source in sorted(sources, key=lambda station: station.id):
        search = box(source.lon - padding, source.lat - padding,
                     source.lon + padding, source.lat + padding)
        candidates = sorted((targets[i] for i in index.query(search)), key=lambda station: station.id)
        for target in candidates:
            _, _, meters = WGS84.inv(source.lon, source.lat, target.lon, target.lat)
            if meters <= radius_m + DISTANCE_TOLERANCE_M:
                yield source, target, meters


def valid_polyline6(shape):
    if not isinstance(shape, str):
        return False
    coordinates = [0, 0]
    count = bits = encoded = 0
    for char in shape:
        digit = ord(char) - 63
        if not 0 <= digit <= 63 or bits > 25:
            return False
        encoded |= (digit & 31) << bits
        if digit >= 32:
            bits += 5
            continue
        axis = count % 2
        delta = -(encoded // 2) - 1 if encoded & 1 else encoded // 2
        coordinates[axis] += delta
        if abs(coordinates[axis]) > (90_000_000, 180_000_000)[axis]:
            return False
        count += 1
        bits = encoded = 0
    return bits == 0 and count >= 4 and count % 2 == 0


class Valhalla:
    def __init__(self, url, use_hills, timeout=20):
        endpoint = urlsplit(url)
        if (endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}
                or endpoint.path not in {"", "/"} or endpoint.username is not None
                or endpoint.query or endpoint.fragment):
            raise ValueError("Valhalla 網址須為本機 HTTP 位址，例如 http://127.0.0.1:8002")
        if not 0 <= use_hills <= 1:
            raise ValueError("use_hills 必須介於 0 到 1")
        self.url = url.rstrip("/") + "/route"
        self.use_hills = use_hills
        self.timeout = timeout

    def __call__(self, source, target):
        payload = {
            "locations": [{"lon": station.lon, "lat": station.lat, "type": "break"}
                          for station in (source, target)],
            "costing": "bicycle",
            "costing_options": {
                "bicycle": {"bicycle_type": "hybrid", "use_hills": self.use_hills, "use_roads": 0.25}
            },
            "units": "kilometers",
        }
        request = Request(self.url, data=json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
        pair = f"{source.id} → {target.id}"
        try:
            with LOCAL_HTTP.open(request, timeout=self.timeout) as response:
                body = json.load(response)
        except HTTPError as error:
            with error:
                try:
                    error_code = json.load(error).get("error_code")
                except (ValueError, AttributeError):
                    error_code = None
            if 400 <= error.code < 500 and isinstance(error_code, int) and error_code in UNROUTABLE:
                return {"status": "unroutable", "error_code": error_code,
                        "duration_seconds": None, "polyline": None}
            raise RuntimeError(f"Valhalla {pair} HTTP {error.code}（引擎代碼 {error_code}）") from error
        except (OSError, URLError, ValueError) as error:
            raise RuntimeError(f"Valhalla {pair} 連線失敗或回傳無效 JSON：{error}") from error

        try:
            trip = body["trip"]
            duration = trip["summary"]["time"]
            shape, = (leg["shape"] for leg in trip["legs"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(f"Valhalla {pair} 缺少單一路段、行駛秒數或折線") from error

        if (type(duration) not in (float, int) or not math.isfinite(duration) or duration < 0
                or not valid_polyline6(shape)):
            raise RuntimeError(f"Valhalla {pair} 回傳無效的行駛秒數或 Polyline6")
        return {"status": "ok", "duration_seconds": duration, "polyline": shape}


def write_matrix(path, sources, targets, radius, router):
    pairs = {station.id: {} for station in sources}
    total = unreachable = 0
    for source, target, meters in match(sources, targets, radius):
        route = router(source, target)
        pairs[source.id][target.id] = {"distance_m": round(meters, 6), **route}
        total += 1
        unreachable += route["status"] == "unroutable"
    result = {
        "schema_version": 1,
        "radius_m": radius,
        "costing": "bicycle",
        "polyline_precision": 6,
        "pairs": pairs,
    }
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)
        stream.write("\n")
    return total, unreachable


def build(bus_path, bike_path, mrt_path, output, router):
    bus, bike, mrt = (load_points(path) for path in (bus_path, bike_path, mrt_path))
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".matrix-") as temp:
        staging = Path(temp)
        plans = (("bus_to_bike_pairs.json", bus, bike, 150),
                 ("bike_to_mrt_pairs.json", bike, mrt, 100))
        counts = {name: write_matrix(staging / name, source, target, radius, router)
                  for name, source, target, radius in plans}
        if not output.exists():
            try:
                staging.rename(output)
                return counts
            except OSError:
                if not output.exists():
                    raise
        if not all((output / name).is_file()
                   and (output / name).read_bytes() == (staging / name).read_bytes()
                   for name in counts):
            raise FileExistsError(f"{output} 已存在且內容不同，請使用新的輸出目錄")
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for label, description in (("bus", "公車站牌 CSV"), ("bike", "YouBike 2.0 站點 CSV"),
                               ("mrt", "台北捷運出口 CSV"), ("output", "輸出目錄")):
        parser.add_argument(f"--{label}", type=Path, required=True, help=description)
    parser.add_argument("--valhalla", default="http://127.0.0.1:8002", help="本機 Valhalla HTTP 位址")
    parser.add_argument("--use-hills", type=float, default=0.2, help="坡度偏好，越低越避坡（預設 0.2）")
    args = parser.parse_args(argv)
    try:
        router = Valhalla(args.valhalla, args.use_hills)
        counts = build(args.bus, args.bike, args.mrt, args.output, router)
    except (OSError, ValueError, RuntimeError) as error:
        print(f"建置失敗：{error}", file=sys.stderr)
        return 1
    for name, (total, unreachable) in counts.items():
        print(f"{args.output / name} 配對 {total} 筆，其中 {unreachable} 筆無自行車路徑")
    return 0


if __name__ == "__main__":
    sys.exit(main())
