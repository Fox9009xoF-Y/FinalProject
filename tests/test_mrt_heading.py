import unittest

from test_dashboard import get_json
from test_mrt_openfun import NOW, stalled


class MetroHeadingTests(unittest.IsolatedAsyncioTestCase):
    def test_bearing_follows_geographic_direction(self):
        from backend.mrt_map import segment_heading

        self.assertAlmostEqual(segment_heading([121, 25], [121, 26]), 0)
        self.assertAlmostEqual(segment_heading([121, 26], [121, 25]), 180)
        self.assertAlmostEqual(segment_heading([121, 0], [122, 0]), 90)
        self.assertAlmostEqual(segment_heading([122, 0], [121, 0]), 270)
        self.assertIsNone(segment_heading([121, 25], [121, 25]))

    async def test_arrivals_and_timetable_supply_headings(self):
        from backend.main import create_app
        from backend.mrt_map import segment_heading

        now = NOW
        async def arrival():
            return stalled()

        app = create_app(offline=True, clock=lambda: now, arrival_collector=arrival)
        _, layers = await get_json(app, "/api/mrt-map", "")
        coords = {code: f["geometry"]["coordinates"] for f in layers["mrt_stations"]["features"]
                  for code in f["properties"]["codes"].split("、")}

        _, result = await get_json(app, "/api/mrt-schedule", "")
        self.assertTrue(any(t["line_id"] == "BL" for t in result["trains"]))
        motion = [w for t in result["trains"] for w in t["motion"]]
        self.assertTrue(any(w["from"] == w["to"] and w.get("heading") is not None for w in motion))
        self.assertTrue(all(w["heading"] == segment_heading(w["from"], w["to"])
                            for w in motion if w["from"] != w["to"]))

        await app.state.refresh_arrivals_once()
        _, result = await get_json(app, "/api/mrt-schedule", "")
        live, = [t for t in result["trains"] if t["line_id"] == "BL"]
        self.assertEqual(live["source"], "openfun")
        self.assertEqual(live["heading"], segment_heading(coords["BL08"], coords["BL07"]))
