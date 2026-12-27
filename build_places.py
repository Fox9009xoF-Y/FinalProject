"""建立雙北離線地點庫。從專案根目錄執行 python build_places.py。"""
import csv
import hashlib
from collections import defaultdict
from contextlib import closing
from pathlib import Path
import sqlite3
from statistics import fmean
from tempfile import TemporaryDirectory

from shapely import from_wkb, prepare
from shapely.geometry import Polygon
from place_audit import CITIES, KEYS, city_for, groups

DATA = Path("data")
PBF = DATA / "taiwan-latest.osm.pbf"
TRANSIT = DATA / "place_stations.csv"
EXITS = DATA / "mrt_exits.csv"
DB = DATA / "places.sqlite3"


def stations(exits, points, cities):
    positions = defaultdict(list)
    with exits.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            positions[r["station"]].append((float(r["lon"]), float(r["lat"])))
    for name, coords in positions.items():
        x, y = (fmean(axis) for axis in zip(*coords))
        yield "mrt", name, name, "", "", city_for(cities,x,y), x, y
    for kind, code, name, lon, lat in points:
        x, y = float(lon), float(lat)
        yield kind, code, name, "", "", city_for(cities,x,y), x, y


def osm_row(typ, oid, t, x, y, cities):
    city = city_for(cities,x,y)
    if not city:
        return
    cats = groups(t)
    full = t.get("addr:full","").strip()
    if not cats and not full:
        return
    kind = "shop" if "店家" in cats else "landmark" if "地標" in cats else "address"
    name = next((t[k].strip() for k in ("name","name:zh","name:zh-Hant","name:zh-TW",
                 "brand","brand:zh","name:en") if t.get(k,"").strip()), "")
    street = (t.get("addr:street") or t.get("addr:place") or "").strip()
    district = (t.get("addr:district") or t.get("addr:suburb") or "").strip()
    number = t.get("addr:housenumber","").strip()
    if number and "號" not in number:
        number += "號"
    address = full or (city + district + street + number if street or number else "")
    if not name and not address:
        return
    return kind, typ+str(oid), name, address, street, city, x, y


def boundaries(path, factory):
    import osmium as o
    fp = o.FileProcessor(path).with_areas(o.filter.IdFilter(list(CITIES)))
    cities = {}
    for a in fp.with_filter(o.filter.EntityFilter(o.osm.AREA)).with_filter(
            o.filter.TagFilter(("admin_level","4"))):
        if not a.from_way() and a.orig_id() in CITIES:
            geom = from_wkb(factory.create_multipolygon(a))
            if not geom.is_valid or geom.is_empty:
                raise ValueError("行政界無效")
            prepare(geom)
            cities[CITIES[a.orig_id()]] = geom
    if set(cities) != set(CITIES.values()):
        raise ValueError("缺少雙北行政界")
    return cities, fp.header.get("osmosis_replication_timestamp")


def osm_rows(path, cities, factory):
    import osmium as o
    bounds = [g.bounds for g in cities.values()]
    w,s,e,n = [fn(v) for fn,v in zip((min,min,max,max),zip(*bounds))]
    keys = (*KEYS, "addr:full")
    stream = o.FileProcessor(path).with_areas(o.filter.KeyFilter(*keys))
    count = 0
    for obj in stream.with_filter(o.filter.KeyFilter(*keys)):
        typ = obj.type_str()
        if typ == "n":
            x,y = obj.location.lon,obj.location.lat
        elif typ == "w":
            pts = [(p.lon,p.lat) for p in obj.nodes]
            if len(pts) >= 4 and pts[0] == pts[-1]:
                p = Polygon(pts).representative_point()
                x,y = p.x,p.y
            else:
                x,y = pts[len(pts)//2]
        elif typ == "a" and not obj.from_way():
            p = from_wkb(factory.create_multipolygon(obj)).representative_point()
            x,y = p.x,p.y
        else:
            continue
        if w <= x <= e and s <= y <= n:
            oid = obj.orig_id() if typ == "a" else obj.id
            row = osm_row("r" if typ == "a" else typ,oid,dict(obj.tags),x,y,cities)
            if row:
                yield row
                count += 1
                if count % 500000 == 0:
                    print("OSM",count,flush=True)


def write_db(path, rows, metadata):
    with TemporaryDirectory(dir=path.parent) as tmp:
        new = Path(tmp)/"new.db"
        with closing(sqlite3.connect(new)) as db:
            db.executescript("""
                PRAGMA cache_size=-131072;
                PRAGMA user_version=1;
                CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE places(
                  id INTEGER PRIMARY KEY,
                  kind TEXT NOT NULL CHECK(kind IN ('address','shop','landmark','mrt','bus','youbike')),
                  source_id TEXT NOT NULL CHECK(length(source_id)>0),
                  name TEXT NOT NULL, address TEXT NOT NULL, street TEXT NOT NULL,
                  city TEXT, lon REAL NOT NULL CHECK(lon BETWEEN 119 AND 123),
                  lat REAL NOT NULL CHECK(lat BETWEEN 21 AND 26),
                  name_key TEXT AS (lower(replace(replace(name,'臺','台'),' ',''))),
                  compact_address TEXT AS (lower(replace(replace(address,'臺','台'),' ',''))),
                  address_key TEXT AS (
                    CASE WHEN substr(ltrim(compact_address,'0123456789-'),1,3) IN ('台北市','新北市')
                    THEN ltrim(compact_address,'0123456789-') ELSE compact_address END),
                  street_key TEXT AS (lower(replace(replace(street,'臺','台'),' ',''))),
                  CHECK(name<>'' OR address<>''), UNIQUE(kind,source_id)
                );
            """)
            db.executemany("INSERT INTO metadata VALUES (?,?)", metadata.items())
            db.executemany("INSERT INTO places(kind,source_id,name,address,street,city,lon,lat) VALUES (?,?,?,?,?,?,?,?)",rows)
            for key in ("name_key","address_key","street_key"):
                print("index",key,flush=True)
                db.execute(f"CREATE INDEX idx_{key} ON places({key})")
            db.commit()
            print(db.execute("SELECT kind,count(*) FROM places GROUP BY kind").fetchall(),flush=True)
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("資料庫檢查失敗")
        new.replace(path)


def main():
    import osmium as o
    from itertools import chain
    factory = o.geom.WKBFactory()
    cities, timestamp = boundaries(PBF,factory)
    meta = {"osm_time":timestamp,"osm":"© OpenStreetMap contributors, ODbL 1.0",
            "transport_time":"2026-12-24T16:12:50.326856+08:00"}
    for path in (PBF,EXITS,TRANSIT):
        with path.open("rb") as f:
            meta[path.name] = hashlib.file_digest(f,"sha256").hexdigest()
    with TRANSIT.open(encoding="utf8",newline="") as f:
        points = csv.reader(f)
        if next(points) != ["kind","id","name","lon","lat"]:
            raise ValueError("站點格式不符")
        write_db(DB,chain(stations(EXITS,points,cities),osm_rows(PBF,cities,factory)),meta)


if __name__ == "__main__":
    main()