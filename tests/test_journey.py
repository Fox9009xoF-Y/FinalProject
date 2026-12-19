import unittest
import httpx
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class JourneyPlannerTests(unittest.TestCase):
    def test_metro_route_includes_access_walk_wait_and_arrival_time(self):
        from backend.journey import plan_journey

        now = datetime(2026, 12, 17, 10, 0, tzinfo=timezone(timedelta(hours=8)))
        stations = [
            {"type": "Feature", "id": "BL01", "geometry": {"type": "Point", "coordinates": [121, 25]},
             "properties": {"name": "頂埔", "codes": "BL01"}},
            {"type": "Feature", "id": "BL02", "geometry": {"type": "Point", "coordinates": [121.02, 25]},
             "properties": {"name": "永寧", "codes": "BL02"}},
        ]
        routes = [{"type": "Feature", "id": "BL",
                   "geometry": {"type": "MultiLineString", "coordinates": [[[121, 25], [121.01, 25], [121.02, 25]]]},
                   "properties": {"name": "板南線", "color": "#529fff"}}]

        result = plan_journey(
            [120.999, 25], [121.021, 25], available_in_minutes=5, now=now,
            mrt_map={"mrt_stations": {"features": stations}, "mrt_routes": {"features": routes}},
            station_sequences={"BL": ["BL01", "BL02"]},
            segment_times={("BL", "頂埔", "永寧"): 60}, bus_stops={"features": []},
            bike_stations={"features": []}, bus_routes={"features": []},
        )

        self.assertEqual(result["status"], "ok")
        self.assertGreater(result["total_seconds"], 300)
        self.assertEqual(result["available_in_minutes"], 5)
        self.assertEqual(result["arrival_at"], (now + timedelta(minutes=5, seconds=result["total_seconds"])).isoformat())
        self.assertIn("mrt", [step["mode"] for step in result["steps"]])
        self.assertTrue(any(step["mode"] == "walk" for step in result["steps"]))
        self.assertTrue(any(step["transfer_seconds"] > 0 for step in result["steps"]))
        self.assertTrue(result["geometry"]["features"])

    def test_bus_route_uses_live_arrival_and_marks_speed_estimate(self):
        from backend.journey import plan_journey

        stop_features = [
            {"type": "Feature", "id": f"taipei:{stop}",
             "geometry": {"type": "Point", "coordinates": [lon, 25]},
             "properties": {"name": stop, "arrivals": [{"route_name": "307區", "direction": "0",
                                                               "eta_seconds": 90}]}}
            for stop, lon in (("A", 121.001), ("B", 121.009))
        ]
        route = {"type": "Feature", "properties": {"City": "台北市", "RouteName": "307",
                    "SubRoute": "307區間車", "Direction": 0},
                 "geometry": {"type": "LineString", "coordinates": [[121, 25], [121.01, 25]]}}
        result = plan_journey([121.001, 25], [121.009, 25], available_in_minutes=0,
            now=datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc), mrt_map={}, station_sequences={},
            segment_times={}, bus_stops={"features": stop_features}, bike_stations={"features": []},
            bus_routes={"features": [route]})

        bus_steps = [step for step in result["steps"] if step["mode"] == "bus"]
        self.assertTrue(bus_steps)
        self.assertEqual(bus_steps[0]["transfer_seconds"], 90)
        self.assertTrue(bus_steps[0]["estimated"])
        self.assertIn("即時到站", bus_steps[0]["transfer_label"])

        delayed = plan_journey([121.001, 25], [121.009, 25], available_in_minutes=2,
            now=datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc), mrt_map={}, station_sequences={},
            segment_times={}, bus_stops={"features": stop_features}, bike_stations={"features": []},
            bus_routes={"features": [route]})
        delayed_bus = next(step for step in delayed["steps"] if step["mode"] == "bus")
        self.assertEqual(delayed_bus["transfer_seconds"], 300)
        self.assertIn("平均候車", delayed_bus["transfer_label"])

    def test_bicycle_prefers_local_road_router_and_uses_its_geometry(self):
        from backend.journey import plan_journey

        stations = [
            {"type": "Feature", "id": "taipei:A", "geometry": {"type": "Point", "coordinates": [121.001, 25]},
             "properties": {"name": "借車站", "available_rent": 5, "available_return": 0,
                            "active": True, "fresh": True}},
            {"type": "Feature", "id": "taipei:B", "geometry": {"type": "Point", "coordinates": [121.009, 25]},
             "properties": {"name": "還車站", "available_rent": 0, "available_return": 5,
                            "active": True, "fresh": True}},
        ]
        calls = []
        def router(origin, destination):
            calls.append((origin, destination))
            return {"status": "ok", "duration_seconds": 40, "polyline": "??"}

        result = plan_journey([121, 25], [121.01, 25], available_in_minutes=0,
            now=datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc), mrt_map={}, station_sequences={},
            segment_times={}, bus_stops={"features": []}, bike_stations={"features": stations},
            bus_routes={"features": []}, bike_router=router)

        bike_steps = [step for step in result["steps"] if step["mode"] == "bike"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(bike_steps), 1)
        self.assertFalse(bike_steps[0]["estimated"])
        self.assertEqual(bike_steps[0]["seconds"], 40)

        def unavailable_router(*_):
            raise RuntimeError("Valhalla 無法連線")

        fallback = plan_journey([121, 25], [121.01, 25], available_in_minutes=0,
            now=datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc), mrt_map={}, station_sequences={},
            segment_times={}, bus_stops={"features": []}, bike_stations={"features": stations},
            bus_routes={"features": []}, bike_router=unavailable_router)
        fallback_bike, = [step for step in fallback["steps"] if step["mode"] == "bike"]
        self.assertTrue(fallback_bike["estimated"])
        self.assertIn("道路速度估算", fallback_bike["label"])


class JourneyApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_returns_metro_geometry_and_estimated_arrival(self):
        from backend.main import create_app

        app = create_app(offline=True, clock=lambda: datetime(2026, 12, 17, 10, 0,
                                                              tzinfo=timezone(timedelta(hours=8))))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            map_response = await client.get("/api/mrt-map")
            stations = map_response.json()["mrt_stations"]["features"]
            by_code = {code: feature for feature in stations
                       for code in feature["properties"]["codes"].split("、")}
            with TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "bus_routes.geojson").write_text(json.dumps({"features": []}), encoding="utf-8")
                with patch("backend.main.ROOT", root):
                    response = await client.post("/api/journey", json={
                        "origin": by_code["BL01"]["geometry"]["coordinates"],
                        "destination": by_code["BL02"]["geometry"]["coordinates"],
                        "available_in_minutes": 7, "origin_label": "頂埔站", "destination_label": "永寧站",
                    })

        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["origin_label"], "頂埔站")
        self.assertEqual(result["destination_label"], "永寧站")
        self.assertGreater(result["total_seconds"], 240)
        self.assertTrue(result["geometry"]["features"])

    async def test_rejects_coordinates_outside_wgs84(self):
        from backend.main import create_app

        app = create_app(offline=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/journey", json={
                "origin": [200, 25], "destination": [121.5, 25.05], "available_in_minutes": 10,
            })

        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
