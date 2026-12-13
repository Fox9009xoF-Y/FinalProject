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

from mrt_module import MrtNetwork, check_last_train_risk

from .fetcher import DashboardCollector, FeedSample, TAIPEI, decode_payload, parse_timestamp
from .mrt_map import build_mrt_map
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
               replay_snapshots=None, offline=False):
    corridors = local_json("corridors.geojson")["features"] if corridors is None else corridors
    patterns = local_json("service_patterns.json")["patterns"] if patterns is None else patterns
    candidates = local_json("bailout_candidates.json")["candidates"] if candidates is None else candidates
    if replay_snapshots is None:
        replay_snapshots = local_json("replay_snapshots.json")["snapshots"]
    archive = {replay_time(row["timestamp"]): row for row in replay_snapshots}
    cache = LiveCache(corridors)
    clock = clock if clock is not None else lambda: datetime.now(TAIPEI)
    if collector is None:
        collector = DashboardCollector(local_json("route_ids.json")["route_names"])
    mrt = MrtNetwork.from_directory(ROOT / "data")
    mrt_map = None
    try:
        mrt_map = build_mrt_map(mrt, ROOT / "捷運資料" / "臺北捷運營運路線車站資料服務_NEW_fixed.csv")
    except (OSError, ValueError, KeyError):
        LOGGER.exception("無法載入捷運地圖資料")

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

    @asynccontextmanager
    async def lifespan(app):
        task = None
        if not offline:
            started = asyncio.get_running_loop().time()
            await refresh_once()
            task = asyncio.create_task(scheduler(started + POLL_INTERVAL_SECONDS))
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="雙北轉乘卡關看板", lifespan=lifespan)
    app.state.refresh_once = refresh_once
    app.state.interval_seconds = POLL_INTERVAL_SECONDS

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
