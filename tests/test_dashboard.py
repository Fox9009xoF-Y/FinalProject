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
        history.ingest(normalize_buses(packed([bus_row()]), {"R1": "307"}), {}, BASE)
        history.ingest(normalize_buses(packed([bus_row()]), {"R1": "307"}), {}, BASE + timedelta(seconds=45))
        props = history.geojson(BASE + timedelta(seconds=45))["features"][0]["properties"]
        self.assertEqual(props["avg_speed"], 8)
        self.assertEqual(props["sample_count"], 1)
        self.assertTrue(props["congested"])
        self.assertIsNone(history.geojson(BASE + timedelta(seconds=181))["features"][0]["properties"]["avg_speed"])
        for offset, expected in [(225, False), (270, False), (315, True)]:
            at = BASE + timedelta(seconds=offset)
            history.ingest([bus_row(at, 21)], normalize_etas(eta), at)
            props = history.geojson(at)["features"][0]["properties"]
            self.assertEqual(props["congested"], expected)
        at = BASE + timedelta(seconds=360)
        history.ingest([bus_row(at, 21)], {("R1", "0", "destination"): 500}, at)
        self.assertFalse(history.geojson(at)["features"][0]["properties"]["congested"])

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
