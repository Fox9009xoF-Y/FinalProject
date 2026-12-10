import asyncio
import gzip
import json
import unittest

from backend.fetcher import BUS_HOST, BUS_NETWORKS
from collect_bus import collect_snapshot, wait_seconds


class CollectBusTests(unittest.TestCase):
    def test_collects_unfiltered_feeds_and_keeps_negative_eta_status(self):
        requested = set()
        bus = {"BusID": "ABC-123", "RouteID": 99999, "GoBack": 3,
               "Latitude": 25.04, "Longitude": 121.52, "DataTime": "2026-12-10 09:00:00"}
        eta = {"StopID": 7, "RouteID": 99999, "GoBack": 3}

        async def fetch(url):
            requested.add(url)
            if url.endswith("GetBusData.gz"):
                rows = [bus]
            else:
                rows = [{**eta, "EstimateTime": seconds} for seconds in (60, 0, -1)]
                rows.append({**eta, "StopID": 8, "EstimateTime": -3})
            return gzip.compress(json.dumps({"BusInfo": rows}).encode())

        snapshot = asyncio.run(collect_snapshot(fetch))
        self.assertEqual(requested, {BUS_HOST + prefix + name for prefix in BUS_NETWORKS.values()
                                     for name in ("GetBusData.gz", "GetEstimateTime.gz")})
        for city in BUS_NETWORKS:
            self.assertEqual(snapshot["cities"][city]["vehicles"]["data"], [bus])
            etas = snapshot["cities"][city]["stop_etas"]["data"]
            self.assertEqual(etas, [{**eta, "EstimateTime": 0, "eta_seconds": 0},
                                    {**eta, "StopID": 8, "EstimateTime": -3, "eta_seconds": None}])

    def test_source_failure_is_reported_and_other_feeds_survive(self):
        async def fetch(url):
            if url.endswith("ntpcbus/GetBusData.gz"):
                raise OSError("offline")
            return []

        cities = asyncio.run(collect_snapshot(fetch))["cities"]
        self.assertEqual(cities["new_taipei"]["vehicles"], {"data": None, "error": "OSError"})
        self.assertEqual(cities["new_taipei"]["stop_etas"], {"data": [], "error": None})
        self.assertEqual(cities["taipei"]["vehicles"], {"data": [], "error": None})

    def test_interval_counts_from_cycle_start(self):
        self.assertEqual(wait_seconds(100, 100), 45)
        self.assertEqual(wait_seconds(100, 108), 37)
        self.assertEqual(wait_seconds(100, 148), 0)
