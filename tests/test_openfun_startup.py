import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from test_dashboard import get_json
from test_mrt_openfun import NOW, stalled


class OpenFunStartupTests(unittest.IsolatedAsyncioTestCase):
    def test_windows_launcher_can_prompt_without_showing_or_persisting_token(self):
        from launch_website import prepare_openfun_token

        script = (Path(__file__).resolve().parents[1] / "啟動網站.cmd").read_text(encoding="ascii")
        self.assertIn("launch_website.py --ask-openfun-token", script)
        read = Mock(return_value="  example-token  ")
        with patch.dict(os.environ, {}, clear=True), patch("sys.stdin.isatty", return_value=True):
            prepare_openfun_token(read)
            self.assertEqual(os.environ.get("OPENFUN_API_TOKEN"), "example-token")
            prepare_openfun_token(read)
            read.assert_called_once()
        with patch.dict(os.environ, {}, clear=True), patch("sys.stdin.isatty", return_value=False):
            prepare_openfun_token(read)
            self.assertNotIn("OPENFUN_API_TOKEN", os.environ)
            read.assert_called_once()
        with patch.dict(os.environ, {}, clear=True), patch("sys.stdin.isatty", return_value=True):
            prepare_openfun_token(Mock(return_value=""))
            self.assertNotIn("OPENFUN_API_TOKEN", os.environ)

    async def test_api_distinguishes_auth_timeout_rate_limit_and_recovery(self):
        from backend.main import create_app
        from backend.mrt_openfun import OpenFunClient

        client = OpenFunClient("example-token")
        connection = MagicMock()
        response = connection.getresponse.return_value.__enter__.return_value
        replies = iter((401, TimeoutError(), 429, stalled()))

        async def collect():
            value = next(replies)
            if isinstance(value, int):
                response.status = value
                return client.fetch()
            if isinstance(value, Exception):
                raise value
            return value

        app = create_app(offline=True, clock=lambda: NOW, arrival_collector=collect)
        with patch("backend.mrt_openfun.http.client.HTTPSConnection", return_value=connection):
            for reason in ("unauthorized", "timeout", "rate_limited", None):
                self.assertEqual(await app.state.refresh_arrivals_once(), reason is None)
                _, result = await get_json(app, "/api/mrt-schedule", "")
                self.assertEqual(result["arrival"]["BL"].get("reason"), reason)
                self.assertEqual(result["arrival"]["BL"]["status"], "error" if reason else "fresh")
                self.assertNotIn("example-token", str(result))
