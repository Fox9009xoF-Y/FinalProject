import asyncio
import os
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock, patch


class PublicLaunch(unittest.TestCase):
    def test_separate_entry(self):
        local = Path("啟動網站.cmd").read_text(encoding="ascii")
        self.assertNotIn("--public", local)
        public = Path("啟動公開網站.cmd").read_text(encoding="ascii")
        self.assertIn("--ask-openfun-token --start-routing --public", public)
        self.assertIn("qrcode", public)

    def test_only_publish_when_listening(self):
        from launch_website import WebsiteServer
        import uvicorn
        tunnel = Mock()
        server = WebsiteServer(uvicorn.Config("backend.main:app", host="127.0.0.1", port=8000), tunnel=tunnel)
        with patch.object(uvicorn.Server, "startup", new_callable=AsyncMock), patch("webbrowser.open"):
            asyncio.run(server.startup())
            tunnel.start.assert_not_called()
            server.started = True
            asyncio.run(server.startup())
            tunnel.start.assert_called_once_with("http://127.0.0.1:8000")

    def test_share_only_cloudflare_host_and_generate_local_qr(self):
        from public_tunnel import tunnel_url, share_page
        url = "https://example-123.trycloudflare.com"
        for invalid in ["https://trycloudflare.com", url+".invalid", "http://example.trycloudflare.com", url+"@bad.org"]:
            self.assertIsNone(tunnel_url(invalid))
        self.assertEqual(tunnel_url("INF |  "+url+"   |"), url)
        page = share_page(url)
        self.assertIn("<svg", page)
        self.assertIn(url, page)
        self.assertIn("公開", page)
        self.assertNotIn("<script", page)

    def test_only_owned_process_is_stopped_and_token_is_private(self):
        from public_tunnel import PublicTunnel
        with patch("public_tunnel.subprocess.Popen") as popen, patch("public_tunnel.Thread"), \
             patch.dict(os.environ, {"OPENFUN_API_TOKEN":"secret"}):
            child = popen.return_value
            child.poll.return_value = None
            tunnel = PublicTunnel()
            tunnel.start("http://127.0.0.1:8000")
            self.assertEqual(popen.call_args.args[0][-2:], ["--url","http://127.0.0.1:8000"])
            self.assertNotIn("OPENFUN_API_TOKEN", popen.call_args.kwargs["env"])
            tunnel.close()
            child.terminate.assert_called_once()
