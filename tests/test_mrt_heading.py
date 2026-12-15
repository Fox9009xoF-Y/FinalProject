import unittest
from datetime import timedelta

from test_dashboard import get_json
from test_mrt_openfun import NOW, stalled
from test_mrt_webcorner import rendered


class MetroHeadingTests(unittest.IsolatedAsyncioTestCase):
    def test_bearing_follows_geographic_direction(self):
        from backend.mrt_map import segment_heading

        self.assertAlmostEqual(segment_heading([121, 25], [121, 26]), 0)
        self.assertAlmostEqual(segment_heading([121, 26], [121, 25]), 180)
        self.assertAlmostEqual(segment_heading([121, 0], [122, 0]), 90)
        self.assertAlmostEqual(segment_heading([122, 0], [121, 0]), 270)
        self.assertIsNone(segment_heading([121, 25], [121, 25]))

    async def test_arrivals_webcorner_and_timetable_supply_headings(self):
        from backend.main import create_app
        from backend.mrt_map import segment_heading

        now = NOW
        samples = iter([rendered(now, slot=3), rendered(now + timedelta(seconds=30), slot=4)])

        async def webcorner():
            return next(samples)

        async def arrival():
            return stalled()

        app = create_app(offline=True, clock=lambda: now, arrival_collector=arrival, metro_collector=webcorner)
        _, layers = await get_json(app, "/api/mrt-map", "")
        coords = {code: f["geometry"]["coordinates"] for f in layers["mrt_stations"]["features"]
                  for code in f["properties"]["codes"].split("、")}

        await app.state.refresh_metro_once()
        _, result = await get_json(app, "/api/mrt-schedule", "")
        web_train, = [t for t in result["trains"] if t["line_id"] == "BL"]
        self.assertEqual(web_train["heading"], segment_heading(coords["BL22"], coords["BL21"]))
        motion = [w for t in result["trains"] if t["line_id"] != "BL" for w in t["motion"]]
        self.assertTrue(any(w["from"] == w["to"] and w.get("heading") is not None for w in motion))
        self.assertTrue(all(w["heading"] == segment_heading(w["from"], w["to"])
                            for w in motion if w["from"] != w["to"]))

        now += timedelta(seconds=30)
        await app.state.refresh_metro_once()
        _, result = await get_json(app, "/api/mrt-schedule", "")
        web_train, = [t for t in result["trains"] if t["line_id"] == "BL"]
        self.assertEqual(web_train["position_kind"], "segment")
        self.assertEqual(web_train["heading"], segment_heading(coords["BL22"], coords["BL21"]))

        await app.state.refresh_arrivals_once()
        _, result = await get_json(app, "/api/mrt-schedule", "")
        live, = [t for t in result["trains"] if t["line_id"] == "BL"]
        self.assertEqual(live["source"], "openfun")
        self.assertEqual(live["heading"], segment_heading(coords["BL08"], coords["BL07"]))
