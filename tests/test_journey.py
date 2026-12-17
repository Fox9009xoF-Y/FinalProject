import unittest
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


if __name__ == "__main__":
    unittest.main()
