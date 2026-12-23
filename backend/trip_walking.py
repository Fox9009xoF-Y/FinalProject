"""一次搜尋共用的有向步行成本。資料庫只讀，時間單位為秒。"""
from collections import OrderedDict, defaultdict
from threading import Lock
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import lru_cache
import os
from pathlib import Path
import sqlite3

from . import routing_startup
from .trip import metres, walk, TRANSFER_RADIUS_M
from .walking_matrix import Point, ValhallaPedestrianMatrix, WalkingMatrixNotReadyError, chunks


def xy(p):
    return p.lon, p.lat


class RowCache:
    """同版矩陣共用有限筆唯讀來源列，連線仍由各搜尋獨立持有。"""
    def __init__(self):
        self.rows = OrderedDict()
        self.lock = Lock()

    def read(self, db, ident):
        with self.lock:
            if ident in self.rows:
                self.rows.move_to_end(ident)
                return self.rows[ident]
        row = dict(db.execute(
            "SELECT destination_id,duration_seconds FROM walking_times WHERE origin_id=?", (ident,)))
        with self.lock:
            self.rows[ident] = row
            if len(self.rows) > 2048:
                self.rows.popitem(last=False)
        return row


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
    return points, by_xy, exits, RowCache()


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
        for name, point in metro:
            self.ids[point] = exits.get(name, index.get(point, ()))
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
        batches = []
        for endpoint, outbound, table in ((origin, True, self.initial), (destination, False, self.final)):
            if outbound and self.onboard:
                continue
            location = xy(endpoint)
            targets = defaultdict(list)
            known = self.ids.get(location)
            for key, ids in self.ids.items():
                for ident in ids:
                    p = self.points[ident]
                    if metres(location, xy(p)) <= TRANSFER_RADIUS_M + 1e-8:
                        targets[ident].append(key)
            if known:
                for key in dict.fromkeys(k for group in targets.values() for k in group):
                    edge = self.transfer(location, key) if outbound else self.transfer(key, location)
                    if edge:
                        table[key] = edge
            else:
                for group in chunks(list(targets), 20):
                    batches.append((endpoint, outbound, table, targets, [self.points[i] for i in group]))
        self.direct = self.transfer(self.start, self.end)
        if not self.onboard and not self.direct and not (self.ids.get(self.start) and self.ids.get(self.end)
                                    and metres(self.start,self.end) <= TRANSFER_RADIUS_M):
            batches.append((origin, True, {}, {None: [self.end]}, [destination]))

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

    def finish(self, point):
        return self.final.get(point)
