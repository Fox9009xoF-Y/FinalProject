import csv
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from import_mrt_timetable import import_timetable
from mrt_module import MrtNetwork, load_timetable


class MrtTimetableImportTests(unittest.TestCase):
    def test_resolves_station_codes_and_keeps_distinct_midnight_departures(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            stations = folder / "stations.csv"
            timetable = folder / "timetable.csv"
            output = folder / "mrt_last_trains.json"
            with stations.open("w", encoding="utf-8-sig", newline="") as stream:
                csv.writer(stream).writerows([
                    ["LineID", "Stations"],
                    ["'G'", "'{'1,G01,新店站','2,G09,古亭站','3,G19,松山站'}'"],
                ])
            with timetable.open("w", encoding="cp950", newline="") as stream:
                csv.writer(stream).writerows([
                    ["LineID", "StationID", "DestinationStaionID", "DestinationStationName",
                     "LastTrainTime", "ServiceDays"],
                    ["'G'", "'G09'", "'G01'", "'新店'", "'00:56'", "'{,1,1,1,1,1,1,1,1}'"],
                    ["'G'", "'G09'", "'G19'", "'松山'", "'00:21'", "'{,1,1,1,1,1,1,1,1}'"],
                ])
            self.assertEqual(import_timetable(timetable, stations, output), 2)
            departures, overrides = load_timetable(output)
            network = MrtNetwork({}, departures, overrides, {}, {}, {})
            for date in ("2026-12-11", "2026-12-13"):
                now = datetime.fromisoformat(f"{date}T00:10+08:00")
                self.assertEqual(network.last_departure(now, "古亭", "G", "新店").isoformat(),
                                 f"{date}T00:56:00+08:00")
                self.assertEqual(network.last_departure(now, "古亭", "G", "松山").minute, 21)

            original = output.read_bytes()
            timetable.write_bytes(timetable.read_bytes().replace(b"1,1,1,1,1,1,1,1", b"1,1,1,1,1,0,0,0"))
            with self.assertRaisesRegex(ValueError, "營運日"):
                import_timetable(timetable, stations, output)
            self.assertEqual(output.read_bytes(), original)
