import io
import unittest
from email.message import Message
from unittest.mock import patch

from youbike_fetcher import download, normalize, parse_records


class FakeResponse:
    def __init__(self, body: bytes, content_type: str):
        self.body = body
        self.headers = Message()
        self.headers["Content-Type"] = content_type

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.body


class YouBikeFetcherTests(unittest.TestCase):
    def test_parse_records_accepts_api_retval_wrapper(self):
        station = {"sno": "001", "sna": "測試站"}
        self.assertEqual(parse_records({"retCode": 1, "retVal": [station]}), [station])

    def test_parse_records_accepts_station_keyed_object(self):
        station = {"sno": "001", "sna": "測試站"}
        self.assertEqual(parse_records({"001": station}), [station])

    def test_parse_records_rejects_empty_feed(self):
        with self.assertRaisesRegex(ValueError, "沒有回傳站點資料"):
            parse_records([])

    def test_normalize_maps_taipei_fields_and_ebike_count(self):
        station = {
            "sno": "001",
            "sna": "測試站",
            "sarea": "中正區",
            "quantity": 20,
            "available_rent_bikes": 7,
            "available_return_bikes": 13,
            "act": 1,
            "mday": "20261207120000",
            "latitude": 25.0,
            "longitude": 121.5,
            "sbi_detail": {"eyb": "2"},
        }
        result = normalize(station, "臺北市", "2026-12-07T12:00:00+08:00")
        self.assertEqual(result["station_id"], "001")
        self.assertEqual(result["bikes_available"], 7)
        self.assertEqual(result["ebikes_available"], "2")
        self.assertEqual(result["docks_available"], 13)
        self.assertEqual(result["total_docks"], 20)

    def test_download_reads_city_csv_feed(self):
        body = "sno,sna,sbi_quantity,bemp\n001,測試站,7,13\n".encode("utf-8")
        response = FakeResponse(body, "text/csv; charset=utf-8")
        with patch("youbike_fetcher.urlopen", return_value=response):
            records, payload = download("https://example.test/stations.csv")
        self.assertEqual(records[0]["sbi_quantity"], "7")
        self.assertEqual(payload, records)


if __name__ == "__main__":
    unittest.main()
