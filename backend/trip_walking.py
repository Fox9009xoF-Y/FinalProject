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
from .walking_matrix import LEGACY_BOUNDS, Point, ValhallaPedestrianMatrix, WalkingMatrixNotReadyError, chunks

DESTINATION_RADII_M = (TRANSFER_RADIUS_M, 2000, 3000)


@lru_cache(maxsize=1)
def outside_exits():
    # 舊版矩陣仍需即時補查，已建庫的出口會依 ID 跳過。
    west, south, east, north = LEGACY_BOUNDS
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
        self.resident = None
        self.load_lock = Lock()

    def preload(self, db):
        """先在私有字典建完，再一次發布。讀取中的行程仍可用原有 LRU。"""
        with self.load_lock:
            if self.resident is not None:
                return True
            if len(self.points) > 30000 or db.execute(
                    "SELECT count(*) FROM walking_times").fetchone()[0] > 3000000:
                return False
            rows, durations = {}, {}
            for ident in self.points:
                row = {}
                # 沿用逐列查詢的同一個 SQL，保留同時間候選的遍歷順序。
                for dest, seconds in db.execute(ROW_SQL, (ident,)):
                    point = self.points.get(dest)
                    if len(durations) < 65536:
                        seconds = durations.setdefault(seconds, seconds)
                    row[point.id if point else dest] = seconds
                rows[ident] = row
            with self.lock:
                self.resident = rows
                self.rows.clear()
                self.pairs = 0
            return True

    def read(self, db, ident):
        if self.resident is not None:
            return self.resident.get(ident, {})
        with self.lock:
            if ident in self.rows:
                self.rows.move_to_end(ident)
                return self.rows[ident]
        # 共用站點目錄的字串，避免長程查詢在每一列重複保留相同站名。
        row = {}
        for dest, seconds in db.execute(ROW_SQL, (ident,)):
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


ROW_SQL = "SELECT destination_id,duration_seconds FROM walking_times WHERE origin_id=?"


def matrix_version(path):
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def preload_matrix(path):
    """只預載靜態步行秒數。不保留即時資料、個人座標或搜尋結果。"""
    try:
        path = Path(path).resolve()
        uri = path.as_uri() + "?mode=ro"
        version = matrix_version(path)
        cache = catalog(uri, version)[3]
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("BEGIN")
            return matrix_version(path) == version and cache.preload(db)
    except (OSError, sqlite3.Error, WalkingMatrixNotReadyError, MemoryError, ValueError):
        return False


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
        self.points, index, exits, self.cache = catalog(uri, matrix_version(path))
        self.start, self.end = tuple(start), tuple(end)
        self.onboard = onboard
        self.ids = {}
        self.rows = {}
        self.links = {}
        self.degraded = False
        self.live_pairs = 0
        self.router = router or ValhallaPedestrianMatrix(os.getenv("VALHALLA_URL", "http://127.0.0.1:8002"), timeout=8)
        buses, metro, bikes, rides = inputs
        self.extra = {}
        self.external_rows = defaultdict(dict)
        limit = DESTINATION_RADII_M[-1] + TRANSFER_RADIUS_M
        for name, point in buses + [(b[0], b[1]) for b in bikes]:
            self.ids[point] = index.get(point, ())
        for field, kind in (("bus_stops", "bus"), ("youbike", "bike")):
            for f in snapshot.get(field, {}).get("features", []):
                key = kind + ":" + str(f.get("id", ""))
                point = tuple(f["geometry"]["coordinates"])
                if point not in self.ids:
                    continue
                if key in self.points:
                    self.ids[point] = (key,)
                elif (not self.ids[point] and f.get("id") is not None and
                      min(metres(point,self.start), metres(point,self.end)) <= limit):
                    self.extra[key] = Point(key, kind, str(f["id"]), *point)
                    self.ids[point] = (key,)
        # 另存捷運出口，不更動共用矩陣或推估站間轉乘。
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
            self._external_connections()
        except Exception:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def row(self, ident):
        if ident not in self.rows:
            row = {} if ident in self.extra else self.cache.read(self.db, ident)
            self.rows[ident] = row
        return self.rows[ident]

    def _external_connections(self):
        """只在首末段附近補齊缺少的捷運接駁，不建立全市兩兩配對。"""
        stops = [p for p in self.extra.values() if p.kind in ("bus","bike")]
        if self.degraded or not stops:
            return
        for station, exits in self.metro_exits.items():
            for outbound, endpoint in ((True,self.start),(False,self.end)):
                if outbound and self.onboard:
                    continue
                nearby = [p for p in exits if metres(endpoint,xy(p)) <= DESTINATION_RADII_M[-1]]
                if not nearby:
                    continue
                candidates = [p for p in stops if any(metres(xy(p),xy(e)) <= TRANSFER_RADIUS_M for e in nearby)]
                for group in chunks(candidates,20):
                    for gates in chunks(nearby,20):
                        sources, targets = (group,gates) if outbound else (gates,group)
                        try:
                            times = self._station_times(sources, targets)
                        except RuntimeError:
                            self.degraded = True
                            return
                        for src, costs in zip(sources,times):
                            for dst, seconds in zip(targets,costs):
                                if seconds is not None and metres(xy(src),xy(dst)) <= TRANSFER_RADIUS_M:
                                    self.external_rows[src.id][dst.id] = seconds
        for ident, edges in self.external_rows.items():
            self.rows[ident] = self.row(ident) | edges
        if self.external_rows:
            self.links.clear()

    def _station_times(self, sources, targets):
        if isinstance(self.router, ValhallaPedestrianMatrix):
            times, count = self.cache.station_times(self.router, sources, targets)
        else:
            times, count = self.router(sources, targets), len(sources)*len(targets)
        self.live_pairs += count
        return times

    def transfer(self, a, b):
        if (a, b) not in self.links:
            best = None
            for src in self.ids.get(a, ()):
                row = self.row(src)
                for dst in self.ids.get(b, ()):
                    t = row.get(dst)
                    if t is not None and (best is None or t < best["walk_seconds"]):
                        source = "valhalla" if dst in self.external_rows.get(src, ()) else "matrix"
                        best = link(self.points[src], self.points[dst], t, source)
            self.links[a, b] = best
        return self.links[a, b]

    def _endpoints(self):
        origin = Point(None, "origin", "", *self.start)
        destination = Point(None, "destination", "", *self.end)
        self.initial, self.final = {}, {}
        self.start_radius_m = self.finish_radius_m = TRANSFER_RADIUS_M
        self._rings = {out: {r: defaultdict(list) for r in DESTINATION_RADII_M[1:]}
                       for out in (True, False)}
        batches = []
        for endpoint, outbound, table in ((origin, True, self.initial), (destination, False, self.final)):
            if outbound and self.onboard:
                continue
            rings = self._rings[outbound]
            location = xy(endpoint)
            targets = defaultdict(list)
            known = any(i not in self.extra for i in self.ids.get(location, ()))
            for key, ids in self.ids.items():
                for ident in ids:
                    p = self.points[ident]
                    distance = metres(location, xy(p))
                    if distance <= TRANSFER_RADIUS_M + 1e-8:
                        targets[ident].append(key)
                    elif distance <= DESTINATION_RADII_M[-1] + 1e-8:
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
        if not self.onboard and not self.direct and not (all(any(i not in self.extra for i in self.ids.get(pt, ()))
                                                            for pt in (self.start,self.end))
                                    and metres(self.start,self.end) <= TRANSFER_RADIUS_M):
            batches.append((origin, True, {}, {None: [self.end]}, [destination]))
        self._resolve(batches)
        if not self.initial and not self.onboard:
            self.expand_start()
        if not self.final:
            self.expand_finish()
        # 公車或可借車輛的存在不代表已能進出捷運。另查缺少的捷運接駁，
        # 交給同一份班表搜尋，以便在其他車站轉線。
        for outbound, table in ((True, self.initial), (False, self.final)):
            if (outbound and self.onboard) or not self.metro_exits:
                continue
            if not any(self.metro_exits.get(pt) for pt in table):
                self._expand(outbound, metro_only=True)

    def expand_start(self):
        return not self.onboard and self._expand(True)

    def expand_finish(self):
        return self._expand(False)

    def _expand(self, outbound, metro_only=False):
        """逐圈查詢單向首末段，保留已算出的成本，不更動站間轉乘。"""
        table = self.initial if outbound else self.final
        endpoint = (Point(None, "origin", "", *self.start) if outbound else
                    Point(None, "destination", "", *self.end))
        rings = self._rings[outbound]
        for radius in list(rings):
            if metro_only:
                ring = rings[radius]
                targets = {i:ring.pop(i) for i in list(ring) if self.points[i].kind == "mrt"}
                if not targets:
                    continue
            else:
                targets = rings.pop(radius)
            if outbound:
                self.start_radius_m = max(radius, self.start_radius_m)
            else:
                self.finish_radius_m = max(radius, self.finish_radius_m)
            if not targets:
                continue
            before = len(table)
            batches = [(endpoint, outbound, table, targets, [self.points[i] for i in group])
                       for group in chunks(list(targets), 20)]
            self._resolve(batches)
            if len(table) > before:
                return True
        return False

    def _resolve(self, batches):
        def compute(task):
            if isinstance(self.router, ValhallaPedestrianMatrix) and not routing_startup.available():
                raise RuntimeError("本機路網尚未就緒")
            endpoint, outbound, _, _, group = task
            sources, targets = ([endpoint], group) if outbound else (group, [endpoint])
            if isinstance(self.router, ValhallaPedestrianMatrix):
                values, count = self.cache.station_times(self.router, sources, targets)
            else:
                values, count = self.router(sources, targets), len(group)
            return (values[0] if outbound else [r[0] for r in values]), count

        def accept(task, result):
            times, count = result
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
            self.live_pairs += count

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
                        if p.id in self.extra:
                            continue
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
                    if origin is not None and destination is not None:
                        durations = self._station_times(src, dst)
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
