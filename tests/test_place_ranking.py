import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from fastapi.testclient import TestClient

from backend.main import create_app
from build_places import write_db


class Ranking(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "places.sqlite3"
        rows = [
            ("shop","n1","小屋","100臺北市中正區幸福里3鄰公園路1號",121.50001),
            ("shop","w2","小屋","台北市中正區公園路１號",121.50002),
            ("shop","n3","小屋","臺北市中正區公園路2號",121.50003),
            ("shop","n4","小屋","臺北市信義區市府路5號",121.56),
            ("shop","n5","小屋","臺北市信義區市府路5號二樓",121.56),
            ("shop","n6","小屋咖啡","臺北市信義區松仁路2號",121.500001),
            ("bus","b1","市府","",121.5), ("mrt","市府","市府","",121.5002),
            ("bus","b2","市府","",121.50001),
            ("landmark","w3","小屋","臺北市中正區公園路1號",121.50005),
            ("shop","n7","好茶","",121.55), ("shop","n8","好茶","",121.55),
            ("shop","n9","好茶","",121.52),
            ("shop","n10","小屋","臺北市中正區公園路1號",121.53),
            ("shop","n11","小屋","臺北市中正區公園路1號",121.50001),
        ]
        write_db(self.path, [(k,s,n,a,"","臺北市",x,25) for k,s,n,a,x in rows], {"osm_time":"test"})
        self.client = TestClient(create_app(offline=True,places_path=self.path))
        self.addCleanup(self.client.close)

    def query(self, q, **params):
        res = self.client.get("/api/places/search",params=dict(q=q,lon=121.5,lat=25,**params))
        self.assertEqual(res.status_code,200,res.text)
        return res.json()["results"]

    def test_merge_before_limit_keep_different_addresses_and_floors(self):
        self.assertEqual([p["source_id"] for p in self.query("小屋",limit=2)],["n1","n3"])
        rows = self.query("小屋")
        self.assertEqual({p["source_id"] for p in rows},{"n1","n3","n4","n5","n6","n10"})
        self.assertEqual(rows, self.query("小屋"))
        self.assertLess([p["source_id"] for p in rows].index("n6"),[p["source_id"] for p in rows].index("n4"))

    def test_district_prefix_suffix_and_city(self):
        for q in ("信义区 小屋","小屋信義區","台北市信義區小屋"):
            rows = self.query(q)
            self.assertEqual({r["source_id"] for r in rows},{"n4","n5","n6"})
            self.assertTrue(all(r["district"]=="信義區" for r in rows))
        self.assertEqual(self.query("新北市信義區小屋"),[])
        self.assertEqual(self.query("信義區公園路1號"),[])

    def test_kind_and_stops(self):
        rows = self.query("市府")
        self.assertEqual(rows[0]["kind"],"mrt")
        self.assertEqual({p["source_id"] for p in rows},{"市府","b1","b2"})

    def test_branches_and_missing_address(self):
        from build_place_details import write_details
        data = {"n7":("信義區","市府店"),"n8":("信義區","百貨店"),"n9":("中正區","車站店")}
        write_details(self.path, data)
        rows = self.query("好茶")
        self.assertEqual([r["branch"] for r in rows],["車站店","市府店","百貨店"])
        self.assertEqual([r["source_id"] for r in self.query("好茶百貨店")],["n8"])
        self.assertEqual([r["source_id"] for r in self.query("信義區好茶")],["n7","n8"])
        self.assertEqual(self.query("好茶市府")[0]["branch"],"市府店")
        self.assertEqual(self.query("好茶")[0]["name"],"好茶")

    def test_wrong_sidecar_is_ignored(self):
        from build_place_details import write_details
        write_details(self.path, {"n7":("信義區","錯誤分店")})
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE metadata SET value='different'")
            db.commit()
        self.assertFalse(any(p.get("branch") for p in self.query("好茶")))

    def test_full_alias_and_branch_conflicts(self):
        from build_place_details import write_details
        rows = [
            ("mrt","台大醫院","台大醫院","","","臺北市",121.505,25),
            ("landmark","w88","國立臺灣大學","","","臺北市",121.54,25),
        ]
        rows += [("shop","s"+str(i),"好茶","臺北市中正區公園路8號","公園路","臺北市",x,25)
                 for i,x in enumerate((121.5,121.5003,121.50031))]
        write_db(self.path,rows,{"osm_time":"test"})
        write_details(self.path,{"s1":("中正區","公園路店"),"s2":("中正區","商場店")})
        self.assertEqual(self.query("台大",limit=1)[0]["source_id"],"w88")
        self.assertEqual({p["branch"] for p in self.query("好茶")},{"公園路店","商場店"})
        self.assertEqual(self.query("中正區好茶公園路店")[0]["source_id"],"s1")
