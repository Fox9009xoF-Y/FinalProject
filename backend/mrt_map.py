"""以捷運實際路線幾何及出口座標組成地圖圖層。"""

from collections import defaultdict
from itertools import pairwise
import json
from math import atan2, cos, degrees, isfinite, radians, sin, sqrt, tan
from pathlib import Path
from statistics import fmean

from import_mrt_timetable import station_sequences

from .fetcher import point_feature
from .routing_engine import collection


LINES = {
    "BR": ("文湖線", "#b78a57"),
    "R": ("淡水信義線", "#ec5556"),
    "G": ("松山新店線", "#35bf82"),
    "O": ("中和新蘆線", "#ff973e"),
    "BL": ("板南線", "#529fff"),
    "Y": ("環狀線", "#f7d747"),
}
UNKNOWN_LINE_COLOR = "#8999a5"
ROUTE_NAME_CODES = {
    "木柵線": "BR", "內湖線": "BR",
    "淡水線": "R", "信義線": "R", "信義線東延段": "R",
    "新店線": "G", "碧潭支線": "G", "松山線": "G",
    "蘆洲線": "O", "新莊線": "O", "中和線": "O",
    "板橋線": "BL", "南港線": "BL", "小南門線": "G",
    "環狀線": "Y",
}


def twd97_to_wgs84(easting, northing):
    """將 EPSG:3826（TWD97 / TM2 zone 121）座標轉為經緯度。"""
    if not isfinite(easting) or not isfinite(northing):
        raise ValueError("捷運路線含無效座標")
    semi_major = 6_378_137.0
    flattening = 1 / 298.257222101
    eccentricity_sq = flattening * (2 - flattening)
    second_eccentricity_sq = eccentricity_sq / (1 - eccentricity_sq)
    scale = 0.9999
    x = easting - 250_000.0
    meridional = northing / scale
    mu = meridional / (semi_major * (1 - eccentricity_sq / 4 - 3 * eccentricity_sq ** 2 / 64
                                     - 5 * eccentricity_sq ** 3 / 256))
    e1 = (1 - sqrt(1 - eccentricity_sq)) / (1 + sqrt(1 - eccentricity_sq))
    phi1 = (mu + (3 * e1 / 2 - 27 * e1 ** 3 / 32) * sin(2 * mu)
            + (21 * e1 ** 2 / 16 - 55 * e1 ** 4 / 32) * sin(4 * mu)
            + 151 * e1 ** 3 / 96 * sin(6 * mu) + 1097 * e1 ** 4 / 512 * sin(8 * mu))
    sin_phi, cos_phi = sin(phi1), cos(phi1)
    tan_phi = tan(phi1)
    n1 = semi_major / sqrt(1 - eccentricity_sq * sin_phi ** 2)
    t1 = tan_phi ** 2
    c1 = second_eccentricity_sq * cos_phi ** 2
    r1 = semi_major * (1 - eccentricity_sq) / (1 - eccentricity_sq * sin_phi ** 2) ** 1.5
    d = x / (n1 * scale)
    latitude = (phi1 - n1 * tan_phi / r1 * (d ** 2 / 2
                - (5 + 3 * t1 + 10 * c1 - 4 * c1 ** 2 - 9 * second_eccentricity_sq) * d ** 4 / 24
                + (61 + 90 * t1 + 298 * c1 + 45 * t1 ** 2 - 252 * second_eccentricity_sq
                   - 3 * c1 ** 2) * d ** 6 / 720))
    longitude = (radians(121) + (d - (1 + 2 * t1 + c1) * d ** 3 / 6
                 + (5 - 2 * c1 + 28 * t1 - 3 * c1 ** 2 + 8 * second_eccentricity_sq
                    + 24 * t1 ** 2) * d ** 5 / 120) / cos_phi)
    return degrees(longitude), degrees(latitude)


def actual_route_features(source):
    with Path(source).open(encoding="utf-8") as stream:
        data = json.load(stream)
    crs = data.get("crs", {}).get("properties", {}).get("name")
    if data.get("type") != "FeatureCollection" or crs != "EPSG:3826":
        raise ValueError("捷運路線檔必須是 EPSG:3826 GeoJSON FeatureCollection")
    grouped = defaultdict(list)
    for feature in data.get("features", []):
        properties = feature.get("properties") or {}
        route_name = properties.get("RouteName")
        line = ROUTE_NAME_CODES.get(route_name)
        if line is None:
            raise ValueError(f"無法辨識捷運路線名稱：{route_name}")
        geometry = feature.get("geometry") or {}
        kind = geometry.get("type")
        parts = [geometry.get("coordinates", [])] if kind == "LineString" else geometry.get("coordinates", [])
        if kind not in {"LineString", "MultiLineString"}:
            raise ValueError(f"不支援的捷運路線幾何：{kind}")
        for part in parts:
            if len(part) < 2:
                continue
            grouped[line].append([list(twd97_to_wgs84(float(point[0]), float(point[1])))
                                  for point in part])
    # 僅在原始測繪端點仍相符時補上永寧延伸段與古亭站內軌道。
    supplement = Path(__file__).resolve().parents[1] / "data" / "mrt_track_supplements.json"
    tracks = json.loads(supplement.read_text(encoding="utf-8"))
    for part in grouped["BL"]:
        if [round(v, 5) for v in part[0]] == [121.43564, 24.9664]:
            part[:0] = tracks["BL"]["coordinates"]
    north = next((p for p in grouped["O"] if [round(v, 5) for v in p[-1]] == [121.52244, 25.02705]), None)
    south = next((p for p in grouped["O"] if [round(v, 5) for v in p[0]] == [121.52268, 25.02672]), None)
    if north and south:
        north[-1:] = tracks["O"]["coordinates"]
        south[0] = north[-1]
    routes = []
    for line, (name, color) in LINES.items():
        coordinates = grouped.get(line, [])
        if coordinates:
            routes.append({"type": "Feature", "id": line,
                           "geometry": {"type": "MultiLineString", "coordinates": coordinates},
                           "properties": {"name": name, "color": color}})
    if len(routes) != len(LINES):
        raise ValueError("捷運路線 GeoJSON 缺少營運路線")
    return routes


def segment_heading(origin, destination):
    if origin is None or destination is None or origin == destination:
        return None
    lon, lat = origin
    end_lon, end_lat = destination
    east = (end_lon - lon) * cos(radians((lat + end_lat) / 2))
    return degrees(atan2(east, end_lat - lat)) % 360


def build_mrt_map(network, station_source, route_source=None):
    station_positions = {
        name: [fmean(axis) for axis in zip(*(exit.location for exit in exits))]
        for name, exits in network.exits.items()
    }
    codes = defaultdict(set)
    station_lines = defaultdict(set)
    edges = defaultdict(dict)
    sequenced_lines = set()
    if station_source.is_file():
        for line, stations in station_sequences(station_source):
            sequenced_lines.add(line)
            for code, name in stations:
                codes[name].add(code)
                station_lines[name].add(line)
            for start, end in pairwise(name for _, name in stations):
                edges[line].setdefault(frozenset((start, end)), (start, end))

    # 路線表缺少環狀線，使用站間行駛時間所列的相鄰站。
    for segment in network.segments:
        line, start, end = segment.line, segment.from_station, segment.to_station
        if line not in sequenced_lines:
            station_lines[start].add(line)
            station_lines[end].add(line)
            edges[line].setdefault(frozenset((start, end)), (start, end))

    routes = []
    if route_source is None:
        for line, pairs in edges.items():
            name, color = LINES.get(line, (line, UNKNOWN_LINE_COLOR))
            coordinates = [
                [station_positions[start], station_positions[end]]
                for start, end in pairs.values()
                if start != end and start in station_positions and end in station_positions
            ]
            if coordinates:
                routes.append({"type": "Feature", "id": line,
                               "geometry": {"type": "MultiLineString", "coordinates": coordinates},
                               "properties": {"name": name, "color": color}})
    else:
        routes = actual_route_features(route_source)

    stations = []
    for name, position in station_positions.items():
        lines = [LINES.get(line, (line, UNKNOWN_LINE_COLOR)) for line in sorted(station_lines[name])]
        colors = list(dict.fromkeys(color for _, color in lines))
        stations.append(point_feature(
            name, position, id=name, name=name, codes="、".join(sorted(codes[name])),
            lines="、".join(line_name for line_name, _ in lines),
            color=colors[0] if colors else UNKNOWN_LINE_COLOR,
            secondary_color=colors[1] if len(colors) > 1 else "",
        ))
    exits = [
        point_feature(exit.id, exit.location, id=exit.id, name=exit.name, station=exit.station,
                      exit_id=exit.exit_id, label="".join(filter(str.isdecimal, exit.exit_id)),
                      accessible=exit.accessible, has_elevator=exit.has_elevator)
        for group in network.exits.values() for exit in group
    ]
    return {"mrt_routes": collection(routes), "mrt_stations": collection(stations), "mrt_exits": collection(exits)}
