import unittest
import httpx
from datetime import datetime, timezone, timedelta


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
             "properties": {"name": stop, "arrivals": [{"route_name": "307", "direction": "0",
                                                               "eta_seconds": 90}]}}
            for stop, lon in (("A", 121.001), ("B", 121.009))
        ]
        route = {"type": "Feature", "properties": {"City": "台北市", "RouteName": "307", "Direction": 0},
                 "geometry": {"type": "LineString", "coordinates": [[121, 25], [121.01, 25]]}}
        result = plan_journey([121, 25], [121.01, 25], available_in_minutes=0,
            now=datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc), mrt_map={}, station_sequences={},
            segment_times={}, bus_stops={"features": stop_features}, bike_stations={"features": []},
            bus_routes={"features": [route]})

        bus_steps = [step for step in result["steps"] if step["mode"] == "bus"]
        self.assertTrue(bus_steps)
        self.assertEqual(bus_steps[0]["transfer_seconds"], 90)
        self.assertTrue(bus_steps[0]["estimated"])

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


class JourneyApiTests(unittest.IsolatedAsyncioTestCase):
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
