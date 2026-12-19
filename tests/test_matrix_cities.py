import unittest
import tempfile
import csv
from pathlib import Path
from backend import walking_matrix as wm
from backend.fetcher import TAIPEI_BIKES, YOUBIKE_OPERATOR_STATIONS

class DualCity(unittest.IsolatedAsyncioTestCase):
    async def test_export(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"bike.csv"
            async def fetch(url):
                if url == TAIPEI_BIKES:
                    return [dict(sno="01",sna="A",lat=25,lng=121.5,tot=10,sbi=0,bemp=10)]
                if url == YOUBIKE_OPERATOR_STATIONS:
                    return [dict(area_code="05",type="2",station_no="01",name_tw="B",lat=25,lng=121.45,parking_spaces=5,available_spaces=1,empty_spaces=4)]
                raise OSError()
            await wm.export_bikes(path,fetch)
            with path.open(encoding="utf-8-sig") as f:
                self.assertEqual({r["id"]:float(r["lon"]) for r in csv.DictReader(f)},{"taipei:01":121.5,"new_taipei:01":121.45})
            original=path.read_bytes()
            async def partial(url):
                return [] if url == TAIPEI_BIKES else await fetch(url)
            with self.assertRaisesRegex(ValueError,"臺北"):
                await wm.export_bikes(path,partial)
            self.assertEqual(path.read_bytes(),original)

    def test_formal_build_requires_both_within_bounds(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            for name,rows in [("bus","1,121.5,25"),("mrt","2,121.5,25"),("bike","Taipei:3,121.5,25\nNewTaipei:4,121.1,25")]:
                (root/name).write_text("id,lon,lat\n"+rows+"\n")
            with self.assertRaisesRegex(ValueError,"新北"):
                wm.build(root/"bus",root/"bike",root/"mrt",root/"out",lambda a,b: self.fail("unexpected routing"))
            self.assertFalse((root/"out").exists())
