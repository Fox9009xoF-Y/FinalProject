"""走廊流速與提前下車比較。時間單位為秒，距離單位為公尺。"""

import math
from collections import defaultdict
from datetime import timedelta

from .fetcher import normalize_route_name, parse_timestamp

HISTORY_WINDOW = timedelta(minutes=3)
POLL_INTERVAL_SECONDS = 45
GPS_INTERVAL_TOLERANCE_SECONDS = 15
MAX_GPS_SPEED_KMH = 120
ARRIVAL_GPS_MAX_AGE = timedelta(seconds=60)
ETA_MAX_GAP = timedelta(seconds=POLL_INTERVAL_SECONDS * 2)
SLOW_SPEED_KMH = 10
DELAY_FACTOR = 1.3
MIN_BIKE_STOCK = 3
MIN_SAVING_SECONDS = 300


def collection(features=()):
    return {"type": "FeatureCollection", "features": list(features)}


def point_to_line(lon, lat, line):
    return line_position(lon, lat, line)[0]


def line_position(lon, lat, line):
    lon_scale = 111_320 * math.cos(math.radians(lat))
    points = [((x - lon) * lon_scale, (y - lat) * 110_574) for x, y in line]
    closest = math.inf
    along = traveled = 0
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        dx, dy = x1 - x0, y1 - y0
        length_squared = dx * dx + dy * dy
        ratio = max(0, min(1, -(x0 * dx + y0 * dy) / length_squared)) if length_squared else 0
        distance = math.hypot(x0 + ratio * dx, y0 + ratio * dy)
        length = math.sqrt(length_squared)
        if distance < closest:
            closest, along = distance, traveled + ratio * length
        traveled += length
    return closest, along


def gps_speed(start, end, seconds):
    lon1, lat1 = map(math.radians, start)
    lon2, lat2 = map(math.radians, end)
    arc = math.sin((lat2 - lat1) / 2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2)**2
    distance_m = 2 * 6_371_000 * math.asin(math.sqrt(min(1, arc)))
    return distance_m * 3.6 / seconds


class TrafficHistory:
    def __init__(self, corridors):
        self.corridors = tuple(corridors)
        self.positions = {}
        self.eta_trends = {}

    def ingest(self, buses, etas, now):
        minimum = now - HISTORY_WINDOW
        self.positions = {key: value for key, value in self.positions.items() if key[-1] >= minimum}
        for row in buses or ():
            stamp = parse_timestamp(row["DataTime"])
            if minimum <= stamp <= now:
                key = (row.get("city", ""), row["RouteID"], row["GoBack"], row["BusID"], stamp)
                if key not in self.positions:
                    self.positions[key] = (self.closest_corridor(row), (row["Longitude"], row["Latitude"]),
                                           row.get("route_name", row["RouteID"]))

        if etas is not None:
            updated = {}
            for key in self.monitored_etas():
                if key not in etas:
                    continue
                current = etas[key]
                previous, repeats, timestamp = self.eta_trends.get(key, (current, 0, now))
                if timestamp == now and key in self.eta_trends:
                    updated[key] = self.eta_trends[key]
                    continue
                equal_or_rising = current >= previous and timedelta(0) < now - timestamp <= ETA_MAX_GAP
                updated[key] = (current, min(repeats + 1, 2) if equal_or_rising else 0, now)
            self.eta_trends = updated

    def eta_keys(self, feature):
        for stop in feature["properties"].get("eta_stops", ()):
            yield str(stop["route_id"]), str(stop["direction"]), str(stop["stop_id"])

    def monitored_etas(self):
        return {key for feature in self.corridors for key in self.eta_keys(feature)}

    def closest_corridor(self, row):
        choices = []
        for feature in self.corridors:
            props = feature["properties"]
            routes = props.get("route_ids")
            if routes and row["RouteID"] not in routes:
                continue
            names = props.get("route_names")
            if names and row.get("route_name") not in names:
                continue
            distance = point_to_line(row["Longitude"], row["Latitude"], feature["geometry"]["coordinates"])
            if distance <= props.get("buffer_m", 75):
                choices.append((distance, props["id"]))
        return min(choices, default=(math.inf, None))[1]

    def gps_intervals(self, now):
        previous = {}
        for key in sorted(self.positions, key=lambda key: key[-1]):
            identity, stamp = key[:-1], key[-1]
            if not now - HISTORY_WINDOW <= stamp <= now:
                continue
            corridor_id, position, _ = self.positions[key]
            before = previous.get(identity)
            previous[identity] = (stamp, corridor_id, position)
            if before is None or corridor_id is None or before[1] != corridor_id:
                continue
            seconds = (stamp - before[0]).total_seconds()
            if abs(seconds - POLL_INTERVAL_SECONDS) > GPS_INTERVAL_TOLERANCE_SECONDS:
                continue
            speed = gps_speed(before[2], position, seconds)
            if speed <= MAX_GPS_SPEED_KMH:
                yield key, corridor_id, before[2], position, speed

    def adjust_stop_arrivals(self, stops, now):
        if not self.corridors:
            return stops
        latest = {}
        for key, observation in self.positions.items():
            identity, stamp = key[:-1], key[-1]
            if now - ARRIVAL_GPS_MAX_AGE <= stamp <= now and (identity not in latest or stamp > latest[identity][0][-1]):
                latest[identity] = key, observation
        intervals = {key: (start, speed) for key, _, start, _, speed in self.gps_intervals(now)}
        corridors = {item["properties"]["id"]: item for item in self.corridors}
        by_service = defaultdict(list)
        for key, (corridor_id, position, route_name) in latest.values():
            if corridor_id is not None:
                by_service[(key[0], normalize_route_name(route_name), key[2])].append((key, corridor_id, position))

        def adjust(arrival, city, target):
            seconds = arrival.get("eta_seconds")
            if not seconds or not 0 < seconds <= 300:
                return arrival
            service = (city, normalize_route_name(arrival["route_name"]), str(arrival["direction"]))
            candidates = []
            for key, corridor_id, position in by_service.get(service, ()):
                corridor = corridors[corridor_id]
                line = corridor["geometry"]["coordinates"]
                offset, to = line_position(*target, line)
                if offset <= corridor["properties"].get("buffer_m", 75):
                    _, here = line_position(*position, line)
                    candidates.append((key, line, here, to))
            if len(candidates) != 1:
                return arrival
            key, line, here, to = candidates[0]
            start, speed = intervals.get(key, (None, 0))
            if speed < 5:
                return arrival
            _, before = line_position(*start, line)
            remaining = abs(to - here)
            if abs(here - before) < 10 or remaining < 10 or (to - here) * (here - before) <= 0:
                return arrival
            gps_seconds = remaining * 3.6 / speed
            correction = max(-60, min(60, (gps_seconds - seconds) / 2))
            return {**arrival, "adjusted_eta_seconds": max(1, round(seconds + correction))}

        result = []
        for stop in stops:
            city = stop["id"].partition(":")[0]
            props = stop["properties"]
            arrivals = [adjust(row, city, stop["geometry"]["coordinates"]) for row in props["arrivals"]]
            result.append({**stop, "properties": {**props, "arrivals": arrivals}})
        return result

    def geojson(self, now):
        speeds = defaultdict(list)
        for _, corridor_id, _, _, speed in self.gps_intervals(now):
            speeds[corridor_id].append(speed)

        features = []
        for feature in self.corridors:
            props = feature["properties"]
            samples = speeds[props["id"]]
            average = sum(samples) / len(samples) if samples else None
            slow = average is not None and average < SLOW_SPEED_KMH
            stalled = any((trend := self.eta_trends.get(key)) is not None and
                          trend[1] >= 2 and now - trend[2] <= ETA_MAX_GAP for key in self.eta_keys(feature))
            features.append({
                **feature,
                "properties": {**props, "avg_speed": round(average, 2) if average is not None else None,
                               "sample_count": len(samples), "eta_stalled": stalled,
                               "congested": slow or stalled},
            })
        return collection(features)


def station_key(name):
    return str(name).strip().replace("臺", "台").removesuffix("站")


def find_plan(patterns, route, direction, current_stop, mrt_station):
    route = normalize_route_name(route)
    station = station_key(mrt_station)
    for pattern in patterns:
        if str(pattern["direction"]) != direction or route not in {
            normalize_route_name(pattern["route_id"]), normalize_route_name(pattern["name"])
        }:
            continue
        stops = pattern["stops"]
        start = next((i for i, stop in enumerate(stops) if current_stop in (str(stop["id"]), stop["name"])), None)
        destination = next((value for name, value in pattern["destinations"].items() if station_key(name) == station),
                           None)
        if destination is not None and start is not None:
            end = next((i for i in range(start, len(stops)) if stops[i]["id"] == destination["stop_id"]), None)
            if end is not None:
                return pattern, start, end, destination
    return None


def leg_times(stops, start, end, congested_corridors):
    delays = []
    corridor_ids = ()
    # 標記表示截至該站的區段，空陣列表示一般路段。
    for index in range(len(stops) - 1, start, -1):
        corridor_ids = stops[index].get("corridor_ids", corridor_ids)
        if index <= end:
            delays.append(bool(congested_corridors.intersection(corridor_ids)))

    elapsed = {stops[start]["id"]: 0}
    travel = 0
    for previous, stop, delayed in zip(stops[start:end], stops[start + 1:end + 1], reversed(delays)):
        seconds = stop["offset_s"] - previous["offset_s"]
        travel += seconds * (DELAY_FACTOR if delayed else 1)
        elapsed[stop["id"]] = travel
    return elapsed


def station_inventory(bikes):
    return {feature["properties"]["id"]: feature for feature in bikes
            if feature["properties"].get("active") and feature["properties"].get("fresh", True)}


def advise(patterns, candidates, bikes, congested_corridors, *, route, direction, current_stop, mrt_station):
    plan = find_plan(patterns, route, direction, current_stop, mrt_station)
    if plan is None:
        return {"status": "missing_data", "reason": "缺少相符的路線、方向、站序或目的地資料"}

    pattern, start, end, destination = plan
    stops = pattern["stops"]
    alight = stops[end]
    remaining = leg_times(stops, start, end, congested_corridors)
    continue_seconds = remaining[alight["id"]] + destination["walk_seconds"]
    available = station_inventory(bikes)
    ahead = {stop["id"]: stop for stop in stops[start + 1:end]}
    choices = []
    found_static = False

    for option in candidates:
        stop_id = option["stop_id"]
        if (option["route_id"] != pattern["route_id"] or str(option["direction"]) != direction
                or station_key(option["mrt_station"]) != station_key(mrt_station) or stop_id not in ahead):
            continue
        found_static = True
        origin = available.get(option["origin_bike_id"])
        target = available.get(option["destination_bike_id"])
        if (origin is None or target is None or option["origin_bike_id"] == option["destination_bike_id"]
                or origin["properties"]["available_rent"] < MIN_BIKE_STOCK
                or target["properties"]["available_return"] < MIN_BIKE_STOCK):
            continue
        total = remaining[stop_id] + option["walk_to_bike_s"] + option["ride_s"] + option["walk_to_mrt_s"]
        choices.append((total, stop_id, option["origin_bike_id"], option["destination_bike_id"], option, origin, target))

    result = {"status": "continue_bus", "continue_seconds": round(continue_seconds, 2), "recommendation": None,
              "bus_arrival_seconds": round(remaining[alight["id"]], 2), "alight_stop": alight,
              "reason": "沒有符合可借可還門檻的前方站" if found_static else "尚無相符的前方替代路線資料"}
    if not choices:
        return result
    total, stop_id, _, _, option, origin, target = min(choices, key=lambda choice: choice[:4])
    result["bailout_seconds"] = round(total, 2)
    saved_seconds = continue_seconds - total
    if saved_seconds + 1e-7 < MIN_SAVING_SECONDS:
        result["reason"] = "改騎預估省時未達 5 分鐘"
        return result
    result.update(
        status="recommend_bailout", reason="符合可借、可還與省時門檻",
        recommendation={
            "stop_id": stop_id, "stop_name": ahead[stop_id]["name"], "exit_id": option.get("exit_id"),
            "walk_to_bike_m": option["walk_to_bike_m"], "walk_to_mrt_m": option["walk_to_mrt_m"],
            "ride_seconds": option["ride_s"], "saved_minutes": round(saved_seconds / 60, 2),
            "origin_station": origin["properties"], "destination_station": target["properties"],
            "points": [ahead[stop_id]["location"], origin["geometry"]["coordinates"],
                       target["geometry"]["coordinates"]],
            "ride_geometry": option.get("ride_geometry"),
        },
    )
    return result
