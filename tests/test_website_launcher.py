import asyncio
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[1]


class WebsiteLauncherTest(unittest.TestCase):
    def test_windows_entry_point(self):
        script = (ROOT / "啟動網站.cmd").read_text(encoding="ascii")
        self.assertIn('pushd "%~dp0"', script)
        self.assertIn("launch_website.py", script)

    def test_browser_opens_only_after_server_starts(self):
        import uvicorn
        from launch_website import WebsiteServer

        server = WebsiteServer(uvicorn.Config("backend.main:app", host="127.0.0.1", port=8123))

        async def starts(sockets=None):
            browser.assert_not_called()
            server.started = True

        with patch.object(uvicorn.Server, "startup", new_callable=AsyncMock) as startup:
            with patch("launch_website.webbrowser.open") as browser:
                asyncio.run(server.startup())
                browser.assert_not_called()
                startup.side_effect = starts
                asyncio.run(server.startup())
                browser.assert_called_once_with("http://127.0.0.1:8123/")
