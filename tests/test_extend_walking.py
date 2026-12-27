from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from backend.walking_matrix import Point, BOUNDS, create_database, input_signature, load_points
from extend_walking_matrix import extend


def point(i, x, y):
    return Point("bus:"+i, "bus", i, x, y)


class Extension(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.old = self.root/"old.db"
        self.new = self.root/"new.db"
        self.a,self.b = point("1",121.41,25.149),point("2",121.411,25.149)
        self.c,self.d = point("3",121.41,25.151),point("4",121.38,25.25)
        self.points = [self.a,self.b,self.c,self.d]
        with closing(sqlite3.connect(self.old)) as db:
            sig = "sparse-v1:1200.0:"+input_signature(self.points[:2],20)
            create_database(db,self.points[:2],sig,20,1200.0)
            db.executemany("insert into walking_times values(?,?,?)",
                           [(self.a.id,self.a.id,0),(self.a.id,self.b.id,None),(self.b.id,self.b.id,0)])
            db.execute("update build_info set value='true' where key='complete'")
            db.commit()
        self.before=self.old.read_bytes()

    def test_exact_bounds(self):
        self.assertEqual(BOUNDS,(121.38,24.95,121.65,25.25))
        path=self.root/"edges.csv"
        path.write_text("id,lon,lat\nA,121.38,25.25\nB,121.65,24.95\nC,121.379,25\nD,121.4,25.251\n")
        self.assertEqual([p.source_id for p in load_points(path,"bus")],["A","B"])

    def test_only_missing_and_resume(self):
        calls=[]
        def router(src,dst):
            calls.extend((p.id,q.id) for p in src for q in dst)
            return [[None if q==self.d else float(p.source_id)*10+int(q.source_id) for q in dst] for p in src]
        extend(self.old,self.new,self.points,router)
        self.assertEqual(self.old.read_bytes(),self.before)
        self.assertCountEqual(calls,[("bus:"+i,"bus:"+j) for i,j in ["21","13","23","31","32","33","44"]])
        with closing(sqlite3.connect(self.new)) as db:
            rows={(a,b):v for a,b,v in db.execute("select * from walking_times")}
            self.assertEqual(len(rows),10)
            self.assertEqual(rows[self.a.id,self.c.id],13)
            self.assertEqual(rows[self.c.id,self.a.id],31)
            self.assertIsNone(rows[self.a.id,self.b.id])
            self.assertIsNone(rows[self.d.id,self.d.id])
            self.assertEqual(dict(db.execute("select * from build_info"))["complete"],"true")
        extend(self.new,self.root/"again.db",self.points,lambda *args:self.fail("重算"))

    def test_interrupt_and_conflict(self):
        def fail(*args):
            raise RuntimeError("offline")
        with self.assertRaises(RuntimeError):
            extend(self.old,self.new,self.points,fail)
        self.assertEqual(self.before,self.old.read_bytes())
        if self.new.exists():
            with closing(sqlite3.connect(self.new)) as db:
                self.assertEqual(dict(db.execute("select * from build_info"))["complete"],"false")
        with self.assertRaises(ValueError):
            extend(self.old,self.root/"bad.db",[point("1",121.42,25),self.b],fail)
        with self.assertRaises(ValueError):
            extend(self.old,self.old,self.points,fail)
