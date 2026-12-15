"""Offline arrival estimates from prepared, directed road sections."""

import json
import math
import sys
from datetime import datetime, timedelta


MAX_TRAFFIC_AGE = timedelta(minutes=5)


def estimate_arrival(sections, traffic, now):
    """Use remaining road distance and add dwell at intermediate stops only.

    Each section supplies baseline driving seconds for its remaining distance.
    Each traffic observation represents one road link and travel direction.
    """
    if now.utcoffset() is None:
        raise ValueError("now requires a time zone")

    latest = {}
    for report in traffic:
        try:
            observed_at = datetime.fromisoformat(report["observed_at"])
            if observed_at.utcoffset() is None or not now - MAX_TRAFFIC_AGE <= observed_at <= now:
                continue
            key = (report["link_id"], report["direction"])
            speed = report.get("speed_kmh")
            speed = speed if type(speed) in (int, float) and math.isfinite(speed) and speed > 0 else None
        except (KeyError, TypeError, ValueError):
            continue
        previous = latest.get(key)
        if previous is None or observed_at > previous[0]:
            latest[key] = (observed_at, speed)
        elif observed_at == previous[0] and previous[1] != speed:
            latest[key] = (observed_at, None)

    elapsed = covered = total = 0
    for section in sections:
        distance = section["remaining_m"]
        baseline = section["baseline_s"]
        dwell = section["dwell_after_s"]
        if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0
               for value in (distance, baseline, dwell)):
            raise ValueError("section distance, baseline time and dwell must be finite and nonnegative")
        elapsed += dwell
        if distance == 0:
            continue
        total += distance
        _, speed = latest.get((section["link_id"], section["direction"]), (None, None))
        if speed is None:
            elapsed += baseline
        else:
            covered += distance
            elapsed += distance * 3.6 / speed

    return {"eta_seconds": math.ceil(elapsed) if covered or total == 0 else None,
            "traffic_distance_m": covered, "total_distance_m": total}


if __name__ == "__main__":
    payload = json.load(sys.stdin)
    result = estimate_arrival(payload["sections"], payload["traffic"], datetime.fromisoformat(payload["now"]))
    print(json.dumps(result, allow_nan=False))
