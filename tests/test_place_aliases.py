import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
from backend.main import create_app
from build_places import write_db
from build_place_aliases import build, alias_path


class PlaceAliases(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "places.sqlite3"
        rows = [
            ("shop", "n42", "甲商店"), ("landmark", "w42", "乙園區"),
            ("landmark", "r42", "丙大樓"), ("shop", "n5", "甲商店"),
            ("mrt", "古亭", "古亭"), ("bus", "taipei:8", "捷運古亭站(和平)"),
            ("landmark", "w9", "臺北市立甲乙國民小學"), ("shop", "n10", "老甲"),
            ("mrt", "台北車站", "台北車站")]
        write_db(self.path, [(k, s, name, "", "", "臺北市", 121.5+i*.001, 25)
                             for i, (k,s,name) in enumerate(rows)], {"osm_time":"test"})
        self.tags = [
            ("n42", {"alt_name":"小甲; 老甲；小甲;甲商店", "short_name":"小甲",
                     "name:en":"Alpha Store", "brand":"好品牌"}),
            ("w42", {"loc_name":"乙花園", "name:en":"Alpha Park"}),
            ("r42", {"short_name":"丙樓"}),
            ("n5", {"brand":"好品牌"}), ("w999", {"name:en":"Outside"})]
        self.before = self.path.read_bytes()
        build(self.path, self.tags)
        self.client = TestClient(create_app(offline=True, places_path=self.path))
        self.addCleanup(self.client.close)

    def query(self, q, **params):
        res = self.client.get("/api/places/search", params=dict(q=q, **params))
        self.assertEqual(res.status_code, 200)
        return res.json()["results"]

    def test_tags_identity_and_normalization(self):
        for q, expected in [("小甲","n42"), ("ＡＬＰＨＡ store","n42"),
                            ("乙花园","w42"), ("丙樓","r42")]:
            found = self.query(q)
            self.assertEqual([(r["source_id"],r["match"]) for r in found], [(expected,"alias")])
        self.assertEqual(self.query("Outside"), [])
        self.assertEqual(self.query("Alpha Store")[0]["name"], "甲商店")
        self.assertEqual(self.query("Alpha Store")[0]["lon"], 121.5)
        self.assertEqual({r["source_id"] for r in self.query("alph")}, {"n42","w42"})

    def test_order_and_duplicates(self):
        self.assertEqual([r["source_id"] for r in self.query("老甲")], ["n10","n42"])
        self.assertEqual(self.query("好品牌",lon=121.503,lat=25,limit=1)[0]["source_id"], "n5")
        self.assertEqual(len(self.query("好品牌")), 2)
        self.assertEqual(self.query("北車")[0]["name"], "台北車站")

    def test_derived(self):
        for key, kind in [("古亭站","bus"), ("捷運古亭","mrt"), ("甲乙國小","landmark")]:
            self.assertIn(kind, [r["kind"] for r in self.query(key)])

    def test_rebuild_and_optional_database(self):
        side = alias_path(self.path)
        build(self.path, self.tags)
        self.assertEqual(self.before, self.path.read_bytes())
        with closing(sqlite3.connect(side)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM place_aliases WHERE alias_key='小甲'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM place_aliases WHERE alias_key='甲商店'").fetchone()[0], 0)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE metadata SET value='other'")
            db.commit()
        self.assertEqual(self.query("小甲"), [])
        side.write_bytes(b"invalid")
        self.assertEqual(self.query("古亭")[0]["name"], "古亭")
        side.unlink()
        self.assertEqual(self.query("北車")[0]["name"], "台北車站")

    def test_reject_historical_names_and_invalid_fragments(self):
        build(self.path, [("n42", {"old_name":"某店;舊店鋪", "name:en":"(Bad Fragment",
                                    "old_name:zh":"以前商號","old_name:en":"Former Store",
                                    "old_name:1990-2000":"往日店面"}),
                          ("w42", {"alt_name":"某店"})])
        found = self.query("某店", lon=121.5, lat=25)
        self.assertEqual([r["source_id"] for r in found], ["w42"])
        for q in ("舊店鋪", "以前商號", "Former Store", "往日店面"):
            self.assertEqual(self.query(q), [])
        with closing(sqlite3.connect(alias_path(self.path))) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM place_aliases WHERE origin GLOB 'old_name*'").fetchone()[0], 0)
        self.assertEqual(self.query("(Bad Fragment"), [])
