"""以營運路線車站表及每日首末班車快照建立捷運模組的末班車資料。"""

import argparse
import json
import re
from pathlib import Path

from import_mrt_exits import source_rows
from mrt_module import clock_minutes, station_key


DAILY_SERVICE = "{,1,1,1,1,1,1,1,1}"
STATION_ENTRY = re.compile(r"\d+,([A-Z]+\d+[A-Z]?),([^']+)")


def station_sequences(source):
    for row in source_rows(source):
        line = row["LineID"].strip("'")
        sequence = row["Stations"].removeprefix("'{").removesuffix("}'")
        stations = []
        for entry in sequence.split("','"):
            match = STATION_ENTRY.fullmatch(entry.strip("'"))
            if match is None:
                raise ValueError(f"無法讀取 {line} 路線的車站項目：{entry}")
            code, raw_name = match.groups()
            stations.append((code, station_key(raw_name)))
        yield line, stations


def station_names(source):
    stations = {}
    for line, sequence in station_sequences(source):
        for code, name in sequence:
            if stations.setdefault((line, code), name) != name:
                raise ValueError(f"{line} 路線的車站 {code} 有不同名稱")
    return stations


def import_timetable(timetable_source, station_source, output):
    stations = station_names(station_source)
    services = {}
    for row in source_rows(timetable_source):
        line = row["LineID"].strip("'")
        station_id = row["StationID"].strip("'")
        terminal_id = row["DestinationStaionID"].strip("'")
        if row["ServiceDays"].strip("'") != DAILY_SERVICE:
            raise ValueError(f"{line} {station_id} → {terminal_id} 的營運日需人工確認")
        try:
            station = stations[line, station_id]
            terminal = stations[line, terminal_id]
        except KeyError as error:
            raise ValueError(f"找不到路線及車站代碼：{error}") from error
        if terminal != station_key(row["DestinationStationName"].strip("'")):
            raise ValueError(f"{line} {terminal_id} 的終點名稱不一致")
        last_train = row["LastTrainTime"].strip("'")
        clock_minutes(last_train)
        key = (station, line, terminal)
        if key in services:
            raise ValueError(f"重複的末班車資料：{key}")
        services[key] = {
            "station": station, "line": line, "terminal": terminal,
            "weekday": last_train, "holiday": last_train,
        }
    if not services:
        raise ValueError("時刻表沒有任何末班車紀錄")

    data = {"services": [services[key] for key in sorted(services)], "day_overrides": {}}
    output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return len(services)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timetable_source", type=Path)
    parser.add_argument("station_source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    count = import_timetable(args.timetable_source, args.station_source, args.output)
    print(f"已匯入 {count} 筆捷運末班車時刻")
