import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from mrt_module import (
    MrtNetwork, OperationalStatus, Segment, ValhallaWalkingRouter, Walk,
    check_last_train_risk, nearest_exit, station_access_seconds,
)


class MrtTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.write_data()
        self.network = MrtNetwork.from_directory(self.root)
        self.now = datetime.fromisoformat("2026-12-04T23:40:00+08:00")
        self.origin = (121.525, 25.027)
        self.calls = []

    def write_data(self, *, populated=True, holiday=False):
        rows = [
            "id,station,exit_id,name,lon,lat,accessible,has_elevator",
            "G09-01,古亭站,01,古亭站 1 號出口,121.5251,25.027,false,false",
            "G09-02,古亭站,02,古亭站 2 號出口,121.526,25.027,true,true",
            "G10-01,中正紀念堂,01,中正紀念堂站 1 號出口,121.518,25.032,true,false",
        ]
        (self.root / "mrt_exits.csv").write_text("\n".join(rows if populated else rows[:1]) + "\n", encoding="utf-8")
        timetable = {
            "services": [
                {"station": "古亭", "line": "G", "terminal": "新店", "weekday": "24:05", "holiday": "24:10"},
                {"station": "古亭", "line": "G", "terminal": "松山", "weekday": "23:58", "holiday": "24:00"},
                {"station": "古亭", "line": "O", "terminal": "新店", "weekday": "23:50", "holiday": None},
            ] if populated else [],
            "day_overrides": {"2026-12-04": "holiday"} if holiday else {},
        }
        (self.root / "mrt_last_trains.json").write_text(json.dumps(timetable), encoding="utf-8")
        travel = {
            "station_types": {"動物園站": "elevated"} if populated else {},
            "segments": [{"line": "G", "from_station": "古亭", "to_station": "台電大樓", "seconds": 115}] if populated else [],
            "transfers": [{"station": "古亭", "from_line": "G", "to_line": "O", "seconds": 180}] if populated else [],
        }
        (self.root / "mrt_travel_times.json").write_text(json.dumps(travel), encoding="utf-8")

    def walking(self, origin, exit_location, *, accessible_only):
        self.assertEqual(origin, self.origin)
        self.calls.append((exit_location, accessible_only))
        if exit_location[0] == 121.5251:
            return Walk(400, 250)
        return Walk(200, 120)

    def risk(self, eta, **kwargs):
        defaults = dict(now=self.now, bus_arrival=eta, origin=self.origin, station="古亭",
                        line="G", terminal="新店", walker=self.walking)
        defaults.update(kwargs)
        return check_last_train_risk(self.network, **defaults)

    def test_exit_uses_walk_network_distance_and_accessible_filter(self):
        exits = self.network.exits["古亭"]
        result = nearest_exit(self.origin, exits, self.walking)
        self.assertEqual(result.exit.exit_id, "02")
        self.assertEqual(result.walk, Walk(200, 120))
        self.assertEqual(len(self.calls), 2)
        self.calls.clear()
        result = nearest_exit(self.origin, exits, self.walking, accessible_only=True)
        self.assertEqual(result.exit.exit_id, "02")
        self.assertEqual(self.calls, [((121.526, 25.027), True)])
        self.assertIsNone(nearest_exit(self.origin, exits, lambda *a, **k: None))

    def test_station_models_and_directional_times(self):
        self.assertEqual(station_access_seconds("臺北車站"), 360)
        for station in ("忠孝復興", "西門", "民權西路", "古亭站", "大安"):
            self.assertIn(station_access_seconds(station), range(300, 361))
        self.assertEqual(station_access_seconds("景美站"), 150)
        self.assertEqual(self.network.access_seconds("動物園"), 120)
        self.assertEqual(self.network.travel_seconds(Segment("G", "古亭站", "台電大樓")), 115)
        self.assertIsNone(self.network.travel_seconds(Segment("G", "台電大樓", "古亭")))
        self.assertEqual(self.network.transfer_seconds("古亭", "G", "O"), 180)
        self.assertIsNone(self.network.transfer_seconds("古亭", "O", "G"))

    def test_last_train_thresholds_calculate_to_seconds(self):
        last_train = datetime.fromisoformat("2026-12-05T00:05:00+08:00")
        for margin, level in ((300, "green"), (299, "yellow"), (60, "yellow"),
                              (59, "yellow"), (1, "yellow"), (0, "red"), (-1, "red")):
            with self.subTest(margin=margin):
                eta = last_train - timedelta(seconds=margin + 120 + 300)
                outcome = self.risk(eta)
                self.assertEqual(outcome["level"], level)
                self.assertEqual(outcome["margin_seconds"], margin)
                self.assertEqual(outcome["last_train"], last_train.isoformat())
                self.assertEqual(outcome["exit_id"], "02")
                if level == "yellow":
                    self.assertIn("02", outcome["message"])

    def test_overnight_service_date_holiday_override_and_separate_directions(self):
        after_midnight = datetime.fromisoformat("2026-12-05T00:01:00+08:00")
        out = self.risk(after_midnight, now=after_midnight.astimezone(timezone.utc))
        self.assertEqual(out["last_train"], "2026-12-05T00:05:00+08:00")
        changed = self.risk(after_midnight, terminal="松山", now=after_midnight)
        self.assertEqual(changed["last_train"], "2026-12-04T23:58:00+08:00")
        other_line = self.risk(after_midnight, line="O", now=after_midnight)
        self.assertEqual(other_line["last_train"], "2026-12-04T23:50:00+08:00")
        self.write_data(holiday=True)
        self.network = MrtNetwork.from_directory(self.root)
        self.assertEqual(self.risk(after_midnight, now=after_midnight)["last_train"],
                         "2026-12-05T00:10:00+08:00")
        self.assertEqual(self.risk(after_midnight, line="O", now=after_midnight)["level"], "unknown")
        saturday = after_midnight.replace(hour=23)
        self.assertEqual(self.risk(saturday, now=saturday)["last_train"],
                         "2026-12-06T00:10:00+08:00")

    def test_late_route_switches_to_bicycle_or_night_bus_lookup(self):
        destination = (121.535, 25.01)
        calls = []

        def lookup(origin, dest):
            calls.append((origin, dest))
            return ["測試夜間公車"]

        decision = self.risk(self.now, destination=destination, night_bus_lookup=lookup)
        self.assertEqual(decision["level"], "green")
        self.assertEqual(calls, [])
        decision = self.risk(self.now + timedelta(minutes=22), destination=destination, night_bus_lookup=lookup)
        self.assertEqual(decision["level"], "red")
        self.assertEqual(calls, [(self.origin, destination)])
        self.assertEqual(decision["alternatives"]["night_bus"]["routes"], ["測試夜間公車"])
        self.assertIn("YouBike", decision["alternatives"]["youbike"]["action"])

    def test_empty_data_and_disruption_do_not_report_an_operable_train(self):
        self.write_data(populated=False)
        self.network = MrtNetwork.from_directory(self.root)
        outcome = self.risk(self.now)
        self.assertEqual(outcome["level"], "unknown")
        self.assertEqual(outcome["reason"], "missing_timetable")
        self.assertEqual(self.calls, [])
        self.write_data()
        self.network = MrtNetwork.from_directory(self.root)
        blocked = Segment("G", "古亭", "台電大樓站")
        reverse = Segment("G", "台電大樓", "古亭")
        status = OperationalStatus.from_provider(lambda: [blocked])
        self.assertFalse(status.segment_available(blocked))
        self.assertTrue(status.segment_available(reverse))
        self.assertIsNone(self.network.travel_seconds(blocked, operational_status=status))
        outcome = self.risk(self.now, operational_status=status, planned_segments=[blocked],
                            parallel_modes={"bus", "youbike"})
        self.assertEqual(outcome["level"], "unavailable")
        self.assertEqual(outcome["mode_weights"], {"bus": 1.5, "youbike": 1.5})
        self.assertEqual(self.calls, [])

    def test_walking_client_uses_pedestrian_costing_and_no_route_is_distinct(self):
        route = ValhallaWalkingRouter("http://127.0.0.1:8002")
        payload = {"trip": {"units": "kilometers", "summary": {"length": 0.21, "time": 120.5}}}
        with patch("mrt_module.LOCAL_HTTP.open", return_value=io.BytesIO(json.dumps(payload).encode())) as mock:
            self.assertEqual(route(self.origin, (121.526, 25.027), accessible_only=True), Walk(210, 120.5))
            request = mock.call_args.args[0]
            self.assertEqual(request.full_url, "http://127.0.0.1:8002/route")
            sent = json.loads(request.data)
            self.assertEqual(sent["costing"], "pedestrian")
            self.assertEqual(sent["costing_options"]["pedestrian"]["type"], "wheelchair")
        with patch("mrt_module.LOCAL_HTTP.open", side_effect=HTTPError(
                "http://127.0.0.1:8002/route", 400, "", {}, io.BytesIO(b'{"error_code":442}'))):
            self.assertIsNone(route(self.origin, (121.526, 25.027)))
        with patch("mrt_module.LOCAL_HTTP.open", side_effect=HTTPError(
                "http://127.0.0.1:8002/route", 503, "", {}, io.BytesIO(b'{}'))):
            outcome = self.risk(self.now, walker=route)
        self.assertEqual(outcome["reason"], "walking_router_failure")
        self.assertEqual(outcome["level"], "unknown")

    def test_blank_input_format_loads_without_fake_data(self):
        self.write_data(populated=False)
        network = MrtNetwork.from_directory(self.root)
        self.assertEqual(network.exits, {})
        self.assertEqual(network.timetable, {})
        self.assertEqual(network.segments, {})
        self.assertEqual(network.transfers, {})
