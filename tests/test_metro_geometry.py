from pathlib import Path
from itertools import pairwise
import unittest

from backend.mrt_map import build_mrt_map
from backend.trip_shapes import render_routes
from backend.journey import distance_m
from import_mrt_timetable import station_sequences
from mrt_module import MrtNetwork


class MetroGeometry(unittest.TestCase):
    def test_real_directed_station_pairs_project_to_connected_tracks(self):
        network = MrtNetwork.from_directory(Path("data"))
        src = Path("捷運資料/臺北捷運營運路線車站資料服務_NEW_fixed.csv")
        layers = build_mrt_map(network, src, Path("TpeMRTRoutes_TWD97-formatted.json"))
        pts = {f["properties"]["name"]: f["geometry"]["coordinates"]
               for f in layers["mrt_stations"]["features"]}
        pairs = {(line, a[1], b[1]) for line, ss in station_sequences(src) for a, b in pairwise(ss)}
        pairs.update((s.line, s.from_station, s.to_station) for s in network.segments if s.line == "Y")
        pairs |= {(line, b, a) for line, a, b in pairs}
        self.assertGreaterEqual(len(pairs), 247)
        ends = {}
        for line, a, b in sorted(pairs):
            with self.subTest(line=line, start=a, end=b):
                ride = dict(mode=f"捷運 {line} 往{b}", name=b, path=[pts[a], pts[b]], end=120, departure=0)
                route = {"legs": [ride]}
                render_routes([route], layers, {})
                self.assertEqual(route["missing"], 0)
                path = route["legs"][0]["path"]
                for name, point in [(a, path[0]), (b, path[-1])]:
                    self.assertLess(distance_m(point, pts[name]), 220)
                    self.assertLess(distance_m(point, ends.setdefault((line, name), point)), 1)
                if a in ("小南門", "頂埔"):
                    self.assertGreater(len(path), 3)

    def test_different_disconnected_tracks_never_join_by_straight_line(self):
        a, b = [121.5,25], [121.52,25]
        parts = [[a,[121.509,25]], [[121.511,25],b]]
        layers = {"mrt_routes":{"features":[{"id":"G","geometry":{"type":"MultiLineString","coordinates":parts}}]}}
        route = {"legs":[dict(mode="捷運 G 往乙",name="乙",path=[a,b],end=100)]}
        render_routes([route], layers, {})
        self.assertTrue(route["legs"][0]["missing"])
        self.assertEqual(route["legs"][0]["path"], [])
