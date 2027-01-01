import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import place_search
from backend.main import create_app
from build_places import write_db


class PlaceCache(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "places.sqlite3"
        write_db(self.path, [("shop", str(i), "臺北咖啡", "", "", "臺北市", x, 25)
                            for i, x in enumerate((121.5,121.55))], {})
        self.client = TestClient(create_app(offline=True,places_path=self.path))
        self.addCleanup(self.client.close)
        self.search = self.enterContext(patch.object(place_search, "search", wraps=place_search.search))

    def query(self, q="台北咖啡", **params):
        return self.client.get("/api/places/search", params=dict(q=q,**params))

    def test_key_and_expiry(self):
        with patch("backend.place_search.monotonic",return_value=2) as now:
            a = self.query(lon=121.5,lat=25).json()
            self.assertEqual(a, self.query(" 臺 北 咖啡",lon=121.5,lat=25).json())
            self.assertEqual(self.search.call_count,1)
            self.assertEqual(self.query(lon=121.55,lat=25).json()["results"][0]["source_id"],"1")
            self.assertEqual(len(self.query(lon=121.55,lat=25,limit=1).json()["results"]),1)
            self.assertIsNone(self.query().json()["results"][0]["distance_m"])
            self.assertEqual(self.search.call_count,4)
            now.return_value = 305
            self.query()
            self.assertEqual(self.search.call_count,5)

    def test_main_and_optional_file_refresh(self):
        self.query()
        self.query()
        self.assertEqual(self.search.call_count,1)
        for suffix in (".aliases.sqlite3",".details.sqlite3"):
            self.path.with_suffix(suffix).touch()
            self.query()
        self.assertEqual(self.search.call_count,3)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DELETE FROM places")
            db.commit()
        self.assertEqual(self.query().json()["results"],[])

    def test_no_cached_failure_or_unbounded_growth(self):
        self.search.side_effect = sqlite3.OperationalError()
        self.assertEqual(self.query().status_code,503)
        self.search.side_effect = None
        self.assertEqual(len(self.query().json()["results"]),2)
        self.query()
        self.assertEqual(self.search.call_count,2)
        self.search.return_value = {"results":[], "partial_window_limited":False}
        for i in range(256):
            self.query(str(i))
        self.query()
        self.assertEqual(self.search.call_count,259)
