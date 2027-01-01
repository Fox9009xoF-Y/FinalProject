"""離線模式，固定班表與時間，量測使用靜態步行矩陣的路線 API（無即時路網）。"""
from datetime import datetime
from hashlib import sha256
import json
from statistics import median
from time import perf_counter
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.main import create_app

TRIPS = (
    (121.5174745,25.0462432,121.5643036,25.0337553),
    (121.45035,25.17498,121.54188,24.98589),
    (121.5163987,25.045572,121.5610251,25.0316247),
    (121.445502,25.168266,121.4135,25.182),
)


def main():
    now = datetime.fromisoformat("2026-12-27T15:30:00+08:00")
    app = create_app(offline=True, clock=lambda: now)
    with patch("backend.routing_startup.available", return_value=False), TestClient(app) as client:
        times, hashes = [[],[]], {}
        for turn in range(4):
            for i, (x,y,u,v) in enumerate(TRIPS):
                t = perf_counter()
                response = client.get("/api/trip", params=dict(lon=x,lat=y,to_lon=u,to_lat=v))
                elapsed = 1000*(perf_counter()-t)
                response.raise_for_status()
                data = response.json()
                stats = data.pop("walking")
                if not stats["matrix"] or stats["live_pairs"] or not data["options"]:
                    raise ValueError((i,stats,data["missing"]))
                signature = sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
                if hashes.setdefault(i,signature) != signature:
                    raise AssertionError((i,turn,signature))
                times[int(turn>0)].append(elapsed)
                print(turn, i, round(elapsed, 1), stats["search_ms"], data["degraded"],
                      data["missing"], len(data["options"]), signature[:12], flush=True)
        print("median ms",*[round(median(t),2) for t in times])
        print("routes",sha256(json.dumps(hashes).encode()).hexdigest())


if __name__ == "__main__":
    main()
