"""唯讀查詢第二步建立的地點資料庫。"""
from contextlib import closing
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
import re
import sqlite3
import unicodedata

from fastapi import FastAPI, HTTPException, Query
from opencc import OpenCC

LABELS = {"shop": "店家", "landmark": "地標", "address": "地址",
          "mrt": "捷運站", "bus": "公車站", "youbike": "YouBike"}
ADDRESS_WINDOW = 512
FIELDS = "id,kind,source_id,name,address,city,lon,lat"


# 別名只比對整個查詢，不在其他店名內替換簡稱。
ALIASES = {
    "北車": "台北車站", "台北火車站": "台北車站", "taipeimainstation": "台北車站",
    "台大": "國立台灣大學", "ntu": "國立台灣大學", "師大": "國立台灣師範大學",
    "政大": "國立政治大學", "淡大": "淡江大學", "北科大": "國立台北科技大學",
    "北市動物園": "台北市立動物園", "木柵動物園": "台北市立動物園",
    "漁人碼頭": "淡水漁人碼頭", "台北101站": "台北101/世貿",
    "101站": "台北101/世貿", "世貿站": "台北101/世貿",
}
CONVERTER = OpenCC("s2tw")


def normalize(text):
    key = "".join(unicodedata.normalize("NFKC", text).split()).replace("臺", "台").lower()
    return re.sub(r"^[0-9-]+(?=台北市|新北市)", "", key)


def traditional(key):
    return CONVERTER.convert(key).replace("臺", "台").replace("裡", "里")


def address_variant(key):
    # 只展開路段與缺少的號字，不更改巷弄、門牌數字或行政區。
    key = re.sub(r"(?<=[路街道])([1-9])段",
                 lambda m: "一二三四五六七八九"[int(m[1])-1]+"段", key)
    if re.search(r"[路街段巷弄道][0-9]+$", key):
        key += "號"
    return key


def fuzzy_names(db, key):
    # 三字以上才放寬一個字。數字、地址、標點均不得以錯字補猜。
    if not re.fullmatch(r"[a-z\u3400-\u9fff]{3,32}", key) or re.search(r"[區路街巷弄段號樓]$", key):
        return
    # 一次增刪、替換或相鄰對調後，開頭兩字至少一個仍在前三字內。
    # 僅讀名稱索引，避免掃描三百多萬個門牌或為每個字產生 SQL。
    choices = set()
    letter = r"[a-z\u3400-\u9fff]"
    for i, char in enumerate(key):
        left, right = key[:i], key[i+1:]
        choices.update((left+letter+right, left+letter+char+right))
        if len(key) > 3:
            choices.add(left+right)
        if right:
            choices.add(left+right[0]+char+right[1:])
    pattern = re.compile("|".join(sorted(choices)))
    complete, prefixes = [], []
    for (name,) in db.execute("""
        SELECT DISTINCT name_key FROM places WHERE name_key>''
        AND (instr(substr(name_key,1,3),?) OR instr(substr(name_key,1,3),?))
    """, key[:2]):
        if pattern.fullmatch(name):
            complete.append(name)
        elif len(key) >= 4 and pattern.match(name):
            prefixes.append(name)
    yield complete
    yield prefixes


def metres(lon, lat, x, y):
    a = (sin(radians(y-lat)/2)**2
         + cos(radians(lat))*cos(radians(y))*sin(radians(x-lon)/2)**2)
    return 12742000 * asin(sqrt(min(1, a)))


def alias_path(path):
    return Path(path).with_suffix(".aliases.sqlite3")


def attach_aliases(db, path):
    side = alias_path(path)
    if not side.is_file():
        return False
    try:
        db.execute("ATTACH DATABASE ? AS extra", (side.resolve().as_uri()+"?mode=ro",))
        db.execute("SELECT alias_key,place_id,place_kind,place_source,origin FROM extra.place_aliases LIMIT 0")
        return (dict(db.execute("SELECT * FROM main.metadata")) ==
                dict(db.execute("SELECT * FROM extra.metadata")))
    except sqlite3.Error:
        return False


def tiers(db, original, seen, aliases=False):
    # 所有欄位與條件都由程式指定，查詢文字一律使用參數。
    def rows(where, *values):
        return db.execute(f"SELECT {FIELDS} FROM places WHERE {where}", values)

    def by_alias(value, partial=False):
        where = "alias_key>? AND alias_key<?" if partial else "alias_key=?"
        args = (value, value+chr(0x10ffff)) if partial else (value,)
        return db.execute(f"""SELECT {FIELDS} FROM extra.place_aliases CROSS JOIN main.places
            WHERE {where} AND origin NOT GLOB 'old_name*'
            AND id=place_id AND kind=place_kind AND source_id=place_source""", args)

    def prefix(column, value):
        # SQLite BINARY 排序下以區間查詢，百分號與底線皆為普通文字。
        return rows(f"{column} >= ? AND {column} < ? ORDER BY {column},id LIMIT ?",
                    value, value+chr(0x10ffff), ADDRESS_WINDOW+1)

    key = traditional(original)
    keys = list(dict.fromkeys((original, key)))
    for value in keys:
        yield "name_exact", [rows("name_key=?", value)]

    # 舊庫只正規化 ASCII 空格與臺台。僅對含全形字的名稱再做 NFKC。
    if key.isascii() or re.search("[a-z0-9]", key):
        wide = [name for name, in db.execute(
            "SELECT DISTINCT name_key FROM places WHERE name_key>'' AND name_key GLOB '*[！-～　]*'")
            if normalize(name) in keys]
        if wide:
            yield "name_exact", (rows("name_key=?", name) for name in wide)

    address = address_variant(key)
    address_keys = list(dict.fromkeys([*keys, address]))
    exact, unit_matches = address_matches(rows, address_keys, address)
    yield "address_exact", exact

    station = key.removeprefix("捷運")
    if station != key or station.endswith("站"):
        targets = {station, station.removesuffix("站"), ALIASES.get(station, station)}
        yield "station", (rows("name_key=? AND kind='mrt'", name) for name in targets if name)
    if key in ALIASES:
        target = ALIASES[key]
        yield "alias", [rows("name_key=?", target)]
        if target.endswith("大學"):
            yield "alias", [rows("name_key>? AND name_key<? AND substr(name_key,-2)='校區'",
                                 target, target+chr(0x10ffff))]

    if aliases:
        yield "alias", [by_alias(value) for value in keys]
    yield "name_prefix", [rows("name_key>? AND name_key<?", value, value+chr(0x10ffff))
                          for value in keys]
    if aliases:
        yield "alias", [by_alias(value, True) for value in keys if len(value) >= 2]
    # 略過數百萬個空名稱，僅在有名的索引項中做包含比對。
    yield "name_contains", [rows("name_key>'' AND instr(name_key,?)>1", value) for value in keys]

    parts = []
    for value in address_keys:
        parts.extend([prefix("address_key", value), prefix("street_key", value)])
        if not value.startswith(("台北市","新北市")):
            parts.extend(prefix("address_key", city+value) for city in ("台北市","新北市"))
    yield "address_partial", parts + unit_matches

    if not seen:
        for names in fuzzy_names(db, key):
            yield "fuzzy", (rows("name_key=?", name) for name in names)


def address_matches(rows, keys, key):
    # 有些匯入門牌在區名與道路間多了「西村里8鄰」。先用路名索引，
    # 再核對行政區與完整門牌，避免把別區、其他路段的同號地址帶進來。
    district = re.match(r"^((?:台北市|新北市)?[^區]{1,5}區)(.+)$", key)
    area, tail = district.groups() if district else ("", key)
    if not area and tail.startswith(("台北市","新北市")):
        area, tail = tail[:3], tail[3:]
    roads = [tail[:m.end()] for m in re.finditer("[路街段巷弄道]", tail)
             if m.end() < len(tail)]
    exact = [rows("address_key=?", value) for value in keys]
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
    return exact, unit_matches


def search(path, key, limit, lon, lat):
    results = []
    seen = set()
    truncated = False
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True,
                                 timeout=1)) as db:
        db.row_factory = sqlite3.Row
        for match, cursors in tiers(db, key, seen, attach_aliases(db, path)):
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
        """支援繁簡、全半形及常用別名。無結果時，純文字名稱可容許一字差異。
        經緯度可一起省略。提供時，同級依直線距離排序。部分地址每個索引範圍最多取 512 筆。"""
        key = normalize(q)
        if not key or "\x00" in key:
            raise HTTPException(422, "請輸入有效的地點名稱或地址")
        if (lon is None) != (lat is None):
            raise HTTPException(422, "請同時提供 lon 和 lat")
        try:
            return search(path, key, limit, lon, lat)
        except (sqlite3.Error, OSError):
            raise HTTPException(503, "地點資料庫無法使用，請確認已還原 places.sqlite3") from None
