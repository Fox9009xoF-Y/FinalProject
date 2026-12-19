import csv
import tempfile
import unittest
from pathlib import Path

import anyio

from mrt_module import MrtExit, MrtNetwork, Segment
from test_dashboard import get_json


class MrtMapTests(unittest.IsolatedAsyncioTestCase):
    async def test_dashboard_revalidates_its_page_and_static_assets(self):
        from backend.main import create_app

        app = create_app(offline=True)
        for path, query in (("/", b"view=metro"), ("/index.html", b""), ("/app.js", b""), ("/style.css", b"")):
            with self.subTest(path=path):
                messages = []

                async def send(message):
                    messages.append(message)

                async def receive():
                    return {"type": "http.request", "body": b""}

                scope = {"type": "http", "method": "GET", "path": path, "root_path": "", "query_string": query,
                         "headers": [], "scheme": "http", "server": ("127.0.0.1", 8000), "client": ("127.0.0.1", 1)}
                with anyio.fail_after(5):
                    await app(scope, receive, send)
                self.assertEqual(messages[0]["status"], 200)
                self.assertIn(b"no-cache", dict(messages[0]["headers"])[b"cache-control"])
                if path == "/":
                    body = b"".join(message.get("body", b"") for message in messages)
                    self.assertIn(b'./app.js?v=', body)
                    self.assertIn(b'./style.css?v=', body)

    async def test_dashboard_api_serves_existing_lines_stations_and_exits(self):
        from backend.main import create_app

        app = create_app(offline=True)
        status, layers = await get_json(app, "/api/mrt-map", "")
        self.assertEqual(status, 200)
        self.assertEqual(set(layers), {"mrt_routes", "mrt_stations", "mrt_exits"})
        self.assertTrue(all(layer["type"] == "FeatureCollection" for layer in layers.values()))
        routes = layers["mrt_routes"]["features"]
        self.assertEqual({f["id"] for f in routes}, {"BR", "R", "G", "O", "BL", "Y"})
        self.assertTrue(all(f["geometry"]["type"] == "MultiLineString" for f in routes))
        stations = {f["id"]: f for f in layers["mrt_stations"]["features"]}
        self.assertEqual(len(stations), 119)
        self.assertIn("R10", stations["台北車站"]["properties"]["codes"])
        exits = {f["id"]: f for f in layers["mrt_exits"]["features"]}
        self.assertEqual(len(exits), 390)
        self.assertEqual(exits["頂埔:1"]["geometry"]["coordinates"], [121.4183364, 24.9593267])
        self.assertTrue(exits["頂埔:1"]["properties"]["has_elevator"])

    async def test_dashboard_uses_real_twd97_metro_routes_in_wgs84_with_line_colors(self):
        from backend.main import create_app

        _, layers = await get_json(create_app(offline=True), "/api/mrt-map", "")
        routes = {feature["id"]: feature for feature in layers["mrt_routes"]["features"]}
        self.assertEqual(set(routes), {"BR", "R", "G", "O", "BL", "Y"})
        self.assertEqual(routes["R"]["properties"]["name"], "淡水信義線")
        self.assertEqual(routes["R"]["properties"]["color"], "#ec5556")
        coordinates = routes["R"]["geometry"]["coordinates"]
        self.assertGreater(sum(len(part) for part in coordinates), 900)
        self.assertAlmostEqual(coordinates[0][0][0], 121.4437882865, places=6)
        self.assertAlmostEqual(coordinates[0][0][1], 25.1690862503, places=6)
        all_points = [point for route in routes.values() for part in route["geometry"]["coordinates"]
                      for point in part]
        self.assertTrue(all(120 <= lon <= 122 and 24 <= lat <= 26 for lon, lat in all_points))

    async def test_station_colors_match_routes_and_exit_markers_use_digits(self):
        from backend.main import create_app

        _, layers = await get_json(create_app(offline=True), "/api/mrt-map", "")
        colors = {route["id"]: route["properties"]["color"] for route in layers["mrt_routes"]["features"]}
        stations = {feature["id"]: feature["properties"] for feature in layers["mrt_stations"]["features"]}
        self.assertEqual([stations["台北車站"][k] for k in ("color", "secondary_color")], [colors["BL"], colors["R"]])
        self.assertEqual(stations["淡水"]["color"], colors["R"])
        self.assertEqual(stations["淡水"]["secondary_color"], "")
        exits = [feature["properties"] for feature in layers["mrt_exits"]["features"]]
        self.assertTrue(all(exit["label"].isdigit() for exit in exits))
        self.assertIn(("M5", "5"), [(exit["exit_id"], exit["label"]) for exit in exits])

    def test_connections_keep_gaps_and_do_not_duplicate_reverse_routes(self):
        from backend.mrt_map import build_mrt_map

        exits = {name: (MrtExit(f"{name}:1", name, "1", f"{name}站出口1", pos, None, None),)
                 for name, pos in (("甲", (121.0, 25.0)), ("丙", (121.2, 25.0)), ("丁", (121.3, 25.0)))}
        exits["丁"] += (MrtExit("丁:2", "丁", "2", "丁站出口2", (121.5, 25.0), True, False),)
        network = MrtNetwork(exits, {}, {}, {}, {Segment("Y", "甲", "丁"): 100}, {})
        with tempfile.TemporaryDirectory() as directory:
            station_source = Path(directory) / "stations.csv"
            with station_source.open("w", encoding="utf-8", newline="") as stream:
                csv.writer(stream).writerows([
                    ["LineID", "Stations"],
                    ["R", "'{'1,R01,甲站','2,R02,乙站','3,R03,丙站','4,R04,丁站'}'"],
                    ["R", "'{'1,R04,丁站','2,R03,丙站','3,R02,乙站','4,R01,甲站'}'"],
                ])
            layers = build_mrt_map(network, station_source)
        lines = {f["id"]: f["geometry"]["coordinates"] for f in layers["mrt_routes"]["features"]}
        self.assertEqual(lines["R"], [[[121.2, 25.0], [121.4, 25.0]]])
        self.assertEqual(lines["Y"], [[[121.0, 25.0], [121.4, 25.0]]])
        stations = {f["id"]: f for f in layers["mrt_stations"]["features"]}
        self.assertNotIn("乙", stations)
        self.assertEqual(stations["丁"]["geometry"]["coordinates"], [121.4, 25.0])
