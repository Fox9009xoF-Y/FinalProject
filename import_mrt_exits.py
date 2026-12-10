"""將臺北市資料大平臺的出口及無障礙設施 CSV 轉成捷運模組格式。"""

import argparse
import csv
import io
import re
from pathlib import Path

from mrt_module import coordinates, station_key


def source_rows(path):
    raw = path.read_bytes()
    try:
        source = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        source = raw.decode("cp950")
    return list(csv.DictReader(io.StringIO(source, newline="")))


def exit_station(name, exit_id):
    if name.startswith(("台北車站", "臺北車站")) and re.fullmatch(r"M\d+", exit_id):
        return station_key("台北車站")
    match = re.match(r"(.+?)站(?:出口|出入口|無障礙坡道)", name)
    if match is None:
        raise ValueError(f"無法辨識出口所屬車站：{name}")
    return station_key(match[1].replace("褔", "福"))


def import_exits(exit_source, facility_source, output):
    exports = {}
    for row in source_rows(exit_source):
        name = row["出入口名稱"].strip()
        exit_id = row["出入口編號"].strip()
        station = exit_station(name, exit_id)
        key = (station, exit_id)
        if not exit_id or key in exports:
            raise ValueError(f"空白或重複的出口編號：{key}")
        lon, lat = row["經度"].strip(), row["緯度"].strip()
        coordinates((lon, lat))
        accessible = {"是": "true", "否": "false", "": ""}[row["是否為無障礙用"].strip()]
        exports[key] = [f"{station}:{exit_id}", station, exit_id, name, lon, lat, accessible, ""]

    if not exports:
        raise ValueError("出口座標資料沒有任何紀錄")

    unmatched = []
    for row in source_rows(facility_source):
        name = row["出入口電梯/無障礙坡道名稱"].strip()
        exit_id = row["出入口編號"].strip()
        exit_id = "0" if exit_id == "單一出口" else exit_id.removeprefix("出口")
        station = exit_station(name, exit_id)
        entry = exports.get((station, exit_id))
        if entry is None:
            unmatched.append((name, row["出入口編號"]))
        elif "電梯" in name:
            entry[7] = "true"

    with output.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("id", "station", "exit_id", "name", "lon", "lat", "accessible", "has_elevator"))
        writer.writerows(exports.values())
    return len(exports), unmatched


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exit_source", type=Path)
    parser.add_argument("facility_source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    count, unmatched = import_exits(args.exit_source, args.facility_source, args.output)
    print(f"已匯入 {count} 筆捷運出口")
    for name, exit_id in unmatched:
        print(f"未配對設施：{name}（{exit_id}）")
