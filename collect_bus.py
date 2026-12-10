"""每 45 秒將雙北公車 GPS 和站牌 ETA 寫入 JSON Lines。"""

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from backend.fetcher import BUS_HOST, BUS_NETWORKS, TAIPEI, fetch_bytes, field, location, records
from backend.routing_engine import POLL_INTERVAL_SECONDS


def vehicle_positions(payload):
    positions = []
    rows = records(payload)
    for row in rows:
        try:
            field(row, "BusID")
            lon, lat = location(row["Longitude"], row["Latitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if lon and lat:
            positions.append({**row, "Longitude": lon, "Latitude": lat})
    if rows and not positions:
        raise ValueError("公車來源沒有有效定位")
    return positions


def next_arrivals(payload):
    arrivals = {}
    rows = records(payload)
    for row in rows:
        try:
            key = tuple(str(field(row, name)) for name in ("RouteID", "GoBack", "StopID"))
        except KeyError:
            continue
        try:
            seconds = int(field(row, "EstimateTime"))
        except (KeyError, TypeError, ValueError):
            seconds = -1
        previous = arrivals.get(key)
        eta = seconds if seconds >= 0 else None
        if previous is None or (
            eta is not None and (previous["eta_seconds"] is None or eta < previous["eta_seconds"])
        ):
            arrivals[key] = {**row, "eta_seconds": eta}
    if rows and not arrivals:
        raise ValueError("公車來源不含站牌識別欄位")
    return list(arrivals.values())


async def collect_snapshot(fetch=fetch_bytes):
    async def capture(url, transform):
        try:
            return {"data": transform(await fetch(url)), "error": None}
        except (OSError, EOFError, ValueError, TypeError, KeyError) as error:
            return {"data": None, "error": type(error).__name__}

    async def collect_city(city, prefix):
        base = BUS_HOST + prefix
        vehicles, etas = await asyncio.gather(
            capture(base + "GetBusData.gz", vehicle_positions),
            capture(base + "GetEstimateTime.gz", next_arrivals),
        )
        return city, {"vehicles": vehicles, "stop_etas": etas}

    started = datetime.now(TAIPEI).isoformat()
    cities = await asyncio.gather(*(collect_city(city, prefix) for city, prefix in BUS_NETWORKS.items()))
    return {"collected_at": started, "cities": dict(cities)}


def wait_seconds(started, now):
    return max(0, POLL_INTERVAL_SECONDS - (now - started))


async def run(output, once):
    loop = asyncio.get_running_loop()
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("a", encoding="utf-8") as stream:
        while True:
            started = loop.time()
            snapshot = await collect_snapshot()
            stream.write(json.dumps(snapshot, ensure_ascii=False) + "\n")
            stream.flush()
            successful = True
            for city, feeds in snapshot["cities"].items():
                for name, feed in feeds.items():
                    status = feed["error"] or f"{len(feed['data'])} 筆"
                    successful = successful and feed["error"] is None
                    print(f"{snapshot['collected_at']} {city} {name} {status}", flush=True)
            if once:
                return 0 if successful else 1
            await asyncio.sleep(wait_seconds(started, loop.time()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("bus_snapshots.jsonl"), help="資料輸出路徑")
    parser.add_argument("--once", action="store_true", help="只採集一次")
    args = parser.parse_args()
    try:
        return asyncio.run(run(args.output, args.once))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
