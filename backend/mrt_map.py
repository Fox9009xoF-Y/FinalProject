"""以站序及出口座標組成捷運示意地圖。"""

from collections import defaultdict
from itertools import pairwise
from math import atan2, cos, degrees, radians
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


def segment_heading(origin, destination):
    if origin is None or destination is None or origin == destination:
        return None
    lon, lat = origin
    end_lon, end_lat = destination
    east = (end_lon - lon) * cos(radians((lat + end_lat) / 2))
    return degrees(atan2(east, end_lat - lat)) % 360


def build_mrt_map(network, station_source):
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
