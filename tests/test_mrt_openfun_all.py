import unittest
from datetime import timedelta

from test_dashboard import get_json
from test_mrt_openfun import NOW, row, stalled


class AllMetroArrivalTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_openfun_lines_use_timetable_and_removed_sources_have_no_endpoint(self):
        from backend.main import create_app

        now = NOW
        red = row("台北車", "列車進站", "101", "淡水")
        replies = iter([[red, *stalled()], [red], []])

        async def collect():
            return next(replies)

        app = create_app(offline=True, clock=lambda: now, arrival_collector=collect)
        _, baseline = await get_json(app, "/api/mrt-schedule", "")
        lines = {train["line_id"] for train in baseline["trains"]}
        self.assertEqual(lines, {"BL", "BR", "R", "G", "O", "Y"})
        self.assertTrue(await app.state.refresh_arrivals_once())
        _, live = await get_json(app, "/api/mrt-schedule", "")
        self.assertEqual({train["line_id"] for train in live["trains"] if train.get("source") == "openfun"}, {"BL", "R"})
        self.assertTrue(await app.state.refresh_arrivals_once())
        _, partial = await get_json(app, "/api/mrt-schedule", "")
        self.assertEqual(partial["trains"], live["trains"])
        self.assertFalse(await app.state.refresh_arrivals_once())
        _, failed = await get_json(app, "/api/mrt-schedule", "")
        self.assertEqual(failed["trains"], baseline["trains"])
        self.assertNotIn("webcorner", failed)
        self.assertFalse(hasattr(app.state, "refresh_metro_once"))
        self.assertFalse(hasattr(app.state, "refresh_crowd_once"))
        code, _ = await get_json(app, "/api/mrt-crowd-stations", "")
        self.assertEqual(code, 404)

    async def test_single_poll_services_six_lines_and_distinguishes_transfers(self):
        from backend.main import create_app
        from backend.mrt_openfun import POLL_SECONDS

        calls = 0
        async def collect():
            nonlocal calls
            calls += 1
            return [
                row("板橋", "01:12", "201", "南港展覽館"),
                row("忠孝復興", "00:54", "", "南港展覽館"),
                row("麟光", "00:57", "", "動物園"),
                row("台北車", "列車進站", "101", "淡水"),
                row("北投", "01:10", "", "新北投"),
                row("古亭", "00:48", "301", "松山"),
                row("七張", "01:20", "", "小碧潭"),
                row("三重國小", "01:12", "401", "南勢角"),
                row("大橋頭", "02:50", "401", "南勢角"),
                row("台北橋", "00:38", "402", "南勢角"),
                row("大橋頭", "02:38", "402", "南勢角"),
                row("頭前庄", "02:16", "", "大坪林"),
            ]

        app = create_app(offline=True, clock=lambda: NOW, arrival_collector=collect)
        self.assertEqual(POLL_SECONDS, 30)
        self.assertTrue(await app.state.refresh_arrivals_once())
        _, result = await get_json(app, "/api/mrt-schedule", "")
        self.assertEqual(calls, 1)
        self.assertEqual(set(result["arrival"]), {"BR", "R", "G", "O", "BL", "Y"})
        for code in ("BL07", "BR06", "R10", "R22", "G09", "G03", "Y18"):
            self.assertIn(code, result["arrivals"])
        self.assertNotIn("BL15", result["arrivals"])
        self.assertNotIn("BR10", result["arrivals"])
        self.assertFalse(result["arrival"]["BR"]["map_active"])
        self.assertFalse(result["arrival"]["Y"]["map_active"])
        self.assertTrue(any(t["source"] == "openfun" and t["line_id"] == "R"
                            for t in result["trains"] if "source" in t))
        branch_trains = [t for t in result["trains"] if t.get("source") == "openfun" and t["line_id"] == "O"]
        self.assertEqual(len(branch_trains), 2)
        self.assertTrue(any("三和國中 → 三重國小" in t["label"] for t in branch_trains))
        self.assertTrue(any("菜寮 → 台北橋" in t["label"] for t in branch_trains))

        _, transfer = await get_json(app, "/api/mrt-transfer",
                                     "station=Y18&terminal=Y07&platform_seconds=60")
        self.assertEqual(transfer["source"], "openfun")
        self.assertEqual(transfer["wait_seconds"], 76)
        _, transfer = await get_json(app, "/api/mrt-transfer",
                                     "station=R22&terminal=R22A&platform_seconds=60")
        self.assertEqual(transfer["wait_seconds"], 10)
