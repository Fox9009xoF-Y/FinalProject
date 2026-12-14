import unittest
from datetime import datetime
from pathlib import Path

from test_dashboard import BASE, get_json


ROOT = Path(__file__).resolve().parents[1]


class BlScheduleTests(unittest.IsolatedAsyncioTestCase):
    def test_unique_departures_and_stop_boundaries(self):
        from backend.bl_schedule import match_trips

        stations = ("甲", "乙", "丙")
        timing = {("甲", "乙"): (100, 0), ("乙", "丙"): (115, 20)}
        (trip,) = match_trips(stations, {"甲": [36000], "乙": [36120]}, timing)
        self.assertEqual([(w.start, w.end, w.label) for w in trip], [
            (36000, 36100, "班表估算位置｜甲站 → 乙站"),
            (36100, 36120, "班表估算｜停靠乙站"),
            (36120, 36235, "班表估算位置｜乙站 → 丙站"),
        ])
        self.assertEqual(match_trips(stations, {"甲": [36000], "乙": [36120, 36120]}, timing), [])
        self.assertEqual(match_trips(stations, {"甲": [36000], "乙": [36120], "丙": []},
                                       {("乙", "甲"): (100, 0), ("丙", "乙"): (115, 20)}), [])
        self.assertEqual(match_trips(stations, {"甲": [36000, 36030], "乙": [36120]},
                                       {("甲", "乙"): (125, 0), ("乙", "丙"): (115, 20)}), [])

    def test_real_schedule_uses_taipei_calendar_and_continues_across_midnight(self):
        from backend.bl_schedule import load_bl_schedule

        schedule = load_bl_schedule(ROOT / "捷運資料")
        for iso, date, day, terminals in [
            ("2026-12-09T23:04:00+00:00", "2026-12-10", "weekday", {"頂埔", "亞東醫院"}),
            ("2026-12-12T10:00:00+08:00", "2026-12-12", "holiday", {"頂埔", "亞東醫院"}),
            ("2026-12-12T00:08:00+08:00", "2026-12-11", "weekday", {"頂埔"}),
        ]:
            with self.subTest(iso=iso):
                result = schedule.snapshot(datetime.fromisoformat(iso))
                self.assertEqual((result["service_date"], result["day_type"]), (date, day))
                self.assertTrue(result["trains"])
                self.assertTrue({row["terminal"] for row in result["trains"]} <= terminals)
                self.assertEqual({row["direction"] for row in result["trains"]}, {"1"})
        for iso in ("2026-12-12T03:30:00+08:00", "2026-12-12T05:59:59+08:00"):
            self.assertEqual(schedule.snapshot(datetime.fromisoformat(iso))["trains"], [])
        for iso in ("2026-08-28T10:00:00+08:00", "2026-12-25T10:00:00+08:00", "2027-01-03T10:00:00+08:00"):
            result = schedule.snapshot(datetime.fromisoformat(iso))
            self.assertEqual((result["status"], result["trains"]), ("unavailable", []))

    async def test_dashboard_exposes_estimates_separately_from_live_data(self):
        from backend.main import create_app

        app = create_app(offline=True, clock=lambda: datetime.fromisoformat("2026-12-12T10:00:00+08:00"))
        status, result = await get_json(app, "/api/mrt-schedule", "")
        self.assertEqual(status, 200)
        self.assertTrue(result["trains"])
        self.assertTrue(all(row["label"].startswith("班表估算") for row in result["trains"]))
        _, live = await get_json(create_app(offline=True, clock=lambda: BASE), "/api/live", "")
        self.assertNotIn("trains", live)
