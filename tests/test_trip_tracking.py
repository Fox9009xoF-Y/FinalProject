import unittest
from datetime import datetime, timezone
from backend.trip import services, plan
from backend.trip_shapes import render_routes


class RideTracking(unittest.TestCase):
    def test_bus_route_identity_and_segment_times(self):
        points = [(121.5, 25), (121.51, 25), (121.52, 25)]
        stops = [{"id": f"taipei:{i}", "geometry": {"coordinates": p},
                  "properties": {"name": str(i), "arrivals": [
                      dict(route_id="52", direction="0", route_name="1", sequence=i, eta_seconds=20+i*300)]}}
                 for i,p in enumerate(points)]
        inputs = services({"bus_stops":{"features":stops}, "youbike":{"features":[]},
                           "source_status":{"bus_stops":{"updated_at":None,"stale":False}}},
                          None, {}, datetime.now(timezone.utc))
        route = plan(points[0], points[2], *inputs)
        render_routes([route], {}, {})
        a,b = route["legs"]
        self.assertEqual(a["route_id"], "52")
        self.assertEqual(a["city"], "taipei")
        self.assertEqual(a["direction"], "0")
        self.assertEqual(a["depart"], 20)
        self.assertEqual(b["depart"], a["end"])
        self.assertEqual(b["board"], points[1])
        self.assertEqual(a["ride_id"], b["ride_id"])

