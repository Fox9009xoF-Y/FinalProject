import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from backend.walking_matrix import Point, ValhallaPedestrianMatrix, WalkingTimeMatrix, build, load_all_points


class WalkingMatrixTests(unittest.TestCase):
    def test_valhalla_uses_pedestrian_batch_and_preserves_unreachable_cells(self):
        source = Point("bus:001", "bus", "001", 121.53, 25.05)
        targets = [
            Point("bike:002", "bike", "002", 121.531, 25.05),
            Point("mrt:E1", "mrt", "E1", 121.532, 25.05),
        ]
        body = {"sources_to_targets": {"durations": [[75, None]],
                                       "distances": [[0.8, None]]}}
        with patch("backend.walking_matrix.LOCAL_HTTP.open",
                   return_value=io.BytesIO(json.dumps(body).encode())) as request:
            router = ValhallaPedestrianMatrix("http://127.0.0.1:8002")
            self.assertEqual(router([source], targets), [[75, None]])
            sent = request.call_args.args[0]
            self.assertEqual(sent.full_url, "http://127.0.0.1:8002/sources_to_targets")
            self.assertEqual(sent.get_method(), "POST")
            payload = json.loads(sent.data)
            self.assertEqual(payload["costing"], "pedestrian")
            self.assertEqual(payload["costing_options"]["pedestrian"]["type"], "foot")
            self.assertEqual([(p["lon"], p["lat"]) for p in payload["sources"]],
                             [(source.lon, source.lat)])
            self.assertEqual([(p["lon"], p["lat"]) for p in payload["targets"]],
                             [(point.lon, point.lat) for point in targets])

    def test_loads_every_mrt_exit_and_namespaces_category_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            bus, bike, mrt = write_inputs(Path(tmp))
            points = load_all_points(bus, bike, mrt)
            self.assertEqual([point.id for point in points],
                             ["bus:001", "bus:002", "bike:001", "mrt:G01-1", "mrt:G01-2"])
            self.assertEqual([point.kind for point in points],
                             ["bus", "bus", "bike", "mrt", "mrt"])

    def test_builds_all_directed_pairs_and_resumes_completed_batches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bus, bike, mrt = write_inputs(root)
            output = root / "walking_times.sqlite3"
            calls = []
            fail_once = True

            def matrix(sources, targets):
                nonlocal fail_once
                calls.append(([point.id for point in sources], [point.id for point in targets]))
                if fail_once and len(calls) == 2:
                    fail_once = False
                    raise RuntimeError("Valhalla interrupted")
                return [[duration(source, target) for target in targets] for source in sources]

            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                build(bus, bike, mrt, output, matrix, batch_size=2)
            completed_calls = len(calls)
            stats = build(bus, bike, mrt, output, matrix, batch_size=2)

            self.assertEqual(calls[completed_calls],
                             (["bus:001", "bus:002"], ["bike:001", "mrt:G01-1"]))
            self.assertEqual(stats, {"point_count": 5, "pair_count": 25,
                                     "unreachable_pairs": 1, "complete": True})
            with closing(sqlite3.connect(output)) as connection:
                forward = WalkingTimeMatrix(output).lookup("bus:001", "bus:002")
                reverse = WalkingTimeMatrix(output).lookup("bus:002", "bus:001")
                unreachable = WalkingTimeMatrix(output).lookup("bus:001", "mrt:G01-2")
                pair_count = connection.execute("SELECT COUNT(*) FROM walking_times").fetchone()[0]
                self.assertNotEqual(forward["duration_seconds"], reverse["duration_seconds"])
                self.assertEqual(unreachable, {"status": "unreachable", "duration_seconds": None})
                self.assertEqual(pair_count, 25)

    def test_changed_inputs_cannot_resume_an_existing_matrix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bus, bike, mrt = write_inputs(root)
            output = root / "walking_times.sqlite3"
            matrix = lambda sources, targets: [[0 for _ in targets] for _ in sources]
            build(bus, bike, mrt, output, matrix, batch_size=20)
            bus.write_text("id,lon,lat\n001,121.53,25.05\n003,121.531,25.05\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "輸入資料或批次設定不同"):
                build(bus, bike, mrt, output, matrix, batch_size=20)


class WalkingTimeAPITests(unittest.IsolatedAsyncioTestCase):
    async def test_endpoint_returns_walk_seconds_and_distinguishes_missing_and_unreachable(self):
        from backend.main import create_app

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bus, bike, mrt = write_inputs(root)
            output = root / "walking_times.sqlite3"
            build(bus, bike, mrt, output, lambda sources, targets:
                  [[duration(source, target) for target in targets] for source in sources], batch_size=20)
            app = create_app(offline=True, corridors=[], patterns=[], candidates=[], replay_snapshots=[],
                             walking_matrix_path=output)

            status, result = await get_json(app, "bus:001", "bike:001")
            self.assertEqual(status, 200)
            self.assertEqual(result["status"], "ok")
            self.assertIsInstance(result["duration_seconds"], (int, float))

            status, result = await get_json(app, "bus:001", "mrt:G01-2")
            self.assertEqual(status, 200)
            self.assertEqual(result, {"origin_id": "bus:001", "destination_id": "mrt:G01-2",
                                      "status": "unreachable", "duration_seconds": None})

            status, _ = await get_json(app, "bus:missing", "bike:001")
            self.assertEqual(status, 404)

    async def test_endpoint_reports_missing_matrix_as_unavailable(self):
        from backend.main import create_app

        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(offline=True, corridors=[], patterns=[], candidates=[], replay_snapshots=[],
                             walking_matrix_path=Path(tmp) / "missing.sqlite3")
            status, _ = await get_json(app, "bus:001", "bike:001")
            self.assertEqual(status, 503)

    async def test_endpoint_does_not_serve_an_incomplete_matrix(self):
        from backend.main import create_app

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "partial.sqlite3"
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("CREATE TABLE build_info (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                connection.execute("INSERT INTO build_info VALUES ('complete', 'false')")
                connection.execute("""CREATE TABLE walking_times (
                    origin_id TEXT NOT NULL, destination_id TEXT NOT NULL, duration_seconds REAL,
                    PRIMARY KEY(origin_id, destination_id))""")
                connection.commit()
            app = create_app(offline=True, corridors=[], patterns=[], candidates=[], replay_snapshots=[],
                             walking_matrix_path=path)
            status, _ = await get_json(app, "bus:001", "bike:001")
            self.assertEqual(status, 503)


async def get_json(app, origin_id, destination_id):
    from urllib.parse import urlencode

    path = "/api/walking-time"
    query = urlencode({"origin_id": origin_id, "destination_id": destination_id})
    scope = {"type": "http", "http_version": "1.1", "method": "GET", "path": path,
             "raw_path": path.encode(), "root_path": "", "scheme": "http", "query_string": query.encode(),
             "headers": [], "client": ("127.0.0.1", 1234), "server": ("127.0.0.1", 8000)}
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    return messages[0]["status"], json.loads(b"".join(m.get("body", b"") for m in messages[1:]))


def duration(source, target):
    if source.id == "bus:001" and target.id == "mrt:G01-2":
        return None
    if source.id == target.id:
        return 0
    source_index = round((source.lon - 121.53) * 10000)
    target_index = round((target.lon - 121.53) * 10000)
    return 100 + source_index - target_index


def write_inputs(root):
    bus = root / "bus.csv"
    bike = root / "bike.csv"
    mrt = root / "mrt_exits.csv"
    bus.write_text("id,lon,lat\n001,121.53,25.05\n002,121.5301,25.05\n", encoding="utf-8")
    bike.write_text("id,lon,lat\n001,121.5302,25.05\n", encoding="utf-8")
    mrt.write_text(
        "id,station,exit_id,name,lon,lat,accessible,has_elevator\n"
        "G01-1,古亭,1,出口1,121.5303,25.05,true,true\n"
        "G01-2,古亭,2,出口2,121.5304,25.05,false,\n",
        encoding="utf-8",
    )
    return bus, bike, mrt


if __name__ == "__main__":
    unittest.main()
