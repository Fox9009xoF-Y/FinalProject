from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from backend import place_search as places, trip_shapes as shapes, trip_walking as walking


class SearchPerformance(unittest.TestCase):
    def test_names_reuse_and_refresh(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "places.db"
            db = sqlite3.connect(path)
            try:
                db.execute("CREATE TABLE places(name_key TEXT)")
                db.executemany("INSERT INTO places VALUES (?)",
                               [("北車",), ("台北車站",), ("台北車站",), ("北車北車",), ("Ａ店",)])
                db.commit()
                def index():
                    return places.name_index(path, places.database_version(path))
                old = index()
                self.assertIs(index(), old)
                self.assertEqual(list(old.contains("北車")), ["台北車站"])
                self.assertEqual(list(old.contains("站Ａ")), [])
                self.assertEqual(old.wide["a店"], ["Ａ店"])
                db.execute("INSERT INTO places VALUES ('新北車行')")
                db.commit()
                self.assertEqual(set(index().contains("北車")), {"台北車站", "新北車行"})
            finally:
                db.close()

    def test_metro_projection_reuse_direction_and_isolation(self):
        a, b = [121.,25.], [121.002,25.]
        paths = [[a, [121.001,25.], b]]
        with patch.object(shapes, "_position_on_line", wraps=shapes._position_on_line) as project:
            result = shapes.metro_shape(paths, a, b, 350)
            calls = project.call_count
            result[0][0] = 0
            again = shapes.metro_shape(paths, a, b, 350)
            self.assertEqual(project.call_count, calls)
            self.assertEqual(again[0], a)
            self.assertEqual(shapes.metro_shape(paths,b,a,350), again[::-1])
            paths[0][1][1] += 0.0001
            self.assertNotEqual(shapes.metro_shape(paths,a,b,350), again)

    @patch.object(walking.routing_startup, "available", return_value=True)
    def test_endpoint_direction_live_count_and_retry(self, available):
        class Router(walking.ValhallaPedestrianMatrix):
            def __call__(self, sources, targets):
                return [[next(costs)]]
        costs = iter([None, 12, 26])
        w = object.__new__(walking.WalkingSearch)
        w.router = Router("http://localhost:8002")
        w.cache = walking.RowCache()
        w.live_pairs = 0
        a = walking.Point(None, "origin", "", 121., 25.)
        b = walking.Point("b", "bus", "b", 121.001, 25.)
        def run(out=True):
            table = {}
            w._resolve([(a, out, table, {"b":["b"]}, [b])])
            return table.get("b", {}).get("walk_seconds")
        self.assertIsNone(run())
        self.assertEqual(run(), 12)
        self.assertEqual(run(), 12)
        self.assertEqual(w.live_pairs, 2)
        self.assertEqual(run(False), 26)
        self.assertEqual(w.live_pairs, 3)
