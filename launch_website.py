"""Start the local dashboard and open it once HTTP is ready."""

import os
import sys
import warnings
import webbrowser
from getpass import GetPassWarning, getpass

try:
    import fastapi
    import opencc
    import uvicorn
except ImportError as error:
    raise SystemExit(
        f"{error}\nInstall dependencies with:\n"
        "python -m pip install fastapi==0.116.1 uvicorn==0.35.0 opencc-python-reimplemented==0.1.7"
    ) from error


def prepare_openfun_token(read_token=getpass):
    if (os.environ.get("OPENFUN_API_TOKEN", "").strip() or os.environ.get("DASHBOARD_OFFLINE") == "1"
            or not sys.stdin.isatty()):
        return
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            token = read_token("歐噴 API token（輸入時不顯示，直接按 Enter 可略過）：").strip()
    except (EOFError, GetPassWarning):
        return
    if token:
        os.environ["OPENFUN_API_TOKEN"] = token


class WebsiteServer(uvicorn.Server):
    def __init__(self, config, *, page="/", tunnel=None):
        super().__init__(config)
        self.page = page
        self.tunnel = tunnel

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if not self.started:
            return

        origin = f"http://{self.config.host}:{self.config.port}"
        if self.tunnel:
            self.tunnel.start(origin)
        url = origin + self.page
        print(f"Dashboard: {url}  (Ctrl+C to stop)", flush=True)
        try:
            webbrowser.open(url)
        except (OSError, webbrowser.Error):
            print(f"Open {url} in your browser.", file=sys.stderr)


if __name__ == "__main__":
    if "--ask-openfun-token" in sys.argv[1:]:
        prepare_openfun_token()
    if "--start-routing" in sys.argv[1:]:
        from backend.routing_startup import start_routing
        start_routing()
    config = uvicorn.Config("backend.main:app", host="127.0.0.1", port=8000, timeout_graceful_shutdown=5)
    tunnel = None
    if "--public" in sys.argv[1:]:
        from public_tunnel import PublicTunnel
        tunnel = PublicTunnel()
    server = WebsiteServer(config, page="/?view=all", tunnel=tunnel)
    try:
        server.run()
    finally:
        if tunnel:
            tunnel.close()
    sys.exit(0 if server.started else 1)
