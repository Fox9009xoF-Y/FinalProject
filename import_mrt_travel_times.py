"""匯入臺北市資料大平臺的相鄰站有向行駛時間。"""

import argparse
import json
from pathlib import Path

from import_mrt_exits import source_rows
from mrt_module import load_json, station_key


SERVICE_LINES = {
    "淡水-廣慈/奉天宮": "R",
    "北投-大安": "R",
    "北投-新北投": "R",
    "松山-新店": "G",
    "松山-台電大樓": "G",
    "七張-小碧潭": "G",
    "南港展覽館-頂埔": "BL",
    "南港展覽館-亞東醫院": "BL",
    "動物園-南港展覽館": "BR",
    "南勢角-蘆洲": "O",
    "南勢角-迴龍": "O",
    "新北產業園區-大坪林": "Y",
}


def import_travel_times(source, output):
    segments = {}
    for row in source_rows(source):
        service = row["stationbus"].strip().replace("臺", "台")
        line = SERVICE_LINES.get(service)
        if line is None:
            raise ValueError(f"營運區間 {service} 缺少路線代碼對應")
        origin = station_key(row["stationA"].strip().removeprefix("捷運"))
        destination = station_key(row["stationB"].strip().removeprefix("捷運"))
        seconds = int(row["traveltime"])
        if seconds <= 0 or origin == destination:
            raise ValueError(f"無效的站間行駛時間：{line} {origin} → {destination}")
        key = (line, origin, destination)
        if segments.setdefault(key, seconds) != seconds:
            raise ValueError(f"行駛時間不一致：{line} {origin} → {destination}")
    if not segments:
        raise ValueError("來源沒有相鄰站行駛時間")

    data = load_json(output) if output.exists() else {"station_types": {}, "transfers": []}
    data["segments"] = [
        {"line": line, "from_station": origin, "to_station": destination, "seconds": seconds}
        for (line, origin, destination), seconds in sorted(segments.items())
    ]
    output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return len(segments)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    count = import_travel_times(args.source, args.output)
    print(f"已匯入 {count} 筆有方向的捷運站間行駛時間")
