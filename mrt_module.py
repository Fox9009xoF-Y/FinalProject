"""臺北捷運出口、進站與末班車風險的後端查詢。"""

import csv
import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

TAIPEI = timezone(timedelta(hours=8), "Asia/Taipei")
SERVICE_DAY_START = 4
LARGE_STATIONS = {
    "台北車站": 360,
    "忠孝復興": 360,
    "西門": 330,
    "民權西路": 330,
    "古亭": 300,
    "大安": 300,
}
ACCESS_SECONDS = {"underground": 150, "elevated": 120, "large": 330}
DAY_TYPES = {"weekday", "holiday"}
EXIT_COLUMNS = {"id", "station", "exit_id", "name", "lon", "lat", "accessible", "has_elevator"}
NO_ROUTE_CODES = frozenset({170, 171, 441, 442})


def required_text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("欄位必須是非空白文字")
    return value.strip()


def station_key(value):
    value = required_text(value).replace("臺", "台")
    if value in {"台北車站", "台北車"}:
        return "台北車站"
    return value.removesuffix("站") or value


def quantity(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("距離與秒數必須為有限的非負數")
    return value


def coordinates(point):
    lon, lat = map(float, point)
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError("座標須為 WGS84 經度、緯度")
    return lon, lat


def read_flag(value):
    text = (value or "").strip().lower()
    if text not in {"true", "false", ""}:
        raise ValueError("無障礙欄位須填 true、false 或留空")
    return {"true": True, "false": False, "": None}[text]


def add_unique(mapping, key, value):
    if key in mapping:
        raise ValueError(f"資料鍵重複：{key}")
    mapping[key] = value


@dataclass(frozen=True)
class MrtExit:
    id: str
    station: str
    exit_id: str
    name: str
    location: tuple[float, float]
    accessible: bool | None
    has_elevator: bool | None


@dataclass(frozen=True)
class Walk:
    distance_m: float
    seconds: float

    def __post_init__(self):
        quantity(self.distance_m)
        quantity(self.seconds)


@dataclass(frozen=True)
class ExitWalk:
    exit: MrtExit
    walk: Walk


@dataclass(frozen=True)
class Segment:
    line: str
    from_station: str
    to_station: str

    def __post_init__(self):
        object.__setattr__(self, "line", required_text(self.line))
        object.__setattr__(self, "from_station", station_key(self.from_station))
        object.__setattr__(self, "to_station", station_key(self.to_station))


@dataclass(frozen=True)
class OperationalStatus:
    """即時來源轉接器提供本快照內確認中斷的有向路段。"""

    blocked_segments: frozenset[Segment]

    @classmethod
    def from_provider(cls, provider):
        segments = frozenset(provider())
        if not all(isinstance(segment, Segment) for segment in segments):
            raise ValueError("營運資料來源必須回傳 Segment 項目")
        return cls(segments)

    def segment_available(self, segment):
        return segment not in self.blocked_segments


def load_exits(path):
    grouped = {}
    seen_ids = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        if rows.fieldnames is None or not EXIT_COLUMNS.issubset(rows.fieldnames):
            raise ValueError(f"{path} 缺少捷運出口欄位")
        for row in rows:
            try:
                entry = MrtExit(
                    required_text(row["id"]), station_key(row["station"]), required_text(row["exit_id"]),
                    required_text(row["name"]), coordinates((row["lon"], row["lat"])),
                    read_flag(row["accessible"]), read_flag(row["has_elevator"]),
                )
                if entry.id in seen_ids:
                    raise ValueError(f"重複的出口 id：{entry.id}")
            except (TypeError, ValueError) as error:
                raise ValueError(f"{path} 第 {rows.line_num} 行：{error}") from error
            seen_ids.add(entry.id)
            grouped.setdefault(entry.station, []).append(entry)
    return {station: tuple(exits) for station, exits in grouped.items()}


def clock_minutes(value):
    if value is None:
        return None
    match = re.fullmatch(r"([0-2][0-9]):([0-5][0-9])", required_text(value))
    if match is None or int(match[1]) >= 24 + SERVICE_DAY_START:
        raise ValueError(f"無效的末班車時間：{value}")
    hour, minute = map(int, match.groups())
    if hour < SERVICE_DAY_START:
        hour += 24
    return hour * 60 + minute


def load_json(path):
    with path.open(encoding="utf-8-sig") as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError(f"{path} 最上層必須為 JSON 物件")
    return data


def load_timetable(path):
    data = load_json(path)
    timetable = {}
    for row in data["services"]:
        key = (station_key(row["station"]), required_text(row["line"]), station_key(row["terminal"]))
        add_unique(timetable, key, {day: clock_minutes(row[day]) for day in DAY_TYPES})
    overrides = {}
    for day, day_type in data["day_overrides"].items():
        if day_type not in DAY_TYPES:
            raise ValueError(f"{day} 的營運日類型無效")
        add_unique(overrides, date.fromisoformat(day), day_type)
    return timetable, overrides


def load_travel_times(path):
    data = load_json(path)
    station_types = {}
    for station, station_type in data["station_types"].items():
        if station_type not in ACCESS_SECONDS:
            raise ValueError(f"{station} 的車站類型無效")
        add_unique(station_types, station_key(station), station_type)
    segments, transfers = {}, {}
    for row in data["segments"]:
        key = Segment(row["line"], row["from_station"], row["to_station"])
        add_unique(segments, key, quantity(row["seconds"]))
    for row in data["transfers"]:
        key = (station_key(row["station"]), required_text(row["from_line"]), required_text(row["to_line"]))
        add_unique(transfers, key, quantity(row["seconds"]))
    return station_types, segments, transfers


@dataclass(frozen=True)
class MrtNetwork:
    exits: dict
    timetable: dict
    day_overrides: dict
    station_types: dict
    segments: dict
    transfers: dict

    @classmethod
    def from_directory(cls, directory):
        directory = Path(directory)
        exits = load_exits(directory / "mrt_exits.csv")
        timetable, overrides = load_timetable(directory / "mrt_last_trains.json")
        types, segments, transfers = load_travel_times(directory / "mrt_travel_times.json")
        return cls(exits, timetable, overrides, types, segments, transfers)

    def access_seconds(self, station):
        return station_access_seconds(station, self.station_types)

    def travel_seconds(self, segment, *, operational_status=None):
        if operational_status is not None and not operational_status.segment_available(segment):
            return None
        return self.segments.get(segment)

    def transfer_seconds(self, station, from_line, to_line):
        return self.transfers.get((station_key(station), required_text(from_line), required_text(to_line)))

    def last_departure(self, now, station, line, terminal):
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("請提供含時區的日期時間")
        now = now.astimezone(TAIPEI)
        service_day = (now - timedelta(hours=SERVICE_DAY_START)).date()
        day = self.day_overrides.get(service_day, "holiday" if service_day.weekday() >= 5 else "weekday")
        key = (station_key(station), required_text(line), station_key(terminal))
        minutes = self.timetable.get(key, {}).get(day)
        if minutes is None:
            return None
        return datetime.combine(service_day, time.min, tzinfo=TAIPEI) + timedelta(minutes=minutes)


def station_access_seconds(station, station_types=None):
    key = station_key(station)
    if key in LARGE_STATIONS:
        return LARGE_STATIONS[key]
    return ACCESS_SECONDS[(station_types or {}).get(key, "underground")]


def nearest_exit(origin, exits, walker, *, accessible_only=False):
    """比較每個可達出口的路網距離，距離相同時比較時間與出口 ID。"""
    origin = coordinates(origin)
    candidates = []
    for entry in exits:
        if accessible_only and not (entry.accessible is True or entry.has_elevator is True):
            continue
        walk = walker(origin, entry.location, accessible_only=accessible_only)
        if walk is not None:
            candidates.append(ExitWalk(entry, walk))
    return min(candidates, default=None,
               key=lambda result: (result.walk.distance_m, result.walk.seconds, result.exit.id))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        return None


LOCAL_HTTP = build_opener(ProxyHandler({}), _NoRedirect())


class WalkingRoutingError(RuntimeError):
    """步行路由供應端故障。"""


class ValhallaWalkingRouter:
    def __init__(self, base_url="http://127.0.0.1:8002", *, timeout=15):
        parsed = urlsplit(base_url)
        if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
                or parsed.path not in {"", "/"} or parsed.username is not None
                or parsed.query or parsed.fragment):
            raise ValueError("步行 Valhalla 須使用本機 HTTP 位址")
        self.url = base_url.rstrip("/") + "/route"
        self.timeout = timeout

    def __call__(self, origin, destination, *, accessible_only=False):
        locations = [{"lon": lon, "lat": lat} for lon, lat in (coordinates(origin), coordinates(destination))]
        payload = {
            "locations": locations,
            "costing": "pedestrian",
            "costing_options": {"pedestrian": {"type": "wheelchair" if accessible_only else "foot"}},
            "units": "kilometers",
        }
        request = Request(self.url, data=json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
        try:
            with LOCAL_HTTP.open(request, timeout=self.timeout) as response:
                trip = json.load(response)["trip"]
            if trip["units"] != "kilometers":
                raise ValueError("步行路由距離單位應為公里")
            summary = trip["summary"]
            return Walk(quantity(summary["length"]) * 1000, quantity(summary["time"]))
        except HTTPError as error:
            with error:
                try:
                    code = json.load(error).get("error_code")
                except (AttributeError, ValueError):
                    code = None
            if error.code in (400, 404) and type(code) is int and code in NO_ROUTE_CODES:
                return None
            raise WalkingRoutingError(f"Valhalla 步行 API HTTP {error.code}") from error
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise WalkingRoutingError("Valhalla 步行 API 無法連線或回應無效") from error


def alternative_actions(origin, destination, night_bus_lookup, now=None):
    routes = None
    lookup_status = "pending"
    if night_bus_lookup is not None:
        try:
            routes = list(night_bus_lookup(origin, destination))
            lookup_status = "checked"
        except (OSError, RuntimeError, ValueError, TypeError):
            lookup_status = "unavailable"
    availability = {"availability": "unverified"}
    if now is not None:
        from youbike_integration import lookup_availability
        availability = lookup_availability(origin, destination, now)
    return {
        "youbike": {
            "action": "提前改騎 YouBike 直達目的地",
            **availability,
            "origin": origin,
            "destination": destination,
        },
        "night_bus": {
            "action": "查詢台北市夜間公車路線",
            "lookup_status": lookup_status,
            "routes": routes,
            "origin": origin,
            "destination": destination,
        },
    }


def risk_result(level, message, reason, **updates):
    return {
        "level": level, "message": message, "reason": reason, "exit_id": None, "exit_name": None,
        "walk_distance_m": None, "walk_seconds": None, "station_access_seconds": None,
        "platform_arrival": None, "last_train": None, "margin_seconds": None,
        "alternatives": {}, "mode_weights": {}, "blocked_segments": [],
        **updates,
    }


def check_last_train_risk(network, *, now, bus_arrival, origin, station, line, terminal, walker=None,
                          accessible_only=False, destination=None, night_bus_lookup=None,
                          operational_status=None, planned_segments=(), parallel_modes=()):
    """回傳給看板的風險、最近出口資訊與替代交通動作。"""
    if any(moment.tzinfo is None or moment.utcoffset() is None for moment in (now, bus_arrival)):
        raise ValueError("目前時間與到站預估都必須包含時區")
    now, bus_arrival = now.astimezone(TAIPEI), bus_arrival.astimezone(TAIPEI)
    if bus_arrival < now:
        raise ValueError("公車到站預估不可早於目前時間")
    origin = coordinates(origin)
    if destination is not None:
        destination = coordinates(destination)
    blocked = ([] if operational_status is None else
               [segment for segment in planned_segments if not operational_status.segment_available(segment)])
    if blocked:
        return risk_result(
            "unavailable", "捷運區段中斷", "disruption",
            blocked_segments=[{"line": s.line, "from_station": s.from_station, "to_station": s.to_station}
                              for s in blocked],
            mode_weights={mode: 1.5 for mode in ("bus", "youbike") if mode in parallel_modes},
            alternatives=alternative_actions(origin, destination, night_bus_lookup, now),
        )
    last_train = network.last_departure(now, station, line, terminal)
    if last_train is None:
        return risk_result("unknown", "缺少該站、路線及方向的末班車資料", "missing_timetable")

    known_last_train = {"last_train": last_train.isoformat()}
    exits = network.exits.get(station_key(station), ())
    if not exits:
        return risk_result("unknown", "缺少該站出入口資料", "missing_exits", **known_last_train)
    try:
        selected = nearest_exit(origin, exits, walker if walker is not None else ValhallaWalkingRouter(),
                                accessible_only=accessible_only)
    except WalkingRoutingError:
        return risk_result("unknown", "步行路由暫不可用", "walking_router_failure", **known_last_train)
    if selected is None:
        return risk_result("unknown", "找不到符合條件的步行出口", "no_reachable_exit", **known_last_train)

    entry, walk = selected.exit, selected.walk
    access = network.access_seconds(station)
    platform = bus_arrival + timedelta(seconds=walk.seconds + access)
    margin = (last_train - platform).total_seconds()
    details = dict(exit_id=entry.exit_id, exit_name=entry.name, walk_distance_m=walk.distance_m,
                   walk_seconds=walk.seconds, station_access_seconds=access, platform_arrival=platform.isoformat(),
                   margin_seconds=margin, **known_last_train)
    if margin >= 300:
        return risk_result("green", "安全趕上", "time_margin", **details)
    if margin > 0:
        return risk_result("yellow", f"極限衝刺警示｜最近出口 {entry.exit_id}（{entry.name}）",
                           "time_margin", **details)
    return risk_result("red", "確定錯過末班車", "time_margin",
                       alternatives=alternative_actions(origin, destination, night_bus_lookup, now), **details)
