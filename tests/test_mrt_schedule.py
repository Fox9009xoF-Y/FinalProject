import unittest
from datetime import datetime
from pathlib import Path

from test_dashboard import get_json


DATA = Path(__file__).resolve().parents[1] / "捷運資料"


class MrtScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def test_dashboard_uses_json_train_times_in_both_directions(self):
        from backend.main import create_app

        app = create_app(offline=True, clock=lambda: datetime.fromisoformat("2026-12-14T06:00:30+08:00"))
        status, result = await get_json(app, "/api/mrt-schedule", "")
        self.assertEqual(status, 200)
        self.assertTrue(all(value != "unavailable" for value in result["lines"].values()))
        pairs = {(row["line_id"], row["terminal"], row["label"]) for row in result["trains"]}
        self.assertIn(("BL", "南港展覽館", "班表估算位置｜頂埔站 → 永寧站"), pairs)
        self.assertIn(("BL", "頂埔", "班表估算位置｜南港展覽館站 → 南港站"), pairs)
        self.assertIn(("Y", "新北產業園區", "班表估算位置｜大坪林站 → 十四張站"), pairs)
        self.assertIn(("Y", "大坪林", "班表估算位置｜新北產業園區站 → 幸福站"), pairs)
        self.assertTrue(any(row["line_id"] == "BR" and "班距推算" in row["label"] for row in result["trains"]))
        shuttle = next(row for row in result["trains"] if row["terminal"] == "新北投")
        self.assertEqual([(motion["start"], motion["end"]) for motion in shuttle["motion"]], [(21600, 21757)])

    async def test_json_holiday_and_cross_midnight(self):
        from backend.main import create_app

        for iso, date, day_type, red_table in [
            ("2026-12-19T00:08:00+08:00", "2026-12-18", "weekday", "weekday"),
            ("2026-12-19T10:00:00+08:00", "2026-12-19", "holiday", "saturday"),
            ("2026-12-25T10:00:00+08:00", "2026-12-25", "holiday", "sunday"),
        ]:
            with self.subTest(iso=iso):
                app = create_app(offline=True, clock=lambda: datetime.fromisoformat(iso))
                status, result = await get_json(app, "/api/mrt-schedule", "")
                self.assertEqual(status, 200)
                self.assertEqual((result["service_date"], result["day_type"], result["lines"]["R"]),
                                 (date, day_type, red_table))
                self.assertTrue(result["trains"])

    def test_all_available_lines_pick_only_supported_directions_and_day_types(self):
        from backend.mrt_schedule import load_mrt_schedule

        schedule = load_mrt_schedule(DATA)
        saturday = schedule.snapshot(datetime.fromisoformat("2026-12-12T10:00:00+08:00"))
        sunday = schedule.snapshot(datetime.fromisoformat("2026-12-13T10:00:00+08:00"))
        weekday = schedule.snapshot(datetime.fromisoformat("2026-12-14T10:00:00+08:00"))
        self.assertEqual(saturday["lines"]["R"], "saturday")
        self.assertEqual(sunday["lines"]["R"], "sunday")
        self.assertEqual(weekday["lines"]["R"], "weekday")
        self.assertEqual({k for k, state in sunday["lines"].items() if state == "unavailable"}, {"BR", "Y"})
        self.assertEqual({row["line_id"] for row in weekday["trains"]}, {"BL", "G", "O", "R"})
        terminals = {code: {row["terminal"] for row in weekday["trains"] if row["line_id"] == code}
                     for code in ("BL", "G", "O", "R")}
        self.assertTrue(terminals["O"] <= {"南勢角"})
        self.assertTrue(terminals["G"] <= {"新店", "台電大樓", "小碧潭"})
        self.assertTrue(terminals["R"] <= {"廣慈/奉天宮", "大安", "新北投"})
        self.assertTrue(terminals["BL"] <= {"頂埔", "亞東醫院"})

    async def test_local_endpoint_includes_station_coordinates_and_motion_boundaries(self):
        from backend.main import create_app

        # 固定在班表可同時觀察到站間行駛與雙連站停靠的秒數。
        app = create_app(offline=True, clock=lambda: datetime.fromisoformat("2026-12-14T10:00:30+08:00"))
        status, result = await get_json(app, "/api/mrt-schedule", "")
        self.assertEqual(status, 200)
        self.assertEqual(result["elapsed"], 36030)
        motions = [motion for row in result["trains"] for motion in row["motion"]]
        self.assertTrue(any(motion["from"] != motion["to"] for motion in motions))
        self.assertTrue(any(motion["from"] == motion["to"] for motion in motions))
        self.assertTrue(all(motion["start"] < motion["end"] and len(motion["from"]) == 2 for motion in motions))
