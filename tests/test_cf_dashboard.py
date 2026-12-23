import gzip
import json
import re
import unittest
from datetime import timedelta
from unittest.mock import patch

from backend.main import ROOT, LiveCache, create_app
from backend.fetcher import FeedSample
from test_dashboard import BASE, bikes


async def request(app, path, encoding="identity"):
    messages = []

    async def send(message):
        messages.append(message)

    async def receive():
        return {"type": "http.request", "body": b""}

    await app({"type": "http", "method": "GET", "path": path, "query_string": b"",
               "headers": [(b"accept-encoding", encoding.encode())]}, receive, send)
    assert messages[0]["status"] == 200
    return dict(messages[0]["headers"]), b"".join(m.get("body", b"") for m in messages)


class DashboardDelivery(unittest.IsolatedAsyncioTestCase):
    async def test_both_pages_embed_the_complete_style(self):
        app = create_app(offline=True)
        style = json.loads((ROOT / "basemap.style.json").read_text(encoding="utf-8"))
        for path in ["/", "/index.html"]:
            headers, body = await request(app, path)
            self.assertIn(b"no-cache", headers[b"cache-control"])
            script = re.search(r'<script id="basemap-style" type="application/json">(.*?)</script>',
                               body.decode(), re.S)
            self.assertIsNotNone(script)
            self.assertEqual(json.loads(script[1]), style)

    async def test_shared_gzip_json_and_refresh(self):
        now = BASE

        async def collect():
            return {"taipei": FeedSample(bikes()[:1])}

        app = create_app(offline=True, collector=collect, clock=lambda: now)
        await app.state.refresh_once()
        for path in ["/api/live", "/api/mrt-schedule"]:
            headers, compressed = await request(app, path, "br, gzip")
            self.assertEqual(headers.get(b"content-encoding"), b"gzip")
            self.assertIn(b"accept-encoding", headers[b"vary"].lower())
            with patch.object(LiveCache, "snapshot", side_effect=AssertionError("重建交通快照")), \
                 patch("gzip.compress", side_effect=AssertionError("重複壓縮")):
                self.assertEqual((await request(app, path, "gzip"))[1], compressed)
                plain_headers, plain = await request(app, path, "gzip;q=0, identity")
                self.assertNotIn(b"content-encoding", plain_headers)
                self.assertEqual(gzip.decompress(compressed), plain)
        now += timedelta(seconds=45)
        await app.state.refresh_once()
        self.assertEqual(json.loads((await request(app, "/api/live"))[1])["timestamp"], now.isoformat())
        self.assertEqual(json.loads((await request(app, "/api/mrt-schedule"))[1])["server_time"], now.isoformat())
