"""開發驗收：另開 localhost 8030，不動原網站與矩陣。"""

import asyncio
import json
from datetime import datetime
from functools import lru_cache
from time import perf_counter
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
import uvicorn
from backend.main import app, RefreshRequest, ROOT, TAIPEI
from backend.trip import services
from backend.trip_shapes import render_routes
from backend.journey import _position_on_line, distance_m
from launch_website import WebsiteServer

check = FastAPI(lifespan=app.router.lifespan_context)


@lru_cache(maxsize=1)
def geometry():
    return json.loads((ROOT / "bus_routes.geojson").read_text("utf8"))


def sample(snapshot):
    rides = services(snapshot, None, {}, datetime.now(TAIPEI))[3]
    vehicles = snapshot["bus_vehicles"]["features"]
    by_route = {(s[0][4], s[0][6], s[0][5]): (m, s) for _, m, s in rides if s}
    for v in sorted(vehicles, key=lambda f: f["properties"]["route_name"] != "234"):
        p = v["properties"]
        k = (v["id"].split(":")[0], p["route_id"], p["direction"])
        if k not in by_route:
            continue
        mode, stops = by_route[k]
        pt = v["geometry"]["coordinates"]
        for j in range(1, len(stops) - 5):
            a, b = stops[j - 1 : j + 1]
            if (
                not b[3]
                or not 1 <= b[3] <= 180
                or distance_m(pt, b[1]) > 550
                or distance_m(pt, b[1]) < 65
            ):
                continue
            if _position_on_line(pt, [a[1], b[1]])[0] > 130:
                continue
            via = [(s[0], s[1], s[2] - a[2]) for s in stops[j : j + 6]]
            route = {
                "legs": [
                    dict(
                        mode=mode,
                        city=k[0],
                        route_id=k[1],
                        direction=k[2],
                        departure=0,
                        name=via[-1][0],
                        end=via[-1][2],
                        path=[a[1], via[-1][1]],
                        via=via,
                    )
                ]
            }
            render_routes([route], {}, geometry())
            if route["missing"]:
                continue
            path = route["legs"][0]["path"]
            pos = _position_on_line(pt, path)
            if pos[0] < 45 and pos[1] > 10:
                return RefreshRequest(
                    vehicle=v["id"], destination=via[-1][1], legs=route["legs"]
                )
    raise HTTPException(409, "目前沒有可比對的六站公車快照")


@check.get("/verify")
async def verify():
    endpoints = {
        r.path: r.endpoint
        for r in app.routes
        if r.path in ("/api/live", "/api/trip/recheck")
    }
    snapshot = await endpoints["/api/live"]()
    data = await asyncio.to_thread(sample, snapshot)
    start = perf_counter()
    result = await endpoints["/api/trip/recheck"](data)
    elapsed = round((perf_counter() - start) * 1000)
    return {
        "snapshot": snapshot["timestamp"],
        "vehicles": len(snapshot["bus_vehicles"]["features"]),
        "mode": data.legs[0].mode,
        "stops": [s.name for s in data.legs],
        "original": result["original"]["seconds"],
        "alternative": (result["alternative"] or {}).get("seconds"),
        "saving": result["saving"],
        "missing": result["original"]["missing"],
        "alight": result["alight"],
        "ms": elapsed,
        "modes": [leg["mode"] for leg in (result["alternative"] or {}).get("legs",[])],
        "engine_ms": result["total_ms"],
    }


@check.get("/mobile", response_class=HTMLResponse)
async def mobile():
    return '<title>手機版驗收</title><iframe width="390" height="844" src="/?view=all"></iframe>'


check.mount("/", app)

if __name__ == "__main__":
    WebsiteServer(
        uvicorn.Config(check, host="127.0.0.1", port=8030), page="/?view=all"
    ).run()
