"""FastAPI 快取、轉乘輸出與離線回放。"""

import asyncio
import gzip
import json
import logging
import math
import os
import sqlite3
from time import perf_counter
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from mrt_module import MrtNetwork, check_last_train_risk

from .mrt_schedule import load_json_mrt_schedule, one_source, read_service_timing
from .fetcher import DashboardCollector, FeedSample, TAIPEI, decode_payload, parse_timestamp
from .mrt_map import LINES, build_mrt_map
from .mrt_openfun import (
    ArrivalCache, OpenFunClient, OpenFunHTTPError, POLL_SECONDS as ARRIVAL_POLL_SECONDS,
    circular_station_codes, transfer_arrival,
)
from .journey import plan_journey
from .place_search import register_place_search
from .routing_engine import ARRIVAL_GPS_MAX_AGE, POLL_INTERVAL_SECONDS, TrafficHistory, advise, collection
from import_mrt_timetable import station_sequences
from .trip import choices, services
from .trip_jobs import TripJobs
from .trip_refresh import refresh, Uncertain
from . import routing_startup
from .trip_shapes import render_routes, road, bike_seconds
from .walking_matrix import WalkingMatrixNotReadyError, WalkingTimeMatrix
from .trip_walking import WalkingSearch, preload_matrix

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(__file__).resolve().parent / "data"
FRONTEND = ROOT / "frontend"
FEEDS = ("buses", "etas", "taipei", "new_taipei", "bus_vehicles", "bus_stops")
FRESHNESS = timedelta(seconds=POLL_INTERVAL_SECONDS * 3)
METRO_STREAM_INTERVAL = 5
LOGGER = logging.getLogger(__name__)


class PublishedSnapshot:
    """每輪更新只編碼一次，HTTP 和 SSE 共用相同內容。"""

    def __init__(self, name, data):
        self.body = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        self.compressed = gzip.compress(self.body, compresslevel=1, mtime=0)
        self.frame = b"event: " + name.encode() + b"\ndata: " + self.body + b"\n\n"

    def response(self, request):
        headers = {"Vary": "Accept-Encoding", "Cache-Control": "no-store"}
        body = self.body
        for entry in request.headers.get("accept-encoding", "").lower().split(","):
            coding, _, params = entry.strip().partition(";")
            if coding.strip() != "gzip":
                continue
            try:
                quality = float(params.split("=", 1)[1]) if params else 1
            except (ValueError, IndexError):
                continue
            if 0 < quality <= 1:
                headers["Content-Encoding"] = "gzip"
                body = self.compressed
            break
        return Response(body, media_type="application/json", headers=headers)


class DashboardFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path in {".", "index.html", "app.js", "style.css"}:
            response.headers["Cache-Control"] = "no-cache"
        return response


class RefreshLeg(BaseModel):
    mode: str = Field(max_length=100)
    name: str = Field(max_length=150)
    point: tuple[float,float]
    board: tuple[float,float] | None = None
    path: list[tuple[float,float]] = Field(default_factory=list,max_length=10000)
    ride_id: str | int | None = None
    city: str | None = None
    direction: str | None = None
    route_id: str | None = None


class RefreshRequest(BaseModel):
    position: tuple[float,float] | None = None
    vehicle: str = Field(min_length=1,max_length=100)
    destination: tuple[float,float]
    legs: list[RefreshLeg] = Field(min_length=1,max_length=500)


class JourneyRequest(BaseModel):
    origin: tuple[float, float]
    destination: tuple[float, float]
    available_in_minutes: int = Field(ge=0, le=180)
    origin_label: str = Field(default="起點", max_length=100)
    destination_label: str = Field(default="終點", max_length=100)


def local_json(path):
    return decode_payload((DATA / path).read_bytes())


def replay_time(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is None:
            raise ValueError
        return stamp.astimezone(TAIPEI)
    except (ValueError, TypeError) as error:
        raise ValueError("timestamp 須為含時區的 ISO 8601 時刻") from error


class LiveCache:
    def __init__(self, corridors):
        self.history = TrafficHistory(corridors)
        self.samples = {}
        self.errors = {}
        self.updated_at = None

    def update(self, result, now):
        valid = {}
        for name, sample in result.items():
            if name not in FEEDS:
                continue
            if sample.data is not None:
                self.samples[name] = (sample.data, now)
                valid[name] = sample.data
            if sample.error is None:
                self.errors.pop(name, None)
            else:
                self.errors[name] = sample.error
        self.history.ingest(valid.get("buses"), valid.get("etas"), now)
        if valid:
            self.updated_at = now

    def snapshot(self, now):
        status = {}
        for name in FEEDS:
            _, stamp = self.samples.get(name, (None, None))
            status[name] = {"updated_at": stamp.isoformat() if stamp is not None else None,
                            "stale": stamp is None or now - stamp > FRESHNESS or name in self.errors,
                            "error": self.errors.get(name)}

        bikes = []
        for city in ("taipei", "new_taipei"):
            stations, _ = self.samples.get(city, ([], None))
            for feature in stations:
                props = feature["properties"]
                updated = props.get("updated_at")
                fresh = not status[city]["stale"] and (
                    updated is None or timedelta(seconds=-60) <= now - parse_timestamp(updated) <= FRESHNESS)
                bikes.append({**feature, "properties": {**props, "fresh": fresh}})
        buses, _ = self.samples.get("buses", ([], None))
        recent = [bus for bus in buses if now - FRESHNESS <= parse_timestamp(bus["DataTime"]) <= now]
        vehicles, _ = self.samples.get("bus_vehicles", ([], None))
        stops, stops_stamp = self.samples.get("bus_stops", ([], None))
        if stops_stamp is not None and now - stops_stamp > FRESHNESS:
            stops = [{**stop, "properties": {**stop["properties"], "arrivals": [
                {**arrival, "eta_seconds": None, "status": None}
                for arrival in stop["properties"]["arrivals"]
            ]}} for stop in stops]
        elif (stops_stamp is not None and now - stops_stamp <= ARRIVAL_GPS_MAX_AGE
              and not status["buses"]["stale"] and not status["bus_stops"]["stale"]):
            stops = self.history.adjust_stop_arrivals(stops, now)
        return {"timestamp": self.updated_at.isoformat() if self.updated_at is not None else None,
                "source_status": status, "corridors": self.history.geojson(now),
                "youbike": collection(bikes), "buses": recent, "bus_stops": collection(stops),
                "bus_vehicles": collection(feature for feature in vehicles
                    if now - FRESHNESS <= parse_timestamp(feature["properties"]["located_at"]) <= now)}


def create_app(*, collector=None, clock=None, corridors=None, patterns=None, candidates=None,
               replay_snapshots=None, offline=False, arrival_collector=None, walking_matrix_path=None,
               places_path=None):
    corridors = local_json("corridors.geojson")["features"] if corridors is None else corridors
    patterns = local_json("service_patterns.json")["patterns"] if patterns is None else patterns
    candidates = local_json("bailout_candidates.json")["candidates"] if candidates is None else candidates
    if replay_snapshots is None:
        replay_snapshots = local_json("replay_snapshots.json")["snapshots"]
    archive = {replay_time(row["timestamp"]): row for row in replay_snapshots}
    cache = LiveCache(corridors)
    sparse_path = ROOT / "data" / "walking_times_1200m.sqlite3"
    walking_matrix = WalkingTimeMatrix(walking_matrix_path or (
        sparse_path if sparse_path.is_file() else ROOT / "data" / "walking_times.sqlite3"))
    clock = clock if clock is not None else lambda: datetime.now(TAIPEI)
    use_live_arrivals = not offline and collector is None
    if collector is None:
        collector = DashboardCollector(local_json("route_ids.json")["route_names"])
    mrt = MrtNetwork.from_directory(ROOT / "data")
    mrt_schedule = None
    try:
        mrt_schedule = load_json_mrt_schedule(ROOT / "捷運資料")
    except (OSError, ValueError, KeyError):
        LOGGER.warning("無法使用捷運班表估算位置", exc_info=True)
    mrt_map = None
    station_positions = {}
    metro_stations = {}
    try:
        mrt_map = build_mrt_map(mrt, ROOT / "捷運資料" / "臺北捷運營運路線車站資料服務_NEW_fixed.csv",
                                ROOT / "TpeMRTRoutes_TWD97-formatted.json")
        station_positions = {feature["properties"]["name"]: feature["geometry"]["coordinates"]
                             for feature in mrt_map["mrt_stations"]["features"]}
        metro_stations = {
            code: {"name": feature["properties"]["name"], "position": feature["geometry"]["coordinates"]}
            for feature in mrt_map["mrt_stations"]["features"]
            for code in feature["properties"]["codes"].split("、") if code
        }
    except (OSError, ValueError, KeyError):
        LOGGER.exception("無法載入捷運地圖資料")

    token = os.environ.get("OPENFUN_API_TOKEN", "").strip()
    if arrival_collector is None and token and use_live_arrivals:
        arrival_collector = OpenFunClient(token)
    service_timing = {}
    try:
        source = one_source((ROOT / "捷運資料").glob("*相鄰兩站間之行駛時間*.csv"))
        service_timing = read_service_timing(source)
    except (OSError, ValueError, KeyError):
        LOGGER.warning("缺少歐噴到站所需的捷運站序與站間秒數")
    if mrt_map is not None:
        circular_codes = circular_station_codes(service_timing)
        for feature in mrt_map["mrt_stations"]["features"]:
            props = feature["properties"]
            code = circular_codes.get(props["name"])
            if code:
                props["codes"] = "、".join(filter(None, (props["codes"], code)))
                metro_stations[code] = {"name": props["name"], "position": feature["geometry"]["coordinates"]}
    arrival_cache = ArrivalCache(arrival_collector, metro_stations, service_timing)
    transfer_options = arrival_cache.options()
    journey_sequences = {}
    try:
        journey_sequences = {line: [code for code, _ in sequence]
                             for line, sequence in station_sequences(one_source(
                                 (ROOT / "捷運資料").glob("*_NEW_fixed.csv")))}
    except (OSError, ValueError, KeyError):
        LOGGER.warning("無法載入綜合轉乘所需的捷運站序", exc_info=True)
    journey_segment_times = {(segment.line, segment.from_station, segment.to_station): seconds
                             for segment, seconds in mrt.segments.items()}
    bus_route_data = None

    def load_journey_bus_routes():
        nonlocal bus_route_data
        if bus_route_data is None:
            try:
                with (ROOT / "bus_routes.geojson").open(encoding="utf-8") as source:
                    bus_route_data = json.load(source)
            except (OSError, ValueError) as error:
                LOGGER.warning("無法載入綜合轉乘的公車路線幾何：%s", error)
                bus_route_data = {"type": "FeatureCollection", "features": []}
        return bus_route_data

    def route_bike_on_local_roads(origin, destination):
        if not routing_startup.available():
            raise RuntimeError("本機路網尚未就緒")
        from build_spatial_matrix import Station, Valhalla

        router = Valhalla(os.environ.get("VALHALLA_URL", "http://127.0.0.1:8002"), 0.2, timeout=3)
        return router(Station("journey-origin", *origin), Station("journey-destination", *destination))

    snapshots = {}
    stream_changed = asyncio.Event()
    metro_stream_at = None

    def publish(name, snapshot):
        nonlocal stream_changed
        snapshots[name] = snapshot
        stream_changed.set()
        stream_changed = asyncio.Event()

    def publish_metro(now):
        nonlocal metro_stream_at
        publish("metro", PublishedSnapshot("metro", metro_snapshot(now)))
        metro_stream_at = now

    def current_metro():
        now = clock()
        if metro_stream_at is None or abs((now - metro_stream_at).total_seconds()) >= METRO_STREAM_INTERVAL:
            publish_metro(now)
        return snapshots["metro"]

    def current_live():
        if "live" not in snapshots:
            publish("live", PublishedSnapshot("live", cache.snapshot(clock())))
        return snapshots["live"]

    async def stream_metro_updates():
        while True:
            await asyncio.sleep(METRO_STREAM_INTERVAL)
            publish_metro(clock())

    async def refresh_once():
        try:
            result = await collector()
        except (OSError, RuntimeError, ValueError) as error:
            LOGGER.warning("交通來源更新失敗：%s", type(error).__name__)
            result = {name: FeedSample(error=type(error).__name__) for name in FEEDS}
        now = clock()
        cache.update(result, now)
        try:
            snapshot = await asyncio.to_thread(PublishedSnapshot, "live", cache.snapshot(now))
        except (TypeError, ValueError):
            LOGGER.exception("交通快照編碼失敗，保留上一輪資料")
            return
        publish("live", snapshot)

    async def scheduler(next_poll):
        loop = asyncio.get_running_loop()
        while True:
            # 更新若意外超過間隔，跳過已錯過的時槽，避免一次追送多輪請求。
            while next_poll <= loop.time():
                next_poll += POLL_INTERVAL_SECONDS
            await asyncio.sleep(next_poll - loop.time())
            await refresh_once()
            next_poll += POLL_INTERVAL_SECONDS

    async def refresh_arrivals_once():
        nonlocal metro_stream_at
        if arrival_cache.collector is None:
            return False
        try:
            async with asyncio.timeout(30):
                await arrival_cache.refresh(clock)
        except OpenFunHTTPError as error:
            arrival_cache.failure_reason = error.reason
        except TimeoutError:
            arrival_cache.failure_reason = "timeout"
        except (OSError, RuntimeError):
            arrival_cache.failure_reason = "network"
        except (ValueError, TypeError, AttributeError):
            arrival_cache.failure_reason = "response_format"
        else:
            return True
        finally:
            metro_stream_at = None
        LOGGER.warning("歐噴即時到站更新失敗（%s）", arrival_cache.failure_reason)
        return False

    async def metro_scheduler(refresh, interval):
        delay = interval
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            if await refresh():
                delay = interval
            else:
                delay = min(delay * 2, interval * 4)
            await asyncio.sleep(max(0, started + delay - loop.time()))

    @asynccontextmanager
    async def lifespan(app):
        tasks = []
        try:
            if not offline:
                tasks.append(asyncio.create_task(asyncio.to_thread(
                    preload_matrix, walking_matrix_path or sparse_path)))
                if arrival_cache.collector is not None:
                    tasks.append(asyncio.create_task(metro_scheduler(refresh_arrivals_once, ARRIVAL_POLL_SECONDS)))
                started = asyncio.get_running_loop().time()
                await refresh_once()
                tasks.append(asyncio.create_task(scheduler(started + POLL_INTERVAL_SECONDS)))
            tasks.append(asyncio.create_task(stream_metro_updates()))
            yield
        finally:
            jobs.close()
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="雙北轉乘服務網站", lifespan=lifespan)
    register_place_search(app, places_path or ROOT / "data" / "places.sqlite3")
    jobs = TripJobs(app)
    app.state.refresh_once = refresh_once
    app.state.interval_seconds = POLL_INTERVAL_SECONDS
    app.state.refresh_arrivals_once = refresh_arrivals_once
    app.state.arrival_poll_seconds = ARRIVAL_POLL_SECONDS

    def lookup_replay(timestamp):
        try:
            stamp = replay_time(timestamp)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        if stamp not in archive:
            raise HTTPException(status_code=404, detail="沒有此時間的歷史快照")
        return archive[stamp], stamp

    @app.get("/api/live")
    async def live(request: Request = None):
        if request is None:
            return cache.snapshot(clock())
        return current_live().response(request)

    @app.get("/api/live-stream")
    async def live_stream():
        current_live()
        current_metro()

        async def events():
            sent = {}
            while True:
                changed = stream_changed
                for name in ("live", "metro"):
                    frame = snapshots[name].frame
                    if frame is not sent.get(name):
                        sent[name] = frame
                        yield frame
                try:
                    await asyncio.wait_for(changed.wait(), timeout=15)
                except TimeoutError:
                    yield b": keep-alive\n\n"

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})

    @app.post("/api/trip/recheck")
    async def recheck(request: RefreshRequest):
        now = clock()
        snapshot = cache.snapshot(now)
        records = arrival_cache.records(now)
        steps = [leg.model_dump(exclude_none=True) for leg in request.legs]
        first = steps[0]
        if not first.get("board") or first.get("ride_id") is None or not first["mode"].startswith(("公車 ","捷運 ")):
            raise HTTPException(status_code=422,detail="需要目前乘車的站序")
        if request.position:
            first["live_position"] = request.position
        speed = None
        if first["mode"].startswith("公車 "):
            for k, _, _, _, value in cache.history.gps_intervals(now):
                if (f"{k[0]}:{k[3]}" == request.vehicle and k[1] == first.get("route_id")
                        and k[2] == first.get("direction") and (now-k[-1]).total_seconds() <= 90):
                    speed = value

        def calculate():
            try:
                return refresh(steps, request.vehicle, request.destination, snapshot, now, records,
                               mrt_schedule, station_positions, walking_matrix_path or sparse_path,
                               mrt_map, load_journey_bus_routes(), speed)
            except Uncertain as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except (OSError, sqlite3.Error, RuntimeError, ValueError, KeyError, IndexError, TypeError) as exc:
                LOGGER.warning("車上重算失敗 %s",type(exc).__name__)
                raise HTTPException(status_code=503, detail="路網或交通資料不完整，暫不建議轉乘") from exc

        return await asyncio.to_thread(calculate)

    @app.get("/api/trip")
    @app.post("/api/trip")
    async def trip(request: Request, lon: float = Query(ge=120, le=123), lat: float = Query(ge=24, le=26),
                   to_lon: float = Query(ge=120, le=123), to_lat: float = Query(ge=24, le=26),
                   departure: datetime | None = None, ready_in: int = Query(0, ge=0, le=3600)):
        now = clock()
        if departure and departure.tzinfo and abs((departure - now).total_seconds()) <= 30:
            now = departure.astimezone(TAIPEI)
        snapshot = cache.snapshot(now)
        # 車上重算以可下車時刻查班表。即時資料仍以擷取當下判斷有效性。
        now += timedelta(seconds=ready_in)

        def search(publish=None, cancelled=None):
            started = perf_counter()
            rendered = {}

            def draw(rows, degraded):
                if cancelled and cancelled():
                    raise InterruptedError
                missing = [row for row in rows if id(row) not in rendered]
                if missing:
                    # render_routes 會展開途經站，不能覆寫仍在搜尋中的原始路段。
                    copies = [dict(row) for row in missing]
                    use_bus = any(leg["mode"].startswith("公車 ") for row in missing for leg in row["legs"])
                    render_routes(copies, mrt_map, load_journey_bus_routes() if use_bus else {})
                    for row, copy in zip(missing, copies):
                        rendered[id(row)] = row, copy
                return [dict(rendered[id(row)][1], degraded=degraded) for row in rows]

            def calculate(walking):
                def progress(rows):
                    publish(draw(rows, walking is None or walking.degraded))
                return choices(start, end, *inputs, walking=walking, bike_router=bike_seconds,
                               progress=progress if publish else None, cancelled=cancelled)

            inputs = services(snapshot, mrt_schedule, station_positions, now)
            start, end = (lon, lat), (to_lon, to_lat)
            try:
                with WalkingSearch(walking_matrix_path or sparse_path, start, end, inputs, snapshot) as walking:
                    routes = calculate(walking)
                    stats = {"matrix": True, "rows": len(walking.rows), "live_pairs": walking.live_pairs,
                             "start_radius_m": walking.start_radius_m, "finish_radius_m": walking.finish_radius_m,
                             "degraded": walking.degraded}
            except InterruptedError:
                raise
            except (OSError, sqlite3.Error, WalkingMatrixNotReadyError) as error:
                LOGGER.warning("步行矩陣無法使用：%s", error)
                routes = calculate(None)
                stats = {"matrix": False, "degraded": True}
            if not routes:
                raise HTTPException(status_code=404, detail="此起終點之間沒有可用的步行或轉乘路徑")
            stats["search_ms"] = round((perf_counter() - started) * 1000)
            routes = draw(routes, stats["degraded"])
            stats["total_ms"] = round((perf_counter() - started) * 1000)
            for route in routes:
                route["degraded"] = stats["degraded"]
            return {"walking": stats, "departure": now.isoformat(), **routes[0], "options": routes}

        if request.method == "POST":
            return jobs.start(search)
        return await asyncio.to_thread(search)

    @app.get("/api/walking-time")
    async def walking_time(origin_id: str = Query(min_length=1, max_length=255),
                           destination_id: str = Query(min_length=1, max_length=255)):
        try:
            result = walking_matrix.lookup(origin_id, destination_id)
        except (FileNotFoundError, WalkingMatrixNotReadyError) as error:
            raise HTTPException(status_code=503, detail="步行時間矩陣尚未建立") from error
        except sqlite3.Error as error:
            raise HTTPException(status_code=503, detail="步行時間矩陣暫時無法讀取") from error
        if result is None:
            raise HTTPException(status_code=404, detail="找不到這組站點配對")
        return {"origin_id": origin_id, "destination_id": destination_id, **result}

    @app.get("/api/mrt-map")
    async def metro_map():
        if mrt_map is None:
            raise HTTPException(status_code=503, detail="捷運圖層暫時無法載入")
        return mrt_map

    def metro_snapshot(now):
        result = (mrt_schedule.snapshot(now, station_positions) if mrt_schedule is not None
                  else {"status": "unavailable", "trains": []})
        local = now.astimezone(TAIPEI)
        elapsed = result.setdefault("elapsed", (local - local.replace(
            hour=0, minute=0, second=0, microsecond=0)).total_seconds())
        live_trains, arrivals = arrival_cache.views(now, elapsed)
        scopes = {train["scope"] for train in live_trains}
        active_lines = {train["line_id"] for train in live_trains}
        if live_trains:
            result["trains"] = [train for train in result["trains"]
                                if train.get("scope", train["line_id"]) not in scopes] + live_trains
            result["status"] = "ok"
        result["arrival"] = {line: {**arrival_cache.metadata(now, line), "map_active": line in active_lines}
                             for line in LINES}
        result["arrivals"] = arrivals
        result["server_time"] = now.isoformat()
        return result

    @app.get("/api/mrt-schedule")
    async def metro_schedule(request: Request):
        return current_metro().response(request)

    def metro_wait(line, station, terminal, platform, now):
        result = transfer_arrival(arrival_cache.records(now, line), platform, station, terminal, now)
        if result["status"] != "unavailable":
            return {**result, "source": "openfun"}
        expected = mrt_schedule.next_arrival(line, station, terminal, platform) if mrt_schedule else None
        if expected is None:
            return result
        wait = int((expected - platform).total_seconds())
        return {"status": "can_board", "source": "timetable", "expected_at": expected.isoformat(),
                "wait_seconds": wait, "platform_margin_seconds": wait}

    @app.get("/api/mrt-transfer-options")
    async def metro_transfer_options():
        return transfer_options

    @app.get("/api/mrt-transfer")
    async def metro_transfer(station: str = Query(pattern=r"^[A-Z]{1,2}[0-9]{2}A?$"),
                             terminal: str = Query(pattern=r"^[A-Z]{1,2}[0-9]{2}A?$"),
                             platform_seconds: int = Query(ge=0, le=3600)):
        start, end = metro_stations.get(station), metro_stations.get(terminal)
        if start is None or end is None or not arrival_cache.allowed_terminal(station, terminal):
            raise HTTPException(status_code=422, detail="請選擇可由此站直達的捷運終點")
        now = clock()
        platform = now + timedelta(seconds=platform_seconds)
        line = station[:2] if station[:2] in LINES else station[0]
        result = metro_wait(line, start["name"], end["name"], platform, now)
        return {**result, "platform_at": platform.isoformat()}

    @app.post("/api/journey")
    async def journey(request: JourneyRequest):
        for point in (request.origin, request.destination):
            if (not all(math.isfinite(value) for value in point) or not -180 <= point[0] <= 180
                    or not -90 <= point[1] <= 90):
                raise HTTPException(status_code=422, detail="起點和終點必須是有效的 WGS84 經緯度")
        now = clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise HTTPException(status_code=500, detail="伺服器時間缺少時區")
        snapshot = cache.snapshot(now)
        result = await asyncio.to_thread(
            plan_journey, request.origin, request.destination,
            available_in_minutes=request.available_in_minutes, now=now, mrt_map=mrt_map,
            station_sequences=journey_sequences, segment_times=journey_segment_times,
            bus_stops=snapshot["bus_stops"], bike_stations=snapshot["youbike"],
            bus_routes=load_journey_bus_routes(), bike_router=route_bike_on_local_roads, walk_router=road,
        )
        return {**result, "origin_label": request.origin_label, "destination_label": request.destination_label}

    @app.get("/api/replay-catalog")
    async def replay_catalog():
        return {"timestamps": [stamp.isoformat() for stamp in sorted(archive)]}

    @app.get("/api/replay")
    async def replay(timestamp: str):
        snapshot, _ = lookup_replay(timestamp)
        return snapshot

    @app.get("/api/bailout-advice")
    async def bailout(route: str, direction: str = Query(pattern="^[01]$"),
                      current_stop: str = Query(min_length=1), mrt_station: str = Query(min_length=1),
                      mrt_line: str | None = None, mrt_terminal: str | None = None, timestamp: str | None = None):
        if bool(mrt_line) != bool(mrt_terminal):
            raise HTTPException(status_code=422, detail="請同時輸入捷運路線與終點方向")
        if timestamp is None:
            now = clock()
            snapshot = cache.snapshot(now)
        else:
            snapshot, now = lookup_replay(timestamp)
        congested = {f["properties"]["id"] for f in snapshot["corridors"]["features"]
                     if f["properties"].get("congested")}
        decision = advise(patterns, candidates, snapshot["youbike"]["features"], congested,
                          route=route, direction=direction, current_stop=current_stop, mrt_station=mrt_station)
        if mrt_line and "alight_stop" in decision:
            decision["mrt_risk"] = await asyncio.to_thread(
                check_last_train_risk, mrt, now=now,
                bus_arrival=now + timedelta(seconds=decision["bus_arrival_seconds"]),
                origin=decision["alight_stop"]["location"], station=mrt_station,
                line=mrt_line, terminal=mrt_terminal,
            )
            platform = decision["mrt_risk"]["platform_arrival"]
            if timestamp is None and mrt_line.upper() in LINES and platform is not None:
                decision["mrt_transfer"] = metro_wait(
                    mrt_line.upper(), mrt_station, mrt_terminal, replay_time(platform), now)
        return decision

    @app.get("/basemap.style.json", include_in_schema=False)
    async def basemap():
        return FileResponse(ROOT / "basemap.style.json", media_type="application/json")

    @app.get("/basemap.mjs", include_in_schema=False)
    async def basemap_module():
        return FileResponse(FRONTEND / "basemap.mjs", media_type="text/javascript")

    @app.get("/bus_routes.geojson", include_in_schema=False)
    async def bus_routes():
        return FileResponse(ROOT / "bus_routes.geojson", media_type="application/geo+json")

    page = (FRONTEND / "index.html").read_text(encoding="utf-8")
    try:
        style = json.dumps(local_json(ROOT / "basemap.style.json"), ensure_ascii=False)
    except (OSError, ValueError):
        LOGGER.warning("底圖設定暫時無法讀取，改由瀏覽器重試")
        style = ""
    page = page.replace("<!--BASEMAP_STYLE-->", style.replace("<", r"\u003c"))

    @app.get("/", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    async def dashboard():
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})

    app.mount("/", DashboardFiles(directory=FRONTEND, html=True), name="dashboard")
    return app


app = create_app(offline=os.environ.get("DASHBOARD_OFFLINE") == "1")
