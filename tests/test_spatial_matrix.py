import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from build_spatial_matrix import Station, Valhalla, build, load_points, match


class MatrixTests(unittest.TestCase):
    def test_geodesic_radius_includes_boundary_and_multiple_candidates(self):
        from pyproj import Geod

        origin = Station("a", 121.53, 25.05)
        geod = Geod(ellps="WGS84")

        def point(name, azimuth, meters):
            lon, lat, _ = geod.fwd(origin.lon, origin.lat, azimuth, meters)
            return Station(name, lon, lat)

        for radius in (100, 150):
            with self.subTest(radius=radius):
                stations = [
                    point("outside", 90, radius + 0.001),
                    point("boundary", 90, radius),
                    point("inside", 225, radius - 0.001),
                ]
                pairs = list(match([origin], stations, radius))
                self.assertEqual([target.id for _, target, _ in pairs], ["boundary", "inside"])
                self.assertAlmostEqual(pairs[0][2], radius, places=5)

    def test_csv_preserves_identifiers_and_filters_bbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "points.csv"
            path.write_text("id,lon,lat\n001,121.53,25.05\n002,121.8,25.05\n", encoding="utf-8-sig")
            self.assertEqual(load_points(path), [Station("001", 121.53, 25.05)])
            for row in ("001,121.54,25.05", "002,nan,25.05", "002,25.05,121.53"):
                path.write_text(f"id,lon,lat\n001,121.53,25.05\n{row}\n", encoding="utf-8")
                with self.subTest(row=row), self.assertRaises(ValueError):
                    load_points(path)

    def test_valhalla_requests_bicycle_costing_and_parses_native_response(self):
        body = {"trip": {"summary": {"time": 12.5}, "legs": [{"shape": "??AA"}]}}
        with patch("build_spatial_matrix.LOCAL_HTTP.open",
                   return_value=io.BytesIO(json.dumps(body).encode())) as request:
            route = Valhalla("http://127.0.0.1:8002", 0.2)
            self.assertEqual(route(A, B),
                             {"status": "ok", "duration_seconds": 12.5, "polyline": "??AA"})
            sent = request.call_args.args[0]
            self.assertEqual(sent.full_url, "http://127.0.0.1:8002/route")
            self.assertEqual(sent.get_method(), "POST")
            payload = json.loads(sent.data)
            self.assertEqual(payload["costing"], "bicycle")
            self.assertEqual(payload["costing_options"]["bicycle"]["use_hills"], 0.2)
            self.assertEqual([(item["lon"], item["lat"]) for item in payload["locations"]],
                             [(A.lon, A.lat), (B.lon, B.lat)])
        with self.assertRaises(ValueError):
            Valhalla("https://routing.example.org", 0.2)

    def test_no_route_and_api_failure_are_distinct(self):
        route = Valhalla("http://localhost:8002", 0.2)
        unavailable = HTTPError("http://localhost:8002/route", 400, "", {},
                                io.BytesIO(b'{"error_code":442}'))
        with patch("build_spatial_matrix.LOCAL_HTTP.open", side_effect=unavailable):
            self.assertEqual(route(A, B), {"status": "unroutable", "error_code": 442,
                                            "duration_seconds": None, "polyline": None})
        broken = HTTPError("http://localhost:8002/route", 503, "", {},
                           io.BytesIO(b'{"error_code":442}'))
        with patch("build_spatial_matrix.LOCAL_HTTP.open", side_effect=broken):
            with self.assertRaises(RuntimeError):
                route(A, B)
        for body in ({}, {"trip": {"summary": {"time": -1}, "legs": [{"shape": "??AA"}]}},
                     {"trip": {"summary": {"time": 1}, "legs": [{"shape": "bad"}]}}):
            with self.subTest(body=body), patch("build_spatial_matrix.LOCAL_HTTP.open",
                   return_value=io.BytesIO(json.dumps(body).encode())):
                with self.assertRaises(RuntimeError):
                    route(A, B)

    def test_build_writes_two_directed_lookups_and_repeats_identically(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = []
            for filename, station in (("bus.csv", A), ("bike.csv", B), ("mrt.csv", C)):
                path = root / filename
                with path.open("w", encoding="utf-8", newline="") as stream:
                    csv.writer(stream).writerows([["id", "lon", "lat"], [station.id, station.lon, station.lat]])
                paths.append(path)

            calls = []

            def router(source, target):
                calls.append((source.id, target.id))
                return {"status": "ok", "duration_seconds": 22, "polyline": "??AA"}

            names = ("bus_to_bike_pairs.json", "bike_to_mrt_pairs.json")
            build(*paths, root / "first", router)
            self.assertEqual(calls, [(A.id, B.id), (B.id, C.id)])
            calls.clear()
            build(*paths, root / "second", router)
            for name, source, target, radius in zip(names, (A, B), (B, C), (150, 100)):
                expected = (root / "first" / name).read_bytes()
                self.assertEqual(expected, (root / "second" / name).read_bytes())
                matrix = json.loads(expected)
                self.assertEqual(matrix["radius_m"], radius)
                self.assertEqual(matrix["polyline_precision"], 6)
                self.assertEqual(matrix["pairs"][source.id][target.id]["duration_seconds"], 22)

            def failing_router(source, target):
                if source == B:
                    raise RuntimeError("engine unavailable")
                return router(source, target)

            with self.assertRaises(RuntimeError):
                build(*paths, root / "failed", failing_router)
            self.assertFalse((root / "failed").exists())
            with self.assertRaises(RuntimeError):
                build(*paths, root / "first", failing_router)
            self.assertTrue((root / "first" / names[0]).exists())


A = Station("bus-1", 121.53, 25.05)
B = Station("bike-1", 121.53, 25.0504)
C = Station("exit-1", 121.5301, 25.0504)
