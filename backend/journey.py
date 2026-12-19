"""以現有捷運、公車及 YouBike 資料估算多運具行程。"""

import heapq
from itertools import count
import math


WALK_METERS_PER_SECOND = 1.25
BUS_METERS_PER_SECOND = 4.2
BIKE_METERS_PER_SECOND = 4.2
MRT_METERS_PER_SECOND = 9.5
WALK_LINK_METERS = 300
ENDPOINT_LINK_METERS = 1_200
METRO_WAIT_SECONDS = 240
BUS_WAIT_SECONDS = 300
BIKE_PICKUP_SECONDS = 60
TRANSFER_SECONDS = 180
LINES = ("BR", "BL", "R", "G", "O", "Y")


def distance_m(a, b):
    lat = math.radians((a[1] + b[1]) / 2)
    return math.hypot((b[0] - a[0]) * 111_320 * math.cos(lat), (b[1] - a[1]) * 110_574)


def _position_on_line(point, line):
    along = 0.0
    best = None
    for start, end in zip(line, line[1:]):
        scale = math.cos(math.radians((start[1] + end[1] + point[1]) / 3))
        dx, dy = (end[0] - start[0]) * 111_320 * scale, (end[1] - start[1]) * 110_574
        px, py = (point[0] - start[0]) * 111_320 * scale, (point[1] - start[1]) * 110_574
        length = math.hypot(dx, dy)
        fraction = max(0, min(1, (px * dx + py * dy) / (length * length))) if length else 0
        projected = [start[0] + (end[0] - start[0]) * fraction,
                     start[1] + (end[1] - start[1]) * fraction]
        separation = distance_m(point, projected)
        candidate = (separation, along + length * fraction, projected)
        if best is None or candidate[0] < best[0]:
            best = candidate
        along += length
    return best


def _clip_line(line, start, end):
    first, last = _position_on_line(start, line), _position_on_line(end, line)
    if first is None or last is None or first[0] > 2_000 or last[0] > 2_000:
        return [list(start), list(end)]
    low, high = sorted((first[1], last[1]))
    points = [first[2]]
    travelled = 0.0
    interior = []
    for a, b in zip(line, line[1:]):
        travelled += distance_m(a, b)
        if low + 0.5 < travelled < high - 0.5:
            interior.append(list(b))
    if first[1] > last[1]:
        interior.reverse()
    points.extend(interior)
    points.append(last[2])
    return points


def _best_route_part(paths, start, end):
    candidates = []
    direct = distance_m(start, end)
    for path in paths:
        if len(path) < 2:
            continue
        first, last = _position_on_line(start, path), _position_on_line(end, path)
        if first is None or last is None:
            continue
        length = abs(first[1] - last[1])
        score = first[0] + last[0] + abs(length - direct) * 0.05
        if first[0] <= 1_500 and last[0] <= 1_500 and length <= direct * 8 + 2_000:
            candidates.append((score, path))
    return min(candidates, default=(None, None), key=lambda item: item[0])[1]


def _lines(geometry):
    if not geometry:
        return []
    if geometry.get("type") == "LineString":
        return [geometry.get("coordinates", [])]
    if geometry.get("type") == "MultiLineString":
        return geometry.get("coordinates", [])
    return []


def _route_key(value):
    name = "".join(str(value or "").split()).casefold()
    for suffix in ("區間車", "區間", "副線", "幹線", "區"):
        if name.endswith(suffix):
            name = name[:-len(suffix)]
            break
    return name


def _add_edge(graph, source, target, *, mode, seconds, label, geometry, estimated,
              boarding_seconds=0, boarding_label="", live_arrival_seconds=None):
    if source == target or seconds < 0 or not math.isfinite(seconds):
        return
    graph.setdefault(source, []).append({"from": source, "to": target, "mode": mode, "seconds": seconds, "label": label,
        "geometry": geometry, "estimated": estimated, "boarding_seconds": boarding_seconds,
        "boarding_label": boarding_label, "live_arrival_seconds": live_arrival_seconds})


def _route_paths(bus_routes):
    paths = {}
    for feature in (bus_routes or {}).get("features", []):
        props = feature.get("properties") or {}
        name = str(props.get("RouteName") or "").strip()
        direction = str(props.get("Direction") if props.get("Direction") is not None else "")
        for line in _lines(feature.get("geometry")):
            if len(line) >= 2:
                city = {"台北市": "taipei", "新北市": "new_taipei"}.get(props.get("City"), "")
                for route_name in {name, str(props.get("SubRoute") or "").strip()} - {""}:
                    key = _route_key(route_name)
                    if key:
                        paths.setdefault((city, key, direction), []).append(line)
    return paths


def _add_bus_edges(nodes, graph, bus_routes):
    routes = _route_paths(bus_routes)
    groups = {}
    for node in nodes.values():
        if node["mode"] != "bus":
            continue
        for arrival in node.get("arrivals", []):
            name = _route_key(arrival.get("route_name"))
            direction = str(arrival.get("direction") if arrival.get("direction") is not None else "")
            groups.setdefault((node["city"], name, direction), []).append((node, arrival))
    for (city, name, direction), values in groups.items():
        paths = routes.get((city, name, direction), []) or routes.get(("", name, direction), [])
        if not paths:
            continue
        scored_paths = []
        for candidate in paths:
            projected = [_position_on_line(node["coordinates"], candidate) for node, _ in values]
            scored_paths.append((sum(item[0] <= 250 for item in projected), -sum(item[0] for item in projected), candidate))
        path = max(scored_paths, key=lambda item: (item[0], item[1]))[2]
        positioned = []
        for node, arrival in values:
            projected = _position_on_line(node["coordinates"], path)
            if projected and projected[0] <= 250:
                positioned.append((projected[1], node, arrival))
        positioned.sort(key=lambda row: (row[0], row[1]["id"]))
        unique = []
        seen = set()
        for row in positioned:
            if row[1]["id"] not in seen:
                unique.append(row)
                seen.add(row[1]["id"])
        for (_, first, arrival), (_, following, _) in zip(unique, unique[1:]):
            meters = distance_m(first["coordinates"], following["coordinates"])
            if meters < 5:
                continue
            eta = arrival.get("eta_seconds")
            live_wait = (float(eta) if isinstance(eta, (int, float)) and 0 <= eta else None)
            _add_edge(graph, first["id"], following["id"], mode="bus", seconds=meters / BUS_METERS_PER_SECOND,
                      label=f"公車 {name}｜方向 {direction}",
                      geometry={"type": "LineString", "coordinates": _clip_line(path, first["coordinates"], following["coordinates"])},
                      estimated=True, boarding_seconds=BUS_WAIT_SECONDS,
                      boarding_label="公車平均候車估算 5 分鐘", live_arrival_seconds=live_wait)


def _add_metro_edges(nodes, graph, mrt_map, station_sequences, segment_times):
    from .trip_shapes import transit_shape
    by_code = {}
    station_nodes = {}
    route_lines = {feature.get("id"): _lines(feature.get("geometry"))
                   for feature in (mrt_map or {}).get("mrt_routes", {}).get("features", [])}
    for feature in (mrt_map or {}).get("mrt_stations", {}).get("features", []):
        props = feature.get("properties") or {}
        for code in filter(None, str(props.get("codes") or "").split("、")):
            line = next((candidate for candidate in LINES if code.startswith(candidate)), None)
            if line is None:
                continue
            node_id = f"mrt:{code}"
            node = {"id": node_id, "mode": "mrt", "coordinates": feature["geometry"]["coordinates"],
                    "name": props.get("name", code), "code": code, "line": line}
            nodes[node_id] = node
            by_code[code] = node
            station_nodes.setdefault(node["name"], []).append(node)
    for line, codes in (station_sequences or {}).items():
        if line not in LINES:
            continue
        for from_code, to_code in zip(codes, codes[1:]):
            first, following = by_code.get(from_code), by_code.get(to_code)
            if first is None or following is None:
                continue
            forward_seconds = segment_times.get((line, first["name"], following["name"]))
            reverse_seconds = segment_times.get((line, following["name"], first["name"]))
            estimated_forward = forward_seconds is None
            estimated_reverse = reverse_seconds is None
            meters = distance_m(first["coordinates"], following["coordinates"])
            if forward_seconds is None:
                forward_seconds = meters / MRT_METERS_PER_SECOND
            if reverse_seconds is None:
                reverse_seconds = meters / MRT_METERS_PER_SECOND
            path = transit_shape(route_lines.get(line, []), first["coordinates"], following["coordinates"], 350)
            route_found = bool(path)
            label = f"捷運 {line}｜{first['name']} 至 {following['name']}"
            for source, target, seconds, estimated in ((first, following, forward_seconds, estimated_forward),
                                                        (following, first, reverse_seconds, estimated_reverse)):
                coords = path if source is first else path[::-1]
                _add_edge(graph, source["id"], target["id"], mode="mrt", seconds=float(seconds), label=label,
                          geometry={"type": "LineString", "coordinates": coords},
                          estimated=estimated or not route_found,
                          boarding_seconds=METRO_WAIT_SECONDS, boarding_label="捷運候車估算 4 分鐘")
    for name, interchange_nodes in station_nodes.items():
        for first, following in zip(interchange_nodes, interchange_nodes[1:]):
            _add_edge(graph, first["id"], following["id"], mode="walk", seconds=TRANSFER_SECONDS,
                      label=f"{name}站內轉乘步行估算", geometry={"type": "LineString",
                          "coordinates": [first["coordinates"], following["coordinates"]]}, estimated=True)
            _add_edge(graph, following["id"], first["id"], mode="walk", seconds=TRANSFER_SECONDS,
                      label=f"{name}站內轉乘步行估算", geometry={"type": "LineString",
                          "coordinates": [following["coordinates"], first["coordinates"]]}, estimated=True)


def _grid_key(point, cell_m=300):
    lat = point[1] * 110_574
    lon = point[0] * 111_320 * math.cos(math.radians(point[1]))
    return math.floor(lon / cell_m), math.floor(lat / cell_m)


def _add_walk_links(nodes, graph, origin_id, destination_id):
    transit = [node for node in nodes.values() if node["mode"] in {"mrt", "bus", "bike"}]
    buckets = {}
    for node in transit:
        buckets.setdefault(_grid_key(node["coordinates"]), []).append(node)
    for node in transit:
        x, y = _grid_key(node["coordinates"])
        candidates = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                candidates.extend(buckets.get((x + dx, y + dy), ()))
        for other in candidates:
            if node["id"] >= other["id"] or node["mode"] == other["mode"]:
                continue
            meters = distance_m(node["coordinates"], other["coordinates"])
            if meters > WALK_LINK_METERS:
                continue
            seconds = meters / WALK_METERS_PER_SECOND
            if node["mode"] == other["mode"] == "mrt" and node["name"] == other["name"]:
                seconds = TRANSFER_SECONDS
            label = f"步行轉乘｜{node['name']} 至 {other['name']}"
            for start, end in ((node, other), (other, node)):
                _add_edge(graph, start["id"], end["id"], mode="walk", seconds=seconds, label=label,
                          geometry={"type": "LineString", "coordinates": [start["coordinates"], end["coordinates"]]},
                          estimated=True)
    for endpoint_id in (origin_id, destination_id):
        endpoint = nodes[endpoint_id]
        candidates = sorted(((distance_m(endpoint["coordinates"], node["coordinates"]), node)
                             for node in transit), key=lambda item: (item[0], item[1]["id"]))
        linked = 0
        for meters, node in candidates:
            if meters > ENDPOINT_LINK_METERS or linked >= 12:
                break
            linked += 1
            seconds = meters * 1.2 / WALK_METERS_PER_SECOND
            start, end = ((endpoint, node) if endpoint_id == origin_id else (node, endpoint))
            _add_edge(graph, start["id"], end["id"], mode="walk", seconds=seconds,
                      label=f"步行至{node['name']}｜速度估算", geometry={"type": "LineString",
                          "coordinates": [start["coordinates"], end["coordinates"]]}, estimated=True)
            if endpoint_id == destination_id:
                _add_edge(graph, endpoint["id"], node["id"], mode="walk", seconds=seconds,
                          label=f"步行至{node['name']}｜速度估算", geometry={"type": "LineString",
                              "coordinates": [endpoint["coordinates"], node["coordinates"]]}, estimated=True)
    direct = distance_m(nodes[origin_id]["coordinates"], nodes[destination_id]["coordinates"])
    _add_edge(graph, origin_id, destination_id, mode="walk", seconds=direct * 1.2 / WALK_METERS_PER_SECOND,
              label="全程步行｜速度估算", geometry={"type": "LineString",
                  "coordinates": [nodes[origin_id]["coordinates"], nodes[destination_id]["coordinates"]]}, estimated=True)


def _add_bike_edges(nodes, graph):
    rentals = [node for node in nodes.values() if node["mode"] == "bike" and node.get("active")
               and node.get("fresh") and node.get("available_rent", 0) > 0]
    returns = [node for node in nodes.values() if node["mode"] == "bike" and node.get("active")
               and node.get("fresh") and node.get("available_return", 0) > 0]
    for source in rentals:
        targets = sorted(((distance_m(source["coordinates"], target["coordinates"]), target)
                          for target in returns if target["id"] != source["id"]),
                         key=lambda item: (item[0], item[1]["id"]))
        count = 0
        for meters, target in targets:
            if meters > 15_000 or count >= 8:
                break
            count += 1
            _add_edge(graph, source["id"], target["id"], mode="bike",
                      seconds=meters * 1.3 / BIKE_METERS_PER_SECOND,
                      label=f"YouBike｜{source['name']} 借車至 {target['name']} 還車｜道路速度估算",
                      geometry={"type": "LineString", "coordinates":[source["coordinates"], target["coordinates"]]},
                      estimated=True, boarding_seconds=BIKE_PICKUP_SECONDS, boarding_label="取車估算 1 分鐘")


def _shortest_path(graph, origin_id, destination_id, available_in_minutes):
    start = (origin_id, "walk", None, False)
    best = {start: 0.0}
    previous = {}
    serial = count()
    queue = [(0.0, next(serial), start)]
    finish = None
    while queue:
        total, _, state = heapq.heappop(queue)
        if total != best.get(state):
            continue
        node_id, last_mode, last_transit_mode, bike_used = state
        if node_id == destination_id:
            finish = state
            break
        for edge in graph.get(node_id, ()):
            if edge["mode"] == "bike" and bike_used:
                continue
            transfer = (TRANSFER_SECONDS if edge["mode"] != "walk" and last_transit_mode is not None
                        and last_transit_mode != edge["mode"] else 0)
            boarding_label = ""
            if edge["mode"] != last_mode:
                boarding = edge["boarding_seconds"]
                if edge["live_arrival_seconds"] is not None:
                    live_wait = edge["live_arrival_seconds"] - available_in_minutes * 60 - total
                    if live_wait > 0:
                        boarding = live_wait
                        boarding_label = "站牌即時到站並扣除預計抵達前時間"
                    elif edge["mode"] == "bus":
                        boarding = BUS_WAIT_SECONDS
                        boarding_label = "公車平均候車估算 5 分鐘（即時班次將先到）"
                if not boarding_label:
                    boarding_label = edge["boarding_label"]
            else:
                boarding = 0
            candidate = total + edge["seconds"] + transfer + boarding
            next_mode = edge["mode"]
            next_transit = last_transit_mode if next_mode == "walk" else next_mode
            target = (edge["to"], next_mode, next_transit, bike_used or next_mode == "bike")
            if candidate < best.get(target, math.inf):
                best[target] = candidate
                previous[target] = (state, edge, transfer, boarding, boarding_label)
                heapq.heappush(queue, (candidate, next(serial), target))
    if finish is None:
        return None
    edges = []
    state = finish
    while state != start:
        prior, edge, transfer, boarding, boarding_label = previous[state]
        edges.append((edge, transfer, boarding, boarding_label))
        state = prior
    edges.reverse()
    return round(best[finish]), edges


def _decode_polyline6(encoded):
    values, result, index = [0, 0], [], 0
    while index < len(encoded):
        pair = []
        for _ in range(2):
            shift = value = 0
            while True:
                digit = ord(encoded[index]) - 63
                index += 1
                value |= (digit & 0x1F) << shift
                shift += 5
                if digit < 0x20:
                    break
            pair.append(-(value >> 1) - 1 if value & 1 else value >> 1)
        values[0] += pair[0]
        values[1] += pair[1]
        result.append([values[1] / 1_000_000, values[0] / 1_000_000])
    return result


def plan_journey(origin, destination, *, available_in_minutes, now, mrt_map, station_sequences,
                 segment_times, bus_stops, bike_stations, bus_routes, bike_router=None, walk_router=None):
    """回傳含各段時間及地圖幾何的估算行程。"""
    nodes = {
        "origin": {"id": "origin", "mode": "endpoint", "coordinates": list(origin), "name": "起點"},
        "destination": {"id": "destination", "mode": "endpoint", "coordinates": list(destination), "name": "終點"},
    }
    graph = {}
    for feature in (bus_stops or {}).get("features", []):
        props = feature.get("properties") or {}
        node_id = f"bus:{feature.get('id', props.get('id', len(nodes)))}"
        nodes[node_id] = {"id": node_id, "mode": "bus", "coordinates": feature["geometry"]["coordinates"],
                          "name": props.get("name") or props.get("stop_name") or "公車站",
                          "city": str(feature.get("id", "")).split(":", 1)[0],
                          "arrivals": props.get("arrivals", [])}
    for feature in (bike_stations or {}).get("features", []):
        props = feature.get("properties") or {}
        node_id = f"bike:{feature.get('id', props.get('id', len(nodes)))}"
        nodes[node_id] = {"id": node_id, "mode": "bike", "coordinates": feature["geometry"]["coordinates"],
            "name": props.get("name") or "YouBike 站", "available_rent": props.get("available_rent", 0),
            "available_return": props.get("available_return", 0), "active": props.get("active", False),
            "fresh": props.get("fresh", False)}

    _add_metro_edges(nodes, graph, mrt_map, station_sequences, segment_times)
    _add_bus_edges(nodes, graph, bus_routes)
    _add_bike_edges(nodes, graph)
    _add_walk_links(nodes, graph, "origin", "destination")
    result = _shortest_path(graph, "origin", "destination", available_in_minutes)
    if result is None:
        return {"status": "no_route", "message": "附近沒有可連接的捷運、公車或 YouBike 路線"}
    total_seconds, edges = result
    steps, features, missing = [], [], 0
    for edge, transfer, boarding, boarding_label in edges:
        geometry = edge["geometry"]
        a, b = nodes[edge["from"]]["coordinates"], nodes[edge["to"]]["coordinates"]
        if edge["mode"] == "walk":
            coords = walk_router("步行", a, b) if walk_router and a != b else []
            geometry = {"type": "LineString", "coordinates": coords}
        if edge["mode"] == "bike":
            geometry = {}
        if edge["mode"] == "bike" and bike_router is not None:
            try:
                source_node = nodes[edge["from"]]
                target_node = nodes[edge["to"]]
                routed = bike_router(source_node["coordinates"], target_node["coordinates"])
                if routed and routed.get("status") == "ok":
                    geometry = {"type": "LineString", "coordinates": _decode_polyline6(routed["polyline"])}
                    edge["seconds"] = routed["duration_seconds"]
                    edge["estimated"] = False
                    edge["label"] = edge["label"].split("｜道路速度")[0] + "｜Valhalla 一般道路"
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, StopIteration, ImportError, IndexError):
                pass
        name = edge["label"]
        transfer_labels = []
        if transfer:
            transfer_labels.append("轉乘時間估算 3 分鐘")
        if boarding:
            transfer_labels.append(boarding_label)
        steps.append({"mode": edge["mode"], "label": name, "seconds": round(edge["seconds"]),
                      "transfer_seconds": transfer + boarding, "transfer_label": "＋".join(transfer_labels),
                      "estimated": edge["estimated"]})
        if len(geometry.get("coordinates", [])) < 2:
            if distance_m(a, b) > 1:
                missing += 1
                for point in (a, b):
                    features.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": point},
                                     "properties": {"mode": edge["mode"], "label": name, "missing": True}})
        elif geometry.get("type") in {"LineString", "MultiLineString"}:
            features.append({"type": "Feature", "geometry": geometry,
                             "properties": {"mode": edge["mode"], "label": name,
                                            "estimated": edge["estimated"]}})
    total_seconds = round(sum(edge["seconds"] + transfer + boarding
                              for edge, transfer, boarding, _ in edges))
    from datetime import timedelta
    arrival = now + timedelta(minutes=available_in_minutes, seconds=total_seconds)
    return {"status": "ok", "missing": missing, "available_in_minutes": available_in_minutes,
            "total_seconds": total_seconds, "arrival_at": arrival.isoformat(), "steps": steps,
            "geometry": {"type": "FeatureCollection", "features": features}}
