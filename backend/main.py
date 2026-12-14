"""FastAPI 快取、轉乘輸出與離線回放。"""

import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from mrt_module import MrtNetwork, check_last_train_risk, station_key

from .mrt_schedule import JSON_TIMING_SERVICES, load_json_mrt_schedule, one_source, read_service_timing
from .fetcher import DashboardCollector, FeedSample, TAIPEI, decode_payload, parse_timestamp
from .mrt_map import build_mrt_map
from .mrt_openfun import ArrivalCache, OpenFunClient, transfer_arrival
from .mrt_crowd_stations import CrowdStationBrowser, CrowdStationCache
from .mrt_webcorner import MetroCache, POLL_SECONDS as METRO_POLL_SECONDS, TERMINALS, WebCornerBrowser
from .routing_engine import POLL_INTERVAL_SECONDS, TrafficHistory, advise, collection

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(__file__).resolve().parent / "data"
FRONTEND = ROOT / "frontend"
FEEDS = ("buses", "etas", "taipei", "new_taipei", "bus_vehicles", "bus_stops")
FRESHNESS = timedelta(seconds=POLL_INTERVAL_SECONDS * 3)
LOGGER = logging.getLogger(__name__)


class DashboardFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path in {".", "index.html", "app.js", "style.css"}:
            response.headers["Cache-Control"] = "no-cache"
        return response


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
        return {"timestamp": self.updated_at.isoformat() if self.updated_at is not None else None,
                "source_status": status, "corridors": self.history.geojson(now),
                "youbike": collection(bikes), "buses": recent, "bus_stops": collection(stops),
                "bus_vehicles": collection(feature for feature in vehicles
                    if now - FRESHNESS <= parse_timestamp(feature["properties"]["located_at"]) <= now)}


def create_app(*, collector=None, clock=None, corridors=None, patterns=None, candidates=None,
               replay_snapshots=None, offline=False, metro_collector=None, crowd_collector=None,
               arrival_collector=None):
    corridors = local_json("corridors.geojson")["features"] if corridors is None else corridors
    patterns = local_json("service_patterns.json")["patterns"] if patterns is None else patterns
    candidates = local_json("bailout_candidates.json")["candidates"] if candidates is None else candidates
    if replay_snapshots is None:
        replay_snapshots = local_json("replay_snapshots.json")["snapshots"]
    archive = {replay_time(row["timestamp"]): row for row in replay_snapshots}
    cache = LiveCache(corridors)
    clock = clock if clock is not None else lambda: datetime.now(TAIPEI)
    live_browsers = not offline and collector is None
    metro_browser = WebCornerBrowser() if live_browsers and metro_collector is None else None
    metro_cache = MetroCache(metro_collector or metro_browser) if metro_collector or metro_browser else None
    crowd_browser = CrowdStationBrowser() if live_browsers and crowd_collector is None else None
    crowd_cache = CrowdStationCache(crowd_collector or crowd_browser) if crowd_collector or crowd_browser else None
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
        mrt_map = build_mrt_map(mrt, ROOT / "捷運資料" / "臺北捷運營運路線車站資料服務_NEW_fixed.csv")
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
    if arrival_collector is None and token and live_browsers:
        arrival_collector = OpenFunClient(token)
    arrival_timing = {}
    if arrival_collector is not None:
        try:
            source = one_source((ROOT / "捷運資料").glob("*相鄰兩站間之行駛時間*.csv"))
            service_timing = read_service_timing(source)
            for service in JSON_TIMING_SERVICES["BL"]:
                for edge, (running, _) in service_timing[service].items():
                    arrival_timing.setdefault(edge, running)
        except (OSError, ValueError, KeyError):
            LOGGER.warning("缺少板南線站間秒數，歐噴到站倒數仍可使用")
    arrival_cache = ArrivalCache(arrival_collector, metro_stations, arrival_timing)

    async def refresh_once():
        try:
            result = await collector()
        except (OSError, RuntimeError, ValueError) as error:
            LOGGER.warning("交通來源更新失敗：%s", type(error).__name__)
            result = {name: FeedSample(error=type(error).__name__) for name in FEEDS}
        cache.update(result, clock())

    async def scheduler(next_poll):
        loop = asyncio.get_running_loop()
        while True:
            # 更新若意外超過間隔，跳過已錯過的時槽，避免一次追送多輪請求。
            while next_poll <= loop.time():
                next_poll += POLL_INTERVAL_SECONDS
            await asyncio.sleep(next_poll - loop.time())
            await refresh_once()
            next_poll += POLL_INTERVAL_SECONDS

    async def refresh_rendered(cache, browser, name):
        try:
            async with asyncio.timeout(30):
                await cache.refresh(clock)
        except TimeoutError:
            cache.failed = True
            LOGGER.warning("%s更新逾時", name)
            if browser is not None:
                await browser.close()
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as error:
            cache.failed = True
            LOGGER.warning("%s更新失敗：%s", name, error)
        else:
            return True
        return False

    async def refresh_metro_once():
        return await refresh_rendered(metro_cache, metro_browser, "北捷動態")

    async def refresh_crowd_once():
        return await refresh_rendered(crowd_cache, crowd_browser, "板南線擁擠車站")

    async def refresh_arrivals_once():
        if arrival_cache.collector is None:
            return False
        return await refresh_rendered(arrival_cache, None, "歐噴即時到站")

    async def metro_scheduler(refresh):
        delay = METRO_POLL_SECONDS
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            if await refresh():
                delay = METRO_POLL_SECONDS
            else:
                delay = min(delay * 2, METRO_POLL_SECONDS * 4)
            await asyncio.sleep(max(0, started + delay - loop.time()))

    @asynccontextmanager
    async def lifespan(app):
        tasks = []
        try:
            if not offline:
                if metro_cache is not None:
                    tasks.append(asyncio.create_task(metro_scheduler(refresh_metro_once)))
                if crowd_cache is not None:
                    tasks.append(asyncio.create_task(metro_scheduler(refresh_crowd_once)))
                if arrival_cache.collector is not None:
                    tasks.append(asyncio.create_task(metro_scheduler(refresh_arrivals_once)))
                started = asyncio.get_running_loop().time()
                await refresh_once()
                tasks.append(asyncio.create_task(scheduler(started + POLL_INTERVAL_SECONDS)))
            yield
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task
            for browser in (metro_browser, crowd_browser):
                if browser is not None:
                    await browser.close()

    app = FastAPI(title="雙北轉乘卡關看板", lifespan=lifespan)
    app.state.refresh_once = refresh_once
    app.state.interval_seconds = POLL_INTERVAL_SECONDS
    app.state.refresh_metro_once = refresh_metro_once
    app.state.refresh_crowd_once = refresh_crowd_once
    app.state.refresh_arrivals_once = refresh_arrivals_once

    def lookup_replay(timestamp):
        try:
            stamp = replay_time(timestamp)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        if stamp not in archive:
            raise HTTPException(status_code=404, detail="沒有此時間的歷史快照")
        return archive[stamp], stamp

    @app.get("/api/live")
    async def live():
        return cache.snapshot(clock())

    @app.get("/api/mrt-map")
    async def metro_map():
        if mrt_map is None:
            raise HTTPException(status_code=503, detail="捷運圖層暫時無法載入")
        return mrt_map

    @app.get("/api/mrt-schedule")
    async def metro_schedule():
        now = clock()
        result = (mrt_schedule.snapshot(now, station_positions) if mrt_schedule is not None
                  else {"status": "unavailable", "trains": []})
        local = now.astimezone(TAIPEI)
        elapsed = result.setdefault("elapsed", (local - local.replace(
            hour=0, minute=0, second=0, microsecond=0)).total_seconds())
        live_trains, arrivals = arrival_cache.views(now, elapsed)
        metadata = arrival_cache.metadata(now)
        metadata["map_active"] = bool(live_trains)
        if live_trains:
            result["trains"] = [train for train in result["trains"] if train["line_id"] != "BL"] + live_trains
            result["status"] = "ok"
        elif metro_cache is not None:
            result = metro_cache.merge(result, now, metro_stations)
        result["arrival"] = {"BL": metadata}
        result["arrivals"] = arrivals
        result["server_time"] = now.isoformat()
        return result

    def bl_transfer(station, terminal, platform, now):
        result = transfer_arrival(arrival_cache.records(now), platform, station, terminal, now)
        if result["status"] != "unavailable":
            return {**result, "source": "openfun"}
        expected = mrt_schedule.next_arrival("BL", station, terminal, platform) if mrt_schedule else None
        if expected is None:
            return result
        wait = int((expected - platform).total_seconds())
        return {"status": "can_board", "source": "timetable", "expected_at": expected.isoformat(),
                "wait_seconds": wait, "platform_margin_seconds": wait}

    @app.get("/api/mrt-transfer")
    async def metro_transfer(station: str = Query(pattern=r"^BL(?:0[1-9]|1[0-9]|2[0-3])$"),
                             terminal: str = Query(pattern=r"^BL(?:01|05|21|23)$"),
                             platform_seconds: int = Query(ge=0, le=3600)):
        start, end = metro_stations.get(station), metro_stations.get(terminal)
        if start is None or end is None:
            raise HTTPException(status_code=503, detail="缺少板南線站點資料")
        terminal_name = station_key(end["name"])
        direction = "0" if station < terminal else "1"
        if station == terminal or terminal_name not in TERMINALS[direction]:
            raise HTTPException(status_code=422, detail="請選擇由此站可搭乘的板南線終點")
        now = clock()
        platform = now + timedelta(seconds=platform_seconds)
        result = bl_transfer(start["name"], terminal_name, platform, now)
        return {**result, "platform_at": platform.isoformat()}

    @app.get("/api/mrt-crowd-stations")
    async def crowd_stations():
        return (crowd_cache.snapshot(clock(), metro_stations) if crowd_cache is not None
                else {"status": "waiting", "source_at": None, "stations": []})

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
            if timestamp is None and mrt_line.upper() == "BL" and platform is not None:
                decision["mrt_transfer"] = bl_transfer(mrt_station, mrt_terminal, replay_time(platform), now)
        return decision

    @app.get("/basemap.style.json", include_in_schema=False)
    async def basemap():
        return FileResponse(ROOT / "basemap.style.json", media_type="application/json")

    @app.get("/basemap.mjs", include_in_schema=False)
    async def basemap_module():
        return FileResponse(FRONTEND / "basemap.mjs", media_type="text/javascript")

    app.mount("/", DashboardFiles(directory=FRONTEND, html=True), name="dashboard")
    return app


app = create_app(offline=os.environ.get("DASHBOARD_OFFLINE") == "1")
