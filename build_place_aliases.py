"""用既有雙北地點與相同快照的臺灣 PBF 建立可獨立更新的搜尋別名。"""
from contextlib import closing
import hashlib
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from backend.place_search import ALIASES, alias_path, normalize
from build_places import DB, PBF

TAGS = ("short_name", "alt_name", "official_name", "loc_name",
        "name:zh", "name:zh-Hant", "name:zh-TW", "name:en", "alt_name:zh",
        "alt_name:en", "short_name:zh", "short_name:en",
        "brand", "brand:zh", "brand:en")
SCHOOLS = {"國民小學":"國小", "國民中學":"國中", "高級中學":"高中",
           "高級職業學校":"高職", "高級工業職業學校":"高工", "高級商業職業學校":"高商"}


def osm_tags(path, ids):
    import osmium as o
    for obj in o.FileProcessor(path).with_filter(o.filter.KeyFilter(*TAGS)):
        source = obj.type_str()+str(obj.id)
        if source in ids:
            yield source, dict(obj.tags)


def derived(kind, name):
    if kind == "mrt":
        for part in (name, *name.split("/")):
            station = part if part.endswith("站") else part+"站"
            yield "mrt", station
            yield "mrt", "捷運"+part
            yield "mrt", "捷運"+station
    elif kind == "bus":
        base = re.sub(r"[（(][^()（）]+[)）]$", "", name)
        yield "bus", base
        if base.startswith("捷運") and base.endswith("站"):
            yield "bus", base[2:]
    elif kind == "landmark":
        for suffix, short in SCHOOLS.items():
            if name.endswith(suffix):
                stem = re.sub(r"^(?:臺北市|台北市|新北市)(?:立|[^區]{1,4}區)?", "", name[:-len(suffix)])
                if len(stem) >= 2:
                    yield "school", stem+short


def build(path, tags=None):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        meta = dict(db.execute("SELECT * FROM metadata"))
        places = db.execute("""SELECT id,kind,source_id,name FROM places
                               WHERE name_key>'' AND city IN ('臺北市','台北市','新北市')
                               ORDER BY id""").fetchall()
    osm = {p[2]:p for p in places if p[1] in ("address","landmark","shop")}
    if tags is None:
        with PBF.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != meta.get(PBF.name):
                raise ValueError("PBF 與地點庫來源不一致")
        tags = osm_tags(PBF, osm)

    entries = {}
    def add(place, origin, alias):
        ident, kind, source, name = place
        alias = alias.strip()
        key = normalize(alias)
        if (2 <= len(key) <= 100 and len(alias) <= 100 and key != normalize(name)
                and key.count("(") == key.count(")")
                and not key.isdecimal() and any(ch.isalpha() for ch in key)
                and key not in {"yes","no","none","null","unknown","無名","未命名","不詳"}):
            entries.setdefault((key,ident), (alias,origin,kind,source))

    for source, values in tags:
        if source not in osm:
            continue
        former = {normalize(part) for k,v in values.items() if k.split(":")[0] == "old_name"
                  for part in re.split("[;；]", v)}
        for tag in TAGS:
            if tag not in values:
                continue
            for alias in re.split("[;；]", values[tag]):
                if normalize(alias) not in former:
                    add(osm[source], tag, alias)
    for place in places:
        for origin, alias in derived(place[1],place[3]):
            add(place, origin, alias)

    target = alias_path(path)
    with TemporaryDirectory(dir=target.parent) as folder:
        tmp = Path(folder)/"aliases.db"
        with closing(sqlite3.connect(tmp)) as out:
            out.executescript("""
                CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE place_aliases(
                    alias_key TEXT NOT NULL, place_id INTEGER NOT NULL, alias TEXT NOT NULL,
                    origin TEXT NOT NULL, place_kind TEXT NOT NULL, place_source TEXT NOT NULL,
                    PRIMARY KEY(alias_key,place_id)) WITHOUT ROWID;
            """)
            out.executemany("INSERT INTO metadata VALUES (?,?)", sorted(meta.items()))
            out.executemany("INSERT INTO place_aliases VALUES (?,?,?,?,?,?)",
                            ((*k,*v) for k,v in sorted(entries.items())))
            out.commit()
            if out.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("別名庫檢查失敗")
            print(out.execute("SELECT origin,count(*) FROM place_aliases GROUP BY origin").fetchall())
        tmp.replace(target)
    keys = {key for key, _ in entries}
    print("unique", len(keys), "new", len(keys-ALIASES.keys()), "pairs", len(entries),
          "places", len({i for _,i in entries}))


if __name__ == "__main__":
    build(DB)
