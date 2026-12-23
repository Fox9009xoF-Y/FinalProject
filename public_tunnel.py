"""只在使用公開入口時建立 Quick Tunnel，分享頁只保存在本機。"""
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import webbrowser


def tunnel_url(line):
    match = re.search(r"(?<!\S)https://[a-z0-9-]+\.trycloudflare\.com(?=\s|$)", line)
    return match.group() if match else None


def share_page(url):
    if tunnel_url(url) != url:
        raise ValueError("無效的 Quick Tunnel 網址")
    sys.path.insert(0, str(Path(__file__).resolve().parent / ".webcorner-deps/public-qr"))
    try:
        import qrcode
        from qrcode.image.svg import SvgPathImage
    finally:
        sys.path.pop(0)
    qr = qrcode.make(url, image_factory=SvgPathImage).to_string().decode()
    return f"""<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>雙北轉乘服務網站｜公開分享</title>
    <style>
    body {{margin:0;background:#121a1e;color:#edf5f6;text-align:center;font:16px/1.6 system-ui}}
    main {{max-width:36rem;margin:6vh auto;padding:1.2rem}}
    svg {{display:block;margin:1.4rem auto;width:min(74vw,340px);height:auto;background:white;border-radius:12px}}
    a {{color:#87eac5;overflow-wrap:anywhere}} small {{color:#ffd169}}
    </style><main><h1>雙北轉乘服務網站</h1><small>公開分享 · 任何取得連結的人都能瀏覽</small>
    {qr}<a href="{url}">{url}</a><p>用手機相機掃描 QR Code 開啟網站</p>
    <p>在啟動視窗按 Ctrl+C 停止分享。重新啟動後請使用新網址。</p></main></html>"""


class PublicTunnel:
    def __init__(self):
        self.process = self.reader = self.folder = None
        self.stopping = False

    def start(self, origin):
        if origin != "http://127.0.0.1:8000":
            raise ValueError("僅允許分享本機網站")
        try:
            self.process = subprocess.Popen(
                ["cloudflared.exe", "tunnel", "--url", origin],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace",
                env={k:v for k,v in os.environ.items() if k != "OPENFUN_API_TOKEN"})
        except OSError as error:
            print(f"無法啟動 Cloudflare，僅開放本機使用。{error}", flush=True)
            return
        self.reader = Thread(target=self.read_output, daemon=True)
        self.reader.start()

    def read_output(self):
        shared = None
        for line in self.process.stdout:
            url = tunnel_url(line)
            if not url:
                if "ERR" in line or "failed" in line.lower():
                    print(line.rstrip(), flush=True)
                continue
            if url == shared or self.stopping:
                continue
            shared = url
            print(f"公開網址（無登入限制） {url}", flush=True)
            try:
                if not self.folder:
                    self.folder = TemporaryDirectory(prefix="dashboard-share-")
                page = Path(self.folder.name) / "share.html"
                page.write_text(share_page(url), encoding="utf-8")
                print(f"本機 QR Code {page}", flush=True)
                webbrowser.open(page.as_uri())
            except (ImportError, OSError, webbrowser.Error, ValueError) as error:
                print(f"無法顯示 QR Code，請使用上方公開網址。{error}", flush=True)
        if not self.stopping:
            print("Cloudflare 已停止，請檢查連線。本機網站仍可使用。", flush=True)

    def close(self):
        self.stopping = True
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.reader:
            self.reader.join(timeout=3)
        if self.folder:
            self.folder.cleanup()
