import unittest
from backend.trip import plan, nearest


class TripTests(unittest.TestCase):
    def test_limits(self):
        points = [(str(i // 2), (121 + i / 1000, 25)) for i in range(30)]
        self.assertEqual(len(nearest(points, (121, 25), 10)), 10)

    def test_transfer(self):
        a, b, c = [(121 + i / 100, 25) for i in range(3)]
        rides = [(60, "公車 1", [("甲", a, 60), ("乙", b, 180)]),
                 (240, "公車 2", [("乙", b, 240), ("丙", c, 360)])]
        route = plan(a, c, [("甲", a)], [], [], rides)
        self.assertEqual(route["seconds"], 360)
        self.assertEqual([leg["mode"] for leg in route["legs"] if leg["mode"] != "步行"],
                         ["公車 1", "公車 2"])

    def test_bike(self):
        a, b = (121, 25), (121.02, 25)
        bikes = [("A", a, 1, 0), ("B", b, 0, 1)]
        self.assertIn("YouBike", [leg["mode"] for leg in plan(a, b, [], [], bikes, [])["legs"]])
        self.assertEqual(plan(a, b, [], [], [], [])["legs"][0]["mode"], "步行")

    def test_bus_platform_and_missed_departure(self):
        from datetime import datetime
        from backend.trip import services

        now = datetime.fromisoformat("2026-12-19T12:00:00+08:00")
        a, b, c = (121, 25), (121.0002, 25), (121.02, 25)
        status = {"updated_at": "2026-12-19T11:59:50+08:00", "stale": False}
        stops = []
        for seq, name, point in [(3, "乙", c), (1, "甲", a), (2, "甲", b)]:
            row = {"sequence": seq, "route_id": "1", "direction": "0", "route_name": "307",
                   "eta_seconds": None, "adjusted_eta_seconds": 60 if seq == 2 else None}
            stops.append({"id": f"city:{seq}", "geometry": {"coordinates": point},
                          "properties": {"name": name, "arrivals": [row]}})
        snapshot = {"source_status": {"bus_stops": status}, "bus_stops": {"features": stops},
                    "youbike": {"features": []}}
        result = plan(a, c, *services(snapshot, None, {}, now))
        self.assertEqual(result["legs"][1]["departure"], 50)
        self.assertEqual(result["legs"][1]["mode"], "公車 307")
        stops[-1]["properties"]["arrivals"][0]["adjusted_eta_seconds"] = 15
        self.assertEqual(len(plan(a, c, *services(snapshot, None, {}, now))["legs"]), 1)
