"""唯讀查詢第二步建立的地點資料庫。"""
from contextlib import closing
from functools import lru_cache
from math import asin, cos, log1p, radians, sin, sqrt
from pathlib import Path
from time import monotonic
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


def fuzzy_names(index, key):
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
    for name in index.names:
        if name.find(key[0], 0, 3) < 0 and name.find(key[1], 0, 3) < 0:
            continue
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


def attach_details(db, path):
    side = Path(path).with_suffix(".details.sqlite3")
    if not side.is_file():
        return False
    try:
        db.execute("ATTACH DATABASE ? AS info", (side.resolve().as_uri()+"?mode=ro",))
        db.execute("SELECT place_id,place_kind,place_source,district,branch,branch_key FROM info.details LIMIT 0")
        return (dict(db.execute("SELECT * FROM main.metadata")) ==
                dict(db.execute("SELECT * FROM info.metadata")))
    except sqlite3.Error:
        return False


def database_version(path):
    def stamp(file):
        try:
            stat = file.stat()
        except FileNotFoundError:
            return None
        return stat.st_ino, stat.st_size, stat.st_mtime_ns
    return stamp(path), stamp(Path(str(path)+"-wal"))


class NameIndex:
    """Keep only distinct nonempty names in memory. SQLite still owns all place rows."""
    def __init__(self, db):
        self.names = tuple(row[0] for row in db.execute(
            "SELECT DISTINCT name_key FROM places WHERE name_key>'' ORDER BY name_key"))
        wide = re.compile("[\uff01-\uff5e\u3000]")
        self.wide = {}
        for name in self.names:
            if wide.search(name):
                self.wide.setdefault(normalize(name), []).append(name)

    def contains(self, value):
        # Match SQL instr(name_key, value)>1, excluding exact and prefix hits.
        return (name for name in self.names if value in name and not name.startswith(value))


@lru_cache(maxsize=2)
def name_index(path, version):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
        return NameIndex(db)


def tiers(db, original, aliases, details, index, names_only=False):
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

    if key.isascii() or re.search("[a-z0-9]", key):
        wide = [name for value in keys for name in index.wide.get(value, ())]
        if wide:
            yield "name_exact", (rows("name_key=?", name) for name in wide)

    address = address_variant(key)
    address_keys = list(dict.fromkeys([*keys, address]))
    if not names_only:
        exact, unit_matches = address_matches(rows, address_keys, address)
        yield "address_exact", exact
    if details:
        for value in keys:
            yield "name_exact", [db.execute(f"""SELECT {FIELDS} FROM info.details CROSS JOIN main.places
                WHERE branch_key=? AND id=place_id AND kind=place_kind AND source_id=place_source""",(value,))]
            yield "name_prefix", [db.execute(f"""SELECT {FIELDS} FROM info.details CROSS JOIN main.places
                WHERE branch_key>? AND branch_key<? AND id=place_id AND kind=place_kind
                AND source_id=place_source""",(value,value+chr(0x10ffff)))]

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
        yield "alias_prefix", [by_alias(value, True) for value in keys if len(value) >= 2]
    # 略過數百萬個空名稱，僅在有名的索引項中做包含比對。
    for value in keys:
        matches = list(index.contains(value))
        for i in range(0, len(matches), 500):
            batch = matches[i:i+500]
            params = ",".join("?" for _ in batch)
            yield "name_contains", [rows(f"name_key IN ({params})", *batch)]

    if names_only:
        return
    parts = []
    for value in address_keys:
        parts.extend([prefix("address_key", value), prefix("street_key", value)])
        if not value.startswith(("台北市","新北市")):
            parts.extend(prefix("address_key", city+value) for city in ("台北市","新北市"))
    yield "address_partial", parts + unit_matches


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


# 名稱分數與距離折減共用尺度。近距離的差別較明顯，遠距離最多扣 48 分。
MATCH_POINTS = {"name_exact":100, "address_exact":100, "station":104,
                "alias":88, "name_prefix":77, "alias_prefix":68,
                "name_contains":54, "address_partial":45, "fuzzy":35, "fuzzy_prefix":15}
TYPE_POINTS = {"mrt":10, "shop":7, "landmark":6, "bus":1, "youbike":1, "address":0}
AREA = re.compile(r"^(台北市|新北市)?([\u3400-\u9fff]{2}區)")


def area_query(key):
    # 保留完整文字比對，例如「台北市立動物園」，另取區名以外的店名查詢。
    match = AREA.match(key)
    if match:
        return *match.groups(), key[match.end():]
    if len(key)>3 and key.endswith("區") and AREA.fullmatch(key[-3:]):
        return None, key[-3:], key[:-3]
    if key.startswith(("台北市","新北市")) and not key.startswith("台北市立"):
        return key[:3], None, key[3:]
    return None, None, key


def details_for(db, ids):
    data = {}
    for start in range(0,len(ids),500):
        batch = ids[start:start+500]
        params = ",".join("?" for _ in batch)
        for ident,kind,source,district,branch in db.execute(
                f"SELECT place_id,place_kind,place_source,district,branch FROM info.details WHERE place_id IN ({params})",
                batch):
            data[ident,kind,source] = district, branch
    return data


def rank(row, match, distance, branch, key):
    kind = row["kind"]
    score = MATCH_POINTS[match]
    if match == "address_exact" and kind == "address":
        score += 12
    elif not match.startswith("address"):
        score += TYPE_POINTS[kind]
    if match in ("name_prefix","name_contains"):
        score += 5 * len(key)/max(len(key),len(normalize(row["name"])))
    if row["city"] is None:
        score -= 3
    if branch:
        score += 1
    if distance is not None:
        # 「台大」這類完整簡稱不要被附近只符合前綴的站點擠掉。
        cap = 15 if match == "alias" and ALIASES.get(key) == normalize(row["name"]) else 48
        score -= min(cap, 12*log1p(distance/250))
    return (-score, distance or 0, len(row["name"] or row["address"]), row["id"])


def duplicate_key(row, district):
    # 不把不同方向站牌、轉乘設施或不同樓層合成一筆。
    if row["kind"] in ("mrt","bus","youbike"):
        return ("stop",row["id"])
    address = normalize(row["address"])
    address = re.sub(r"^(?:台北市|新北市)?(?:..區)?(?:.{1,6}里\d+鄰)?", "", address)
    if "號" not in address:
        # 無門牌時只接受同座標，避免誤合併同一商場附近的分店。
        address = (address,row["lon"],row["lat"])
    return (normalize(row["city"] or ""),district,normalize(row["name"]),address)


def search(path, key, limit, lon, lat):
    path = Path(path)
    results = []
    truncated = False
    converted = traditional(key)
    city, district, term = area_query(converted)
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True,
                                 timeout=1)) as db:
        db.row_factory = sqlite3.Row
        aliases = attach_aliases(db, path)
        details = attach_details(db, path)
        candidates = {}

        def collect(groups, scoped=False):
            nonlocal truncated
            for match, cursors in groups:
                for cursor in cursors:
                    for i, row in enumerate(cursor):
                        if match == "address_partial" and i == ADDRESS_WINDOW:
                            truncated = True
                            break
                        ident = row["id"]
                        old = candidates.get(ident)
                        if old is None or MATCH_POINTS[match] > MATCH_POINTS[old[1]]:
                            candidates[ident] = row, match, scoped

        index = name_index(path, database_version(path))
        collect(tiers(db,key,aliases,details,index))
        scoped = bool(term and term != converted and not re.search(r"\d+號|[路街巷弄段號樓]\d*$",term))
        if scoped:
            collect(tiers(db,term,aliases,details,index,names_only=True),True)
        if not candidates:
            for match, names in zip(("fuzzy","fuzzy_prefix"), fuzzy_names(index,term if scoped else converted)):
                collect([(match, (db.execute(f"SELECT {FIELDS} FROM places WHERE name_key=?", (name,))
                                  for name in names))], scoped)

        info = details_for(db,list(candidates)) if details else {}
        ordered = []
        labelled = {}
        for row, match, stripped in candidates.values():
            area, branch = info.get((row["id"],row["kind"],row["source_id"]), ("",""))
            located = AREA.match(normalize(row["address"]))
            if located:
                area = located[2]
            if stripped and ((district and area != district) or (city and normalize(row["city"] or "") != city)):
                continue
            distance = None if lon is None else metres(lon,lat,row["lon"],row["lat"])
            order = rank(row,match,distance,branch,term or key)
            identity = duplicate_key(row,area)
            if branch:
                labelled.setdefault(identity,[]).append(row)
            ordered.append((order,row,match,distance,area,branch,identity))

        selected = {}
        for _,row,match,distance,area,branch,identity in sorted(ordered):
            # 先保留有店名的紀錄，避免無標籤者把兩間分店合併。
            group = selected.setdefault((identity,normalize(branch)),[])
            nearby = group if branch else group + labelled.get(identity,[])
            if any(metres(row["lon"],row["lat"],other["lon"],other["lat"]) <= 40
                   for other in nearby):
                continue
            kind = row["kind"]
            result = dict(id=f"{kind}:{row['source_id']}", kind=kind,
                          category=LABELS[kind], source_id=row["source_id"],
                          name=row["name"] or row["address"], address=row["address"], city=row["city"],
                          district=area or None, branch=branch or None,
                          lon=row["lon"], lat=row["lat"], match=match.removesuffix("_prefix")
                          if match in ("alias_prefix","fuzzy_prefix") else match,
                          distance_m=None if distance is None else round(distance))
            group.append(result)
            results.append(result)
            if len(results) == limit:
                break
    return {"results":results, "partial_window_limited":truncated}


def register_place_search(app: FastAPI, path: Path):
    path = Path(path).resolve()
    sources = path, alias_path(path), path.with_suffix(".details.sqlite3")

    # 每個應用獨立快取。位置保持原精度，避免套用其他起點的距離或分店。
    @lru_cache(maxsize=256)
    def cached(key, limit, lon, lat, versions, window):
        return search(path, key, limit, lon, lat)

    @app.get("/api/places/search", summary="依名稱或地址搜尋雙北地點")
    def places(q: str = Query(min_length=1, max_length=100),
               limit: int = Query(8, ge=1, le=20),
               lon: float | None = Query(None, ge=-180, le=180),
               lat: float | None = Query(None, ge=-90, le=90)):
        """支援繁簡、全半形及常用別名。無結果時，純文字名稱可容許一字差異。
        經緯度可一起省略。依文字、行政區、類別及距離排序，回傳 district 和 branch。部分地址每個索引範圍最多取 512 筆。"""
        key = normalize(q)
        if not key or "\x00" in key:
            raise HTTPException(422, "請輸入有效的地點名稱或地址")
        if (lon is None) != (lat is None):
            raise HTTPException(422, "請同時提供 lon 和 lat")
        try:
            versions = tuple(database_version(file) for file in sources)
            return cached(key, limit, lon, lat, versions, int(monotonic() // 300))
        except (sqlite3.Error, OSError):
            raise HTTPException(503, "地點資料庫無法使用，請確認已還原 places.sqlite3") from None
