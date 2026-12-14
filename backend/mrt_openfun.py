"""歐噴全線到站快照與板南線位置推估。"""

import asyncio
import http.client
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from mrt_module import TAIPEI, station_key

from .mrt_map import LINES
from .mrt_schedule import station_label
from .mrt_webcorner import STATIONS, TERMINALS


HOST = "metro-taipei.api.openfun.dev"
ARRIVAL_PATH = "/trains/arrival"
MAX_AGE = timedelta(seconds=90)
MAX_PAYLOAD_BYTES = 2_000_000
COUNTDOWN = re.compile(r"([0-9]{2,}):([0-5][0-9])")
FUTURE_TOLERANCE = timedelta(seconds=5)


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
                    raise OSError(f"歐噴到站 API HTTP {response.status}")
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

    @property
    def expected_at(self):
        return self.reported_at + timedelta(seconds=self.eta or 0)


def readable(value):
    # 某些匯出工具將 UTF-8 的每個位元組寫成單獨的 Latin-1 字元。
    try:
        return value.encode("latin1").decode("utf-8")
    except UnicodeError:
        return value


def decode_arrivals(payload):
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
        direction = next((key for key, names in TERMINALS.items() if terminal in names), None)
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
        raise ValueError("歐噴快照沒有可用的板南線到站欄位")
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


class ArrivalCache:
    def __init__(self, collector, stations, timing):
        self.collector = collector
        self.timing = timing
        self.stations = {station_key(stations[code]["name"]): (index, stations[code])
                         for index, code in enumerate(reversed(STATIONS)) if code in stations}
        self.order = {index: name for name, (index, _) in self.stations.items()}
        self.rows = ()
        self.latest = None
        self.failed = False

    def on_line(self, record):
        if record.station not in self.stations or record.terminal not in self.stations:
            return False
        index, _ = self.stations[record.station]
        terminal_index, _ = self.stations[record.terminal]
        if record.terminal == "南港展覽館" and record.station == "忠孝復興" and not record.train:
            return False  # 此站與終點都和文湖線共站，無車次時無法判明路線。
        return index <= terminal_index if record.direction == "0" else index >= terminal_index

    async def refresh(self, clock):
        rows = tuple(record for record in decode_arrivals(await self.collector()) if self.on_line(record))
        now = clock()
        rows = tuple(record for record in rows if record.reported_at <= now + FUTURE_TOLERANCE)
        if not rows:
            raise ValueError("歐噴快照缺少可判定路線、方向及時間的板南線紀錄")
        stamp = max(record.reported_at for record in rows)
        if self.latest is None or stamp > self.latest:
            self.rows, self.latest = rows, stamp
        self.failed = False

    def records(self, now):
        if self.failed:
            return ()
        return tuple(record for record in self.rows if -FUTURE_TOLERANCE <= now - record.reported_at <= MAX_AGE)

    def metadata(self, now):
        status = ("disabled" if self.collector is None else "error" if self.failed else
                  "waiting" if self.latest is None else "fresh" if self.records(now) else "stale")
        return {"status": status, "updated_at": self.latest.isoformat() if self.latest else None}

    def views(self, now, elapsed):
        records = self.records(now)
        groups, terminals, arrivals = defaultdict(list), defaultdict(set), defaultdict(list)
        for record in records:
            index, _ = self.stations[record.station]
            if record.expected_at >= now or record.eta is None:
                arrivals[f"BL{index + 1:02d}"].append({
                    "terminal": record.terminal, "train_number": record.train or None,
                    "expected_at": record.expected_at.isoformat() if record.eta is not None else None,
                    "updated_at": record.reported_at.isoformat(),
                    "status": "entering" if record.eta is None else "countdown",
                })
            if record.train:
                terminals[record.train].add(record.terminal)
                groups[record.train, record.terminal].append(record)
        trains = []
        for (train, terminal), rows in groups.items():
            if len(terminals[train]) == 1:
                position = self.position(sorted(set(rows), key=lambda row: row.expected_at), now, elapsed)
                if position:
                    trains.append(position)
        return trains, dict(arrivals)

    def position(self, rows, now, elapsed):
        stops = [row for row in rows if row.eta is None]
        if len(stops) > 1 or len({row.station for row in rows}) != len(rows):
            return None
        target = stops[0] if stops else rows[0]
        indices = [self.stations[row.station][0] for row in rows]
        step = 1 if target.direction == "0" else -1
        if any((b - a) * step <= 0 for a, b in zip(indices, indices[1:])) or target != rows[0]:
            return None
        index, station = self.stations[target.station]
        line, color = LINES["BL"]
        train = {"id": f"openfun/BL/{target.train}/{target.terminal}", "source": "openfun",
                 "line_id": "BL", "line": line, "color": color, "terminal": target.terminal,
                 "direction": target.direction, "updated_at": target.reported_at.isoformat(),
                 "train_number": target.train}
        if target.eta is None:
            return {**train, "position_kind": "station", "coordinates": station["position"],
                    "label": f"歐噴即時到站｜{station_label(target.station)}（列車進站）"}

        previous = self.order.get(index - step)
        directed = self.timing.get((previous, target.station))
        running = directed or self.timing.get((target.station, previous))
        if previous is None or not running or not 0 <= target.eta <= running:
            return None
        remaining = (target.expected_at - now).total_seconds()
        end = elapsed + remaining
        expires = elapsed + (target.reported_at + MAX_AGE - now).total_seconds()
        timing_note = "站間推估" if directed else "站間推估，採反向行車秒數"
        label = f"歐噴即時到站｜{previous} → {target.station}（{timing_note}）"
        motion = [{
            "start": end - running, "end": end,
            "from": self.stations[previous][1]["position"], "to": station["position"], "label": label,
        }]
        pending = f"歐噴即時到站｜預計抵達{station_label(target.station)}（待更新）"
        if end < expires:
            motion.append({"start": end, "end": expires, "from": station["position"],
                           "to": station["position"], "label": pending})
        return {**train, "position_kind": "segment", "label": label if remaining > 0 else pending,
                "motion": motion}
