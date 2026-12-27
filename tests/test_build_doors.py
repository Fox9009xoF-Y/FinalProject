import csv
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.place_search import search
from build_places import write_db
from places_archive import pack, restore


class DoorImport(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.base = self.root / "base.db"
        self.archive = self.root / "parts"
        self.dest = self.root / "restored.db"
        write_db(self.base, [
            ("shop", "n1", "舊店", "105臺北市松山區三民里2鄰三民路91號三樓之2", "三民路", "臺北市", 121.5, 25),
            ("address", "n2", "", "新北市板橋區三民路二段正隆巷46弄1號", "三民路二段正隆巷46弄", "新北市", 121.5, 25),
        ], {"osm_time":"keep"})
        self.files = [self.root / f"{i}.csv" for i in range(2)]
        with self.files[0].open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow("省市縣市代碼 鄉鎮市區代碼 村里 鄰 街路段 地區 巷 弄 號 橫座標 縱座標".split())
            for n in ("９１號", "９１之１號", "９３號三樓", "９３號", "９３號五樓之１"):
                w.writerow(["63000","63000010","三民里","002","三民路","","","",n,306847.966,2772208.374])
        with self.files[1].open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow("countycode areacode village neighbor street、road、section area lane alley number x_3826 y_3826".split())
            for n,x in (("１號",298143),("１號之２",298143),("３號",0),("５號","")):
                w.writerow(["65000","65000010","九如里","012","三民路二段","","正隆巷","４６弄",n,x,2767433.78])
            w.writerow(["65000","65000010","九如里","012","","自強新村","","","１號",298143,2767433.78])

    def build(self):
        from build_doors import build
        pack(self.base, self.archive, 512)
        build(self.base, self.files, self.archive)

    def test_merge_and_search(self):
        before = self.base.read_bytes()
        self.build()
        restore(self.archive, self.dest)
        self.assertEqual(before, self.base.read_bytes())
        with closing(sqlite3.connect(self.dest)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(db.execute("SELECT * FROM metadata").fetchall(), [("osm_time","keep")])
            self.assertEqual(db.execute("SELECT id,source_id FROM places WHERE id<=2").fetchall(), [(1,"n1"),(2,"n2")])
            addresses = db.execute("SELECT address FROM places WHERE id>2").fetchall()
            self.assertCountEqual([a for a, in addresses], [
                "臺北市松山區三民路91之1號", "臺北市松山區三民路93號",
                "新北市板橋區三民路二段正隆巷46弄1號之2", "新北市板橋區自強新村1號"])
        hit = search(self.dest, "松山區三民路93號", 1, None, None)["results"][0]
        self.assertEqual(hit["match"], "address_exact")
        self.assertTrue(121.55 < hit["lon"] < 121.58 and 25.04 < hit["lat"] < 25.07)

    def test_corruption_preserves_destination(self):
        self.build()
        self.dest.write_bytes(b"prior")
        (self.archive / "doors.json.gz").write_bytes(b"broken")
        with self.assertRaises(ValueError):
            restore(self.archive, self.dest)
        self.assertEqual(self.dest.read_bytes(), b"prior")

    def test_upgrade_rejects_wrong_or_repeated_base(self):
        from places_archive import upgrade
        self.build()
        upgrade(self.archive, self.base)
        before = self.base.read_bytes()
        with self.assertRaises(ValueError):
            upgrade(self.archive, self.base)
        self.assertEqual(before, self.base.read_bytes())

    def test_bad_header(self):
        from build_doors import build
        pack(self.base, self.archive)
        self.files[1].write_text("wrong,format\n", encoding="utf8")
        with self.assertRaises(ValueError):
            build(self.base, self.files, self.archive)
        self.assertNotIn("doors", json.loads((self.archive/"manifest.json").read_text()))

    def test_special_spelling_and_annotation(self):
        from build_doors import key
        self.assertEqual(key("新北市瑞芳區[魚桀]魚坑路２號之１"), key("新北市瑞芳區𫙮魚坑路2之1號"))
        self.assertEqual(key("新北市萬里區烏(塗)炭9號之2"), key("新北市萬里區烏塗炭9之2號"))
        self.assertNotEqual(key("三民路9號"), key("三民路9號之2"))
        with self.files[0].open("a", encoding="utf8", newline="") as f:
            csv.writer(f).writerow(["63000","63000050","某里","001",
                                    "臺北市中正區戶政事務所(羅斯福路一段","","","","8號)",306848,2772208])
        self.build()
        self.assertEqual(json.loads((self.archive/"manifest.json").read_text())["doors"]["count"],4)
