"""以固定班表及有向站間秒數估算捷運列車位置。"""

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from itertools import pairwise
import json

from import_mrt_exits import source_rows
from import_mrt_timetable import station_sequences
from mrt_module import SERVICE_DAY_START, TAIPEI, clock_minutes, station_key

from .mrt_map import LINES, segment_heading


# 日曆僅用來排除無法確認北捷班表的節日與補假，以免把平日表套到該日。
# 年末跨年疏運亦無專用班表。2027 年以後的適用日期尚未核對。
UNCONFIRMED_DAYS = frozenset({(9, 25), (9, 28), (10, 9), (10, 10), (10, 25), (10, 26), (12, 25), (12, 31)})
SERVICE_DAYS = {
    "weekday": "{'平日',1,1,1,1,1,0,0,0}",
    "holiday": "{'假日',0,0,0,0,0,1,1,1}",
    "saturday": "{'週六',0,0,0,0,0,1,0,0}",
    "sunday": "{'週日',0,0,0,0,0,0,1,1}",
}
FILES = {
    "BL": ("板南線", {"weekday": "平日", "holiday": "假日"}),
    "R": ("淡水信義線東延段通車", {"weekday": "平日", "saturday": "週六", "sunday": "週日"}),
    "G": ("松山新店線", {"weekday": "平日", "holiday": "假日"}),
    "O": ("中和新蘆線", {"weekday": "平日", "holiday": "假日"}),
}
# 班表路線、方向、起站、實際終點，以及有向秒數對應的服務名稱。
SERVICES = (
    ("BL-1", "1", "BL23", "BL01", "南港展覽館-頂埔"),
    ("BL-2", "1", "BL23", "BL05", "南港展覽館-亞東醫院"),
    ("R-1", "1", "R28", "R01", "淡水-廣慈/奉天宮"),
    ("R-2", "1", "R22", "R05", "北投-大安"),
    ("R-2", "1", "R22", "R01", "淡水-廣慈/奉天宮"),
    ("R-3", "0", "R22", "R22A", "北投-新北投"),
    ("G-1", "1", "G19", "G01", "松山-新店"),
    ("G-2", "1", "G19", "G08", "松山-台電大樓"),
    ("G-3", "1", "G03", "G03A", "七張-小碧潭"),
    ("O-1", "1", "O21", "O01", "南勢角-迴龍"),
    ("O-2", "1", "O54", "O01", "南勢角-蘆洲"),
)
JSON_TIMETABLE = "捷運每站時刻表/trtc_times.json"
JSON_SNAPSHOT_DATE = date(2026, 10, 15)
JSON_PUBLIC_HOLIDAYS = frozenset({(10, 25), (10, 26), (12, 25)})
JSON_STATION_ORDER = {
    "R": ("R", "R01", "R28"),
    "R_XBT": ("R", "R22", "R22A"),
    "G": ("G", "G01", "G19"),
    "G_XBT": ("G", "G03", "G03A"),
    "O_XINZHUANG": ("O", "O01", "O21"),
    "O_LUZHOU": ("O", "O01", "O54"),
    "BL": ("BL", "BL01", "BL23"),
    "BR": ("BR", "BR01", "BR24"),
}
JSON_TIMING_SERVICES = {
    "R": ("淡水-廣慈/奉天宮", "北投-大安"),
    "R_XBT": ("北投-新北投",),
    "G": ("松山-新店", "松山-台電大樓"),
    "G_XBT": ("七張-小碧潭",),
    "O_XINZHUANG": ("南勢角-迴龍",),
    "O_LUZHOU": ("南勢角-蘆洲",),
    "BL": ("南港展覽館-頂埔", "南港展覽館-亞東醫院"),
    "BR": ("動物園-南港展覽館",),
    "Y": ("新北產業園區-大坪林",),
}
JSON_DAY_KINDS = {"平日": "weekday", "假日": "holiday", "週六": "saturday", "週日": "sunday"}


@dataclass(frozen=True)
class Window:
    start: int
    end: int
    origin: str
    destination: str
    label: str


def station_label(name):
    return name if name.endswith("站") else f"{name}站"


def match_trips(stations, departures, timing):
    edges = list(pairwise(stations))
    if not edges or any(edge not in timing for edge in edges):
        return []

    connections = []
    for (a, b), following in pairwise(edges):
        running = timing[a, b][0]
        dwell = timing[following][1]
        starts = Counter(departures.get(a, ()))
        ends = Counter(departures.get(b, ()))
        sorted_ends = sorted(ends)
        matches = []
        for start in starts:
            expected = start + running + dwell
            candidates = sorted_ends[bisect_right(sorted_ends, expected - 60):bisect_left(sorted_ends, expected + 60)]
            matches.extend((start, end) for end in candidates if end - dwell > start)
        by_start = Counter(start for start, _ in matches)
        by_end = Counter(end for _, end in matches)
        connections.append({start: end for start, end in matches
                            if starts[start] == ends[end] == by_start[start] == by_end[end] == 1})

    trips = []
    for start, count in Counter(departures.get(stations[0], ())).items():
        if count != 1:
            continue
        times = [start]
        for candidates in connections:
            if times[-1] not in candidates:
                break
            times.append(candidates[times[-1]])
        if len(times) != len(edges):
            continue

        windows = []
        for index, (a, b) in enumerate(edges):
            leave = times[index]
            if index + 1 < len(times):
                departure = times[index + 1]
                arrival = departure - timing[edges[index + 1]][1]
            else:
                arrival = departure = leave + timing[a, b][0]
            windows.append(Window(leave, arrival, a, b, f"班表估算位置｜{station_label(a)} → {station_label(b)}"))
            if arrival < departure:
                windows.append(Window(arrival, departure, b, b, f"班表估算｜停靠{station_label(b)}"))
        trips.append(tuple(windows))
    return trips


def read_departures(source, day_type, routes):
    departures = defaultdict(lambda: defaultdict(list))
    dates = set()
    for row in source_rows(source):
        service = row["RouteID"], row["Direction"], row["DestinationStaionID"]
        if service not in routes:
            continue
        stations, terminal_name, _ = routes[service]
        if (row["StationID"] not in stations or terminal_name != station_key(row["DestinationStationName"]) or
                stations[row["StationID"]] != station_key(row["StationName"])):
            continue
        if row["ServiceDays"] != SERVICE_DAYS[day_type]:
            raise ValueError(f"營運日欄位不符：{source.name}")
        date = row["EffectiveDate"]
        dates.add(datetime.strptime(date, "%Y/%m/%d" if "/" in date else "%Y%m%d").date())
        # 第一欄的序號會在各站重複，不能當作跨站班次 ID。
        fields = row["DepartureTimes"].removeprefix("{").removesuffix("}").split(",")
        if len(fields) != 5 or not fields[3]:
            raise ValueError(f"發車時刻欄位不符：{source.name}")
        departures[service][stations[row["StationID"]]].append(clock_minutes(fields[3]) * 60)
    if len(dates) != 1:
        raise ValueError(f"無法確認班表生效日：{source.name}")
    return dates.pop(), departures


def one_source(paths):
    paths = tuple(paths)
    if len(paths) != 1:
        raise ValueError("捷運資料來源缺少或有多個版本")
    return paths[0]


def read_service_timing(source):
    timing = defaultdict(dict)
    invalid = set()
    for row in source_rows(source):
        service = row["stationbus"]
        edge = tuple(station_key(row[key].removeprefix("捷運")) for key in ("stationA", "stationB"))
        try:
            times = int(row["traveltime"]), int(row["stoptime"])
        except (ValueError, TypeError):
            invalid.add((service, edge))
            continue
        if times[0] <= 0 or times[1] < 0 or timing[service].setdefault(edge, times) != times:
            invalid.add((service, edge))
    for service, edge in invalid:
        timing[service].pop(edge, None)
    return timing


def load_mrt_schedule(folder, *, only=None):
    sequences = {(line, stations[0][0], stations[-1][0]): stations for line, stations in
                 station_sequences(one_source(folder.glob("*_NEW_fixed.csv")))}
    routes = defaultdict(dict)
    for route, direction, origin, terminal, timing_name in SERVICES:
        line = route.split("-")[0]
        sequence = sequences.get((line, origin, terminal))
        if (route, origin, terminal) == ("R-2", "R22", "R01"):
            full = sequences.get(("R", "R28", "R01"), ())
            codes = [code for code, _ in full]
            if origin in codes:
                sequence = full[codes.index(origin):]
        if sequence:
            routes[line][route, direction, terminal] = dict(sequence), sequence[-1][1], timing_name

    timing = read_service_timing(one_source(folder.glob("*相鄰兩站間之行駛時間*.csv")))
    schedules = {}
    for line, (prefix, day_types) in FILES.items():
        if only is not None and line not in only:
            continue
        for kind, suffix in day_types.items():
            try:
                source = one_source((folder / "捷運班次").glob(f"{prefix}{suffix}*.csv"))
                effective, departures = read_departures(source, kind, routes[line])
            except (ValueError, KeyError, OSError):
                continue
            trips = []
            for service, (sequence, terminal, timing_name) in routes[line].items():
                names = tuple(sequence.values())
                trips.extend((service, terminal, trip) for trip in
                             match_trips(names, departures[service], timing[timing_name]))
            schedules[line, kind] = effective, trips
    return MrtSchedule(schedules, tuple(LINES) if only is None else only)


def json_trip(row, stations, timings, estimated):
    if len(row) < 4 or len(row) % 2 or any(type(value) is not int for value in row):
        raise ValueError("捷運 JSON 班次必須包含成對的整數車站索引與秒數")
    indices, seconds = row[::2], row[1::2]
    step = indices[1] - indices[0]
    if (step not in (-1, 1) or any(b - a != step for a, b in pairwise(indices))
            or any(not 0 <= index < len(stations) for index in indices)
            or not 0 <= seconds[0] < 86400 + SERVICE_DAY_START * 3600
            or seconds[-1] >= 86400 + SERVICE_DAY_START * 3600
            or any(b <= a for a, b in pairwise(seconds))):
        raise ValueError("捷運 JSON 班次的站序或秒數無效")

    names = [stations[index] for index in indices]
    suffix = "（文湖線班距推算）" if estimated else ""
    windows = []
    for index, (origin, destination) in enumerate(pairwise(names)):
        start, end = seconds[index:index + 2]
        dwell = 0
        if index + 2 < len(names):
            next_edge = destination, names[index + 2]
            dwell = next((timing[next_edge][1] for timing in timings if next_edge in timing), 0)
        arrival = end - dwell if dwell < end - start else end
        windows.append(Window(start, arrival, origin, destination,
                              f"班表估算位置｜{station_label(origin)} → {station_label(destination)}{suffix}"))
        if arrival < end:
            windows.append(Window(arrival, end, destination, destination,
                                  f"班表估算｜停靠{station_label(destination)}{suffix}"))
    return ("0" if step > 0 else "1"), names[-1], tuple(windows)


def load_json_mrt_schedule(folder):
    with (folder / JSON_TIMETABLE).open(encoding="utf-8-sig") as source:
        data = json.load(source)
    if data["system"] != "TRTC":
        raise ValueError("捷運 JSON 的系統識別不符")
    routes = {(line, stations[0][0], stations[-1][0]): [name for _, name in stations]
              for line, stations in station_sequences(one_source(folder.glob("*_NEW_fixed.csv")))}
    timing = read_service_timing(one_source(folder.glob("*相鄰兩站間之行駛時間*.csv")))
    station_orders = {key: routes[route] for key, route in JSON_STATION_ORDER.items()}
    # 環狀線索引由大坪林起算，與站間秒數 CSV 所列方向相反。
    circular = tuple(timing[JSON_TIMING_SERVICES["Y"][0]])
    if (len(circular) != 13 or circular[0][0] != "新北產業園區" or circular[-1][1] != "大坪林"
            or any(a[1] != b[0] for a, b in pairwise(circular))):
        raise ValueError("無法確認環狀線 JSON 車站索引")
    station_orders["Y"] = [circular[-1][1], *(origin for origin, _ in reversed(circular))]

    schedules = defaultdict(list)
    public_holiday_kinds = {}
    for route, stations in station_orders.items():
        config = data["lines"][route]
        days = config["days"]
        if len(days) != 7 or len(set(days[1:6])) != 1:
            raise ValueError(f"捷運 JSON 的營運日設定不符：{route}")
        line = route.split("_")[0]
        timings = [timing[service] for service in JSON_TIMING_SERVICES[route]]
        tables = {}
        for name, rows in config["sets"].items():
            trips = []
            for index, row in enumerate(rows):
                direction, terminal, windows = json_trip(row, stations, timings, config.get("estimated", False))
                trips.append(((f"{route}-{index}", direction, terminal), terminal, windows))
            tables[name] = trips
        for kind, name in (("weekday", days[1]), ("saturday", days[6]), ("sunday", days[0]),
                           ("public_holiday", config["holiday"])):
            schedules[line, kind].extend(tables[name])
        public_holiday_kinds.setdefault(line, JSON_DAY_KINDS[config["holiday"]])
    return MrtSchedule({key: (JSON_SNAPSHOT_DATE, trips) for key, trips in schedules.items()},
                       tuple(LINES), public_holiday_kinds)


@dataclass(frozen=True)
class MrtSchedule:
    schedules: dict
    lines: tuple
    public_holiday_kinds: dict | None = None

    def service_time(self, now):
        local = now.astimezone(TAIPEI)
        service_date = (local - timedelta(hours=SERVICE_DAY_START)).date()
        weekday = service_date.weekday()
        month_day = service_date.month, service_date.day
        public_holiday = self.public_holiday_kinds is not None and month_day in JSON_PUBLIC_HOLIDAYS
        day_type = "holiday" if weekday >= 5 or public_holiday else "weekday"
        elapsed = (local - datetime.combine(service_date, time.min, tzinfo=TAIPEI)).total_seconds()
        return service_date, elapsed, day_type, public_holiday

    def service_table(self, service_date, day_type, public_holiday, line):
        kind = day_type
        if public_holiday:
            kind = "public_holiday"
        elif service_date.weekday() >= 5 and (line == "R" or self.public_holiday_kinds is not None):
            kind = "saturday" if service_date.weekday() == 5 else "sunday"
        table = self.schedules.get((line, kind))
        if (service_date.year != 2026 or
                ((service_date.month, service_date.day) in UNCONFIRMED_DAYS and not public_holiday) or
                table is None or service_date < table[0] or not table[1]):
            return kind, ()
        return kind, table[1]

    def next_arrival(self, line, station, terminal, platform):
        service_date, elapsed, day_type, public_holiday = self.service_time(platform)
        _, trips = self.service_table(service_date, day_type, public_holiday, line)
        # 起站以表定發車時間計算，其餘各站使用站間行程的結束時間。
        station, terminal = station_key(station), station_key(terminal)
        following = []
        for _, destination, windows in trips:
            if destination != terminal:
                continue
            first = windows[0]
            if first.origin == station and first.start >= elapsed:
                following.append(first.start)
            for window in windows:
                if window.destination == station and window.origin != station and window.end >= elapsed:
                    following.append(window.end)
        return (datetime.combine(service_date, time.min, tzinfo=TAIPEI) + timedelta(seconds=min(following))
                if following else None)

    def snapshot(self, now, positions=None):
        positions = positions or {}
        service_date, elapsed, day_type, public_holiday = self.service_time(now)
        result = {"status": "unavailable", "service_date": service_date.isoformat(),
                  "day_type": day_type, "elapsed": elapsed, "trains": [],
                  "lines": dict.fromkeys(self.lines, "unavailable")}
        for line in self.lines:
            kind, trips = self.service_table(service_date, day_type, public_holiday, line)
            if not trips:
                continue
            result["status"] = "ok"
            result["lines"][line] = self.public_holiday_kinds[line] if public_holiday else kind
            name, color = LINES[line]
            for (route, direction, terminal_code), terminal, windows in trips:
                if not windows[0].start <= elapsed < windows[-1].end:
                    continue
                active = next(window for window in windows if window.start <= elapsed < window.end)
                motion = []
                for index, window in enumerate(windows):
                    origin, destination = positions.get(window.origin), positions.get(window.destination)
                    if window.end <= elapsed or window.start > elapsed + 8 or origin is None or destination is None:
                        continue
                    segment = window
                    if window.origin == window.destination:
                        segment = windows[index + 1] if index + 1 < len(windows) else windows[index - 1]
                    heading = segment_heading(positions.get(segment.origin), positions.get(segment.destination))
                    motion.append({"start": window.start, "end": window.end, "from": origin,
                                   "to": destination, "label": window.label, "heading": heading})
                service = route.split("-", 1)[0]
                result["trains"].append({
                    "id": f"{service_date}/{route}/{direction}/{terminal_code}/{windows[0].start}",
                    "line_id": line, "line": name, "color": color, "direction": direction,
                    "terminal": terminal, "label": active.label, "motion": motion,
                    "scope": service if service.endswith("_XBT") else line,
                })
        return result
