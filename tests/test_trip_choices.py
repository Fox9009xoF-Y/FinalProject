import unittest
from backend.trip import plan

A, B, C = (121.5, 25), (121.51, 25.01), (121.55, 25)


class Choices(unittest.TestCase):
    def test_later_faster_and_farther_station(self):
        stops = [("近", (121.5001, 25)), ("甲", A)]
        rides = [(200, "捷運 G 往丙", [("甲", A, 200, 1400), ("丙", C, 1400)]),
                 (300, "捷運 G 往丙", [("甲", A, 300, 600), ("丙", C, 600)])]
        self.assertEqual(plan(A, C, [], stops, [], rides)["seconds"], 600)
        self.assertEqual(plan(stops[0][1], C, [], stops, [], rides)["seconds"], 600)

    def test_long_wait_and_three_distinct_choices(self):
        buses = [(str(i), (121.5 + i*.00001, 25)) for i in range(11)] + [("甲", A)]
        rides = [(1900, "公車 1", [("甲", A, 1900), ("丙", C, 2100)]),
                 (2200, "公車 2", [("甲", A, 2200), ("丙", C, 2500)])]
        self.assertEqual(plan(A, C, buses, [], [], rides)["seconds"], 2100)
        bikes = [("甲", A, 1, 1), ("丙", C, 1, 1)]
        from backend.trip import choices
        results = choices(A, C, buses, [], bikes, rides)
        self.assertEqual([r["seconds"] for r in results], [1577, 2100, 2500])
        self.assertEqual(len(choices(A, C, [], [], [], [])), 1)

    def test_geometry_and_intermediate_stops(self):
        from backend.trip_shapes import render_routes
        rides = [(50, "公車 1", [("甲", A, 50), ("乙", B, 120), ("丙", C, 220)])]
        route = plan(A, C, [("甲", A)], [], [], rides)
        bend = [121.505, 25.009]
        bus = {"features": [{"properties": {"RouteName": "1", "Direction": 0},
                             "geometry": {"type": "LineString", "coordinates": [A, bend, B, C]}}]}
        render_routes([route], {}, bus, lambda *args: None)
        self.assertEqual([s["name"] for s in route["legs"]], ["乙", "丙"])
        self.assertIn(bend, route["legs"][0]["path"])
        self.assertEqual(route["legs"][0]["end"], 120)
        self.assertEqual(route["legs"][0]["point"], B)
        direct = plan(A, C, [], [], [], [])
        render_routes([direct], {}, {}, lambda *args: None)
        self.assertFalse(direct["legs"][0]["path"])
        self.assertTrue(direct["missing"])

    def test_walking_and_cycling_geometry(self):
        from backend.trip_shapes import render_routes
        for bikes in [[], [("甲", A, 1, 0), ("丙", C, 0, 1)]]:
            route = plan(A, C, [], [], bikes, [])
            render_routes([route], {}, {}, lambda mode, a, b: [a, B, b])
            self.assertEqual(route["legs"][0]["path"][1], B)
            self.assertFalse(route["missing"])

    def test_connected_track_parts_without_shortcut(self):
        from backend.trip_shapes import transit_shape
        bend = (121.52,25.012)
        self.assertEqual([tuple(p) for p in transit_shape([[A,B],[C,bend,B]],A,C,100)], [A,B,bend,C])
        self.assertFalse(transit_shape([[A,B],[(121.53,25),C]],A,C,100))

    def test_route_engine_polyline_response(self):
        from backend.trip_shapes import _road
        from unittest.mock import patch
        import io, json
        encoded = "_izlhA~rlgdF_{geC~ywl@_kwzCn\u0060{nI"
        from backend.journey import _decode_polyline6
        points = _decode_polyline6(encoded)
        data = {"trip":{"legs":[{"shape":encoded}]}}
        with patch("backend.trip_shapes.urlopen", return_value=io.BytesIO(json.dumps(data).encode())):
            self.assertEqual(_road("http://127.0.0.1:8002","pedestrian",tuple(points[0]),tuple(points[-1])),points)

    def test_same_track_different_terminals_do_not_fill_two_slots(self):
        from backend.trip import choices
        rides = [(200, "捷運 O 往蘆洲", [("甲", A, 200, 500), ("丙", C, 500)]),
                 (320, "捷運 O 往迴龍", [("甲", A, 320, 600), ("丙", C, 600)]),
                 (400, "捷運 G 往松山", [("甲", A, 400, 700), ("丙", C, 700)])]
        options = choices(A, C, [], [("甲", A)], [], rides)
        self.assertEqual([r["seconds"] for r in options[:2]], [500, 700])
