import csv
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from youbike_integration import publish, refresh_city, station_availability


NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone(timedelta(hours=8)))


def payload(city, captured=NOW, count=3):
    station = {"sno": "001", "sna": "測試站", "lat": 25.04,
               "lng": 121.52 if city == "Taipei" else 121.46,
               "sbi": count, "bemp": 4, "act": 1,
               "eyb_quantity": "0", "mday": "20261210T120000"}
    return {"captured_at": captured.isoformat(), "data": [station]}


class YouBikeIntegrationTests(unittest.TestCase):
    def test_two_cities_share_ids_between_geojson_and_routing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for city in ("Taipei", "NewTaipei"):
                (root / city).mkdir()
                (root / city / "latest.json").write_text(json.dumps(payload(city)), encoding="utf-8")
            collection = publish(root)
            with (root / "bike.csv").open(encoding="utf-8", newline="") as source:
                rows = list(csv.DictReader(source))
            self.assertEqual(rows, [
                {"id": "NewTaipei:001", "lon": "121.46", "lat": "25.04"},
                {"id": "Taipei:001", "lon": "121.52", "lat": "25.04"},
            ])
            self.assertEqual({f["id"] for f in collection["features"]}, {r["id"] for r in rows})
            self.assertEqual(collection["features"][0]["properties"]["ebikes_available"], 0)
            self.assertEqual(collection["features"][1]["properties"]["bikes_available"], 3)
            self.assertEqual(collection["features"][1]["geometry"]["coordinates"], [121.52, 25.04])

    def test_failed_refresh_keeps_previous_city_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = payload("Taipei")
            with patch("youbike_integration.download", return_value=(old["data"], old["data"])):
                refresh_city(root, "Taipei", NOW)
            path = root / "Taipei" / "latest.json"
            previous = path.read_bytes()
            with patch("youbike_integration.download", return_value=([{"sno": "broken"}], [{"sno": "broken"}])):
                with self.assertRaises(ValueError):
                    refresh_city(root, "Taipei", NOW)
            self.assertEqual(path.read_bytes(), previous)

    def test_borrow_and_return_require_fresh_station_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for city, captured in (("Taipei", NOW), ("NewTaipei", NOW - timedelta(minutes=20))):
                (root / city).mkdir()
                (root / city / "latest.json").write_text(json.dumps(payload(city, captured)), encoding="utf-8")
            collection = publish(root)
            origin, destination = (121.52, 25.04), (121.46, 25.04)
            self.assertEqual(station_availability(collection, origin, destination, NOW)["availability"], "unverified")
            result = station_availability(collection, origin, (121.5201, 25.04), NOW)
            self.assertEqual(result["availability"], "available")
            self.assertEqual(result["rent_station"]["id"], "Taipei:001")
            self.assertEqual(result["return_station"]["id"], "Taipei:001")
