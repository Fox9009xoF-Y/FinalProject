import csv
import json
import tempfile
import unittest
from pathlib import Path

from import_mrt_travel_times import import_travel_times
from mrt_module import Segment, load_travel_times


class MrtTravelTimeImportTests(unittest.TestCase):
    def test_keeps_direction_merges_identical_running_times_and_preserves_other_data(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.csv"
            output = Path(directory) / "mrt_travel_times.json"
            output.write_text(json.dumps({
                "station_types": {"古亭": "underground"},
                "segments": [],
                "transfers": [{"station": "古亭", "from_line": "O", "to_line": "G", "seconds": 70}],
            }), encoding="utf-8")
            with source.open("w", newline="", encoding="cp950") as stream:
                csv.writer(stream).writerows([
                    ["stationbus", "stationA", "stationB", "traveltime", "stoptime"],
                    ["淡水-廣慈/奉天宮", "捷運北投站", "捷運奇岩站", 91, 27],
                    ["北投-大安", "捷運北投站", "捷運奇岩站", 91, 0],
                    ["新北產業園區-大坪林", "捷運新北產業園區站", "捷運幸福站", 135, 0],
                ])
            self.assertEqual(import_travel_times(source, output), 2)
            types, segments, transfers = load_travel_times(output)
            self.assertEqual(types, {"古亭": "underground"})
            self.assertEqual(transfers, {("古亭", "O", "G"): 70})
            self.assertEqual(segments, {
                Segment("R", "北投", "奇岩"): 91,
                Segment("Y", "新北產業園區", "幸福"): 135,
            })

            previous = output.read_bytes()
            source.write_bytes(source.read_bytes().replace(b",91,0", b",92,0"))
            with self.assertRaisesRegex(ValueError, "行駛時間不一致"):
                import_travel_times(source, output)
            self.assertEqual(output.read_bytes(), previous)
