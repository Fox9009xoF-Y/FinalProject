"""以按下搜尋的時間為零點，對可搭乘的班次做最早抵達搜尋。"""
from collections import defaultdict
from heapq import heappop, heappush
from itertools import count
from math import ceil, hypot

from .fetcher import parse_timestamp


def metres(a, b):
    return hypot((a[0] - b[0]) * 100900, (a[1] - b[1]) * 111000)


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
    for route in routes.values():
        route.sort(key=lambda item: item[0])
        # 各站倒數可能分屬不同車輛，僅用上車站的倒數，沿站序推算行車時間。
        stops = []
        offset = 0
        for _, name, point, departure, label in route:
            if stops:
                offset += 15 + ceil(metres(stops[-1][1], point) * 1.2 / 6)
            stops.append((name, point, offset, departure))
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
    return int(point[0] * 200), int(point[1] * 200)


def leg(mode, name, path, end):
    return {"mode": mode, "name": name, "path": path, "end": end}


def plan(start, end, buses, metro, bikes, rides):
    # 下車後才能展開其他站點，避免連續步行繞過起點名額。
    start, end = tuple(start), tuple(end)
    rentals = [(name, point) for name, point, rent, _ in bikes if rent]
    returns = [(name, point) for name, point, _, slots in bikes if slots]
    candidates = {"bus": nearest(buses, start, 10), "metro": nearest(metro, start, 1),
                  "bike": sorted(rentals, key=lambda item: metres(start, item[1]))[:3]}
    nearby = defaultdict(set)
    for kind, points in (("bus", buses), ("metro", metro), ("bike", rentals)):
        for name, point in points:
            nearby[cell(point)].add((kind, name, point))

    boarding = defaultdict(list)
    for departure, mode, stops in rides:
        rail = mode.startswith("捷運")
        for index in range(len(stops) - 1):
            name, point, time = stops[index][:3]
            if not rail and departure is None:
                time = stops[index][3]
                if time is None or time < 0:
                    continue
            boarding["metro" if rail else "bus", name, point].append((time, mode, index, stops))
    for key, options in boarding.items():
        nearby[cell(key[2])].add(key)
        options.sort(key=lambda row: row[0])

    best = walk(start, end)
    result = [leg("步行", "目的地", [start, end], best)]
    queue, times, serial = [], {}, count()

    def offer(key, at, path):
        if at < best and at < times.get(key, best):
            times[key] = at
            heappush(queue, (at, next(serial), key, path))

    def approach(kind, name, point, here, at, path):
        arrival = at + walk(here, point)
        if kind == "metro":
            arrival += 150
        offer((kind, name, point), arrival, path + [leg("步行", name, [here, point], arrival)])

    # 同站名的對向站牌共用一個名額，分別計算步行時間。
    selected = dict(candidates["bus"])
    for name, point in buses:
        anchor = selected.get(name.strip())
        if anchor is not None and metres(anchor, point) <= 250:
            approach("bus", name, point, start, 0, [])
    for kind, points in candidates.items():
        if kind == "bus":
            continue
        for name, point in points:
            approach(kind, name, point, start, 0, [])

    bike_starts = []
    while queue:
        at, _, key, path = heappop(queue)
        kind, name, point = key
        if at >= best:
            break
        if at != times[key]:
            continue
        if kind == "off":
            finish = at + walk(point, end)
            if finish < best:
                best = finish
                result = path + [leg("步行", "目的地", [point, end], best)]
            x, y = cell(point)
            for i in range(x - 1, x + 2):
                for j in range(y - 1, y + 2):
                    for next_kind, target, dest in nearby.get((i, j), ()):
                        if metres(point, dest) <= 500:
                            approach(next_kind, target, dest, point, at, path)
        elif kind == "bike":
            # 較早的租借點若已能騎到此處，直接從該點騎往任意還車站都不會更慢。
            if any(t + ceil(metres(p, point) * 1.25 / 4.2) <= at for t, p in bike_starts):
                continue
            bike_starts.append((at, point))
            for target, dest in returns:
                if dest == point:
                    continue
                arrival = at + 75 + ceil(metres(point, dest) * 1.25 / 4.2)
                if arrival < times.get(("off", "", dest), best):
                    offer(("off", "", dest), arrival, path + [leg("YouBike", target, [point, dest], arrival)])
        else:
            taken = set()
            for departure, mode, index, stops in boarding[key]:
                if departure >= best:
                    break
                if departure < at:
                    continue
                if kind == "metro":
                    if mode in taken:
                        continue
                    taken.add(mode)
                coords = [point]
                for k in range(index + 1, len(stops)):
                    target, dest, arrival = stops[k][:3]
                    if kind == "metro":
                        arrival = stops[k - 1][3]
                    else:
                        arrival += departure - stops[index][2]
                    if arrival >= best:
                        break
                    coords.append(dest)
                    if arrival < times.get(("off", "", dest), best):
                        ride = leg(mode, target, coords.copy(), arrival)
                        ride["departure"] = departure
                        offer(("off", "", dest), arrival, path + [ride])
    return {"seconds": best, "legs": result, "counts": {k: len(v) for k, v in candidates.items()}}
