"""只輸出有路網或營運軌跡支持的行程線形。"""
import json
import os
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen
from urllib.parse import urlsplit
from heapq import heappop, heappush
from itertools import count

from . import routing_startup
from .walk_policy import has_ferry, pedestrian_location, pedestrian_options
from .journey import (_decode_polyline6, _best_route_part, _clip_line, _lines, _position_on_line,
                      _route_paths, _route_key, distance_m)


@lru_cache(maxsize=2048)
def _route_data(url, costing, start, end):
    endpoint = urlsplit(url)
    if (endpoint.scheme != "http" or endpoint.hostname not in {"localhost", "127.0.0.1", "::1"}
            or endpoint.path not in {"", "/"} or endpoint.username or endpoint.query or endpoint.fragment):
        raise ValueError("僅允許本機 Valhalla")
    payload = {"locations": [{"lon": x, "lat": y} for x, y in (start, end)],
               "costing": costing, "shape_format": "polyline6", "units": "kilometers"}
    if costing == "pedestrian":
        payload["locations"] = [pedestrian_location(*p) for p in (start, end)]
        payload["costing_options"] = pedestrian_options()
    elif costing == "bicycle":
        payload["costing_options"] = {"bicycle": {"use_roads": 0.25, "use_hills": 0.2, "bicycle_type": "hybrid"}}
    req = Request(url.rstrip("/") + "/route", data=json.dumps(payload).encode(),
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=8) as response:
        trip = json.load(response)["trip"]
        if costing == "pedestrian" and has_ferry(trip):
            raise ValueError("步行路線含渡輪")
        leg = trip["legs"][0]
        shape = leg["shape"]
    points = _decode_polyline6(shape) if isinstance(shape, str) else shape["coordinates"]
    if (len(points) < 2 or
            distance_m(points[0], start) > 150 or distance_m(points[-1], end) > 150):
        raise ValueError("無法配對道路端點")
    return points, leg.get("summary", {}).get("time")


def _road(url, costing, start, end):
    return _route_data(url, costing, start, end)[0]


def bike_seconds(start, end):
    if not routing_startup.available():
        return None
    return _route_data(os.environ.get("VALHALLA_URL", "http://127.0.0.1:8002"),
                       "bicycle", tuple(start), tuple(end))[1]


def road(mode, start, end):
    if start == end or not routing_startup.available():
        return []
    try:
        return _road(os.environ.get("VALHALLA_URL", "http://127.0.0.1:8002"),
                     "pedestrian" if mode == "步行" else "bicycle", tuple(start), tuple(end))
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return []


def transit_shape(paths, start, end, tolerance):
    # 分段路網僅從共用端點接續，禁止以兩站座標補線。
    paths = [p for p in paths if len(p) >= 2]
    path = _best_route_part(paths, start, end)
    if path and all(_position_on_line(p, path)[0] <= tolerance for p in (start, end)):
        clipped = _clip_line(path, start, end)
        if distance_m(clipped[0], clipped[-1]) > 1:
            return clipped
    if len(paths) < 2:
        return []

    serial = count()
    queue, edges, best = [], {}, {}
    for path in paths:
        for part in (path, path[::-1]):
            edges.setdefault(tuple(part[0]), []).append(part)
            if _position_on_line(start, part)[0] <= tolerance:
                section = _clip_line(part, start, part[-1])
                length = sum(distance_m(a, b) for a, b in zip(section, section[1:]))
                heappush(queue, (length, next(serial), tuple(part[-1]), section))
    result, limit = [], distance_m(start, end) * 8 + 2000
    while queue:
        length, _, key, prefix = heappop(queue)
        if length >= min(limit, best.get(key, float("inf"))):
            continue
        best[key] = length
        for part in edges.get(key, []):
            if _position_on_line(end, part)[0] <= tolerance:
                tail = _clip_line(part, key, end)
                cost = length + sum(distance_m(a, b) for a, b in zip(tail, tail[1:]))
                if cost < limit:
                    result, limit = prefix + tail[1:], cost
            cost = length + sum(distance_m(a, b) for a, b in zip(part, part[1:]))
            heappush(queue, (cost, next(serial), tuple(part[-1]), prefix + part[1:]))
    return result


def metro_shape(paths, start, end, tolerance):
    tracks = _freeze_tracks(paths)
    return [list(point) for point in _metro_shape(tracks, tuple(start), tuple(end), tolerance)]


def _freeze_tracks(paths):
    return _shared_tracks(tuple(tuple(map(tuple, p)) for p in paths if len(p) >= 2))


@lru_cache(maxsize=32)
def _shared_tracks(tracks):
    # Intern identical geometry so cached station pairs share a single track.
    return tracks


@lru_cache(maxsize=1024)
def _metro_shape(paths, start, end, tolerance):
    if not paths:
        return []
    # 每站固定投影到最近軌道，避免上下游各自選中不同分段。
    def locate(point):
        return min((_position_on_line(point, path), i) for i, path in enumerate(paths))

    (a, first), (b, last) = locate(start), locate(end)
    if max(a[0], b[0]) > tolerance:
        return []
    if first == last:
        return _clip_line(paths[first], start, end)

    # 支線端點可能落在主線中段。僅容許 3 公尺內的測繪誤差。
    junctions = {tuple(point) for path in paths for point in (path[0], path[-1])}
    edges = {}
    for i, path in enumerate(paths):
        nodes = []
        for key in junctions:
            gap, offset, _ = _position_on_line(key, path)
            if gap <= 3:
                nodes.append((offset, key))
        if i == first:
            nodes.append((a[1], tuple(a[2])))
        if i == last:
            nodes.append((b[1], tuple(b[2])))
        nodes.sort()
        for (x, u), (y, v) in zip(nodes, nodes[1:]):
            edges.setdefault(u, []).append((v, y-x, path))
            edges.setdefault(v, []).append((u, y-x, path))

    queue = [(0, tuple(a[2]), [])]
    visited = set()
    while queue:
        length, key, shape = heappop(queue)
        if key in visited:
            continue
        visited.add(key)
        if key == tuple(b[2]):
            if len(shape) < 2:
                return []
            shape[0], shape[-1] = a[2], b[2]
            return shape
        for target, cost, path in edges.get(key, []):
            if target not in visited:
                section = _clip_line(path, key, target)
                heappush(queue, (length + cost, target, shape + section[1:] if shape else section))
    return []


def render_routes(routes, mrt, buses, router=road):
    tracks = {f["id"]: _freeze_tracks(_lines(f["geometry"])) for f in
              (mrt or {}).get("mrt_routes", {}).get("features", [])}
    bus_paths = _route_paths(buses)
    requests = {(leg["mode"], tuple(leg["path"][0]), tuple(leg["path"][-1]))
                for route in routes for leg in route["legs"]
                if leg["mode"] in ("步行", "YouBike") and leg["path"][0] != leg["path"][-1]}
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = {key: pool.submit(router, *key) for key in requests}
    for route in routes:
        steps = []
        for ride_id, leg in enumerate(route["legs"]):
            if leg.get("aboard"):
                steps.append(leg)
                continue
            depart = leg.get("departure")
            mode = leg["mode"]
            start, end = leg["path"][0], leg["path"][-1]
            if mode == "步行" and start == end and len(route["legs"]) > 1:
                continue
            for name, point, seconds in leg.get("via", [(leg["name"], end, leg["end"])]):
                if mode.startswith("捷運 "):
                    track = tracks.get(mode.split()[1], ())
                    path = [list(p) for p in _metro_shape(track, tuple(start), tuple(point), 350)]
                elif mode.startswith("公車 "):
                    label = _route_key(mode[3:])
                    paths = [line for (city, key, direction), lines in bus_paths.items()
                             if key == label and city in ("", leg.get("city", city))
                             and direction in ("", str(leg.get("direction", direction))) for line in lines]
                    path = transit_shape(paths, start, point, 180)
                else:
                    job = jobs.get((mode, tuple(start), tuple(point)))
                    path = (job.result() or []) if job else []
                details = {key: leg[key] for key in ("walk_seconds", "walk_source", "origin_id", "destination_id")
                           if key in leg}
                if depart is not None:
                    details.update(ride_id=f"transfer:{ride_id}" if route.get("refreshed") else ride_id, board=start, depart=depart)
                    for key in ("city", "direction", "route_id"):
                        if key in leg:
                            details[key] = leg[key]
                    depart = seconds
                steps.append({**details, "name": name, "mode": mode, "end": seconds, "point": point,
                              "path": path, "missing": not path and distance_m(start, point) > 1})
                start = point
        route["legs"] = steps
        route["missing"] = sum(step["missing"] for step in steps)
    return routes
