import os
import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class RoutingStartupTests(unittest.TestCase):
    def test_both_windows_entries_enable_monitor_before_server(self):
        script = Path("啟動網站.cmd").read_text(encoding="ascii")
        self.assertEqual(script.count("launch_website.py --ask-openfun-token --start-routing"), 2)
        calls = []
        with patch("backend.routing_startup.start_routing", side_effect=lambda: calls.append("routing")), \
             patch("uvicorn.Server.run", side_effect=lambda: calls.append("server")), \
             patch("sys.argv", ["launch_website.py", "--start-routing"]), self.assertRaises(SystemExit):
            runpy.run_path("launch_website.py", run_name="__main__")
        self.assertEqual(calls, ["routing", "server"])

    def test_wait_for_engine_then_start_once_and_recover(self):
        from backend.routing_startup import Monitor
        monitor = Monitor()
        monitor.healthy = Mock(side_effect=[False, False, False, False, True, False, True])
        monitor.open_desktop = Mock()
        monitor.docker = Mock(side_effect=[None, None, "ok", "exited", "taipei-valhalla", "ok", "running"])
        for _ in range(4):
            monitor.tick()
            self.assertFalse(monitor.ready.is_set())
        monitor.open_desktop.assert_called_once()
        starts = [c.args for c in monitor.docker.call_args_list if c.args[0] == "start"]
        self.assertEqual(starts, [("start", "taipei-valhalla")])
        for state in [True, False, True]:
            monitor.tick()
            self.assertEqual(monitor.ready.is_set(), state)

    def test_healthy_running_or_missing_never_restarted(self):
        from backend.routing_startup import Monitor
        for state in ["running", None, "paused"]:
            monitor = Monitor()
            monitor.healthy = Mock(side_effect=[False, True])
            monitor.docker = Mock(side_effect=["ok", state])
            monitor.open_desktop = Mock()
            monitor.tick()
            monitor.tick()
            monitor.open_desktop.assert_not_called()
            self.assertEqual([c.args[0] for c in monitor.docker.call_args_list], ["info", "inspect"])

    def test_deadline_and_fast_fallback_until_recovery(self):
        from backend import routing_startup as rs, trip_shapes as shapes
        with patch.dict(os.environ, {}, clear=True), patch.object(rs, "_monitor", None), \
             patch.object(rs, "Thread") as thread, patch.object(rs.Monitor, "wait", return_value=False) as wait:
            rs.start_routing()
            wait.assert_called_once_with(60)
            thread.return_value.start.assert_called_once()
            a, b = (121.51, 25.04), (121.52, 25.05)
            with patch.object(shapes, "_route_data", return_value=([a, b], 80)) as route:
                self.assertFalse(rs.available())
                self.assertEqual(shapes.road("步行", a, b), [])
                self.assertIsNone(shapes.bike_seconds(a, b))
                route.assert_not_called()
                rs._monitor.ready.set()
                self.assertEqual(shapes.road("步行", a, b), [a, b])
                self.assertEqual(shapes.bike_seconds(a, b), 80)

    def test_custom_router_and_offline_mode_leave_docker_alone(self):
        from backend import routing_startup as rs
        for env in [{"VALHALLA_URL": "http://localhost:8123"}, {"DASHBOARD_OFFLINE": "1"}]:
            with patch.dict(os.environ, env, clear=True), patch.object(rs, "Thread") as thread:
                rs.start_routing()
                thread.assert_not_called()
