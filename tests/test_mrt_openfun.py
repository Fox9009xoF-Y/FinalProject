import unittest
from datetime import datetime, timedelta

from test_dashboard import get_json
from test_mrt_webcorner import rendered


NOW = datetime.fromisoformat("2026-12-14T10:00:00+08:00")


def row(station, countdown, train="205", terminal="亞東醫院", at=NOW):
    return {"TrainNumber": train, "StationName": station + "站",
            "DestinationName": terminal + "站", "CountDown": countdown,
            "NowDateTime": at.strftime("%Y-%m-%d %H:%M:%S")}


def stalled():
    return [row("新埔", "列車進站"), row("板橋", "02:17"), row("府中", "03:48"),
            row("板橋", "01:40", "", "頂埔"), row("板橋", "01:25", "", "大坪林")]


class OpenFunTests(unittest.IsolatedAsyncioTestCase):
    async def test_eastbound_animation_and_timetable_transfer_fallback(self):
        from backend.main import create_app

        async def collect():
            return [row("新埔", "00:45", "217", "南港展覽館"),
                    row("江子翠", "02:15", "217", "南港展覽館")]

        app = create_app(offline=True, clock=lambda: NOW, arrival_collector=collect)
        await app.state.refresh_arrivals_once()
        _, result = await get_json(app, "/api/mrt-schedule", "")
        eastbound, = [t for t in result["trains"] if t["line_id"] == "BL"]
        self.assertEqual(eastbound["direction"], "0")
        self.assertIn("板橋 → 新埔", eastbound["motion"][0]["label"])
        _, result = await get_json(app, "/api/mrt-transfer", "station=BL07&terminal=BL05&platform_seconds=60")
        self.assertEqual(result["source"], "timetable")
        self.assertGreaterEqual(result["wait_seconds"], 0)

    async def test_station_transfer_works_without_bus_route_or_walking_engine(self):
        from backend.main import create_app

        async def collect():
            return stalled()

        app = create_app(offline=True, clock=lambda: NOW, arrival_collector=collect, patterns=[])
        await app.state.refresh_arrivals_once()
        status, result = await get_json(app, "/api/mrt-transfer",
                                        "station=BL07&terminal=BL05&platform_seconds=60")
        self.assertEqual(status, 200)
        self.assertEqual(result["wait_seconds"], 77)
        self.assertEqual(result["platform_at"], (NOW + timedelta(seconds=60)).isoformat())
        status, _ = await get_json(app, "/api/mrt-transfer",
                                   "station=O18&terminal=BL05&platform_seconds=60")
        self.assertEqual(status, 422)

    def test_saved_encoding_and_transfer_wait(self):
        from backend.mrt_openfun import decode_arrivals, transfer_arrival

        legacy = {k: v.encode("utf-8").decode("latin1") for k, v in stalled()[1].items()}
        record, = decode_arrivals([legacy])
        self.assertEqual((record.station, record.terminal, record.eta), ("板橋", "亞東醫院", 137))
        records = decode_arrivals(stalled())
        result = transfer_arrival(records, NOW + timedelta(seconds=140), "板橋站", "亞東醫院站", NOW)
        self.assertEqual(result["status"], "too_soon")
        self.assertEqual(result["platform_margin_seconds"], -3)
        result = transfer_arrival(records, NOW + timedelta(seconds=60), "板橋", "亞東醫院", NOW)
        self.assertEqual(result["wait_seconds"], 77)

    async def test_openfun_priority_hold_repeat_depart_and_fallback(self):
        from backend.main import create_app

        now = NOW
        moving = [row("板橋", "00:50", at=NOW + timedelta(seconds=30)),
                  row("府中", "02:26", at=NOW + timedelta(seconds=30))]
        replies = iter([stalled(), [row("板橋", "00:40")], moving, []])

        async def arrival():
            return next(replies)

        async def webcorner():
            return rendered(now)

        app = create_app(offline=True, clock=lambda: now, arrival_collector=arrival, metro_collector=webcorner)

        async def read():
            status, payload = await get_json(app, "/api/mrt-schedule", "")
            self.assertEqual(status, 200)
            return payload, [t for t in payload["trains"] if t["line_id"] == "BL"]

        await app.state.refresh_metro_once()
        await app.state.refresh_arrivals_once()
        payload, trains = await read()
        self.assertEqual(payload["arrival"]["BL"]["status"], "fresh")
        self.assertEqual(len(trains), 1)
        self.assertEqual(trains[0]["position_kind"], "station")
        self.assertIn("新埔", trains[0]["label"])
        self.assertEqual({r["terminal"] for r in payload["arrivals"]["BL07"]}, {"亞東醫院", "頂埔"})
        now += timedelta(seconds=30)
        await app.state.refresh_arrivals_once()
        self.assertEqual((await read())[1], trains)
        await app.state.refresh_arrivals_once()
        payload, trains = await read()
        self.assertEqual(trains[0]["position_kind"], "segment")
        self.assertIn("新埔", trains[0]["motion"][0]["label"])
        self.assertEqual(trains[0]["motion"][0]["end"], payload["elapsed"] + 50)
        now += timedelta(seconds=91)
        await app.state.refresh_metro_once()
        payload, trains = await read()
        self.assertEqual(payload["arrival"]["BL"]["status"], "stale")
        self.assertEqual(payload["arrivals"], {})
        self.assertTrue(trains[0]["id"].startswith("webcorner/"))
        await app.state.refresh_arrivals_once()
        self.assertEqual((await read())[0]["arrival"]["BL"]["status"], "error")

    def test_train_ambiguity_and_branch_direction(self):
        from backend.mrt_openfun import decode_arrivals

        records = decode_arrivals([
            row("新埔", "列車進站", "217", "南港展覽館"),
            row("板橋", "00:00", "217", "南港展覽館"),
            row("頂埔", "資料擷取中", "", "南港展覽館"),
            row("府中", "01:10", "203", "昆陽"),
            row("頭前庄", "00:40", "", "大坪林"),
        ])
        self.assertEqual([(r.station, r.direction, r.eta) for r in records],
                         [("新埔", "0", None), ("板橋", "0", 0), ("府中", "0", 70)])
