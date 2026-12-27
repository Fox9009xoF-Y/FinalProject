"""以按下搜尋的時間為零點，對可搭乘的班次做最早抵達搜尋。"""
from bisect import bisect_left
from collections import defaultdict
from datetime import timedelta
from heapq import heappop, heappush
from itertools import count
from math import ceil, hypot, isfinite
from operator import itemgetter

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


def _service_days(schedule, now):
    if not schedule:
        return
    date, elapsed, kind, holiday = schedule.service_time(now)
    yield date, elapsed, kind, holiday
    # 深夜可能趕不上某方向末班車，保留跨午夜班次並接上下一營運日。
    if elapsed >= 22 * 3600:
        tomorrow, _, kind, holiday = schedule.service_time(now + timedelta(days=1))
        yield tomorrow, elapsed - (tomorrow - date).days * 86400, kind, holiday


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
    for date, elapsed, kind, holiday in _service_days(schedule, now):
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


class SearchWork:
    """單次快照共用資料。抵達時間、排除線路和路網修正由各分支自行保留。"""
    def __init__(self):
        self.station = None
        self.cancelled = None
        self.inventory = None
        self.costs = {}
        self.connections = {}
        self.targets = {}
        self.nodes = []
        self.ids = {}
        self.off = {}

    def number(self, key):
        index = self.ids.setdefault(key, len(self.nodes))
        if index == len(self.nodes):
            self.nodes.append(key)
        return index

    def alight(self, point):
        if point not in self.off:
            self.off[point] = self.number(("off", "", point))
        return self.off[point]

    def transfers(self, walking, ident, at):
        """保留矩陣原順序及各出口方向。若另一分支更早抵達就重建該列。"""
        cached = self.connections.get(ident)
        if cached is not None and at >= cached[0]:
            return cached[1]
        edges = []
        for dest_id, seconds in walking.row(ident).items():
            if seconds is None:
                continue
            for target, last in self.targets.get(dest_id, ()):
                # 多出口站在 approach 選最短步行，不能拿單一出口的成本判定錯過。
                if at <= last:
                    edges.append((seconds, target, last))
        self.connections[ident] = at, edges
        return edges

    def bike_data(self, bikes, walking, nearby, destinations):
        inventory = tuple(bikes)
        if inventory != self.inventory:
            rentals = [(name, pt) for name, pt, rent, _ in inventory if rent]
            returns = [(name, pt, self.alight(pt)) for name, pt, _, slots in inventory if slots]
            if not walking:
                nearby = defaultdict(set, {k: v.copy() for k, v in nearby.items()})
            if self.inventory is not None:
                # 只有庫存真的換版才移除先前的租車索引，公車與捷運順序不變。
                self.targets = {k:[entry for entry in v if self.nodes[entry[0]][0] != "bike"]
                                for k,v in self.targets.items()}
            for name, pt in rentals:
                node = self.number(("bike", name, pt))
                if walking:
                    for ident in walking.ids.get(pt, ()):
                        self.targets.setdefault(ident, []).append((node, float("inf")))
                else:
                    nearby[cell(pt)].add(("bike", name, pt))
            self.inventory = inventory
            self.data = rentals, returns, nearby, destinations
            self.costs.clear()
            self.connections.clear()
        return self.data


def first_departure(options, ready):
    """站序已按發車秒數穩定排序，同秒的第一班也能搭。"""
    return bisect_left(options, ready, key=itemgetter(0))


def prepare_boarding(rides, walking):
    work = SearchWork()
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
    destinations = defaultdict(list)
    for key, options in boarding.items():
        node = work.number(key)
        options.sort(key=itemgetter(0))
        if walking:
            last = options[-1][0] - (150 if key[0] == "metro" else 0)
            for ident in walking.ids.get(key[2], ()):
                destinations[ident].append(node)
                work.targets.setdefault(ident, []).append((node, last))
        else:
            nearby[cell(key[2])].add(key)
    return boarding, nearby, destinations, work


def _ride_details(segment):
    """搜尋期間只保存班次與上下車索引，選定後才展開逐站資料。"""
    if isinstance(segment, dict):
        return segment
    kind, mode, departure, stops, first, last = segment
    via = []
    for k in range(first + 1, last + 1):
        name, point, arrival = stops[k][:3]
        if kind == "metro":
            arrival = stops[k-1][3]
        else:
            arrival += departure - stops[first][2]
        via.append((name, point, arrival))
    ride = leg(mode, via[-1][0], [s[1] for s in stops[first:last+1]], via[-1][2])
    ride.update(departure=departure, via=via)
    if kind == "bus" and len(stops[first]) >= 6:
        ride["city"], ride["direction"] = stops[first][4:6]
        if len(stops[first]) > 6:
            ride["route_id"] = stops[first][6]
    return ride


def plan(start, end, buses, metro, bikes, rides, *, walking=None, prepared=None, excluded=frozenset(), require_ride=False,
         onboard=(), bike_costs=None, deadline=float("inf"), first_line=None):
    start, end = tuple(start), tuple(end)
    corrected = bike_costs or {}
    revised_sources = {src for src, _ in corrected}
    if prepared is None:
        prepared = prepare_boarding(rides, walking)
    boarding, nearby, destinations, work = prepared
    rentals = returns = ()
    if bikes and "YouBike" not in excluded:
        rentals, returns, nearby, destinations = work.bike_data(bikes, walking, nearby, destinations)
    candidates = {"bus": buses, "metro": metro, "bike": rentals}

    direct = walking.direct if walking else {"path": [start, end], "walk_seconds": walk(start, end)}
    if onboard:
        direct = None
    best = deadline if require_ride or not direct else min(deadline,direct["walk_seconds"])
    result = [dict(direct, mode="步行", name="目的地", end=best)] if direct else []
    for step in onboard:
        work.alight(tuple(step["point"]))
    nodes, ids, off_ids = work.nodes, work.ids, work.off
    queue, times, serial = [], [best] * len(nodes), count()

    def offer(key, at, path):
        if at < best and at < times[key]:
            times[key] = at
            heappush(queue, (at, next(serial), key, path))

    def approach(target, here, at, path):
        kind, name, point = nodes[target]
        inside = not path and kind == "metro" and point == work.station
        entry = (60 if inside else 150) if kind == "metro" else 0
        latest = boarding[nodes[target]][-1][0] if kind != "bike" else best - 75
        if at + entry > latest or at + entry >= times[target]:
            return
        if inside:
            edge = {"path": [here, point], "walk_seconds": 0}
        elif walking:
            edge = walking.transfer(here, point) if path else walking.access(point)
            if not edge:
                return
        else:
            edge = {"path": [here, point], "walk_seconds": walk(here, point)}
        arrival = at + edge["walk_seconds"] + entry
        if arrival <= latest and arrival < best and arrival < times[target]:
            offer(target, arrival, path + [dict(edge, mode="步行", name=name, end=arrival)])

    # 同車的每個可下車站只需一次入列，乘車途中不能直接步行或租車。
    if onboard:
        for index, step in enumerate(onboard):
            offer(off_ids[tuple(step["point"])], step["end"], list(onboard[:index+1]))
    elif first_line:
        for key in boarding:
            if key[0] == "metro" and key[2] == work.station:
                approach(ids[key], start, 0, [])
    elif walking:
        if work.station is not None:
            for key in boarding:
                if key[0] == "metro" and key[2] == work.station:
                    approach(ids[key], start, 0, [])
        for pt in walking.initial:
            for ident in walking.ids.get(pt, ()):
                for node in destinations.get(ident, ()):
                    approach(node, start, 0, [])
    else:
        for key in boarding:
            approach(ids[key], start, 0, [])
    for name, point in (() if onboard or first_line else rentals):
        approach(ids["bike", name, point], start, 0, [])

    bike_starts = []
    while queue:
        if work.cancelled and work.cancelled():
            raise InterruptedError
        at, _, key, path = heappop(queue)
        if at >= best:
            break
        if at != times[key]:
            continue
        kind, name, point = nodes[key]
        if kind == "off":
            edge = walking.finish(point) if walking else {"path": [point, end], "walk_seconds": walk(point, end)}
            if edge and at + edge["walk_seconds"] < best:
                best = at + edge["walk_seconds"]
                result = path + [dict(edge, mode="步行", name="目的地", end=best)]
            if walking:
                for ident in walking.ids.get(point, ()):
                    for seconds, target, last in work.transfers(walking, ident, at):
                        if at > last or (not rentals and nodes[target][0] == "bike"):
                            continue
                        if at + seconds < best and at + seconds < times[target]:
                            approach(target, point, at, path)
                continue
            x, y = cell(point)
            for i in range(x - 1, x + 2):
                for j in range(y - 1, y + 2):
                    for next_kind, target, dest in nearby.get((i, j), ()):
                        if metres(point, dest) <= TRANSFER_RADIUS_M + 1e-8:
                            approach(ids[next_kind, target, dest], point, at, path)
        elif kind == "bike":
            ready = at + 75
            if ready >= best:
                continue
            # 較早的租借點若已能騎到此處，直接從該點騎往任意還車站都不會更慢。
            revised = point in revised_sources
            if not revised and any(t + ceil(metres(p, point) * 1.25 / 4.2) <= at
                                   for t, p in bike_starts):
                continue
            if not revised:
                bike_starts.append((at, point))
            estimates = work.costs.get(point)
            if estimates is None:
                estimates = [None] * len(returns)
                if len(work.costs) < 96:
                    work.costs[point] = estimates
            for pos, (target, dest, off) in enumerate(returns):
                if dest == point:
                    continue
                limit = times[off]
                if limit > best:
                    limit = best
                if ready >= limit:
                    continue
                cost = corrected.get((point, dest)) if revised else None
                if cost is None:
                    cost = estimates[pos]
                if cost is None:
                    # 任一軸的位移已超過剩餘時間可騎的距離，就不必算完整距離。
                    reach = (limit - ready) * 4.2 / 1.25
                    if (abs(point[0]-dest[0]) * LON_M_PER_DEGREE > reach or
                            abs(point[1]-dest[1]) * LAT_M_PER_DEGREE > reach):
                        continue
                    cost = ceil(metres(point, dest) * 1.25 / 4.2)
                    estimates[pos] = cost
                arrival = ready + cost
                if arrival < limit:
                    offer(off, arrival, path + [leg("YouBike", target, [point, dest], arrival)])
        else:
            options = boarding[nodes[key]]
            # 縮短進站時仍須在發車前抵達月台，保留末班車的安全邊界。
            inside = len(path) == 1 and point == work.station and at == 60
            first = first_departure(options, at + int(inside)) if kind == "metro" else 0
            for pos in range(first, len(options)):
                departure, mode, index, stops = options[pos]
                if departure >= best:
                    break
                if first_line and len(path) == 1 and route_family(mode) != first_line:
                    continue
                # 延誤中的同車下游倒數不是另一班可以超車的班次。
                if (onboard and len(path)>=2 and isinstance(path[-2], dict) and path[-2].get("aboard") and
                        mode==path[-2]["mode"] and point==tuple(path[-2]["point"]) and
                        (kind=="metro" or tuple(stops[index][4:7])==tuple(
                            path[-2].get(k) for k in ("city","direction","route_id")))):
                    continue
                if departure < at or route_family(mode) in excluded:
                    continue
                for k in range(index + 1, len(stops)):
                    if kind == "metro":
                        arrival = stops[k - 1][3]
                    else:
                        arrival = stops[k][2]
                        arrival += departure - stops[index][2]
                    if arrival >= best:
                        break
                    point_k = stops[k][1]
                    off = off_ids.get(point_k)
                    if off is None:
                        off = work.alight(point_k)
                        times.append(best)
                    if arrival < times[off]:
                        offer(off, arrival, path + [(kind, mode, departure, stops, index, k)])
    if best >= deadline:
        return None
    return {"seconds": best, "legs": [_ride_details(step) for step in result],
            "counts": {k: len(v) for k, v in candidates.items()}}


def check_bikes(routes, boarding, router):
    """只核對入選路段。騎程改變後沿原站序重找可搭班次。"""
    costs = {}
    checked = []
    for route in routes:
        legs = []
        at = previous = 0
        changed = estimated = False
        for step in route["legs"]:
            mode = step["mode"]
            updated = step
            if mode == "YouBike":
                pair = tuple(map(tuple, step["path"]))
                if pair not in costs:
                    try:
                        value = router(*pair)
                        costs[pair] = ceil(value) if value and isfinite(value) and value > 0 else None
                    except (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError):
                        costs[pair] = None
                cost = costs[pair]
                estimated |= cost is None
                duration = 75 + cost if cost is not None else step["end"] - previous
                updated = dict(step, end=at + duration)
                changed = True
            elif changed and mode == "步行":
                updated = dict(step, end=at + step["end"] - previous)
            elif changed:
                kind = "metro" if mode.startswith("捷運 ") else "bus"
                path = step["path"]
                origin = legs[-1]["name"]
                options = boarding.get((kind, origin, path[0]), ())
                if not options:
                    options = (row for (k, _, p), group in boarding.items()
                               if k == kind and p == path[0] for row in group)
                best = None
                for dep, line, i, stops in options:
                    if dep < at or line != mode or i + len(path) > len(stops):
                        continue
                    if kind == "bus" and len(stops[i]) >= 7 and tuple(stops[i][4:7]) != tuple(
                            step.get(k) for k in ("city", "direction", "route_id")):
                        continue
                    if any(stops[i+j][1] != p for j, p in enumerate(path)):
                        continue
                    candidate = _ride_details((kind, mode, dep, stops, i, i+len(path)-1))
                    if not best or candidate["end"] < best["end"]:
                        best = candidate
                if best is None:
                    break
                updated = best
            legs.append(updated)
            previous, at = step["end"], updated["end"]
        else:
            result = dict(route, legs=legs, seconds=at) if changed else route
            if estimated:
                result["bike_estimated"] = True
            checked.append(result)
    return sorted(checked, key=itemgetter("seconds"))


def rail_start(route, station):
    """回傳首段捷運的線別及是否騎車到別站上車。"""
    bike = False
    for leg in route["legs"]:
        mode = leg["mode"]
        if mode == "步行":
            continue
        if mode == "YouBike":
            bike = True
            continue
        if mode.startswith("捷運 ") and (leg["path"][0] != station) == bike:
            return route_family(mode), bike
        break
    return None, False


def station_rank(routes, station):
    direct = {}
    for route in routes:
        line, bike = rail_start(route, station)
        if line and not bike:
            direct[line] = min(direct.get(line, float("inf")), route["seconds"])

    def priority(route):
        line, bike = rail_start(route, station)
        seconds = route["seconds"]
        if bike and line in direct and (route.get("bike_estimated") or seconds + 300 > direct[line]):
            return max(seconds, direct[line]), 1
        return seconds, 0
    return sorted(routes, key=priority)


def station_options(inputs, walking, prepared, routes, station):
    prepared[3].station = station
    candidates = list(routes)
    starts = {rail_start(r, station) for r in routes}
    for line, bike in sorted(starts, key=lambda row: row[0] or ""):
        if not bike or (line, False) in starts:
            continue
        if not any(key[0] == "metro" and key[2] == station and
                   any(route_family(row[1]) == line for row in group)
                   for key, group in prepared[0].items()):
            continue
        direct = plan(*inputs, walking=walking, prepared=prepared, first_line=line,
                      excluded={"YouBike"}, require_ride=True)
        if direct:
            candidates.append(direct)
    return station_rank(candidates, station)[:3]


def label_stations(routes, metro, boarding, station):
    names = {point: name for name, point in metro}
    for route in routes:
        first = next((l for l in route["legs"] if "departure" in l), None)
        if not first or not first["mode"].startswith("捷運 "):
            continue
        point = first["path"][0]
        if point in names:
            route["boarding_station"] = names[point]
        if station is None:
            continue
        # 只列本站同方向且可抵達行程下車站的表定發車，不把反向列車算進來。
        options = boarding.get(("metro", names[station], station), ())
        departures = []
        for dep, mode, i, stops in options:
            if dep <= 0 or route_family(mode) != route_family(first["mode"]):
                continue
            if any(s[1] == first["path"][-1] for s in stops[i+1:]):
                departures.append(dep)
                if len(departures) == 12:
                    break
        if departures:
            route["station_board"] = dict(name=names[station], departures=departures)


def origin_station(start, metro, exits):
    candidates = []
    for _, point in metro:
        distance = metres(start, point)
        if distance <= 30:
            candidates.append((distance, point))
        for gate in exits.get(point, ()):
            distance = metres(start, (gate.lon, gate.lat))
            if distance <= 10:
                candidates.append((distance, point))
    return min(candidates)[1] if candidates else None


def choices(start, end, buses, metro, bikes, rides, *, walking=None, bike_router=None,
            progress=None, cancelled=None):
    """從最早抵達解逐次排除已選線路，依全程抵達時間排序。"""
    inputs = (start, end, buses, metro, bikes, rides)
    prepared = prepare_boarding(rides, walking)
    station = origin_station(start, metro, walking.metro_exits if walking else {})
    prepared[3].station = station
    prepared[3].cancelled = cancelled
    checked = {}

    def verify(rows):
        if not bike_router:
            return rows
        # 以物件識別同一搜尋的候選，保留原物件避免 id 被重用。
        result = []
        for row in rows:
            if id(row) not in checked:
                checked[id(row)] = row, check_bikes([row], prepared[0], bike_router)
            result.extend(checked[id(row)][1])
        return sorted(result, key=itemgetter("seconds"))

    def preview(rows):
        if cancelled and cancelled():
            raise InterruptedError
        ready = verify(rows)
        if ready:
            label_stations(ready, metro, prepared[0], station)
            progress(station_rank(ready, station) if station is not None else ready)

    while True:
        routes = _choices_at_radius(inputs, walking, prepared, preview if progress else None)
        # 有步行接駁的站點也可能沒有可搭班次或可還車位。
        if any(leg["mode"] != "步行" for route in routes for leg in route["legs"]):
            break
        if not walking or not (walking.expand_finish() or walking.expand_start()):
            break
    if walking and metro and not walking.degraded:
        routes = _metro_options(inputs, walking, routes, station)
    routes = verify(routes)
    if station is not None:
        routes = station_options(inputs, walking, prepared, routes, station)
    label_stations(routes, metro, prepared[0], station)
    return routes


def _metro_options(inputs, walking, routes, station=None):
    """同一班車的站序決定能否直達，長步行不寫入公車或租車的搜尋圖。"""
    start, end, buses, metro, bikes, rides = inputs

    def signature(route):
        return tuple(route_family(l["mode"]) for l in route["legs"] if l["mode"] != "步行")

    has_direct = any(len(sig) == 1 and sig[0].startswith("捷運 ") for sig in map(signature, routes))
    if len(routes) >= 3 and has_direct:
        return routes
    # 已排好序的三條路線只接受更早抵達者。即使接駁為零也趕不上的班次先排除。
    cutoff = routes[2]["seconds"] if len(routes) >= 3 else float("inf")
    counts = {"bus": len(buses), "metro": len(metro), "bike": sum(bool(b[2]) for b in bikes)}
    patterns = defaultdict(list)
    for _, mode, stops in rides:
        if mode.startswith("捷運 ") and stops[0][3] < cutoff and stops[-2][2] >= (60 if station else 150):
            patterns[mode, tuple((s[0], s[1]) for s in stops)].append(stops)
    if not patterns:
        return routes

    def ride(segment, ready):
        key, i, j = segment
        train = min((t for t in patterns[key] if t[i][2] >= max(61, ready) and t[j-1][3] < cutoff),
                    key=lambda t: t[j-1][3], default=None)
        if train is None:
            return None
        via = [(train[k][0], train[k][1], train[k-1][3]) for k in range(i+1, j+1)]
        return dict(mode=key[0], name=train[j][0], path=[s[1] for s in train[i:j+1]],
                    end=via[-1][2], departure=train[i][2], via=via)

    def enter(edge, name, at=0, *, point=None):
        if station is not None and point == station:
            return dict(mode="步行", name=name, path=[start, station], walk_seconds=0, end=60)
        return dict(edge, mode="步行", name=name, end=at + edge["walk_seconds"] + 150)

    def complete(legs, finish):
        seconds = legs[-1]["end"] + finish["walk_seconds"]
        return dict(legs=legs+[dict(finish, mode="步行", name="目的地", end=seconds)],
                    seconds=seconds, counts=counts)

    direct, outgoing, incoming = [], {}, {}
    for key in patterns:
        _, stations = key
        earliest = [min(t[j][3] for t in patterns[key]) for j in range(len(stations)-1)]
        for i, (name, a) in enumerate(stations):
            if not walking.metro_exits.get(a):
                continue
            access = walking.access(a)
            for j in range(i+1, len(stations)):
                if earliest[j-1] >= cutoff:
                    break
                b = stations[j][1]
                if not walking.metro_exits.get(b):
                    continue
                segment = (key, i, j)
                if not has_direct:
                    direct.append((metres(start,a) + metres(b,end), segment))
                if len(routes) < 3 and access and not walking.finish(b):
                    first = enter(access, name, point=a)
                    train = ride(segment, first["end"])
                    if train and (b not in outgoing or train["end"] < outgoing[b][1]["end"]):
                        outgoing[b] = first, train, {pt for _, pt in stations[i:]}
                if len(routes) < 3 and walking.finish(b):
                    incoming.setdefault(a, []).append(segment)

    # 依接駁距離找首個可行站對，再比較同站對各班次。
    extra = []
    best_pair = None
    for distance, segment in sorted(direct, key=lambda item: item[0]):
        if best_pair is not None and distance > best_pair:
            break
        key, i, j = segment
        name, a = key[1][i]
        b = key[1][j][1]
        access = walking.access(a) or walking.metro_walk(None, a)
        if not access:
            continue
        first = enter(access, name, point=a)
        train = ride(segment, first["end"])
        if not train:
            continue
        finish = walking.finish(b) or walking.metro_walk(b, None)
        if finish:
            best_pair = distance
            extra.append(complete([first, train], finish))
    if extra:
        extra = [min(extra, key=lambda r: r["seconds"])]

    # 轉乘只連接捷運出口，首末段沿用正常接駁範圍。
    pairs = sorted((metres(a,b),a,b) for a in outgoing for b in incoming
                   if a != b and (metres(a,b) > TRANSFER_RADIUS_M or
                                  any(p.id in walking.extra for p in walking.metro_exits[a]+walking.metro_exits[b])))
    for _, a, b in pairs:
        first, train, served = outgoing[a]
        # 不在已經過目的站後換車折返，也不重走同一段。
        visited = set(train["path"])
        segments = [(key,i,j) for key,i,j in incoming[b]
                    if key[0] != train["mode"] and key[1][j][1] not in served and
                    all(pt not in visited for _, pt in key[1][i:j+1])]
        if not any(ride(segment, train["end"] + 150) for segment in segments):
            continue
        edge = walking.metro_walk(a,b)
        if not edge:
            continue
        options = []
        for segment in segments:
            (_, stations), i, _ = segment
            transfer = enter(edge, stations[i][0], train["end"])
            second = ride(segment, transfer["end"])
            if second:
                options.append(complete([first, train, transfer, second], walking.finish(second["path"][-1])))
        if options:
            extra.append(min(options, key=lambda r: r["seconds"]))
            break
    unique = {}
    for route in sorted(routes + extra, key=lambda r: r["seconds"]):
        unique.setdefault(signature(route), route)
    return list(unique.values())[:3]


def _choices_at_radius(inputs, walking, prepared, preview=None):
    start, end = inputs[:2]
    fastest = plan(*inputs, walking=walking, prepared=prepared)
    if not fastest:
        return []
    if preview:
        preview([fastest])
    def signature(route):
        return tuple(route_family(row["mode"]) for row in route["legs"] if row["mode"] != "步行")

    results = {}
    direct = walking.direct if walking else {"walk_seconds": walk(start,end), "path": [start,end]}
    queue, serial, tried = [], count(), set()
    # 僅本輪半徑與快照有效。較寬鬆搜尋的最佳解若仍合法，縮小集合後仍為最佳。
    solved = [(frozenset(), signature(fastest), fastest)] if signature(fastest) else []
    # 只有已完成且不同的方案可提供上界，候車、進站與末段步行都必須計入。
    complete_times = {():direct["walk_seconds"]} if direct else {}

    def explore(excluded):
        if prepared[3].cancelled and prepared[3].cancelled():
            raise InterruptedError
        if excluded in tried:
            return
        tried.add(excluded)
        for previous, modes, route in solved:
            if previous <= excluded and excluded.isdisjoint(modes):
                break
        else:
            limit = sorted(complete_times.values())[2] if len(complete_times) >= 3 else float("inf")
            route = plan(*inputs, walking=walking, prepared=prepared, excluded=excluded,
                         require_ride=True, deadline=limit)
            if route:
                solved.append((excluded, signature(route), route))
        if route:
            key = signature(route)
            complete_times[key] = min(complete_times.get(key, float("inf")), route["seconds"])
            heappush(queue, (route["seconds"], next(serial), excluded, route))

    # 每次換掉其中一條線，再按實際抵達順序比較所有分支。
    # 不預先排除單車，否則即使「單車接捷運」較快也可能被三條公車擠掉。
    explore(frozenset())
    while queue and len(results) < 3:
        if len(results) == 2 and direct and queue[0][0] >= direct["walk_seconds"]:
            break
        _, _, excluded, candidate = heappop(queue)
        key = signature(candidate)
        if key not in results:
            results[key] = candidate
            if preview and candidate is not fastest:
                rows = list(results.values())
                if not signature(fastest):
                    rows.insert(0, fastest)
                preview(rows[:3])
        if len(results) < 3:
            for mode in dict.fromkeys(key):
                explore(excluded | {mode})
    if direct:
        duration = direct["walk_seconds"]
        results[()] = dict(seconds=duration, counts=fastest["counts"],
                           legs=[dict(direct, mode="步行", name="目的地", end=duration)])
    return sorted(results.values(), key=lambda option: option["seconds"])[:3]
