import unittest
from datetime import datetime, timedelta

from test_dashboard import get_json


BASE = datetime.fromisoformat("2026-12-14T10:00:00+08:00")


def rendered(stamp=BASE, *, slot=3, empty=False, broken=False):
    return {
        "stamp": stamp.strftime("更新日期時間：%Y/%m/%d 上午 %I:%M:%S"),
        "stations": [f"BL{i:02d}" for i in range(23, 0, -1)],
        "slots": [f"Ypointbox{i}" for i in range(1, 46)],
        "complete": not broken,
        "trains": [] if empty else [{"slot": slot, "arrow": "下行箭頭", "destination": "BL-頂埔站"}],
    }


class WebCornerTests(unittest.IsolatedAsyncioTestCase):
    def test_poll_interval_allows_source_timestamp_lag(self):
        from backend.mrt_webcorner import MAX_AGE, POLL_SECONDS

        self.assertEqual(POLL_SECONDS, 60)
        self.assertEqual(MAX_AGE.total_seconds(), 90)

    def test_rendered_slot_and_timestamp_validation(self):
        from backend.mrt_webcorner import decode_bl

        stopped = decode_bl(rendered())
        self.assertEqual(stopped.updated_at, BASE)
        self.assertEqual(stopped.trains[0].stations, ("BL22",))
        self.assertEqual(decode_bl(rendered(slot=4)).trains[0].stations, ("BL22", "BL21"))
        self.assertEqual(decode_bl(rendered(empty=True)).trains, ())
        for bad in (rendered(empty=True, broken=True), rendered(slot=46), {**rendered(), "stamp": ""}):
            with self.assertRaises(ValueError):
                decode_bl(bad)

    async def test_endpoint_holds_train_until_source_advances_and_then_falls_back(self):
        from backend.main import create_app

        now, responses = BASE, iter([rendered(), rendered(slot=4), rendered(BASE + timedelta(seconds=30), slot=4)])

        async def collect():
            return next(responses)

        app = create_app(offline=True, clock=lambda: now, metro_collector=collect)

        async def read():
            status, payload = await get_json(app, "/api/mrt-schedule", "")
            self.assertEqual(status, 200)
            self.assertTrue(any(train["line_id"] == "R" for train in payload["trains"]))
            return payload["webcorner"]["BL"], [t for t in payload["trains"] if t["line_id"] == "BL"]

        await app.state.refresh_metro_once()
        metadata, trains = await read()
        self.assertEqual(metadata["updated_at"], BASE.isoformat())
        self.assertEqual(len(trains), 1)
        self.assertEqual(trains[0]["position_kind"], "station")
        self.assertIn("南港", trains[0]["label"])
        station_position = trains[0]["coordinates"]

        now += timedelta(seconds=30)
        await app.state.refresh_metro_once()
        metadata, trains = await read()
        self.assertEqual(trains[0]["coordinates"], station_position)
        self.assertEqual(trains[0]["position_kind"], "station")

        await app.state.refresh_metro_once()
        metadata, trains = await read()
        self.assertEqual(trains[0]["position_kind"], "segment")
        self.assertIn("推估", trains[0]["label"])
        self.assertNotEqual(trains[0]["coordinates"], station_position)

        now += timedelta(seconds=75)
        metadata, trains = await read()
        self.assertEqual(metadata["status"], "fresh")
        self.assertEqual(trains[0]["position_kind"], "segment")

        now += timedelta(seconds=16)
        metadata, trains = await read()
        self.assertEqual(metadata["status"], "stale")
        self.assertTrue(trains)
        self.assertTrue(all("motion" in train for train in trains))

    async def test_healthy_empty_differs_from_failure(self):
        from backend.main import create_app

        responses = iter([rendered(empty=True), rendered(empty=True, broken=True)])

        async def collect():
            return next(responses)

        app = create_app(offline=True, clock=lambda: BASE, metro_collector=collect)
        await app.state.refresh_metro_once()
        _, payload = await get_json(app, "/api/mrt-schedule", "")
        self.assertEqual(payload["webcorner"]["BL"]["status"], "empty")
        self.assertFalse(any(t["line_id"] == "BL" for t in payload["trains"]))
        await app.state.refresh_metro_once()
        _, payload = await get_json(app, "/api/mrt-schedule", "")
        self.assertEqual(payload["webcorner"]["BL"]["status"], "error")
        self.assertTrue(any(t["line_id"] == "BL" for t in payload["trains"]))
