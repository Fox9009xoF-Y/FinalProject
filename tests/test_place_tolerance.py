import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from backend.main import create_app
from build_places import write_db


class SearchTolerance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.path = Path(tmp.name) / "places.sqlite3"
        rows = [(kind, str(i), name, "", "", "臺北市", 121.5+i/1000, 25)
                for i, (kind, name) in enumerate([
                    ("mrt", "臺北車站"), ("landmark", "國立臺灣大學"),
                    ("landmark", "淡水漁人碼頭"), ("shop", "Apple 台北 101"),
                    ("mrt", "台北101/世貿"), ("shop", "麥當勞"),
                    ("shop", "麥當勞"), ("bus", "臺大"), ("shop", "ＡＢＣ咖啡"),
                    ("shop", "Apple 信義店"), ("shop", "北車書局")])]
        for i, (district, number) in enumerate([("信義",45), ("信義",450), ("其他",45)]):
            rows.append(("address", f"a{i}", "", f"臺北市{district}區西村里8鄰忠孝東路四段{number}號",
                         "忠孝東路四段", "臺北市", 121.5, 25))
        write_db(cls.path, rows, {})
        cls.client = TestClient(create_app(offline=True, places_path=cls.path))
        cls.addClassCleanup(cls.client.close)

    def query(self, q, **params):
        res = self.client.get("/api/places/search", params=dict(q=q, **params))
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["results"]

    def test_script_width_and_original_display(self):
        for q in ("台北车站", "臺　北\t車 站"):
            self.assertEqual(self.query(q)[0]["name"], "臺北車站")
        self.assertEqual(self.query("ＡＰＰＬＥ　台北１０１")[0]["id"], "shop:3")
        self.assertEqual(self.query("abc咖啡")[0]["name"], "ＡＢＣ咖啡")
        self.assertEqual(self.query("渔人码")[0]["id"], "landmark:2")

    def test_alias_and_explicit_station(self):
        for q in ("北車", "北车", "捷運台北車站", "捷运台北101站"):
            self.assertEqual(self.query(q)[0]["kind"], "mrt", q)
        self.assertEqual(self.query("臺大")[0]["match"], "name_exact")
        self.assertIn("國立臺灣大學", [r["name"] for r in self.query("台大")])
        self.assertEqual(self.query("北車書局")[0]["id"], "shop:10")

    def test_incomplete_address(self):
        for q in ("信义区忠孝东路４段４５", "台北市信義區忠孝東路四段45號"):
            self.assertEqual(self.query(q)[0]["source_id"], "a0")
            self.assertNotIn("a2", [r["source_id"] for r in self.query(q)])
        for q in ("忠孝東路四段46號", "信義區忠孝東路五段45號", "其他區忠孝東路四段450號"):
            self.assertEqual(self.query(q), [])

    def test_single_typo(self):
        for q in ("淡水魚人碼頭", "淡水漁碼頭", "淡水漁人人碼頭", "淡水漁人頭碼"):
            result = self.query(q)[0]
            self.assertEqual((result["id"], result["match"]), ("landmark:2", "fuzzy"))
        self.assertEqual(self.query("applf")[0]["kind"], "shop")

    def test_fuzzy_distance_limits_and_guards(self):
        before = self.path.read_bytes()
        rows = self.query("麥當牢", lon=121.506, lat=25, limit=1)
        self.assertEqual([r["id"] for r in rows], ["shop:6"])
        self.assertEqual(self.path.read_bytes(), before)
        for q in ("台車", "麥%勞", "麥_勞", "Apple台北102", "淡水魚人馬頭", "１２３４"):
            self.assertEqual(self.query(q), [], q)
        self.assertEqual(self.query("麥當勞")[0]["match"], "name_exact")

    def test_whole_fuzzy_before_nearby_prefix(self):
        path = self.path.with_name("priority.db")
        write_db(path, [
            ("bus", "near", "臺北車站(忠孝)", "", "", "臺北市", 121.5, 25),
            ("mrt", "full", "台北車站", "", "", "臺北市", 121.51, 25),
        ], {})
        with TestClient(create_app(offline=True, places_path=path)) as client:
            res = client.get("/api/places/search", params=dict(q="台北車戰", lon=121.5, lat=25))
            self.assertEqual([r["source_id"] for r in res.json()["results"]], ["full", "near"])

    def test_campus_alias(self):
        path = self.path.with_name("campus.db")
        write_db(path, [("landmark", suffix, "國立臺灣師範大學"+suffix, "", "", "臺北市", 121.5, 25)
                        for suffix in ("和平校區", "公館校區", "林口校區", "設計學系")], {})
        with TestClient(create_app(offline=True, places_path=path)) as client:
            res = client.get("/api/places/search", params=dict(q="师大"))
            self.assertEqual({r["source_id"] for r in res.json()["results"]},
                             {"和平校區", "公館校區", "林口校區"})
