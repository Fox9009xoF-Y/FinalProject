"""唯讀查詢第二步建立的地點資料庫。"""
from contextlib import closing
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
import re
import sqlite3

from fastapi import FastAPI, HTTPException, Query

LABELS = {"shop": "店家", "landmark": "地標", "address": "地址",
          "mrt": "捷運站", "bus": "公車站", "youbike": "YouBike"}
ADDRESS_WINDOW = 512
FIELDS = "id,kind,source_id,name,address,city,lon,lat"


def normalize(text):
    key = text.strip().replace(" ", "").replace("臺", "台").lower()
    return re.sub(r"^[0-9-]+(?=台北市|新北市)", "", key)


def metres(lon, lat, x, y):
    a = (sin(radians(y-lat)/2)**2
         + cos(radians(lat))*cos(radians(y))*sin(radians(x-lon)/2)**2)
    return 12742000 * asin(sqrt(min(1, a)))


def tiers(db, key):
    # 所有欄位與條件都由程式指定，查詢文字一律使用參數。
    def rows(where, *values):
        return db.execute(f"SELECT {FIELDS} FROM places WHERE {where}", values)

    def prefix(column, value):
        # SQLite BINARY 排序下以區間查詢，百分號與底線皆為普通文字。
        return rows(f"{column} >= ? AND {column} < ? ORDER BY {column},id LIMIT ?",
                    value, value+chr(0x10ffff), ADDRESS_WINDOW+1)

    yield "name_exact", [rows("name_key=?", key)]
    # 有些匯入門牌在區名與道路間多了「西村里8鄰」。先用路名索引，
    # 再核對行政區與完整門牌，避免把別區、其他路段的同號地址帶進來。
    district = re.match(r"^((?:台北市|新北市)?[^區]{1,5}區)(.+)$", key)
    area, tail = district.groups() if district else ("", key)
    if not area and tail.startswith(("台北市","新北市")):
        area, tail = tail[:3], tail[3:]
    roads = [tail[:m.end()] for m in re.finditer("[路街段巷弄道]", tail)
             if m.end() < len(tail)]
    exact = [rows("address_key=?", key)]
    unit_matches = []
    if roads:
        params = ",".join("?" for _ in roads)
        where = f"street_key IN ({params}) AND instr(address_key,?)>0"
        if area:
            where += " AND instr(address_key,?)>0"
        values = [*roads, tail] + ([area] if area else [])
        if "號" in tail:
            exact.append(rows(where+" AND substr(address_key,-length(?))=?", *values, tail, tail))
        unit_matches.append(rows(where+" ORDER BY street_key,id LIMIT ?", *values, ADDRESS_WINDOW+1))
    yield "address_exact", exact
    if key.endswith("站") and len(key)>1:
        yield "station", [rows("name_key=? AND kind='mrt'", key[:-1])]
    yield "name_prefix", [rows("name_key>? AND name_key<?", key, key+chr(0x10ffff))]
    # 略過數百萬個空名稱，僅在有名的索引項中做包含比對。
    yield "name_contains", [rows("name_key>'' AND instr(name_key,?)>1", key)]

    parts = [prefix("address_key", key), prefix("street_key", key)]
    if not key.startswith(("台北市","新北市")):
        parts.extend(prefix("address_key", city+key) for city in ("台北市","新北市"))
    yield "address_partial", parts + unit_matches


def search(path, key, limit, lon, lat):
    results = []
    seen = set()
    truncated = False
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True,
                                 timeout=1)) as db:
        db.row_factory = sqlite3.Row
        for match, cursors in tiers(db, key):
            candidates = []
            for cursor in cursors:
                for i, row in enumerate(cursor):
                    if match == "address_partial" and i == ADDRESS_WINDOW:
                        truncated = True
                        break
                    if row["id"] in seen:
                        continue
                    seen.add(row["id"])
                    distance = None if lon is None else metres(lon,lat,row["lon"],row["lat"])
                    name = row["name"] or row["address"]
                    order = (distance or 0, row["city"] is None, len(name), row["id"])
                    candidates.append((order, row, name, distance))
            for _, row, name, distance in sorted(candidates)[:limit-len(results)]:
                kind = row["kind"]
                results.append(dict(id=f"{kind}:{row['source_id']}", kind=kind,
                                    category=LABELS[kind], source_id=row["source_id"],
                                    name=name, address=row["address"], city=row["city"],
                                    lon=row["lon"], lat=row["lat"], match=match,
                                    distance_m=None if distance is None else round(distance)))
            if len(results) == limit:
                break
    return {"results":results, "partial_window_limited":truncated}


def register_place_search(app: FastAPI, path: Path):
    @app.get("/api/places/search", summary="依名稱或地址搜尋雙北地點")
    def places(q: str = Query(min_length=1, max_length=100),
               limit: int = Query(8, ge=1, le=20),
               lon: float | None = Query(None, ge=-180, le=180),
               lat: float | None = Query(None, ge=-90, le=90)):
        """經緯度可一起省略。提供時，同級依直線距離排序。部分地址每個索引範圍最多取 512 筆。"""
        key = normalize(q)
        if not key or "\x00" in key:
            raise HTTPException(422, "請輸入有效的地點名稱或地址")
        if (lon is None) != (lat is None):
            raise HTTPException(422, "請同時提供 lon 和 lat")
        try:
            return search(path, key, limit, lon, lat)
        except (sqlite3.Error, OSError):
            raise HTTPException(503, "地點資料庫無法使用，請確認已還原 places.sqlite3") from None