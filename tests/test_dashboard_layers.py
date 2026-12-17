from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend.fetcher import BUS_HOST, BUS_NETWORKS, DashboardCollector, map_vehicles
from test_dashboard import BASE, bus_row, get_json


class BusRouteLabelTests(unittest.TestCase):
    def test_zero_or_missing_route_keeps_vehicle_and_displays_status(self):
        base = bus_row()
        del base["RouteID"]
        routes = ({}, {"RouteID": None}, {"RouteID": ""}, {"RouteID": " "},
                  {"RouteID": 0}, {"RouteID": "0"}, {"RouteID": "158019"}, {"RouteID": "12345"})
        rows = [{**base, **route, "BusID": f"test-{i}"} for i, route in enumerate(routes)]
        features = map_vehicles(rows, {"0": "錯誤對照", "158019": "F521"}, "new_taipei")

        self.assertEqual([feature["id"] for feature in features],
                         [f"new_taipei:test-{i}" for i in range(len(routes))])
        self.assertEqual([feature["properties"]["route_name"] for feature in features],
                         ["公車調度中或離線"] * 6 + ["F521", "12345"])


class DashboardLayersTests(unittest.IsolatedAsyncioTestCase):
    async def test_bus_routes_geojson_is_served_alongside_metro_map(self):
        from backend.main import create_app

        app = create_app(offline=True)
        fixture = {"type": "FeatureCollection", "features": [
            {"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[121.50, 25.04], [121.51, 25.05]]},
             "properties": {"RouteName": "234", "Direction": 0, "City": "台北市"}},
        ]}
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "bus_routes.geojson").write_text(json.dumps(fixture), encoding="utf-8")
            with patch("backend.main.ROOT", root):
                status, routes = await get_json(app, "/bus_routes.geojson", "")
        self.assertEqual((status, routes), (200, fixture))
        status, layers = await get_json(app, "/api/mrt-map", "")
        self.assertEqual(status, 200)
        self.assertTrue(layers["mrt_stations"]["features"])

    async def test_first_snapshot_is_ready_when_server_starts(self):
        from backend.fetcher import FeedSample
        from backend.main import create_app

        async def collect():
            return {"taipei": FeedSample([])}

        app = create_app(collector=collect, clock=lambda: BASE, corridors=[],
                         patterns=[], candidates=[], replay_snapshots=[])
        async with app.router.lifespan_context(app):
            _, snapshot = await get_json(app, "/api/live", "")
            self.assertEqual(snapshot["timestamp"], BASE.isoformat())

    async def test_live_api_uses_shared_feeds_and_stop_directions(self):
        from backend.main import create_app

        requests = []
        now = [BASE]
        fail_eta = False

        async def fetch(url):
            requests.append(url)
            if not any(url.startswith(BUS_HOST + prefix) for prefix in BUS_NETWORKS.values()):
                return []
            name = url.rsplit("/", 1)[-1]
            if name == "GetRoute.gz":
                return [{"Id": "R1", "nameZh": "307", "pathAttributeId": "R1A", "pathAttributeName": "307區"},
                        {"Id": "X", "nameZh": "藍1"}]
            if name == "GetBusData.gz":
                heading = "360" if "ntpcbus" in url else "043"
                return [{**bus_row(), "RouteID": "R1A", "Azimuth": heading},
                        {**bus_row(), "BusID": "OTHER", "RouteID": "X", "Azimuth": "-1"}]
            if name == "GetStop.gz":
                return [{"Id": i, "routeId": route, "goBack": direction, "stopLocationId": "P",
                         "nameZh": "同站牌", "longitude": "121.5", "latitude": "25.05"}
                        for i, route, direction in ((1, "R1", "0"), (2, "R1", "1"), (3, "X", "0"))]
            if fail_eta and "ntpcbus" in url:
                raise OSError("offline")
            return [{"RouteID": "R1", "StopID": i, "GoBack": direction, "EstimateTime": seconds}
                    for i, direction, seconds in ((1, "0", 120), (1, "0", 60), (2, "2", -1))]

        app = create_app(collector=DashboardCollector({}, fetch), clock=lambda: now[0], corridors=[],
                         patterns=[], candidates=[], replay_snapshots=[])
        await app.state.refresh_once()
        _, snapshot = await get_json(app, "/api/live", "")
        vehicles = snapshot["bus_vehicles"]["features"]
        self.assertEqual(len(vehicles), 4)
        self.assertEqual({item["properties"]["route_name"] for item in vehicles}, {"307區", "藍1"})
        self.assertEqual({item["properties"]["RouteName"] for item in vehicles}, {"307", "藍1"})
        self.assertEqual({item["properties"]["city"] for item in vehicles}, {"台北市", "新北市"})
        self.assertEqual({(item["properties"]["route_id"], item["properties"]["RouteName"]) for item in vehicles},
                         {("R1A", "307"), ("X", "藍1")})
        self.assertEqual(vehicles[0]["properties"]["located_at"], BASE.isoformat())
        self.assertEqual({(item["id"].split(":")[0], item["properties"]["route_name"]):
                          item["properties"].get("heading") for item in vehicles},
                         {("taipei", "307區"): 43, ("new_taipei", "307區"): 0,
                          ("taipei", "藍1"): None, ("new_taipei", "藍1"): None})
        stops = snapshot["bus_stops"]["features"]
        self.assertEqual({item["id"] for item in stops}, {"taipei:P", "new_taipei:P"})
        self.assertEqual(stops[0]["properties"]["arrivals"], [
            {"route_name": "307", "direction": "0", "eta_seconds": 60, "status": None},
            {"route_name": "307", "direction": "1", "eta_seconds": None, "status": -1},
            {"route_name": "藍1", "direction": "0", "eta_seconds": None, "status": None},
        ])

        now[0] += timedelta(seconds=45)
        fail_eta = True
        await app.state.refresh_once()
        _, snapshot = await get_json(app, "/api/live", "")
        stops = {item["id"]: item["properties"]["arrivals"] for item in snapshot["bus_stops"]["features"]}
        self.assertEqual(stops["taipei:P"][0]["eta_seconds"], 60)
        self.assertIsNone(stops["new_taipei:P"][0]["eta_seconds"])
        for prefix in BUS_NETWORKS.values():
            for name, count in (("GetStop.gz", 1), ("GetRoute.gz", 1),
                                ("GetBusData.gz", 2), ("GetEstimateTime.gz", 2)):
                self.assertEqual(requests.count(BUS_HOST + prefix + name), count)
