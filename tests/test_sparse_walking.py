import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
from backend import walking_matrix as wm


class SparseTests(unittest.TestCase):
    def test_radius_cli_and_resume(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            args = []
            for kind, rows in {
                "bus": "a,121.45,25",
                "bike": f"taipei:b,{121.45+1200/100900},25\nnew_taipei:c,{121.45+1201/100900},25",
                "mrt": "d,121.62,25"
            }.items():
                (root/kind).write_text("id,lon,lat\n"+rows+"\n")
                args.extend(["--"+kind, str(root/kind)])
            db = root/"matrix.db"
            args.extend(["--output", str(db), "--batch-size", "2", "--radius", "1200"])
            calls = []
            def route(sources, targets):
                calls.append([(s.id,t.id) for s in sources for t in targets])
                if len(calls) == 2:
                    raise RuntimeError("interrupted")
                return [[0 if s == t else 900 for t in targets] for s in sources]
            with patch.object(wm.ValhallaPedestrianMatrix, "__call__", side_effect=route):
                self.assertEqual(wm.main(args), 1)
                self.assertEqual(wm.main(args), 0)
                self.assertEqual(calls.count(calls[0]), 1)
                self.assertEqual(wm.main(args[:-1]+["500"]), 1)
                self.assertEqual(wm.main(args[:-2]), 1)
            with closing(sqlite3.connect(db)) as c:
                rows = set(c.execute("select origin_id,destination_id from walking_times"))
                self.assertEqual(len(rows), 8)
                self.assertIn(("bus:a","bike:taipei:b"), rows)
                self.assertIn(("bike:taipei:b","bus:a"), rows)
                self.assertNotIn(("bus:a","bike:new_taipei:c"), rows)
                self.assertEqual(rows, {p for batch in calls for p in batch})
                self.assertEqual(dict(c.execute("select * from build_info"))["complete"], "true")
