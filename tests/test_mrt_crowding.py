import unittest
from datetime import timedelta

from test_dashboard import get_json
from test_mrt_webcorner import BASE, rendered


class MetroCrowdingTests(unittest.IsolatedAsyncioTestCase):
    async def test_station_report_repeats_and_expires_without_changing_trains(self):
        from backend.main import create_app

        now = BASE
        rows = {f"BL{i:02d}": [[], []] for i in range(1, 24)}
        rows["BL22"] = [[1, 1, 2, 2, 1, 1], [1, 1, 1, 1, 1, 1]]

        async def metro():
            return rendered()

        async def crowd():
            return rows

        app = create_app(offline=True, clock=lambda: now, metro_collector=metro, crowd_collector=crowd)
        await app.state.refresh_metro_once()
        _, initial = await get_json(app, "/api/mrt-schedule", "")
        await app.state.refresh_crowd_once()
        _, report = await get_json(app, "/api/mrt-crowd-stations", "")
        self.assertIsNone(report["source_at"])
        self.assertEqual([(r["code"], r["observed_at"]) for r in report["stations"]], [("BL22", BASE.isoformat())])
        _, after = await get_json(app, "/api/mrt-schedule", "")
        self.assertEqual(initial, after)
        self.assertEqual([t["position_kind"] for t in after["trains"] if t["line_id"] == "BL"], ["station"])

        now += timedelta(seconds=60)
        await app.state.refresh_crowd_once()
        _, report = await get_json(app, "/api/mrt-crowd-stations", "")
        self.assertEqual(report["stations"][0]["observed_at"], BASE.isoformat())
        now += timedelta(seconds=61)
        await app.state.refresh_crowd_once()
        _, report = await get_json(app, "/api/mrt-crowd-stations", "")
        self.assertEqual((report["status"], report["stations"]), ("stale", []))
        _, fallback = await get_json(app, "/api/mrt-schedule", "")
        self.assertTrue(all("motion" in t for t in fallback["trains"] if t["line_id"] == "BL"))

        rows["BL22"] = [[2, 1, 2, 2, 1, 1], []]
        await app.state.refresh_crowd_once()
        _, report = await get_json(app, "/api/mrt-crowd-stations", "")
        self.assertEqual(report["stations"][0]["observed_at"], now.isoformat())

    async def test_missing_station_rows_are_not_treated_as_empty(self):
        from backend.main import create_app

        async def crowd():
            return {"BL22": [[], []]}

        app = create_app(offline=True, clock=lambda: BASE, crowd_collector=crowd)
        self.assertFalse(await app.state.refresh_crowd_once())
        _, report = await get_json(app, "/api/mrt-crowd-stations", "")
        self.assertEqual((report["status"], report["stations"]), ("error", []))
