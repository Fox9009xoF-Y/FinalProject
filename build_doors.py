"""以雙北民政局 CSV 建立與指定 places 分卷配對的門牌差額。"""
import argparse
from collections import Counter
from contextlib import closing
import csv
import gzip
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

from pyproj import Transformer
from places_archive import ARCHIVE, DB

DISTRICTS = {
    "63000": ("臺北市", "松山 信義 大安 中山 中正 大同 萬華 文山 南港 內湖 士林 北投"),
    "65000": ("新北市", "板橋 三重 中和 永和 新莊 新店 樹林 鶯歌 三峽 淡水 汐止 瑞芳 土城 蘆洲 五股 泰山 林口 深坑 石碇 坪林 三芝 石門 八里 平溪 雙溪 貢寮 金山 萬里 烏來"),
}
AREAS = {city+f"{n:02d}0": name+district+"區"
         for city, (name, districts) in DISTRICTS.items()
         for n, district in enumerate(districts.split(), 1)}
HEADERS = {
    "63000": "省市縣市代碼 鄉鎮市區代碼 村里 鄰 街路段 地區 巷 弄 號 橫座標 縱座標",
    "65000": "countycode areacode village neighbor street、road、section area lane alley number x_3826 y_3826",
}
TO_WGS84 = Transformer.from_crs(3826, 4326, always_xy=True)
NUMBER = re.compile(r"臨?\d+(?:之\d+)*號(?:之\d+)?")
NEIGHBOR = re.compile(r"^.{1,6}里\d+鄰")
DISTRICT = re.compile(r"^(?:台北市|新北市)?(.{2}區)(.+)")
SECTION = re.compile(r"(?<=[路街道])([1-9])段")
SUBNUMBER = re.compile(r"號之(\d+)$")
# 政府 CSV 拆字寫法，逐筆抽核原庫同座標的地名。
SPELLINGS = {"[魚桀]": "𫙮", "[魚逮]": "𩻸", "[石曹]": "𥕢",
             "豊(廪)": "豊廪", "烏(塗)炭": "烏塗炭", "名(流)路": "名流路"}


def clean(value):
    return "".join(unicodedata.normalize("NFKC", value).split())


def spelling(value):
    if "[" in value or "(" in value:
        for old, new in SPELLINGS.items():
            value = value.replace(old, new)
    return value


def key(value):
    value = spelling(clean(value))
    if "號之" in value:
        value = SUBNUMBER.sub(r"之\1號", value)
    return SECTION.sub(lambda m: "一二三四五六七八九"[int(m[1])-1]+"段",
                       value.replace("臺","台").replace("-", "之"))


def existing(db):
    known = set()
    for city, address in db.execute("SELECT city,address FROM places WHERE address<>''"):
        if not city:
            continue
        value = clean(address).replace("臺","台").lstrip("0123456789-")
        match = DISTRICT.match(value)
        if match:
            district, tail = match.groups()
            tail = NEIGHBOR.sub("", tail)
            number = NUMBER.search(tail)
            if number:
                known.add(key(city+district+tail[:number.end()]))
    return known


def read_city(path, county, known, additions):
    counts = Counter()
    seen = set()
    districts = set()
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        if next(reader, None) != HEADERS[county].split():
            raise ValueError(f"{path} 欄位不符")
        for row in reader:
            if not row:
                continue
            if len(row) != 11 or row[0] != county or row[1] not in AREAS or not row[1].startswith(county):
                raise ValueError(f"{path} 第 {reader.line_num} 行行政區或格式錯誤")
            counts["rows"] += 1
            code = row[1]
            districts.add(code)
            street, area, lane, alley, unit = map(clean, row[4:9])
            road = spelling(street + (area if area != street else "") + lane + alley)
            number = NUMBER.match(unit)
            if not road or not number or any(c in road for c in "?■�[]()"):
                counts["invalid_address"] += 1
                continue
            try:
                lon, lat = TO_WGS84.transform(float(row[9]), float(row[10]))
            except ValueError:
                counts["invalid_xy"] += 1
                continue
            if not (121.25 <= lon <= 122.03 and 24.63 <= lat <= 25.31):
                counts["invalid_xy"] += 1
                continue
            address = AREAS[code]+road+number[0]
            identity = key(address)
            if identity in seen:
                counts["duplicates"] += 1
                continue
            seen.add(identity)
            if identity in known:
                counts["existing"] += 1
                continue
            city = DISTRICTS[county][0]
            additions.append(["gov:"+code+":"+identity[6:], address, road, city,
                              round(lon,7), round(lat,7)])
            counts["added"] += 1
    if not districts:
        raise ValueError(f"{path} 無資料")
    return dict(counts, districts=len(districts))


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def build(base, files, directory):
    manifest = directory/"manifest.json"
    info = json.loads(manifest.read_text(encoding="utf8"))
    if digest(base) != info["sha256"]:
        raise ValueError("地點庫與原始分卷不一致")
    with closing(sqlite3.connect(base.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        known = existing(db)
    print("原庫可識別門牌", len(known), flush=True)
    additions, sources = [], {}
    for county, path in zip(DISTRICTS, files, strict=True):
        report = read_city(path, county, known, additions)
        sources[county] = dict(report, sha256=digest(path))
        print(county, sources[county], flush=True)
    data = gzip.compress(json.dumps(sorted(additions), ensure_ascii=False,
                                    separators=(",",":")).encode(), mtime=0)
    info["doors"] = dict(sha256=hashlib.sha256(data).hexdigest(),
                         count=len(additions), sources=sources)
    (directory/"doors.json.gz").write_bytes(data)
    manifest.write_text(json.dumps(info, indent=2)+"\n", encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("taipei", type=Path)
    parser.add_argument("new_taipei", type=Path)
    parser.add_argument("--base", type=Path, default=DB)
    parser.add_argument("--archive", type=Path, default=ARCHIVE)
    args = parser.parse_args()
    build(args.base, [args.taipei, args.new_taipei], args.archive)
