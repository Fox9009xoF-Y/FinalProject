import asyncio
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[1]


class WebsiteLauncherTest(unittest.TestCase):
    def test_script_bounds_shutdown_wait_with_open_streams(self):
        import runpy
        import uvicorn

        def run(server):
            self.assertEqual(server.config.timeout_graceful_shutdown, 5)
            server.started = True

        with patch.object(uvicorn.Server, "run", autospec=True, side_effect=run), self.assertRaises(SystemExit):
            runpy.run_path(str(ROOT / "launch_website.py"), run_name="__main__")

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

    def test_accepts_metro_view_launch_url(self):
        import uvicorn
        from launch_website import WebsiteServer

        server = WebsiteServer(uvicorn.Config("backend.main:app", host="127.0.0.1", port=8000),
                               page="/?view=metro")
        server.started = True
        with patch.object(uvicorn.Server, "startup", new_callable=AsyncMock), \
             patch("launch_website.webbrowser.open") as browser:
            asyncio.run(server.startup())
        browser.assert_called_once_with("http://127.0.0.1:8000/?view=metro")

    def test_script_default_opens_the_view_with_all_layers(self):
        import runpy
        import uvicorn

        def run(server):
            server.started = True
            with patch.object(uvicorn.Server, "startup", new_callable=AsyncMock):
                asyncio.run(server.startup())

        with patch.object(uvicorn.Server, "run", autospec=True, side_effect=run), \
             patch("webbrowser.open") as browser, self.assertRaises(SystemExit) as result:
            runpy.run_path(str(ROOT / "launch_website.py"), run_name="__main__")
        self.assertEqual(result.exception.code, 0)
        browser.assert_called_once_with("http://127.0.0.1:8000/?view=all")
