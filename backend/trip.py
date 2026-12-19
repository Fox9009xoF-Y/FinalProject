"""以按下搜尋的時間為零點，對可搭乘的班次做最早抵達搜尋。"""
from collections import defaultdict
from heapq import heappop, heappush
from itertools import count
from math import ceil, hypot

from .fetcher import parse_timestamp

TRANSFER_RADIUS_M = 1200
LON_M_PER_DEGREE = 100900
LAT_M_PER_DEGREE = 111000


def metres(a, b):
    return hypot((a[0] - b[0]) * LON_M_PER_DEGREE, (a[1] - b[1]) * LAT_M_PER_DEGREE)


def walk(a, b):
    return ceil(metres(a, b) * 1.25 / 1.3)


def nearest(points, start, limit):
    selected = {}
    for name, point in sorted(points, key=lambda item: metres(start, item[1])):
        selected.setdefault(name.strip(), point)
        if len(selected) == limit:
            break
    return list(selected.items())


def services(snapshot, schedule, positions, now):
    buses, bikes, rides = [], [], []
    routes = defaultdict(list)
    status = snapshot["source_status"]["bus_stops"]
    age = max(0, (now - parse_timestamp(status["updated_at"])).total_seconds()) if status["updated_at"] else 0
    for feature in snapshot["bus_stops"]["features"]:
        props = feature["properties"]
        point = tuple(feature["geometry"]["coordinates"])
        buses.append((props["name"], point))
        if status["stale"]:
            continue
        for row in props["arrivals"]:
            if "sequence" not in row:
                continue
            key = (feature["id"].split(":")[0], row["route_id"], row["direction"])
            eta = row.get("adjusted_eta_seconds", row["eta_seconds"])
            departure = ceil(eta - age) if eta is not None else None
            routes[key].append((row["sequence"], props["name"], point, departure, row["route_name"]))
    for (city, route_id, direction), route in routes.items():
        route.sort(key=lambda item: item[0])
        # 各站倒數可能分屬不同車輛，僅用上車站的倒數，沿站序推算行車時間。
        stops = []
        offset = 0
        for _, name, point, departure, label in route:
            if stops:
                offset += 15 + ceil(metres(stops[-1][1], point) * 1.2 / 6)
            stops.append((name, point, offset, departure, city, direction, route_id))
        rides.append((None, "公車 " + label, stops))

    for feature in snapshot["youbike"]["features"]:
        props = feature["properties"]
        if props["fresh"] and props["active"]:
            bikes.append((props["name"], tuple(feature["geometry"]["coordinates"]),
                          props["available_rent"], props["available_return"]))
    metro = [(name, tuple(point)) for name, point in positions.items()]
    if schedule:
        date, elapsed, kind, holiday = schedule.service_time(now)
        for line in schedule.lines:
            _, trips = schedule.service_table(date, kind, holiday, line)
            for _, terminal, windows in trips:
                if windows[-1].end < elapsed:
                    continue
                stops = []
                for window in windows:
                    if window.origin == window.destination:
                        continue
                    if window.origin not in positions or window.destination not in positions:
                        break
                    stops.append((window.origin, tuple(positions[window.origin]),
                                  ceil(window.start - elapsed), ceil(window.end - elapsed)))
                else:
                    if stops:
                        stops.append((window.destination, tuple(positions[window.destination]), stops[-1][3]))
                        rides.append((stops[0][2], f"捷運 {line} 往{terminal}", stops))
    return buses, metro, bikes, rides


def cell(point):
    # 每格邊長等於轉乘半徑，檢查相鄰九格即可涵蓋所有候選站。
    return (int(point[0] * LON_M_PER_DEGREE / TRANSFER_RADIUS_M),
            int(point[1] * LAT_M_PER_DEGREE / TRANSFER_RADIUS_M))


def leg(mode, name, path, end):
    return {"mode": mode, "name": name, "path": path, "end": end}


def route_family(mode):
    return mode.partition(" 往")[0] if mode.startswith("捷運 ") else mode


def prepare_boarding(rides, walking):
    nearby = defaultdict(set)

    boarding = defaultdict(list)
    for departure, mode, stops in rides:
        rail = mode.startswith("捷運")
        for index in range(len(stops) - 1):
            name, point, time = stops[index][:3]
            if not rail and departure is None:
                time = stops[index][3]
                if time is None or time < 0:
                    continue
            options = boarding["metro" if rail else "bus", name, point]
            options.append((time, mode, index, stops))
            if not rail and len(stops[index]) > 7:
                options.extend((later, mode, index, stops) for later in stops[index][7] if later > time)
    for key, options in boarding.items():
        if not walking:
            nearby[cell(key[2])].add(key)
        options.sort(key=lambda row: row[0])

    destinations = defaultdict(list)
    if walking:
        for key in boarding:
            for ident in walking.ids.get(key[2], ()):
                destinations[ident].append(key)
    return boarding, nearby, destinations


def plan(start, end, buses, metro, bikes, rides, *, walking=None, prepared=None, excluded=frozenset(), require_ride=False,
         onboard=(), bike_costs=None):
    start, end = tuple(start), tuple(end)
    rentals = [] if "YouBike" in excluded else [(name, point) for name, point, rent, _ in bikes if rent]
    returns = [(name, point) for name, point, _, slots in bikes if slots]
    candidates = {"bus": buses, "metro": metro, "bike": rentals}
    if prepared is None:
        prepared = prepare_boarding(rides, walking)
    boarding, nearby, destinations = prepared
    if not walking and rentals:
        nearby = defaultdict(set, {k: v.copy() for k, v in nearby.items()})
    if walking and rentals:
        destinations = defaultdict(list, {k: v.copy() for k, v in destinations.items()})
    for name, point in rentals:
        if walking:
            for ident in walking.ids.get(point, ()):
                destinations[ident].append(("bike", name, point))
        else:
            nearby[cell(point)].add(("bike", name, point))

    direct = walking.direct if walking else {"path": [start, end], "walk_seconds": walk(start, end)}
    if onboard:
        direct = None
    best = float("inf") if require_ride or not direct else direct["walk_seconds"]
    result = [dict(direct, mode="步行", name="目的地", end=best)] if direct else []
    queue, times, serial = [], {}, count()

    def offer(key, at, path):
        if at < best and at < times.get(key, best):
            times[key] = at
            heappush(queue, (at, next(serial), key, path))

    def approach(kind, name, point, here, at, path):
        if at >= times.get((kind, name, point), best):
            return
        if walking:
            edge = walking.transfer(here, point) if path else walking.access(point)
            if not edge:
                return
        else:
            edge = {"path": [here, point], "walk_seconds": walk(here, point)}
        arrival = at + edge["walk_seconds"]
        if kind == "metro":
            arrival += 150
        target = (kind, name, point)
        if arrival < best and arrival < times.get(target, best):
            offer(target, arrival, path + [dict(edge, mode="步行", name=name, end=arrival)])

    # 同車的每個可下車站只需一次入列，乘車途中不能直接步行或租車。
    if onboard:
        for index, step in enumerate(onboard):
            offer(("off", "", tuple(step["point"])), step["end"], list(onboard[:index+1]))
    elif walking:
        for pt in walking.initial:
            for ident in walking.ids.get(pt, ()):
                for kind, name, point in destinations.get(ident, ()):
                    if kind != "bike":
                        approach(kind, name, point, start, 0, [])
    else:
        for kind, name, point in boarding:
            approach(kind, name, point, start, 0, [])
    for name, point in (() if onboard else rentals):
        approach("bike", name, point, start, 0, [])

    bike_starts = []
    while queue:
        at, _, key, path = heappop(queue)
        kind, name, point = key
        if at >= best:
            break
        if at != times[key]:
            continue
        if kind == "off":
            edge = walking.finish(point) if walking else {"path": [point, end], "walk_seconds": walk(point, end)}
            if edge and at + edge["walk_seconds"] < best:
                best = at + edge["walk_seconds"]
                result = path + [dict(edge, mode="步行", name="目的地", end=best)]
            if walking:
                for ident in walking.ids.get(point, ()):
                    for dest_id, seconds in walking.row(ident).items():
                        if seconds is None or at + seconds >= best:
                            continue
                        targets = destinations.get(dest_id)
                        if not targets:
                            continue
                        for target in targets:
                            if at + seconds < times.get(target, best):
                                approach(*target, point, at, path)
                continue
            x, y = cell(point)
            for i in range(x - 1, x + 2):
                for j in range(y - 1, y + 2):
                    for next_kind, target, dest in nearby.get((i, j), ()):
                        if metres(point, dest) <= TRANSFER_RADIUS_M + 1e-8:
                            approach(next_kind, target, dest, point, at, path)
        elif kind == "bike":
            # 較早的租借點若已能騎到此處，直接從該點騎往任意還車站都不會更慢。
            if any(not revised and t + ceil(metres(p, point) * 1.25 / 4.2) <= at
                   for t, p, revised in bike_starts) and not any(src==point for src,_ in bike_costs or ()):
                continue
            bike_starts.append((at, point, any(src==point for src,_ in bike_costs or ())))
            for target, dest in returns:
                if dest == point:
                    continue
                cost = (bike_costs or {}).get((point, dest))
                arrival = at + 75 + (cost if cost is not None else ceil(metres(point, dest) * 1.25 / 4.2))
                if arrival < times.get(("off", "", dest), best):
                    offer(("off", "", dest), arrival, path + [leg("YouBike", target, [point, dest], arrival)])
        else:
            for departure, mode, index, stops in boarding[key]:
                if departure >= best:
                    break
                # 延誤中的同車下游倒數不是另一班可以超車的班次。
                if (onboard and len(path)>=2 and path[-2].get("aboard") and
                        mode==path[-2]["mode"] and point==tuple(path[-2]["point"]) and
                        (kind=="metro" or tuple(stops[index][4:7])==tuple(
                            path[-2].get(k) for k in ("city","direction","route_id")))):
                    continue
                if departure < at or route_family(mode) in excluded:
                    continue
                coords = [point]
                via = []
                for k in range(index + 1, len(stops)):
                    target, dest, arrival = stops[k][:3]
                    if kind == "metro":
                        arrival = stops[k - 1][3]
                    else:
                        arrival += departure - stops[index][2]
                    if arrival >= best:
                        break
                    coords.append(dest)
                    via.append((target, dest, arrival))
                    if arrival < times.get(("off", "", dest), best):
                        ride = leg(mode, target, coords.copy(), arrival)
                        ride["departure"] = departure
                        ride["via"] = via.copy()
                        if kind == "bus" and len(stops[index]) >= 6:
                            ride["city"], ride["direction"] = stops[index][4:6]
                            if len(stops[index]) > 6:
                                ride["route_id"] = stops[index][6]
                        offer(("off", "", dest), arrival, path + [ride])
    if best == float("inf"):
        return None
    return {"seconds": best, "legs": result, "counts": {k: len(v) for k, v in candidates.items()}}


def choices(start, end, buses, metro, bikes, rides, *, walking=None):
    """先保留不限運具的最早抵達解，再搜尋不騎車、避開已選線路的替代解。"""
    inputs = (start, end, buses, metro, bikes, rides)
    prepared = prepare_boarding(rides, walking)
    fastest = plan(*inputs, walking=walking, prepared=prepared)
    if not fastest:
        return []
    def signature(route):
        return tuple(route_family(row["mode"]) for row in route["legs"] if row["mode"] != "步行")

    results = {signature(fastest): fastest}
    queue, serial, tried = [], count(), set()

    def explore(excluded):
        if excluded in tried:
            return
        tried.add(excluded)
        route = plan(*inputs, walking=walking, prepared=prepared, excluded=excluded, require_ride=True)
        if route:
            heappush(queue, (route["seconds"], next(serial), excluded, route))

    # 每次換掉其中一條線，再按實際抵達順序比較所有分支。
    explore(frozenset({"YouBike"}))
    while queue and len(results) < 3:
        _, _, excluded, candidate = heappop(queue)
        key = signature(candidate)
        results.setdefault(key, candidate)
        if len(results) < 3:
            for mode in dict.fromkeys(key):
                explore(excluded | {mode})
    if len(results) < 3 and () not in results:
        foot = plan(start, end, [], [], [], [], walking=walking)
        if foot:
            results[()] = dict(foot, counts=fastest["counts"])
    if len(results) < 3 and bikes and not any("YouBike" in k for k in results):
        rental = plan(start, end, [], [], bikes, [], walking=walking, require_ride=True)
        if rental:
            results[signature(rental)] = rental
    return sorted(results.values(), key=lambda option: option["seconds"])
