import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend.trip import choices
from backend.trip_shapes import render_routes

A, B, C, D = [(121.5 + i*.007, 25.) for i in range(4)]
X = (121.5141,25.0002)
S, T = (121.499,25.), (121.522,25.)


class WalkingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/"walking_times_1200m.sqlite3"
        db = sqlite3.connect(self.path)
        db.executescript("""
          CREATE TABLE build_info(key TEXT PRIMARY KEY, value TEXT);
          INSERT INTO build_info VALUES ('complete','true'),('costing','pedestrian'),('radius_m','1200.0');
          CREATE TABLE points(id TEXT PRIMARY KEY,kind TEXT,source_id TEXT,lon REAL,lat REAL);
          CREATE TABLE walking_times(origin_id TEXT,destination_id TEXT,duration_seconds REAL,
                                     PRIMARY KEY(origin_id,destination_id));
          INSERT INTO walking_times VALUES ('bus:b','mrt:丙:1',650),('bus:b','mrt:丙:2',55),
            ('mrt:丙:2','bus:b',88),('bus:a','bus:b',NULL);
        """)
        for k, ident, pt in [('bus','a',A),('bus','b',B),('mrt','丙:1',C),('mrt','丙:2',X),('bus','d',D)]:
            db.execute('INSERT INTO points VALUES(?,?,?,?,?)',(k+':'+ident,k,ident,*pt))
        db.commit()
        db.close()
        self.before = self.path.read_bytes()
        self.inputs = ([("甲",A),("乙",B),("丁",D)], [("丙",C)], [], [
            (30,"公車 1",[("甲",A,30),("乙",B,90)]),
            (310,"捷運 G 往丁",[("丙",C,310,410),("丁",D,410)]),
            (60,"公車 2",[("甲",A,60),("丁",D,600)])])
        self.calls = []

    def router(self, sources, targets):
        self.calls.append((len(sources),len(targets)))
        times = {(S,A):12,(D,T):19,(S,T):2000}
        return [[times.get(((a.lon,a.lat),(b.lon,b.lat)),1500) for b in targets] for a in sources]

    def prepare(self, start=S, end=T):
        from backend.trip_walking import WalkingSearch
        return WalkingSearch(self.path, start, end, self.inputs, {}, router=self.router)

    def test_direction_exit_and_no_fabricated_link(self):
        with self.prepare() as w:
            self.assertEqual(w.transfer(B,C)["walk_seconds"],55)
            self.assertEqual(w.transfer(B,C)["path"][-1],X)
            self.assertEqual(w.transfer(C,B)["walk_seconds"],88)
            self.assertIsNone(w.transfer(A,B))
            self.assertIsNone(w.transfer(B,A))
        self.assertEqual(self.path.read_bytes(), self.before)

    def test_all_choices_and_arrival_share_directed_costs(self):
        with self.prepare() as w:
            calls = len(self.calls)
            routes = choices(S,T,*self.inputs,walking=w)
            self.assertEqual(len(self.calls),calls)
            self.assertEqual([r["seconds"] for r in routes],[429,619,2000])
            render_routes(routes, {}, {}, lambda mode,a,b:[a,b])
            steps = routes[0]["legs"]
            self.assertEqual([l["walk_seconds"] for l in steps if l["mode"]=="步行"],[12,55,19])
            self.assertEqual(steps[2]["destination_id"],"mrt:丙:2")
            self.assertEqual(steps[2]["path"][-1],X)
            self.assertEqual(steps[2]["end"],295)
        with self.prepare(B,T) as w:
            self.assertEqual(w.access(C)["walk_seconds"],55)
            self.assertEqual(w.access(C)["walk_source"],"matrix")
        self.assertEqual(self.path.read_bytes(),self.before)

    def test_missed_train_changes_result(self):
        db = sqlite3.connect(self.path)
        db.execute("UPDATE walking_times SET duration_seconds=80 WHERE origin_id='bus:b'")
        db.commit()
        db.close()
        with self.prepare() as w:
            self.assertEqual(choices(S,T,*self.inputs,walking=w)[0]["seconds"],619)

    def test_incomplete_database_rejected(self):
        from backend.walking_matrix import WalkingMatrixNotReadyError
        db = sqlite3.connect(self.path)
        db.execute("UPDATE build_info SET value='false' WHERE key='complete'")
        db.commit()
        db.close()
        with self.assertRaises(WalkingMatrixNotReadyError):
            with self.prepare():
                pass
