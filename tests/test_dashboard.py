import asyncio
import gzip
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from backend.fetcher import DashboardCollector, FeedSample, normalize_bikes, normalize_buses, normalize_etas
from backend.routing_engine import TrafficHistory, advise, leg_times


BASE = datetime.fromisoformat("2026-12-04T07:30:00+08:00")
CORRIDOR = {"type": "Feature", "properties": {
    "id": "bridge", "name": "測試橋", "kind": "bridge", "buffer_m": 75,
    "eta_stops": [{"route_id": "R1", "direction": "0", "stop_id": "destination"}],
}, "geometry": {"type": "LineString", "coordinates": [[121.50, 25.05], [121.52, 25.05]]}}
STOPS = [
    {"id": "start", "name": "起點", "offset_s": 0, "location": [121.50, 25.05]},
    {"id": "transfer", "name": "下車站", "offset_s": 120, "location": [121.51, 25.05]},
    {"id": "destination", "name": "終點", "offset_s": 1200, "location": [121.52, 25.05],
     "corridor_ids": ["bridge"]},
]
PATTERN = {"route_id": "R1", "name": "307", "direction": "0", "stops": STOPS,
           "destinations": {"測試捷運": {"stop_id": "destination", "walk_seconds": 30}}}
CANDIDATE = {"route_id": "R1", "direction": "0", "stop_id": "transfer",
             "mrt_station": "測試捷運", "origin_bike_id": "taipei:001", "destination_bike_id": "new_taipei:002",
             "walk_to_bike_m": 60, "walk_to_bike_s": 60, "ride_s": 840,
             "walk_to_mrt_m": 40, "walk_to_mrt_s": 60, "exit_id": "2"}


def bus_row(t=BASE, speed=8):
    return {"BusID": "ABC-123", "RouteID": "R1", "GoBack": "0", "Longitude": 121.51,
            "Latitude": 25.05, "Speed": speed, "DataTime": t.isoformat()}


def packed(rows):
    return gzip.compress(json.dumps({"BusInfo": rows}).encode())


def bikes(rent=3, returned=3):
    return normalize_bikes([{"sno": "001", "sna": "起點單車站", "longitude": "121.5", "latitude": "25.05",
                             "quantity": 20, "available_rent_bikes": rent, "available_return_bikes": 10,
                             "act": "1"}], "taipei") + normalize_bikes(
        [{"sno": "002", "sna": "還車站", "lng": "121.52", "lat": "25.05", "tot_quantity": 20,
          "sbi_quantity": 10, "bemp": returned, "act": "1"}], "new_taipei")


def decision(*, candidate=None, fleet=None, congested=True, current="start"):
    return advise([PATTERN], [CANDIDATE if candidate is None else candidate],
                  bikes() if fleet is None else fleet, {"bridge"} if congested else set(),
                  route="307", direction="0", current_stop=current, mrt_station="測試捷運")


class DashboardLogicTests(unittest.TestCase):
    def test_corridor_end_applies_to_legs_until_explicit_clear_segment(self):
        stops = [
            {"id": "first", "offset_s": 0},
            {"id": "crossing", "offset_s": 100},
            {"id": "bridge_end", "offset_s": 200, "corridor_ids": ["bridge"]},
            {"id": "clear", "offset_s": 300, "corridor_ids": []},
            {"id": "last", "offset_s": 400},
        ]
        self.assertEqual(leg_times(stops, 0, 4, {"bridge"}), {
            "first": 0, "crossing": 130, "bridge_end": 260, "clear": 360, "last": 460,
        })

    def test_bus_gzip_and_route_id_mapping(self):
        rows = [bus_row(), {**bus_row(), "RouteID": "X"}, {**bus_row(), "BusID": "bad", "Latitude": "nan"}]
        buses = normalize_buses(packed(rows), {"R1": "307", "X": "15"})
        self.assertEqual(buses, [{**bus_row(), "route_name": "307"}])
        with self.assertRaises(ValueError):
            normalize_buses(packed([{"unexpected": 1}]), {"R1": "307"})

    def test_youbike_normalization_stock_and_city_ids(self):
        stations = bikes()
        self.assertEqual([s["properties"]["id"] for s in stations], ["taipei:001", "new_taipei:002"])
        self.assertEqual(stations[0]["geometry"]["coordinates"], [121.5, 25.05])
        self.assertEqual(stations[0]["properties"]["available_rent"], 3)
        self.assertEqual(stations[1]["properties"]["available_return"], 3)
        self.assertEqual(stations[1]["properties"]["total"], 20)
        self.assertEqual(normalize_bikes({"data": {"retVal": []}}, "new_taipei"), [])

    def test_rolling_speed_and_eta_two_updates(self):
        history = TrafficHistory([CORRIDOR])
        eta = packed([{"RouteID": "R1", "GoBack": "0", "StopID": "destination", "EstimateTime": 600},
                      {"RouteID": "R1", "GoBack": "0", "StopID": "ignored", "EstimateTime": -3}])
        self.assertEqual(normalize_etas(eta), {("R1", "0", "destination"): 600})
        later = BASE + timedelta(seconds=45)
        history.ingest(normalize_buses(packed([bus_row(speed=55)]), {"R1": "307"}), {}, BASE)
        history.ingest(normalize_buses(packed([bus_row(speed=55)]), {"R1": "307"}), {}, later)
        self.assertIsNone(history.geojson(later)["features"][0]["properties"]["avg_speed"])
        second = {**bus_row(later, speed=55), "Longitude": 121.511}
        history.ingest(normalize_buses(packed([second, second]), {"R1": "307"}), {}, later)
        props = history.geojson(BASE + timedelta(seconds=45))["features"][0]["properties"]
        self.assertAlmostEqual(props["avg_speed"], 8.06, delta=0.03)
        self.assertEqual(props["sample_count"], 1)
        self.assertTrue(props["congested"])
        self.assertIsNone(history.geojson(BASE + timedelta(seconds=181))["features"][0]["properties"]["avg_speed"])
        for offset, expected in [(225, False), (270, False), (315, True)]:
            at = BASE + timedelta(seconds=offset)
            history.ingest([], normalize_etas(eta), at)
            props = history.geojson(at)["features"][0]["properties"]
            self.assertEqual(props["congested"], expected)
        at = BASE + timedelta(seconds=360)
        history.ingest([], {("R1", "0", "destination"): 500}, at)
        self.assertFalse(history.geojson(at)["features"][0]["properties"]["congested"])

    def test_gps_pairs_require_same_bus_direction_and_corridor_and_valid_interval(self):
        for seconds, changes in [(29, {}), (61, {}), (45, {"BusID": "OTHER"}),
                                 (45, {"RouteID": "OTHER"}), (45, {"GoBack": "1"}),
                                 (45, {"Latitude": 25.06}), (30, {"Longitude": 121.52})]:
            with self.subTest(seconds=seconds, changes=changes):
                history = TrafficHistory([CORRIDOR])
                time = BASE + timedelta(seconds=seconds)
                history.ingest([bus_row()], None, BASE)
                history.ingest([{**bus_row(time), **changes}], None, time)
                self.assertIsNone(history.geojson(time)["features"][0]["properties"]["avg_speed"])

    def test_gps_passes_without_reported_speed_and_uses_real_elapsed_time(self):
        for seconds, expected in [(30, 12.09), (45, 8.06), (60, 6.04)]:
            with self.subTest(seconds=seconds):
                history = TrafficHistory([CORRIDOR])
                time = BASE + timedelta(seconds=seconds)
                first = bus_row(speed=-99)
                second = {**bus_row(time), "Longitude": 121.511}
                del second["Speed"]
                history.ingest(normalize_buses([first, second], {"R1": "307"}), None, time)
                self.assertAlmostEqual(history.geojson(time)["features"][0]["properties"]["avg_speed"],
                                       expected, delta=0.03)
        history = TrafficHistory([CORRIDOR])
        time = BASE + timedelta(seconds=45)
        history.ingest([bus_row(), bus_row(time)], None, time)
        self.assertEqual(history.geojson(time)["features"][0]["properties"]["avg_speed"], 0)

    def test_bailout_boundary_inventory_delay_and_only_ahead(self):
        result = decision()
        self.assertEqual(result["status"], "recommend_bailout")
        self.assertEqual(result["continue_seconds"], 1590)
        self.assertEqual(result["bailout_seconds"], 1116)
        self.assertEqual(result["recommendation"]["stop_id"], "transfer")
        self.assertEqual(result["recommendation"]["ride_seconds"], 840)
        self.assertAlmostEqual(result["recommendation"]["saved_minutes"], 7.9)
        for fleet in (bikes(rent=2), bikes(returned=2)):
            self.assertEqual(decision(fleet=fleet)["status"], "continue_bus")
        self.assertEqual(decision(current="transfer")["status"], "continue_bus")
        self.assertEqual(decision(congested=False)["continue_seconds"], 1230)
        self.assertEqual(decision(candidate={**CANDIDATE, "ride_s": 1014})["status"], "recommend_bailout")
        self.assertEqual(decision(candidate={**CANDIDATE, "ride_s": 1015})["status"], "continue_bus")
        self.assertEqual(advise([], [], bikes(), set(), route="R1", direction="0",
                               current_stop="start", mrt_station="測試捷運")["status"], "missing_data")


class DashboardApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_shares_updates_and_reconnects_with_latest_snapshots(self):
        from contextlib import AsyncExitStack, asynccontextmanager
        from backend.main import create_app

        now = BASE
        samples = 0

        async def collector():
            nonlocal samples
            samples += 1
            row = {**bus_row(now), "BusID": f"BUS-{samples}"}
            return {"buses": FeedSample([row])}

        app = create_app(collector=collector, clock=lambda: now, offline=True)

        @asynccontextmanager
        async def connect(headers=()):
            messages = asyncio.Queue()
            incoming = asyncio.Queue()
            incoming.put_nowait({"type": "http.request"})
            scope = {"type": "http", "http_version": "1.1", "asgi": {"spec_version": "2.3"},
                     "method": "GET", "path": "/api/live-stream", "headers": list(headers),
                     "query_string": b"", "scheme": "http", "server": ("local", 80)}
            request = asyncio.create_task(app(scope, incoming.get, messages.put))
            try:
                start = await asyncio.wait_for(messages.get(), 2)
                self.assertEqual(start["status"], 200)
                self.assertIn(b"text/event-stream", dict(start["headers"])[b"content-type"])

                async def event():
                    message = await asyncio.wait_for(messages.get(), 2)
                    self.assertTrue(message["more_body"])
                    name, data = message["body"].decode().strip().split("\n")
                    return name.removeprefix("event: "), json.loads(data.removeprefix("data: "))

                yield event
            finally:
                incoming.put_nowait({"type": "http.disconnect"})
                await asyncio.wait_for(request, 2)

        await app.state.refresh_once()
        async with AsyncExitStack() as clients:
            first = await clients.enter_async_context(connect())
            second = await clients.enter_async_context(connect())
            for event in (first, second):
                name, live = await event()
                self.assertEqual((name, live["buses"][0]["BusID"]), ("live", "BUS-1"))
                name, metro = await event()
                self.assertEqual((name, metro["server_time"]), ("metro", BASE.isoformat()))
            self.assertEqual(samples, 1)
            now += timedelta(seconds=45)
            await app.state.refresh_once()
            update = await first()
            self.assertEqual(update, await second())
            self.assertEqual((update[0], update[1]["buses"][0]["BusID"]), ("live", "BUS-2"))
        now += timedelta(seconds=45)
        await app.state.refresh_once()
        async with connect([(b"last-event-id", b"old-client")]) as reconnected:
            name, live = await reconnected()
            self.assertEqual((name, live["buses"][0]["BusID"]), ("live", "BUS-3"))
            name, metro = await reconnected()
            self.assertEqual((name, metro["server_time"]), ("metro", now.isoformat()))
        self.assertEqual(samples, 3)

    async def test_live_stop_blends_official_eta_with_unique_approaching_bus(self):
        from backend.main import LiveCache

        cache = LiveCache([CORRIDOR])
        time = BASE + timedelta(seconds=45)
        stop = {"id": "taipei:P", "geometry": {"coordinates": [121.512, 25.05]}, "properties": {"arrivals": [
            {"route_name": "234", "direction": "0", "eta_seconds": 100, "status": None},
            {"route_name": "234", "direction": "1", "eta_seconds": 100, "status": None},
            {"route_name": "234", "direction": "0", "eta_seconds": 0, "status": None},
        ]}}
        first = {**bus_row(), "route_name": "234", "city": "taipei"}
        second = {**first, "Longitude": 121.511, "DataTime": time.isoformat()}
        cache.update({"buses": FeedSample([first])}, BASE)
        cache.update({"buses": FeedSample([second]), "bus_stops": FeedSample([stop])}, time)

        def arrivals(now=time):
            return cache.snapshot(now)["bus_stops"]["features"][0]["properties"]["arrivals"]

        self.assertEqual(arrivals()[0]["eta_seconds"], 100)
        self.assertEqual(arrivals()[0]["adjusted_eta_seconds"], 73)
        self.assertNotIn("adjusted_eta_seconds", arrivals()[1])
        self.assertNotIn("adjusted_eta_seconds", arrivals()[2])
        self.assertNotIn("adjusted_eta_seconds", arrivals(time + timedelta(seconds=61))[0])
        cache.update({"buses": FeedSample([second, {**second, "BusID": "another"}])}, time)
        self.assertNotIn("adjusted_eta_seconds", arrivals()[0])

    async def test_corridor_bus_uses_parent_route_for_path_attribute_id(self):
        async def fetch(url):
            if url.endswith("GetRoute.gz"):
                return packed([{"Id": "10132", "nameZh": "234", "pathAttributeId": "101320",
                                "pathAttributeName": "234往西門"}])
            if url.endswith("GetBusData.gz"):
                return packed([{**bus_row(), "RouteID": "101320"}])
            return packed([])

        buses, _, vehicles, _ = await DashboardCollector({}, fetch).bus_network("taipei", "blobbus/", BASE)
        self.assertEqual([(r["RouteID"], r["route_name"]) for r in buses.data], [("101320", "234")])
        self.assertEqual(vehicles.data[0]["properties"]["route_name"], "234往西門")

    async def test_live_returns_gps_speed_for_configured_guangfu_bridge(self):
        from backend.main import create_app

        clock = [BASE]
        async def collector():
            lon, lat = (121.48667, 25.02271) if clock[0] == BASE else (121.48928, 25.02372)
            row = {**bus_row(clock[0], 1), "Longitude": lon, "Latitude": lat, "RouteID": "test-id"}
            return {"buses": FeedSample(normalize_buses([row], {"test-id": "234"}))}

        app = create_app(collector=collector, clock=lambda: clock[0], offline=True)
        await app.state.refresh_once()
        clock[0] += timedelta(seconds=45)
        await app.state.refresh_once()
        status, data = await get_json(app, "/api/live", "")
        self.assertEqual(status, 200)
        bridge = next(f["properties"] for f in data["corridors"]["features"]
                      if f["properties"]["id"] == "guangfu-bridge")
        self.assertEqual(bridge["sample_count"], 1)
        self.assertAlmostEqual(bridge["avg_speed"], 22.84, delta=0.08)

    async def test_new_taipei_uses_operator_feed_when_city_api_cannot_connect(self):
        from urllib.error import URLError

        from backend.fetcher import new_taipei_bikes

        requested = []
        station = {"area_code": "05", "type": 2, "status": 1, "station_no": "500201001",
                   "name_tw": "下庄市場", "lat": "25.14678", "lng": "121.3999", "parking_spaces": 20,
                   "available_spaces": 7, "empty_spaces": 13, "updated_at": "2026-12-06 12:05:36"}

        async def fetch(url):
            requested.append(url)
            if url.startswith("https://data.ntpc.gov.tw/"):
                raise URLError("fixture connection error")
            return [station, {**station, "area_code": "00", "station_no": "500101001"}]

        result = await new_taipei_bikes(fetch)
        self.assertEqual(len(requested), 2)
        self.assertEqual(requested[1], "https://apis.youbike.com.tw/json/station-yb2.json")
        self.assertEqual([feature["id"] for feature in result], ["new_taipei:500201001"])
        props = result[0]["properties"]
        self.assertEqual((props["available_rent"], props["available_return"]), (7, 13))
        self.assertEqual(props["updated_at"], "2026-12-06T12:05:36+08:00")

        async def primary_fetch(url):
            self.assertTrue(url.startswith("https://data.ntpc.gov.tw/"))
            return [{"sno": "500201001", "sna": "下庄市場", "lat": 25.14678, "lng": 121.3999,
                     "tot_quantity": 20, "sbi_quantity": 7, "bemp": 13, "act": "1"}]

        self.assertEqual((await new_taipei_bikes(primary_fetch))[0]["id"], "new_taipei:500201001")

    async def test_collector_merges_two_bus_sources_and_reports_partial_failure(self):
        host = "https://tcgbusfs.blob.core.windows.net/"
        feeds = {
            host + "blobbus/GetBusData.gz": packed([bus_row()]),
            host + "blobbus/GetRoute.gz": packed([{"Id": "R1", "nameZh": "307"}]),
            host + "blobbus/GetEstimateTime.gz": packed([
                {"RouteID": "R1", "GoBack": "0", "StopID": "1", "EstimateTime": 100},
            ]),
            host + "ntpcbus/GetBusData.gz": packed([{**bus_row(), "RouteID": "R2"}]),
            host + "ntpcbus/GetRoute.gz": packed([{"Id": "R2", "nameZh": "262"}]),
            host + "ntpcbus/GetEstimateTime.gz": packed([
                {"RouteID": "R2", "GoBack": "0", "StopID": "2", "EstimateTime": 200},
            ]),
            host + "dotapp/youbike/v2/youbike_immediate.json": [],
            "https://data.ntpc.gov.tw/api/datasets/010e5b15-3823-4b20-b401-b1cf000550c5/json?page=0&size=1000": [],
        }

        async def fetch(url):
            if url not in feeds:
                raise OSError("offline")
            return feeds[url]

        collector = DashboardCollector({}, fetch)
        combined = await collector()
        self.assertEqual([row["route_name"] for row in combined["buses"].data], ["307", "262"])
        self.assertEqual(combined["etas"].data, {("R1", "0", "1"): 100, ("R2", "0", "2"): 200})
        self.assertIsNone(combined["buses"].error)

        configured = await DashboardCollector({"R2": "853"}, fetch)()
        self.assertEqual([row["route_name"] for row in configured["buses"].data], ["307", "853"])

        del feeds[host + "ntpcbus/GetBusData.gz"]
        partial = await collector()
        self.assertEqual([row["route_name"] for row in partial["buses"].data], ["307"])
        self.assertIn("new_taipei", partial["buses"].error)

    async def test_uses_in_memory_cache_without_request_fetch_and_serves_replay(self):
        from backend.main import create_app

        calls = []

        async def collector():
            calls.append(1)
            return {"buses": FeedSample([bus_row()]), "etas": FeedSample({}),
                    "taipei": FeedSample(bikes()[:1]), "new_taipei": FeedSample(bikes()[1:])}

        replay = {"timestamp": BASE.isoformat(), "corridors": {"type": "FeatureCollection", "features": [CORRIDOR]},
                  "youbike": {"type": "FeatureCollection", "features": bikes()}}
        app = create_app(collector=collector, clock=lambda: BASE, corridors=[CORRIDOR],
                         patterns=[PATTERN], candidates=[CANDIDATE], replay_snapshots=[replay])
        self.assertEqual(app.state.interval_seconds, 45)
        await app.state.refresh_once()
        paths = [
            ("/api/live", "", 200), ("/api/live", "", 200), ("/api/replay-catalog", "", 200),
            ("/api/replay", "timestamp=2026-12-04T07%3A30%3A00%2B08%3A00", 200),
            ("/api/replay", "timestamp=not-a-timestamp", 422),
            ("/api/bailout-advice", "route=307&direction=0&current_stop=start&mrt_station=unused", 200),
        ]
        for path, query, status in paths:
            with self.subTest(path=path, query=query):
                actual, data = await get_json(app, path, query)
                self.assertEqual(actual, status)
                if path == "/api/live":
                    self.assertEqual(len(data["youbike"]["features"]), 2)
                if path == "/api/replay" and actual == 200:
                    self.assertEqual(data["timestamp"], BASE.isoformat())
                if path == "/api/bailout-advice":
                    self.assertEqual(data["status"], "missing_data")
        self.assertEqual(calls, [1])

    async def test_failed_feed_retains_display_but_expires_for_advice(self):
        from backend.main import create_app

        clock = [BASE]
        payload = [{"buses": FeedSample([bus_row()]), "etas": FeedSample({}),
                    "taipei": FeedSample(bikes()[:1]), "new_taipei": FeedSample(bikes()[1:])},
                   {"taipei": FeedSample(error="offline")}]

        async def collect():
            return payload.pop(0)

        app = create_app(collector=collect, clock=lambda: clock[0], corridors=[CORRIDOR],
                         patterns=[PATTERN], candidates=[CANDIDATE], replay_snapshots=[])
        await app.state.refresh_once()
        clock[0] += timedelta(seconds=45)
        await app.state.refresh_once()
        _, live = await get_json(app, "/api/live", "")
        self.assertTrue(live["source_status"]["taipei"]["stale"])
        self.assertEqual(len(live["youbike"]["features"]), 2)
        self.assertFalse(next(f for f in live["youbike"]["features"]
                             if f["properties"]["city"] == "taipei")["properties"]["fresh"])


async def get_json(app, path, query):
    scope = {"type": "http", "http_version": "1.1", "method": "GET", "path": path,
             "raw_path": path.encode(), "root_path": "", "scheme": "http", "query_string": query.encode(),
             "headers": [], "client": ("127.0.0.1", 1234), "server": ("127.0.0.1", 8000)}
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await asyncio.wait_for(app(scope, receive, send), timeout=2)
    return messages[0]["status"], json.loads(b"".join(m.get("body", b"") for m in messages[1:]))
