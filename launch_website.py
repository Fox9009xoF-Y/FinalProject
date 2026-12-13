"""Start the local dashboard and open it once HTTP is ready."""

import sys
import webbrowser

try:
    import fastapi
    import uvicorn
except ImportError as error:
    raise SystemExit(
        f"{error}\nInstall dependencies with:\n"
        "python -m pip install fastapi==0.116.1 uvicorn==0.35.0"
    ) from error


class WebsiteServer(uvicorn.Server):
    def __init__(self, config, *, page="/"):
        super().__init__(config)
        self.page = page

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if not self.started:
            return

        url = f"http://{self.config.host}:{self.config.port}{self.page}"
        print(f"Dashboard: {url}  (Ctrl+C to stop)", flush=True)
        try:
            webbrowser.open(url)
        except (OSError, webbrowser.Error):
            print(f"Open {url} in your browser.", file=sys.stderr)


if __name__ == "__main__":
    server = WebsiteServer(uvicorn.Config("backend.main:app", host="127.0.0.1", port=8000), page="/?view=metro")
    server.run()
    sys.exit(0 if server.started else 1)
