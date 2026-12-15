import json
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone

from backend.bus_traffic_eta import estimate_arrival


class TrafficArrivalTests(unittest.TestCase):
    now = datetime(2026, 12, 15, 8, tzinfo=timezone(timedelta(hours=8)))

    def section(self, distance=500, baseline=60, dwell=0):
        return {"link_id": "A", "direction": "east", "remaining_m": distance,
                "baseline_s": baseline, "dwell_after_s": dwell}

    def report(self, speed=18, age=60, direction="east"):
        stamp = self.now - timedelta(seconds=age)
        return {"link_id": "A", "direction": direction,
                "speed_kmh": speed, "observed_at": stamp.isoformat()}

    def test_partial_coverage_and_intermediate_stop(self):
        sections = [self.section(dwell=15), {**self.section(250, 50), "link_id": "B"}]
        data = [self.report(36, age=90), self.report(18, age=300), self.report()]
        result = estimate_arrival(sections, data, self.now)
        self.assertEqual(result, {"eta_seconds": 165, "traffic_distance_m": 500,
                                  "total_distance_m": 750})

    def test_only_fresh_same_direction_positive_speed_is_used(self):
        for report in [self.report(direction="west"), self.report(age=301),
                       self.report(age=-1), self.report(speed=0), self.report(speed=-1)]:
            with self.subTest(report=report):
                result = estimate_arrival([self.section()], [report], self.now)
                self.assertEqual(result, {"eta_seconds": None, "traffic_distance_m": 0,
                                          "total_distance_m": 500})
        self.assertEqual(estimate_arrival([self.section()], [self.report(age=300)], self.now)
                         ["eta_seconds"], 100)

    def test_latest_observation_controls_section(self):
        data = [self.report(36, age=90), self.report(18, age=60)]
        for reports in (data, reversed(data)):
            self.assertEqual(estimate_arrival([self.section()], reports, self.now)["eta_seconds"], 100)
        self.assertIsNone(estimate_arrival([self.section()], [*data, self.report(0, age=30)], self.now)
                          ["eta_seconds"])

    def test_no_remaining_distance_at_target(self):
        self.assertEqual(estimate_arrival([], [], self.now),
                         {"eta_seconds": 0, "traffic_distance_m": 0, "total_distance_m": 0})

    def test_offline_command(self):
        payload = {"now": self.now.isoformat(), "sections": [self.section()], "traffic": [self.report()]}
        result = subprocess.run([sys.executable, "-m", "backend.bus_traffic_eta"], input=json.dumps(payload),
                                text=True, capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), {"eta_seconds": 100, "traffic_distance_m": 500,
                                                     "total_distance_m": 500})
