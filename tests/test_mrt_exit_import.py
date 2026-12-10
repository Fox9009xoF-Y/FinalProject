import csv
import tempfile
import unittest
from pathlib import Path

from import_mrt_exits import import_exits
from mrt_module import load_exits, station_key


class MrtExitImportTests(unittest.TestCase):
    def test_preserves_exit_codes_and_distinguishes_elevators_from_ramps(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            exit_source = folder / "exits.csv"
            facility_source = folder / "facilities.csv"
            output = folder / "mrt_exits.csv"
            with exit_source.open("w", encoding="cp950", newline="") as stream:
                csv.writer(stream).writerows([
                    ["項次", "出入口名稱", "出入口編號", "經度", "緯度", "是否為無障礙用"],
                    [1, "台北車站M2", "M2", 121.51908, 25.048159, "是"],
                    [2, "中和站出口", "0", 121.49649, 25.00221, "是"],
                    [3, "幸福站出口1", "1", 121.46014, 25.05012, "是"],
                    [4, "幸福站出口2", "2", 121.46024, 25.04976, "否"],
                ])
            with facility_source.open("w", encoding="cp950", newline="") as stream:
                csv.writer(stream).writerows([
                    ["項次", "出入口電梯/無障礙坡道名稱", "出入口編號", "經度", "緯度"],
                    [1, "台北車站出口電梯1", "M2", 121.51864, 25.04823],
                    [2, "中和站出口無障礙坡道", "單一出口", 121.49654, 25.00236],
                    [3, "幸褔站出口電梯", "出口1", 121.46019, 25.04985],
                ])
            import_exits(exit_source, facility_source, output)
            stations = load_exits(output)

        taipei_main = stations[station_key("臺北車站")][0]
        self.assertEqual(taipei_main.exit_id, "M2")
        self.assertTrue(taipei_main.has_elevator)
        self.assertEqual(stations["中和"][0].exit_id, "0")
        self.assertIsNone(stations["中和"][0].has_elevator)
        self.assertTrue(stations["幸福"][0].has_elevator)
        self.assertIsNone(stations["幸福"][1].has_elevator)
        self.assertFalse(stations["幸福"][1].accessible)
