"""只由 Windows 網站啟動器啟用，監看本機 Valhalla。"""
import json
from http.client import HTTPException
import os
from pathlib import Path
import subprocess
from threading import Event, Thread
from time import sleep
from urllib.request import urlopen


URL = "http://127.0.0.1:8002"
CONTAINER = "taipei-valhalla"
_monitor = None


def available():
    return _monitor is None or _monitor.ready.is_set()


class Monitor:
    def __init__(self):
        self.ready = Event()
        self.desktop_requested = False
        self.container_requested = False
        self.started = False
        self.message = ""

    def report(self, message):
        if message != self.message:
            self.message = message
            print(message, flush=True)

    def healthy(self):
        try:
            with urlopen(URL + "/status", timeout=1) as response:
                status = json.load(response)
                return isinstance(status, dict) and bool(status.get("version")) and status.get("has_tiles", True)
        except (OSError, ValueError, HTTPException):
            return False

    def docker(self, *args):
        # 固定本機 Linux 引擎，不能因使用者切換 Docker context 而操作遠端。
        try:
            result = subprocess.run(
                ["docker.exe", "--host", "npipe:////./pipe/dockerDesktopLinuxEngine", *args],
                capture_output=True, timeout=5, encoding="utf-8", errors="replace",
                env={k: v for k, v in os.environ.items() if k not in {"DOCKER_CONTEXT", "DOCKER_HOST", "OPENFUN_API_TOKEN"}},
            )
            return result.stdout.strip() if result.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            return None

    def open_desktop(self):
        try:
            running = subprocess.run(["tasklist.exe", "/FI", "IMAGENAME eq Docker Desktop.exe", "/NH"],
                                     capture_output=True, timeout=3)
            if b"docker desktop.exe" in running.stdout.lower():
                return
        except (OSError, subprocess.TimeoutExpired):
            pass
        for root, folder in [("LOCALAPPDATA", "Programs/DockerDesktop"), ("ProgramFiles", "Docker/Docker")]:
            if not os.getenv(root):
                continue
            executable = Path(os.environ[root]) / folder / "Docker Desktop.exe"
            if executable.is_file():
                try:
                    subprocess.Popen([str(executable)], cwd=executable.parent,
                                     env={k: v for k, v in os.environ.items() if k != "OPENFUN_API_TOKEN"})
                    return
                except OSError:
                    continue
        self.report("無法啟動 Docker Desktop，請確認安裝位置。")

    def tick(self):
        if self.healthy():
            self.started = True
            self.ready.set()
            self.report("Valhalla 路網已就緒。")
            return
        self.ready.clear()
        if self.started:
            # 使用者之後手動停止服務時，不反覆強制開啟。
            self.report("路網暫時離線，先用估算，恢復後自動切回。")
            return
        if self.docker("info", "--format", "{{.ServerVersion}}") is None:
            if not self.desktop_requested:
                self.desktop_requested = True
                self.report("等待 Docker Desktop 啟動…")
                self.open_desktop()
            return
        state = self.docker("inspect", "--type", "container", "--format", "{{.State.Status}}", CONTAINER)
        if state in ("created", "exited") and not self.container_requested:
            self.report("正在啟動 taipei-valhalla…")
            self.container_requested = self.docker("start", CONTAINER) is not None
        elif state is None:
            self.report("無法讀取 taipei-valhalla 容器，請依 ROUTING.md 確認本機路網。")
        else:
            self.report(f"taipei-valhalla 狀態為 {state}，等待路網回應…")

    def run(self):
        while True:
            self.tick()
            sleep(10 if self.started else 2)

    def wait(self, seconds):
        return self.ready.wait(seconds)


def start_routing():
    global _monitor
    if (_monitor is not None or os.getenv("DASHBOARD_OFFLINE") == "1"
            or os.getenv("VALHALLA_URL", URL).rstrip("/") != URL):
        return
    _monitor = Monitor()
    print("正在檢查本機路網，最多等待 60 秒…", flush=True)
    Thread(target=_monitor.run, name="valhalla-monitor", daemon=True).start()
    if not _monitor.wait(60):
        print("路網尚未就緒，網站先以估算模式啟動，背景繼續檢查。", flush=True)
