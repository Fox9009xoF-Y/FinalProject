"""同一交通快照內的車上重算。所有時間均為距快照時刻的秒數。"""

from collections import defaultdict
from math import ceil, inf
from time import perf_counter

from .fetcher import parse_timestamp
from .journey import _position_on_line, _clip_line, distance_m
from .routing_engine import line_position, gps_speed
from .trip import plan, prepare_boarding, services, walk, metres
from .trip_shapes import render_routes, bike_seconds
from .trip_walking import WalkingSearch, link
from .walking_matrix import Point, chunks


class Uncertain(ValueError):
    """沒有足夠資料作同基準比較。"""


def length(path):
    return sum(distance_m(a, b) for a, b in zip(path, path[1:]))


def bus_position(step, key, vehicles, now):
    for f in vehicles:
        p = f["properties"]
        if (
            f["id"] != key
            or not key.startswith(step["city"] + ":")
            or p["route_id"] != step["route_id"]
            or p["direction"] != step["direction"]
        ):
            continue
        age = (now - parse_timestamp(p["located_at"])).total_seconds()
        pos = _position_on_line(f["geometry"]["coordinates"], step["path"])
        if -5 <= age <= 90 and pos and pos[0] <= 90:
            return pos[2]
    raise Uncertain("無法確認原車位置或定位資料過期")


def road_cost(path, label, corridors, speed=None, dwell=15):
    if len(path) < 2:
        raise Uncertain("缺少行駛軌跡")
    seconds = 0
    for a, b in zip(path, path[1:]):
        kmh = 21.6
        for f in corridors:
            p = f["properties"]
            if not p.get("sample_count") or p.get("avg_speed") is None:
                continue
            if p.get("route_names") and label not in p["route_names"]:
                continue
            line = f["geometry"]["coordinates"]
            if max(line_position(*pt, line)[0] for pt in (a, b)) <= p.get(
                "buffer_m", 75
            ):
                kmh = min(kmh, max(2, p["avg_speed"]))
        if speed is not None and 0 <= speed < kmh:
            kmh = max(3, speed)
        seconds += distance_m(a, b) * 3.6 / kmh
    return ceil(seconds) + dwell


def bus_times(legs, estimates, corridors, speed):
    times = []
    t = 0
    for i, (leg, eta) in enumerate(zip(legs, estimates)):
        cost = road_cost(
            leg["path"],
            leg["mode"][3:],
            corridors,
            speed if not i else None,
            15 if i else 0,
        )
        # 倒數相對於快照，不是相對上一站，不能將已發生的延誤再加一次。
        predicted = t + cost
        if eta is not None and eta > t:
            if not i and speed is None and not corridors:
                predicted = eta
            elif (
                not i
                and speed is None
                and cost == road_cost(leg["path"], leg["mode"][3:], [], dwell=0)
            ):
                predicted = eta
            else:
                predicted = max(predicted, eta)
        t = max(t + 1, predicted)
        times.append(t)
    return times


def train_times(legs, key, now, records, rides, remaining):
    mode = legs[0]["mode"]
    line, terminal = mode[3:].split(" 往", 1)
    actual = {
        r.station: ceil((r.expected_at - now).total_seconds())
        for r in records
        if r.line == line
        and r.train == key
        and r.terminal == terminal
        and r.eta is not None
    }
    times = []
    fallback = False
    for i, leg in enumerate(legs):
        t = actual.get(leg["name"])
        if t is None or t <= (times[-1] if times else 0):
            fallback = True
            duration = next(
                (
                    a[3] - a[2] + (stops[j][2] - stops[j - 1][3] if i and j else 0)
                    for _, m, stops in rides
                    if m == mode
                    for j, a in enumerate(stops[:-1])
                    if stops[j + 1][0] == leg["name"]
                    and tuple(stops[j + 1][1]) == tuple(leg["point"])
                ),
                None,
            )
            if not duration:
                raise Uncertain("捷運站間資料不足")
            t = times[-1] + duration if times else max(1, ceil(duration * remaining))
        times.append(t)
    return times, fallback


def next_service(group, at, boarding):
    first = group[0]
    kind = "metro" if first["mode"].startswith("捷運 ") else "bus"
    best = None
    missed = False
    for (k, _, pt), options in boarding.items():
        if k != kind or pt != tuple(first["board"]):
            continue
        for dep, mode, j, stops in options:
            if mode != first["mode"] or j + len(group) >= len(stops):
                continue
            if (
                kind == "bus"
                and len(stops[j]) >= 7
                and tuple(stops[j][4:7])
                != tuple(first.get(x) for x in ("city", "direction", "route_id"))
            ):
                continue
            if any(
                tuple(stops[j + 1 + n][1]) != tuple(l["point"])
                for n, l in enumerate(group)
            ):
                continue
            if dep < at:
                missed = True
                continue
            via = [
                (
                    name,
                    point,
                    stops[i - 1][3] if kind == "metro" else dep + time - stops[j][2],
                )
                for i, (name, point, time, *_) in enumerate(
                    stops[j + 1 : j + 1 + len(group)], j + 1
                )
            ]
            if best is None or via[-1][2] < best["end"]:
                best = dict(
                    mode=mode,
                    name=via[-1][0],
                    path=[pt] + [v[1] for v in via],
                    departure=dep,
                    via=via,
                    end=via[-1][2],
                )
                for field in ("city", "direction", "route_id"):
                    if field in first:
                        best[field] = first[field]
    if not best:
        raise Uncertain("尚無可確認的下一班 " + first["mode"])
    return best, missed


def bike_time(pair, costs):
    if pair not in costs:
        seconds = bike_seconds(*pair)
        if seconds is None or seconds <= 0:
            raise Uncertain("缺少自行車路網時間")
        costs[pair] = ceil(seconds)
    return costs[pair]


def follow(tail, prefix, end, bikes, walking, boarding, costs):
    path = list(prefix)
    here = tuple(path[-1]["point"])
    t = path[-1]["end"]
    stock = {p: (rent, slots) for _, p, rent, slots in bikes}
    missed = False
    i = 0
    while i < len(tail):
        step = tail[i]
        mode = step["mode"]
        if mode == "步行":
            i += 1
            if i == len(tail):
                break
            continue
        target = tuple(step.get("board") or (tail[i - 1]["point"] if i else here))
        if target != here:
            edge = (
                walking.transfer(here, target)
                if walking
                else {"path": [here, target], "walk_seconds": walk(here, target)}
            )
            if not edge:
                raise Uncertain("原轉乘步行時間無法確認")
            t += edge["walk_seconds"]
            path.append(dict(edge, mode="步行", name=tail[i - 1]["name"], end=t))
        if mode == "YouBike":
            dest = tuple(step["point"])
            if not stock.get(target, (0, 0))[0] or not stock.get(dest, (0, 0))[1]:
                raise Uncertain("原路線可借車或可還車位不足")
            t += 75 + bike_time((target, dest), costs)
            path.append(dict(mode=mode, name=step["name"], path=[target, dest], end=t))
            here = dest
            i += 1
        else:
            j = i + 1
            while (
                j < len(tail)
                and tail[j].get("ride_id") == step["ride_id"]
                and tail[j]["mode"] == mode
            ):
                j += 1
            if mode.startswith("捷運 "):
                t += 150
            ride, late = next_service(tail[i:j], t, boarding)
            missed |= late
            path.append(ride)
            here = tuple(tail[j - 1]["point"])
            t = ride["end"]
            i = j
    if here != end:
        edge = (
            walking.finish(here)
            if walking
            else {"path": [here, end], "walk_seconds": walk(here, end)}
        )
        if not edge:
            raise Uncertain("缺少原路線終點步行時間")
        t += edge["walk_seconds"]
        path.append(dict(edge, mode="步行", name="目的地", end=t))
    return dict(legs=path, seconds=t, refreshed=True, original=True), missed


def compare(legs, times, end, inputs, walking):
    prefix = []
    for i, t in enumerate(times):
        prefix.append(
            dict(
                legs[i],
                aboard=True,
                missing=not legs[i]["path"],
                depart=times[i - 1] if i else 0,
                end=t,
            )
        )
    prepared = prepare_boarding(inputs[3], walking)
    costs = {}
    original, missed = follow(
        legs[len(prefix) :], prefix, end, inputs[2], walking, prepared[0], costs
    )
    # 在同一次最早抵達搜尋中放入每個同車下車機會，保留原路線作可行上界。
    while True:
        candidate = plan(
            tuple(prefix[0]["point"]),
            end,
            *inputs,
            walking=walking,
            prepared=prepared,
            onboard=prefix,
            bike_costs=costs or None,
        )
        if not candidate or candidate["seconds"] >= original["seconds"]:
            candidate = None
            break
        unknown = [
            tuple(map(tuple, l["path"]))
            for l in candidate["legs"]
            if l["mode"] == "YouBike" and tuple(map(tuple, l["path"])) not in costs
        ]
        if not unknown:
            candidate["refreshed"] = True
            break
        for pair in unknown:
            bike_time(pair, costs)
    alight = sum(1 for l in candidate["legs"] if l.get("aboard")) if candidate else 0
    return dict(
        original=original,
        alternative=candidate,
        alight=alight,
        missed=missed,
        saving=original["seconds"] - candidate["seconds"] if candidate else 0,
    )


def align_trains(rides, records, now):
    """每一班即時列車僅校準一個班表班次，避免保留同一班的舊發車時間。"""
    lookup = defaultdict(list)
    for i, (_, mode, stops) in enumerate(rides):
        if mode.startswith("捷運 "):
            for j, s in enumerate(stops[:-1]):
                lookup[mode, s[0]].append((s[2], i, j))
    groups = defaultdict(list)
    for r in records:
        if r.train:
            groups[f"捷運 {r.line} 往{r.terminal}", r.train].append(r)
    used = set()
    for (mode, _), rows in groups.items():
        observed = {
            r.station: max(0, ceil((r.expected_at - now).total_seconds())) for r in rows
        }
        matches = [
            (abs(at - observed[name]), idx, j)
            for name in observed
            for at, idx, j in lookup[mode, name]
            if idx not in used
        ]
        if not matches:
            continue
        diff, idx, _ = min(matches)
        if diff > 300:
            continue
        used.add(idx)
        stops = rides[idx][2]
        updated = []
        delta = 0
        for j, (name, pt, t, *rest) in enumerate(stops):
            if name in observed:
                delta = observed[name] - t
            dep = t + delta
            if updated:
                last = updated[-1]
                dep = max(dep, last[2] + 1)
                updated[-1] = (*last[:3], min(dep, max(last[2] + 1, last[3])))
            updated.append((name, pt, dep, *([rest[0] + delta] if rest else [])))
        rides[idx] = (updated[0][2], mode, updated)


def session_bus(rides, legs, vehicles, now, key, corridors, observed_speed):
    # 低頻站牌倒數沒有車號，只在站序可對應、同方向沒有更靠近的車時採用。
    step = legs[0]
    service = step["city"], step["direction"], step["route_id"]
    stops = next(
        (s for _, m, s in rides if s and m == step["mode"] and s[0][4:7] == service),
        None,
    )
    if not stops:
        raise Uncertain("公車站序或到站資料已過期")
    offset = next(
        (
            j
            for j, s in enumerate(stops)
            if s[1] == tuple(step["point"])
            and all(
                j + k < len(stops) and stops[j + k][1] == tuple(l["point"])
                for k, l in enumerate(legs)
            )
        ),
        None,
    )
    if offset is None:
        raise Uncertain("無法核對原公車站序")
    pt = bus_position(step, key, vehicles, now)
    first = step["path"]
    if distance_m(pt, first[-1]) < 5:
        raise Uncertain("車輛已進站，等待站點更新")
    step["path"] = _clip_line(first, pt, first[-1])
    step["inMotion"] = True
    others = [
        v["geometry"]["coordinates"]
        for v in vehicles
        if v["id"] != key
        and v["id"].startswith(service[0] + ":")
        and v["properties"]["direction"] == service[1]
        and v["properties"]["route_id"] == service[2]
    ]
    estimates = []
    ambiguous = False
    for j, leg in enumerate(legs):
        if not leg["path"]:
            raise Uncertain("原公車缺少可核對的軌跡")
        if any(
            (pos := _position_on_line(q, leg["path"])) and pos[0] < 60 for q in others
        ):
            ambiguous = True
        estimates.append(None if ambiguous else stops[offset + j][3])
    return bus_times(legs, estimates, corridors, observed_speed), pt


def update_bus_services(rides, vehicles, now, corridors, key, paths):
    from .journey import _route_key

    fleet = defaultdict(list)
    for f in vehicles:
        p = f["properties"]
        if (
            f["id"] == key
            or not 0 <= (now - parse_timestamp(p["located_at"])).total_seconds() <= 90
        ):
            continue
        fleet[f["id"].partition(":")[0], p["direction"], p["route_id"]].append(
            f["geometry"]["coordinates"]
        )
    for _, mode, stops in rides:
        if not stops or not mode.startswith("公車 "):
            continue
        service = stops[0][4:7]
        city, direction, _ = service
        label = mode[3:]
        lines = paths.get((city, _route_key(label), direction), [])
        observed = [
            f
            for f in corridors
            if f["properties"].get("sample_count")
            and label in f["properties"].get("route_names", [])
        ]
        # 後車定位投影到同方向的實際路線。只有能核對站序的路線可推估第二班。
        fleet_pts = fleet.get(service, [])
        etas = defaultdict(set)
        offsets = ()
        if len(lines) == 1 and len(lines[0]) >= 2:
            line = lines[0]
            offsets = station_offsets(line, stops)
            if offsets:
                for q in fleet_pts:
                    pos = _position_on_line(q, line)
                    if not pos or pos[0] > 65:
                        continue
                    start = next(
                        (j for j, d in enumerate(offsets) if d >= pos[1]), None
                    )
                    if start is None:
                        continue
                    remaining = ceil((offsets[start] - pos[1]) / 6)
                    for j in range(start, len(stops)):
                        etas[j].add(remaining + stops[j][2] - stops[start][2])
        offset = 0
        previous = None
        for j, s in enumerate(stops):
            if j:
                delta = (
                    15 + ceil((offsets[j] - offsets[j - 1]) / 6)
                    if offsets
                    else s[2] - previous[2]
                )
                if observed:
                    delta = max(delta, road_cost([previous[1], s[1]], label, observed))
                offset += delta
            dep = s[3]
            later = sorted(v for v in etas[j] if dep is None or dep < 0 or v > dep + 75)
            if (dep is None or dep < 0) and later:
                dep = later.pop(0)
            stops[j] = (s[0], s[1], offset, dep, *s[4:7], later)
            previous = s


# 靜態幾何和站序快取，絕不快取當輪的 ETA 或車輛位置。
from functools import lru_cache
from .journey import _route_paths


@lru_cache(maxsize=4096)
def offsets_for(line, points):
    grid = defaultdict(list)
    offset = 0
    for a, b in zip(line, line[1:]):
        for x in range(int(min(a[0], b[0]) * 500), int(max(a[0], b[0]) * 500) + 1):
            for y in range(int(min(a[1], b[1]) * 500), int(max(a[1], b[1]) * 500) + 1):
                grid[x, y].append((a, b, offset))
        offset += metres(a, b)
    values = []
    for p in points:
        x, y = int(p[0] * 500), int(p[1] * 500)
        best = min(
            (
                (d, t + along)
                for i in range(x - 1, x + 2)
                for j in range(y - 1, y + 2)
                for a, b, t in grid[i, j]
                for d, along, _ in [_position_on_line(p, (a, b))]
                if not values or t + along >= values[-1]
            ),
            default=None,
        )
        if not best or best[0] > 120:
            return ()
        values.append(best[1])
    return tuple(values)


def station_offsets(line, stops):
    return offsets_for(tuple(map(tuple, line)), tuple(s[1] for s in stops))


def direct_walks(walking, steps, end):
    points = {}
    if walking.direct:
        walking.final.setdefault(walking.start, walking.direct)
    for s in steps:
        p = tuple(s["point"])
        if walking.finish(p) or p == end:
            continue
        for ident in walking.ids.get(p, ()):
            points[ident] = p
    dst = Point(None, "destination", "", *end)
    for group in chunks(list(points), 20):
        origins = [walking.points[i] for i in group]
        for src, (seconds,) in zip(origins, walking.router(origins, [dst])):
            pt = points[src.id]
            if seconds is not None and seconds < (walking.finish(pt) or {}).get(
                "walk_seconds", inf
            ):
                walking.final[pt] = link(src, dst, seconds, "valhalla")


def refresh(
    legs,
    key,
    end,
    snapshot,
    now,
    records,
    schedule,
    positions,
    path,
    mrt,
    buses,
    speed=None,
):
    started = perf_counter()
    first = legs[0]
    count = 0
    for l in legs:
        if l.get("ride_id") != first["ride_id"] or l["mode"] != first["mode"]:
            break
        count += 1
    if not count or len(first.get("path", ())) < 2:
        raise Uncertain("無法確認乘車路段")
    aboard = legs[:count]
    inputs = services(snapshot, schedule, positions, now)
    rides = inputs[3]
    vehicles = snapshot["bus_vehicles"]["features"]
    corridors = snapshot["corridors"]["features"]
    estimated = True
    if first["mode"].startswith("公車 "):
        if any(
            snapshot["source_status"][s]["stale"] for s in ("bus_stops", "bus_vehicles")
        ):
            raise Uncertain("公車位置或到站資料過期")
        times, pt = session_bus(rides, aboard, vehicles, now, key, corridors, speed)
    else:
        line, terminal = first["mode"][3:].split(" 往", 1)
        matching = [
            r
            for r in records
            if r.train == key and r.line == line and r.terminal == terminal
        ]
        pos = _position_on_line(
            first.get("live_position", first["path"][0]), first["path"]
        )
        if not pos or pos[0] > 160:
            raise Uncertain("無法核對捷運位置")
        pt = pos[2]
        first["path"] = _clip_line(first["path"], pt, first["path"][-1])
        full = distance_m(first["board"], first["point"])
        remaining = min(1, length(first["path"]) / max(1, full))
        first["inMotion"] = True
        times, estimated = train_times(aboard, key, now, records, rides, remaining)
    align_trains(rides, records, now)
    update_bus_services(rides, vehicles, now, corridors, key, _route_paths(buses))
    with WalkingSearch(
        path, tuple(first["point"]), end, inputs, snapshot, onboard=True
    ) as walking:
        if walking.degraded:
            raise Uncertain("路網服務不足，暫不比較")
        direct_walks(walking, aboard, end)
        result = compare(legs, times, end, inputs, walking)
    routes = [r for r in (result["original"], result["alternative"]) if r]
    render_routes(routes, mrt, buses)
    original, other = result["original"], result["alternative"]

    def signature(route):
        return [
            (s["mode"], tuple(s["point"]), s.get("direction")) for s in route["legs"]
        ]

    if first["mode"].startswith("捷運 ") and not matching:
        result["status"] = "列車即時到站不足，按班表估算，暫不提示轉乘。"
        result.update(alternative=None, saving=0, alight=0)
    if other and (
        other["missing"]
        or original["missing"]
        or signature(original) == signature(other)
    ):
        result.update(alternative=None, saving=0, alight=0)
    result.update(
        departure=now.isoformat(),
        position=pt,
        estimated=estimated
        or any(
            s["mode"].startswith("捷運 ") and not s.get("aboard")
            for r in routes
            for s in r["legs"]
        ),
        total_ms=round((perf_counter() - started) * 1000),
    )
    return result
