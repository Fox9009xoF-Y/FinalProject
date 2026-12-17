"""歐噴全線到站快照、路線辨識及列車位置推估。"""

import asyncio
import http.client
import json
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import pairwise

from mrt_module import TAIPEI, station_key

from .mrt_map import LINES, segment_heading
from .mrt_schedule import JSON_TIMING_SERVICES, station_label


HOST = "metro-taipei.api.openfun.dev"
ARRIVAL_PATH = "/trains/arrival"
POLL_SECONDS = 30
MAX_AGE = timedelta(seconds=90)
MAX_PAYLOAD_BYTES = 2_000_000
COUNTDOWN = re.compile(r"([0-9]{2,}):([0-5][0-9])")
FUTURE_TOLERANCE = timedelta(seconds=5)
BL_TERMINALS = {"0": {"南港展覽館", "昆陽"}, "1": {"頂埔", "亞東醫院"}}
HTTP_FAILURE_REASONS = {401: "unauthorized", 403: "forbidden", 429: "rate_limited"}


class OpenFunHTTPError(OSError):
    def __init__(self, status):
        super().__init__(f"歐噴到站 API HTTP {status}")
        self.reason = HTTP_FAILURE_REASONS.get(status, "upstream")


class OpenFunClient:
    def __init__(self, token):
        self.token = token

    async def __call__(self):
        return await asyncio.to_thread(self.fetch)

    def fetch(self):
        connection = http.client.HTTPSConnection(HOST, timeout=10)
        try:
            connection.request("GET", ARRIVAL_PATH, headers={
                "Authorization": f"Bearer {self.token}", "Accept": "application/json",
            })
            with connection.getresponse() as response:
                if response.status != 200:
                    raise OpenFunHTTPError(response.status)
                body = response.read(MAX_PAYLOAD_BYTES + 1)
                if len(body) > MAX_PAYLOAD_BYTES:
                    raise ValueError("歐噴到站 API 回應超過大小限制")
                return json.loads(body)
        except (http.client.HTTPException, UnicodeError):
            raise OSError("歐噴到站 API 傳輸失敗") from None
        finally:
            connection.close()


@dataclass(frozen=True)
class Arrival:
    train: str
    station: str
    terminal: str
    direction: str
    eta: int | None
    reported_at: datetime
    line: str = ""
    routes: tuple = ()

    @property
    def expected_at(self):
        return self.reported_at + timedelta(seconds=self.eta or 0)


def readable(value):
    # 某些匯出工具將 UTF-8 的每個位元組寫成單獨的 Latin-1 字元。
    try:
        return value.encode("latin1").decode("utf-8")
    except UnicodeError:
        return value


def decode_arrivals(payload, *, all_lines=False):
    if not isinstance(payload, list) or not payload:
        raise ValueError("歐噴到站回應未提供列車紀錄")
    arrivals = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        fields = [row.get(key) for key in
                  ("TrainNumber", "StationName", "DestinationName", "CountDown", "NowDateTime")]
        if not all(isinstance(value, str) for value in fields):
            continue
        train, station, terminal, countdown, stamp = (readable(value.strip()) for value in fields)
        if not station or not terminal:
            continue
        station, terminal = station_key(station), station_key(terminal)
        direction = "" if all_lines else next((key for key, names in BL_TERMINALS.items() if terminal in names), None)
        match = COUNTDOWN.fullmatch(countdown)
        if direction is None or (match is None and countdown != "列車進站"):
            continue
        try:
            reported = datetime.fromisoformat(stamp)
        except ValueError:
            continue
        reported = (reported.replace(tzinfo=TAIPEI) if reported.tzinfo is None
                    else reported.astimezone(TAIPEI))
        eta = int(match[1]) * 60 + int(match[2]) if match is not None else None
        if eta is None or eta <= 3600:
            arrivals.append(Arrival(train, station, terminal, direction, eta, reported))
    if not arrivals:
        raise ValueError("歐噴快照沒有可用的到站欄位")
    return tuple(arrivals)


def transfer_arrival(records, platform, station, terminal, now):
    station, terminal = station_key(station), station_key(terminal)
    candidates = sorted((record for record in records if record.station == station
                         and record.terminal == terminal and record.expected_at >= now),
                        key=lambda record: record.expected_at)
    if not candidates:
        return {"status": "unavailable"}
    boarding = next((record for record in candidates if record.expected_at >= platform), None)
    record = boarding if boarding is not None else candidates[-1]
    margin = int((record.expected_at - platform).total_seconds())
    return {"status": "can_board" if boarding is not None else "too_soon",
            "train_number": record.train or None, "expected_at": record.expected_at.isoformat(),
            "updated_at": record.reported_at.isoformat(), "platform_margin_seconds": margin,
            "wait_seconds": margin if boarding is not None else None}


@dataclass(frozen=True)
class Route:
    line: str
    scope: str
    direction: str
    stops: tuple[str, ...]


def ordered_stations(edges):
    pairs = tuple(edges)
    if not pairs or any(left[1] != right[0] for left, right in pairwise(pairs)):
        return ()
    return (pairs[0][0], *(to for _, to in pairs))


def circular_station_codes(timing):
    order = ordered_stations(timing.get(JSON_TIMING_SERVICES["Y"][0], {}))
    if len(order) != 14 or (order[0], order[-1]) != ("新北產業園區", "大坪林"):
        return {}
    return {name: f"Y{20 - index:02d}" for index, name in enumerate(order)}


class ArrivalCache:
    def __init__(self, collector, stations, timing):
        self.collector = collector
        self.stations = stations
        self.codes = {(re.match(r"[A-Z]+", code)[0], station_key(station["name"])): code
                      for code, station in stations.items()}
        self.routes = defaultdict(list)
        self.timing = {}
        for service, services in JSON_TIMING_SERVICES.items():
            line = service.split("_")[0]
            scope = service if service.endswith("_XBT") else line
            for name in services:
                edges = timing.get(name, {})
                sequence = ordered_stations(edges)
                if not sequence:
                    continue
                for (start, end), (seconds, _) in edges.items():
                    self.timing.setdefault((line, start, end), seconds)
                self.add_route(line, scope, sequence)
                self.add_route(line, scope, sequence[::-1])
                if name in {"南港展覽館-頂埔", "淡水-廣慈/奉天宮"}:
                    # 既有路線資料的區間終點。
                    terminal = "昆陽" if line == "BL" else "象山"
                    toward_terminal = sequence[::-1] if line == "BL" else sequence
                    if terminal in toward_terminal:
                        self.add_route(line, scope, toward_terminal[:toward_terminal.index(terminal) + 1])

        self.rows = ()
        self.latest = None
        self.failure_reason = None

    def add_route(self, line, scope, sequence):
        origin, terminal = (self.codes.get((line, sequence[index])) for index in (0, -1))
        if origin is None or terminal is None or origin == terminal:
            return
        route = Route(line, scope, "0" if terminal > origin else "1", tuple(sequence))
        if route not in self.routes[sequence[-1]]:
            self.routes[sequence[-1]].append(route)

    def allowed_terminal(self, origin_code, terminal_code):
        origin, terminal = self.stations.get(origin_code), self.stations.get(terminal_code)
        if origin is None or terminal is None or origin_code == terminal_code:
            return False
        start, end = station_key(origin["name"]), station_key(terminal["name"])
        return any(self.codes.get((route.line, start)) == origin_code
                   and self.codes.get((route.line, end)) == terminal_code and start in route.stops
                   for route in self.routes[end])

    def options(self):
        options = defaultdict(set)
        for terminal, routes in self.routes.items():
            for route in routes:
                end = self.codes[route.line, terminal]
                for station in route.stops[:-1]:
                    code = self.codes.get((route.line, station))
                    if code is not None:
                        options[code].add(end)
        return {code: sorted(codes) for code, codes in options.items()}

    async def refresh(self, clock):
        incoming = decode_arrivals(await self.collector(), all_lines=True)
        now = clock()
        candidates, evidenced_lines = [], defaultdict(set)
        for record in incoming:
            if record.reported_at > now + FUTURE_TOLERANCE:
                continue
            routes = tuple(route for route in self.routes.get(record.terminal, ())
                           if record.station in route.stops and (route.line, record.station) in self.codes)
            if not routes:
                continue
            lines = {route.line for route in routes}
            key = record.train, record.terminal
            if record.train and len(lines) == 1 and now - record.reported_at <= MAX_AGE:
                evidenced_lines[key].update(lines)
            candidates.append((record, routes, lines))

        rows = []
        for record, routes, lines in candidates:
            if len(lines) > 1 and record.train:
                lines = lines.intersection(evidenced_lines[record.train, record.terminal])
            if len(lines) != 1:
                continue
            line, = lines
            routes = tuple(route for route in routes if route.line == line)
            directions = {route.direction for route in routes}
            if len(directions) == 1:
                rows.append(replace(record, line=line, direction=routes[0].direction, routes=routes))
        if not rows:
            raise ValueError("歐噴快照缺少能對應營運路線及時間的到站紀錄")
        stamp = max(record.reported_at for record in rows)
        if self.latest is None or stamp > self.latest:
            self.rows, self.latest = tuple(rows), stamp
        self.failure_reason = None

    def records(self, now, line=None):
        if self.failure_reason is not None:
            return ()
        return tuple(record for record in self.rows
                     if (line is None or line == record.line)
                     and -FUTURE_TOLERANCE <= now - record.reported_at <= MAX_AGE)

    def metadata(self, now, line):
        stamp = max((row.reported_at for row in self.rows if row.line == line), default=None)
        status = ("disabled" if self.collector is None else "error" if self.failure_reason else
                  "waiting" if self.latest is None else "missing" if stamp is None else
                  "fresh" if -FUTURE_TOLERANCE <= now - stamp <= MAX_AGE else "stale")
        return {"status": status, "updated_at": stamp.isoformat() if stamp else None, "reason": self.failure_reason}

    def views(self, now, elapsed):
        groups, terminals, arrivals = defaultdict(list), defaultdict(set), defaultdict(list)
        for record in self.records(now):
            if record.expected_at >= now or record.eta is None:
                code = self.codes[record.line, record.station]
                arrivals[code].append({
                    "terminal": record.terminal, "train_number": record.train or None,
                    "expected_at": record.expected_at.isoformat() if record.eta is not None else None,
                    "updated_at": record.reported_at.isoformat(),
                    "status": "entering" if record.eta is None else "countdown",
                })
            if record.train:
                terminals[record.line, record.train].add(record.terminal)
                groups[record.line, record.train, record.terminal].append(record)
        trains = []
        for (line, train, _), rows in groups.items():
            if len(terminals[line, train]) == 1:
                position = self.position(sorted(set(rows), key=lambda row: row.expected_at), now, elapsed)
                if position:
                    trains.append(position)
        return trains, dict(arrivals)

    def position(self, rows, now, elapsed):
        target = rows[0]
        stops = [row for row in rows if row.eta is None]
        if len(stops) > 1 or (stops and stops[0] != target) or len({row.station for row in rows}) != len(rows):
            return None
        possible = []
        for route in target.routes:
            if not all(route in row.routes for row in rows):
                continue
            indices = [route.stops.index(row.station) for row in rows]
            if all(a < b for a, b in pairwise(indices)):
                possible.append((route, route.stops[indices[0] - 1] if indices[0] else None))
        if not possible or len({route.scope for route, _ in possible}) != 1:
            return None

        name, color = LINES[target.line]
        code = self.codes[target.line, target.station]
        station = self.stations[code]["position"]
        train = {"id": f"openfun/{target.line}/{target.train}/{target.terminal}", "source": "openfun",
                 "line_id": target.line, "line": name, "color": color, "terminal": target.terminal,
                 "direction": target.direction, "updated_at": target.reported_at.isoformat(),
                 "train_number": target.train, "scope": possible[0][0].scope}
        if target.eta is None:
            segments = set()
            for route, previous in possible:
                index = route.stops.index(target.station)
                if index + 1 < len(route.stops):
                    segments.add((target.station, route.stops[index + 1]))
                elif previous is not None:
                    segments.add((previous, target.station))
            heading = None
            if len(segments) == 1:
                start, end = segments.pop()
                origin_code = self.codes.get((target.line, start))
                destination_code = self.codes.get((target.line, end))
                heading = segment_heading(self.stations.get(origin_code, {}).get("position"),
                                          self.stations.get(destination_code, {}).get("position"))
            return {**train, "position_kind": "station", "coordinates": station,
                    "heading": heading,
                    "label": f"歐噴即時到站｜{station_label(target.station)}（列車進站）"}

        previous_codes = {self.codes.get((target.line, previous)) for _, previous in possible}
        if len(previous_codes) != 1 or None in previous_codes:
            return None
        previous_code = next(iter(previous_codes))
        previous_station = self.stations[previous_code]
        previous = station_key(previous_station["name"])
        directed = self.timing.get((target.line, previous, target.station))
        running = directed or self.timing.get((target.line, target.station, previous))
        if not running or target.eta > running:
            return None
        end = elapsed + (target.expected_at - now).total_seconds()
        expires = elapsed + (target.reported_at + MAX_AGE - now).total_seconds()
        timing_note = "站間推估" if directed else "站間推估，採反向行車秒數"
        label = f"歐噴即時到站｜{previous} → {target.station}（{timing_note}）"
        heading = segment_heading(previous_station["position"], station)
        motion = [{"start": end - running, "end": end, "from": previous_station["position"],
                   "to": station, "label": label, "heading": heading}]
        pending = f"歐噴即時到站｜預計抵達{station_label(target.station)}（待更新）"
        if end < expires:
            motion.append({"start": end, "end": expires, "from": station, "to": station, "label": pending,
                           "heading": heading})
        return {**train, "position_kind": "segment", "label": label if end > elapsed else pending,
                "motion": motion}
