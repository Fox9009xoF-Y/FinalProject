import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from fastapi.testclient import TestClient
from backend.main import create_app
from build_places import write_db


class PlaceSearch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.path = Path(tmp.name) / "places.sqlite3"
        rows = [
            ("shop","n1","臺北店","", "", "臺北市",121.5,25),
            ("landmark","w2","老台北","", "", "臺北市",121.5,25),
            ("mrt","台北","台北","", "", "臺北市",121.5,25),
            ("youbike","a:01","APPLE 101","11049臺北市信義區市府路45號", "市府路","臺北市",121.55,25),
            ("address","n3","","臺北市信義區市府路45號2樓", "市府路","臺北市",121.55,25),
            ("shop","n4","台北市信義區市府路45號店","","","臺北市",121.55,25),
            ("bus","a:02","同名","","","新北市",121.51,25),
            ("bus","a:01","同名","","","臺北市",121.4,25),
            ("bus","a:03","同名","","",None,121.5,25),
            ("mrt","西門","西門","","","臺北市",121.5,25),
        ]
        write_db(cls.path, rows, {})
        cls.client = TestClient(create_app(offline=True, places_path=cls.path))
        cls.addClassCleanup(cls.client.close)

    def query(self,q,**params):
        res = self.client.get("/api/places/search",params={"q":q,**params})
        self.assertEqual(res.status_code,200,res.text)
        return res.json()["results"]

    def test_order_and_identity(self):
        rows = self.query(" 臺 北 ")
        self.assertEqual([r["source_id"] for r in rows[:4]],["台北","n1","n4","w2"])
        self.assertEqual(len(rows),len({r["id"] for r in rows}))
        self.assertEqual(rows,self.query("台北"))
        self.assertEqual(self.query("西門站")[0]["kind"],"mrt")
        self.assertEqual(self.query("apple101")[0]["kind"],"youbike")

    def test_address(self):
        rows = self.query("台北市信義區市府路45號")
        self.assertEqual([r["source_id"] for r in rows],["a:01","n4","n3"])
        self.assertEqual(rows[0]["address"],"11049臺北市信義區市府路45號")
        self.assertEqual((rows[0]["lon"],rows[0]["lat"]),(121.55,25))
        for q in ("市府路45號","信義區市府路","11049臺北市信義區市府路45號","市府路"):
            self.assertIn("a:01",[r["source_id"] for r in self.query(q)])
        self.assertTrue(next(r["name"] for r in rows if r["kind"]=="address"))

    def test_distance(self):
        self.assertIsNotNone(self.query("同名")[-2]["city"])
        self.assertIsNone(self.query("同名")[-1]["city"])
        rows = self.query("同名",lon=121.51,lat=25,limit=2)
        self.assertEqual([r["source_id"] for r in rows],["a:02","a:03"])
        self.assertEqual(rows[0]["distance_m"],0)
        self.assertTrue(900<rows[1]["distance_m"]<1100)

    def test_invalid_and_literal(self):
        for p in ({},{"q":" "},{"q":"a"*101},{"q":"甲","limit":0},{"q":"甲","limit":21},
                  {"q":"甲","lon":121},{"q":"甲","lat":25},{"q":"甲","lon":181,"lat":25}):
            self.assertEqual(self.client.get("/api/places/search",params=p).status_code,422)
        for q in ("%","_", "' OR 1=1 --","找不到"):
            self.assertEqual(self.query(q),[])

    def test_unavailable(self):
        bad = self.path.with_name("absent.db")
        client = TestClient(create_app(offline=True,places_path=bad))
        self.addCleanup(client.close)
        for state in ("absent","broken"):
            if state=="broken":
                bad.write_bytes(b"bad")
            r = client.get("/api/places/search",params={"q":"台北"})
            self.assertEqual(r.status_code,503)
            self.assertNotIn(str(bad),r.text)
            self.assertEqual(client.get("/").status_code,200)
            if state=="absent":
                self.assertFalse(bad.exists())

    def test_neighbourhood(self):
        path = self.path.with_name("neighbours.db")
        streets = [("信義區西村里8鄰市府路45號","市府路"),
                   ("信義區市府路45號2樓","市府路"),
                   ("信義區西村里8鄰東市府路45號","東市府路"),
                   ("其他區其他里市府路45號","市府路")]
        rows = [("address",str(i),"","110051臺北市"+addr,street,"臺北市",121.5,25)
                for i,(addr,street) in enumerate(streets)]
        rows.extend(("address","a"+str(i),"",f"臺北市甲區乙路{i}號","乙路","臺北市",121.5,25)
                    for i in range(520))
        write_db(path,rows,{})
        with TestClient(create_app(offline=True,places_path=path)) as client:
            for q in ("台北市信義區市府路45號","信義區市府路45號"):
                found = client.get("/api/places/search",params={"q":q}).json()["results"]
                self.assertEqual([r["source_id"] for r in found],["0","1"])
            wide = client.get("/api/places/search",params={"q":"乙路"}).json()
            self.assertTrue(wide["partial_window_limited"])
            self.assertEqual(len(wide["results"]),8)
