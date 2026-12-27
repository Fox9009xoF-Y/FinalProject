"""以同版 PBF 的行政界及分店標籤建立可選的地點補充表。"""
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from backend.place_search import normalize


def write_details(path, details):
    dest = path.with_suffix(".details.sqlite3")
    with TemporaryDirectory(dir=dest.parent) as tmp:
        output = Path(tmp) / "details.db"
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as src, \
                closing(sqlite3.connect(output)) as db:
            db.executescript("""
                CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT);
                CREATE TABLE details(place_id INTEGER PRIMARY KEY,place_kind TEXT,place_source TEXT,
                                     district TEXT,branch TEXT,branch_key TEXT);
            """)
            db.executemany("INSERT INTO metadata VALUES (?,?)", src.execute("SELECT * FROM metadata"))
            rows = src.execute("SELECT id,kind,source_id,name FROM places WHERE name_key>'' ORDER BY id")
            for ident, kind, source, name in rows:
                district, branch = details.get((kind,source), details.get(source, ("","")))
                if not district and not branch:
                    continue
                db.execute("INSERT INTO details VALUES (?,?,?,?,?,?)",
                           (ident,kind,source,district,branch,normalize(name+branch) if branch else None))
            db.execute("CREATE INDEX branches ON details(branch_key) WHERE branch_key IS NOT NULL")
            db.commit()
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("地點補充表檢查失敗")
        output.replace(dest)


def extract(path, pbf):
    import osmium as o
    import shapely
    from build_doors import AREAS
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        with pbf.open("rb") as f:
            if hashlib.file_digest(f,"sha256").hexdigest() != dict(db.execute("SELECT * FROM metadata")).get(pbf.name):
                raise ValueError("PBF 與地點庫版本不符")
        rows = db.execute("""SELECT kind,source_id,name,lon,lat,city FROM places
                             WHERE name_key>'' AND city IS NOT NULL ORDER BY id""").fetchall()
    wanted = {area[3:] for area in AREAS.values()}
    ids = [r.id for r in o.FileProcessor(pbf,o.osm.RELATION).with_filter(o.filter.TagFilter(("admin_level","7")))
           if r.tags.get("name") in wanted and r.tags.get("boundary")=="administrative"]
    factory = o.geom.WKBFactory()
    from build_places import boundaries
    cities, _ = boundaries(pbf, factory)
    polygons = {}
    for a in o.FileProcessor(pbf).with_areas(o.filter.IdFilter(ids)).with_filter(o.filter.EntityFilter(o.osm.AREA)):
        if a.from_way() or a.orig_id() not in ids:
            continue
        shape = shapely.from_wkb(factory.create_multipolygon(a))
        center = shape.representative_point()
        if any(city.contains(center) for city in cities.values()):
            district = a.tags["name"]
            if district in polygons or not shape.is_valid:
                raise ValueError(f"行政界重複或無效 {district}")
            polygons[district] = shape
    if set(polygons) != wanted:
        raise ValueError(f"缺少行政界 {wanted-set(polygons)}")
    tree = shapely.STRtree(list(polygons.values()))
    names = list(polygons)
    places, areas = tree.query(shapely.points([(r[3],r[4]) for r in rows]),predicate="within")
    districts = {i:names[j] for i,j in zip(places,areas) if rows[i][5]+names[j] in AREAS.values()}
    shops = {source for kind,source,*_ in rows if kind=="shop"}
    branches = {}
    for obj in o.FileProcessor(pbf).with_filter(o.filter.KeyFilter("branch","branch:zh","branch:zh-Hant")):
        source = obj.type_str()+str(obj.id)
        if source not in shops:
            continue
        label = (obj.tags.get("branch:zh-Hant") or obj.tags.get("branch:zh") or obj.tags.get("branch","")).strip()
        if 1 < len(label) <= 60 and label.lower() not in {"yes","no","none","unknown"}:
            branches[source] = label
    details = {}
    for i,(kind,source,name,*_) in enumerate(rows):
        branch = branches.get(source,"") if kind=="shop" else ""
        if normalize(branch) in normalize(name):
            branch = ""
        details[kind,source] = districts.get(i,""),branch
    print("行政區", len(polygons), "有行政區的地點",len(districts),
          "有分店的店家",sum(bool(b) for _,b in details.values()),flush=True)
    return details


if __name__ == "__main__":
    from build_places import DB, PBF
    write_details(DB,extract(DB,PBF))
