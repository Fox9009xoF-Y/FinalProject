"""一次搜尋共用的有向步行成本。資料庫只讀，時間單位為秒。"""
from collections import ChainMap, OrderedDict, defaultdict
from threading import Lock
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import lru_cache
import os
from pathlib import Path
import sqlite3
import time

from . import routing_startup
from mrt_module import load_exits
from .trip import metres, walk, TRANSFER_RADIUS_M
from .walking_matrix import BOUNDS, Point, ValhallaPedestrianMatrix, WalkingMatrixNotReadyError, chunks

DESTINATION_RADII_M = (TRANSFER_RADIUS_M, 2000, 3000)


@lru_cache(maxsize=1)
def outside_exits():
    west, south, east, north = BOUNDS
    stations = load_exits(Path(__file__).resolve().parents[1] / "data" / "mrt_exits.csv")
    result = defaultdict(list)
    for name, exits in stations.items():
        for entry in exits:
            lon, lat = entry.location
            if not (west <= lon <= east and south <= lat <= north):
                result[name].append(Point("mrt:" + entry.id, "mrt", entry.id, lon, lat))
    return result


def xy(p):
    return p.lon, p.lat


class RowCache:
    """同版矩陣共用有限筆唯讀來源列，連線仍由各搜尋獨立持有。"""
    def __init__(self, points=None):
        self.rows = OrderedDict()
        self.points = points or {}
        self.pairs = 0
        self.walks = OrderedDict()
        self.lock = Lock()

    def read(self, db, ident):
        with self.lock:
            if ident in self.rows:
                self.rows.move_to_end(ident)
                return self.rows[ident]
        # 共用站點目錄的字串，避免長程查詢在每一列重複保留相同站名。
        row = {}
        for dest, seconds in db.execute(
                "SELECT destination_id,duration_seconds FROM walking_times WHERE origin_id=?", (ident,)):
            point = self.points.get(dest)
            row[point.id if point else dest] = seconds
        with self.lock:
            if ident in self.rows:
                return self.rows[ident]
            self.rows[ident] = row
            self.pairs += len(row)
            while len(self.rows) > 8192 or self.pairs > 1600000:
                self.pairs -= len(self.rows.popitem(last=False)[1])
        return row

    def station_times(self, router, sources, targets):
        key = router.url, tuple(sources), tuple(targets)
        with self.lock:
            cached = self.walks.get(key)
            if cached and time.monotonic() < cached[0]:
                self.walks.move_to_end(key)
                return cached[1], 0
        # 呼叫路網時不持鎖。只共用完整、成功的站間結果。
        values = tuple(tuple(row) for row in router(sources, targets))
        if all(t is not None for row in values for t in row):
            with self.lock:
                self.walks[key] = time.monotonic() + 600, values
                self.walks.move_to_end(key)
                if len(self.walks) > 1024:
                    self.walks.popitem(last=False)
        return values, len(sources) * len(targets)


@lru_cache(maxsize=2)
def catalog(uri, version):
    with closing(sqlite3.connect(uri, uri=True)) as db:
        meta = dict(db.execute("SELECT key,value FROM build_info"))
        if meta.get("complete") != "true" or meta.get("costing") != "pedestrian":
            raise WalkingMatrixNotReadyError("步行時間矩陣尚未完成")
        if float(meta.get("radius_m", TRANSFER_RADIUS_M)) != TRANSFER_RADIUS_M:
            raise WalkingMatrixNotReadyError("站間轉乘半徑與矩陣不符")
        points, by_xy, exits = {}, defaultdict(list), defaultdict(list)
        for row in db.execute("SELECT id,kind,source_id,lon,lat FROM points"):
            p = Point(*row)
            points[p.id] = p
            by_xy[xy(p)].append(p.id)
            if p.kind == "mrt":
                exits[p.source_id.rsplit(":", 1)[0]].append(p.id)
    return points, by_xy, exits, RowCache(points)


def link(a, b, seconds, source):
    return {"walk_seconds": seconds, "walk_source": source, "path": [xy(a), xy(b)],
            "origin_id": a.id, "destination_id": b.id}


class WalkingSearch:
    def __init__(self, path, start, end, inputs, snapshot, *, router=None, onboard=False):
        path = Path(path).resolve()
        uri = path.as_uri() + "?mode=ro"
        stat = path.stat()
        self.points, index, exits, self.cache = catalog(uri, (stat.st_ino, stat.st_mtime_ns, stat.st_size))
        self.start, self.end = tuple(start), tuple(end)
        self.onboard = onboard
        self.ids = {}
        self.rows = {}
        self.links = {}
        self.degraded = False
        self.live_pairs = 0
        self.router = router or ValhallaPedestrianMatrix(os.getenv("VALHALLA_URL", "http://127.0.0.1:8002"), timeout=8)
        buses, metro, bikes, rides = inputs
        for name, point in buses + [(b[0], b[1]) for b in bikes]:
            self.ids[point] = index.get(point, ())
        for field, kind in (("bus_stops", "bus"), ("youbike", "bike")):
            for f in snapshot.get(field, {}).get("features", []):
                key = kind + ":" + str(f.get("id", ""))
                point = tuple(f["geometry"]["coordinates"])
                if point in self.ids and key in self.points:
                    self.ids[point] = (key,)
        # 另存捷運出口，不更動共用矩陣或推估站間轉乘。
        self.extra = {}
        self.metro_exits = {}
        self.metro_walks = {}
        for name, point in metro:
            ids = list(exits.get(name, index.get(point, ())))
            for entry in outside_exits().get(name, ()):
                if entry.id not in self.points:
                    self.extra[entry.id] = entry
                    ids.append(entry.id)
            self.ids[point] = ids
            self.metro_exits[point] = [self.points[i] if i in self.points else self.extra[i]
                                       for i in ids if i.startswith("mrt:")]
        if self.extra:
            self.points = ChainMap(self.extra, self.points)
        for point in ((self.end,) if onboard else (self.start, self.end)):
            if point in index:
                self.ids[point] = index[point]
        self.db = sqlite3.connect(uri, uri=True)
        try:
            self.db.execute("PRAGMA query_only=ON")
            self.db.execute("PRAGMA mmap_size=268435456")
            self._endpoints()
        except Exception:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def row(self, ident):
        if ident not in self.rows:
            self.rows[ident] = self.cache.read(self.db, ident)
        return self.rows[ident]

    def transfer(self, a, b):
        if (a, b) not in self.links:
            best = None
            for src in self.ids.get(a, ()):
                row = self.row(src)
                for dst in self.ids.get(b, ()):
                    t = row.get(dst)
                    if t is not None and (best is None or t < best["walk_seconds"]):
                        best = link(self.points[src], self.points[dst], t, "matrix")
            self.links[a, b] = best
        return self.links[a, b]

    def _endpoints(self):
        origin = Point(None, "origin", "", *self.start)
        destination = Point(None, "destination", "", *self.end)
        self.initial, self.final = {}, {}
        self.finish_radius_m = TRANSFER_RADIUS_M
        rings = {radius: defaultdict(list) for radius in DESTINATION_RADII_M[1:]}
        self._finish_rings = iter(rings.items())
        batches = []
        for endpoint, outbound, table in ((origin, True, self.initial), (destination, False, self.final)):
            if outbound and self.onboard:
                continue
            location = xy(endpoint)
            targets = defaultdict(list)
            known = any(i not in self.extra for i in self.ids.get(location, ()))
            for key, ids in self.ids.items():
                for ident in ids:
                    p = self.points[ident]
                    distance = metres(location, xy(p))
                    if distance <= TRANSFER_RADIUS_M + 1e-8:
                        targets[ident].append(key)
                    elif not outbound and distance <= DESTINATION_RADII_M[-1] + 1e-8:
                        for radius, ring in rings.items():
                            if distance <= radius + 1e-8:
                                ring[ident].append(key)
                                break
            if known:
                for key in dict.fromkeys(k for group in targets.values() for k in group):
                    edge = self.transfer(location, key) if outbound else self.transfer(key, location)
                    if edge:
                        table[key] = edge
            live = [i for i in targets if not known or i in self.extra]
            for group in chunks(live, 20):
                batches.append((endpoint, outbound, table, targets, [self.points[i] for i in group]))
        self.direct = self.transfer(self.start, self.end)
        if not self.onboard and not self.direct and not (self.ids.get(self.start) and self.ids.get(self.end)
                                    and metres(self.start,self.end) <= TRANSFER_RADIUS_M):
            batches.append((origin, True, {}, {None: [self.end]}, [destination]))
        self._resolve(batches)
        if not self.final:
            self.expand_finish()

    def expand_finish(self):
        """只查新增範圍的站點到終點，不把較長的步行加入站間矩陣。"""
        destination = Point(None, "destination", "", *self.end)
        for radius, targets in self._finish_rings:
            self.finish_radius_m = radius
            if not targets:
                continue
            before = len(self.final)
            batches = [(destination, False, self.final, targets, [self.points[i] for i in group])
                       for group in chunks(list(targets), 20)]
            self._resolve(batches)
            if len(self.final) > before:
                return True
        return False

    def _resolve(self, batches):
        def compute(task):
            if isinstance(self.router, ValhallaPedestrianMatrix) and not routing_startup.available():
                raise RuntimeError("本機路網尚未就緒")
            endpoint, outbound, _, _, group = task
            if outbound:
                return self.router([endpoint], group)[0]
            return [r[0] for r in self.router(group, [endpoint])]

        def accept(task, times):
            endpoint, outbound, table, targets, group = task
            for p, t in zip(group, times):
                if t is None:
                    continue
                a, b = (endpoint, p) if outbound else (p, endpoint)
                edge = link(a, b, t, "valhalla")
                if p.id is None:
                    self.direct = edge
                for key in targets[p.id]:
                    if key not in table or table[key]["walk_seconds"] > t:
                        table[key] = edge
            self.live_pairs += len(group)

        if batches:
            completed = 0
            # 首批確認服務可用，再用兩條工作執行緒對應本機路由引擎。
            try:
                accept(batches[0], compute(batches[0]))
                completed = 1
                with ThreadPoolExecutor(max_workers=2) as pool:
                    for task, times in zip(batches[1:], pool.map(compute, batches[1:])):
                        accept(task, times)
                        completed += 1
            except RuntimeError:
                self.degraded = True
                # 引擎離線時保留既有任意點估算，但絕不替代缺漏的站間成本。
                for endpoint, outbound, table, targets, group in batches[completed:]:
                    for p in group:
                        a, b = (endpoint, p) if outbound else (p, endpoint)
                        edge = link(a, b, walk(xy(a), xy(b)), "estimate")
                        if p.id is None and not self.direct:
                            self.direct = edge
                        for key in targets[p.id]:
                            old = table.get(key)
                            if not old or (old["walk_source"] == "estimate" and old["walk_seconds"] > edge["walk_seconds"]):
                                table[key] = edge

    def access(self, point):
        return self.initial.get(point)

    def metro_walk(self, origin, destination):
        """只供捷運方案使用，查詢有向出口組合，無路徑時不以直線代替。"""
        key = origin, destination
        if key in self.metro_walks:
            return self.metro_walks[key]
        self.metro_walks[key] = None
        sources = ([Point(None, "origin", "", *self.start)] if origin is None
                   else self.metro_exits.get(origin, ()))
        targets = ([Point(None, "destination", "", *self.end)] if destination is None
                   else self.metro_exits.get(destination, ()))
        if self.degraded or not sources or not targets:
            return None
        best = None
        try:
            for src in chunks(sources, 20):
                for dst in chunks(targets, 20):
                    if origin is not None and destination is not None and isinstance(self.router, ValhallaPedestrianMatrix):
                        durations, calls = self.cache.station_times(self.router, src, dst)
                        self.live_pairs += calls
                    else:
                        durations = self.router(src, dst)
                        self.live_pairs += len(src) * len(dst)
                    for a, row in zip(src, durations):
                        for b, seconds in zip(dst, row):
                            if seconds is not None and (best is None or seconds < best["walk_seconds"]):
                                best = link(a, b, seconds, "valhalla")
        except RuntimeError:
            self.degraded = True
            return None
        self.metro_walks[key] = best
        return best

    def finish(self, point):
        return self.final.get(point)
