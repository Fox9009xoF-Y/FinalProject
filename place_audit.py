"""唯讀統計本機 OSM 快照。只輸出彙總資料。"""
from collections import Counter
import json
from shapely import contains_xy, from_wkb, prepare
from shapely.geometry import Polygon

CITIES = {1293250: "臺北市", 1527220: "新北市"}
FOOD = set("restaurant cafe fast_food food_court bar pub ice_cream".split())
PUBLIC = set("school university college kindergarten hospital library townhall theatre cinema arts_centre place_of_worship community_centre police fire_station post_office courthouse".split())
TOUR = set("attraction museum gallery viewpoint zoo theme_park aquarium".split())
KEYS = ("shop","amenity","tourism","historic","leisure","railway","public_transport",
        "addr:street","addr:housenumber","addr:place")


def groups(t):
    result = set()
    if (t.get("shop","") not in ("","no","vacant","closed","disused","abandoned","construction")
            or t.get("amenity") in FOOD):
        result.add("店家")
    if (t.get("amenity") in PUBLIC or t.get("tourism") in TOUR
            or t.get("historic") in {"monument","memorial","fort","castle","ruins","archaeological_site"}
            or t.get("leisure") in {"park","stadium","sports_centre"}
            or t.get("railway") in {"station","halt"} or t.get("public_transport") == "station"):
        result.add("地標")
    if any(t.get(k,"").strip() for k in KEYS[-3:]):
        result.add("地址")
    return result


def fields(t):
    def has(*keys):
        return any(t.get(k,"").strip() for k in keys)
    name = has("name","name:zh","name:zh-Hant","name:zh-TW")
    house = has("addr:housenumber")
    street = has("addr:street")
    return {"名稱":name, "名稱或品牌":name or has("brand","brand:zh"),
            "路名":street, "門牌":house, "路名門牌":street and house,
            "市區路號":street and house and has("addr:city") and has("addr:district","addr:suburb"),
            "地名或路名加號":house and (street or has("addr:place")),
            "具名且路號齊":name and street and house}


def city_for(cities, x, y):
    return next((c for c, shape in cities.items() if contains_xy(shape,x,y)), None)


def audit(path):
    import osmium as osm
    factory = osm.geom.WKBFactory()
    cities, pending, assembled = {}, set(), set()
    errors = Counter()
    boundary = osm.FileProcessor(path).with_areas(osm.filter.IdFilter(list(CITIES)))
    print(boundary.header.get("osmosis_replication_timestamp"), flush=True)
    for obj in boundary.with_filter(osm.filter.EntityFilter(osm.osm.AREA)).with_filter(
            osm.filter.TagFilter(("admin_level","4"))):
        if not obj.from_way() and obj.orig_id() in CITIES:
            shape = from_wkb(factory.create_multipolygon(obj))
            assert shape.is_valid and not shape.is_empty
            prepare(shape)
            cities[CITIES[obj.orig_id()]] = shape
            print(CITIES[obj.orig_id()],shape.bounds,flush=True)
    assert len(cities)==2
    del boundary
    bounds = [s.bounds for s in cities.values()]
    west,south,east,north = [fn(axis) for fn,axis in zip((min,min,max,max),zip(*bounds))]
    out = {}
    for city in CITIES.values():
        out[city] = {key:Counter() for key in ("店家","地標","地址","交集")}
    unique = {c:set() for c in out}
    stream = osm.FileProcessor(path).with_areas(osm.filter.KeyFilter(*KEYS))
    seen = Counter()
    for obj in stream.with_filter(osm.filter.KeyFilter(*KEYS)):
        typ = obj.type_str()
        if typ == "a":
            if obj.from_way():
                continue
            assembled.add(obj.orig_id())
        if typ == "n":
            seen["n"] += 1
            if seen["n"] % 2000000 == 0:
                print("nodes",seen["n"],flush=True)
            x,y = obj.location.lon, obj.location.lat
            if not (west <= x <= east and south <= y <= north):
                continue
            city = city_for(cities,x,y)
            if not city:
                continue
        t = dict(obj.tags)
        cats = groups(t)
        if not cats:
            continue
        if typ == "r":
            if t.get("type") in ("multipolygon","boundary"):
                pending.add(obj.id)
            else:
                errors["非面關係"] += 1
            continue
        try:
            if typ == "n":
                x,y = obj.location.lon, obj.location.lat
            elif typ == "w":
                pts = [(n.lon,n.lat) for n in obj.nodes]
                if len(pts) >= 4 and pts[0] == pts[-1]:
                    pt = Polygon(pts).representative_point()
                    x,y = pt.x,pt.y
                else:
                    x,y = pts[len(pts)//2]
            else:
                pt = from_wkb(factory.create_multipolygon(obj)).representative_point()
                x,y = pt.x,pt.y
        except (RuntimeError, ValueError, IndexError):
            errors[typ] += 1
            continue
        if typ != "n":
            city = city_for(cities,x,y)
            if not city:
                continue
        flags = fields(t)
        district,suburb,street,number = (t.get("addr:"+k,"").strip()
                        for k in ("district","suburb","street","housenumber"))
        for cat in cats:
            count = out[city][cat]
            count["總數"] += 1
            count[typ] += 1
            count.update(flags)
        if "店家" in cats and "地標" in cats:
            out[city]["交集"]["店家地標"] += 1
        if flags["路名門牌"]:
            unique[city].add((district or suburb,street,number))
    print("全檔略過",errors,"未組面",len(pending-assembled),flush=True)
    for city in out:
        out[city]["地址"]["區路號字串去重"] = len(unique[city])
    print(json.dumps(out,ensure_ascii=False))


if __name__ == "__main__":
    audit("data/taiwan-latest.osm.pbf")
