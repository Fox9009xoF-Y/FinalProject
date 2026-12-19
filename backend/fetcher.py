"""雙北交通來源的非同步讀取及欄位正規化。"""

import asyncio
import gzip
import io
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TAIPEI = timezone(timedelta(hours=8), "Asia/Taipei")
BUS_HOST = "https://tcgbusfs.blob.core.windows.net/"
BUS_NETWORKS = {"taipei": "blobbus/", "new_taipei": "ntpcbus/"}
TAIPEI_BIKES = "https://tcgbusfs.blob.core.windows.net/dotapp/youbike/v2/youbike_immediate.json"
NEW_TAIPEI_BIKES = "https://data.ntpc.gov.tw/api/datasets/010e5b15-3823-4b20-b401-b1cf000550c5/json"
YOUBIKE_OPERATOR_STATIONS = "https://apis.youbike.com.tw/json/station-yb2.json"
NEW_TAIPEI_OPERATOR_AREA = "05"
TARGET_ROUTES = frozenset({"234", "307", "262", "299", "235", "羅斯福路幹線"})
MAX_FEED_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class FeedSample:
    data: object = None
    error: str | None = None


def parse_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("缺少時間")
    text = value.strip()
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        for pattern in ("%Y/%m/%d %H:%M:%S", "%Y%m%d%H%M%S", "%Y%m%dT%H%M%S"):
            try:
                stamp = datetime.strptime(text, pattern)
                break
            except ValueError:
                continue
        else:
            raise ValueError("無效的資料時間") from None
    return stamp.astimezone(TAIPEI) if stamp.tzinfo else stamp.replace(tzinfo=TAIPEI)


def decode_payload(data):
    if isinstance(data, bytes):
        if data.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as archive:
                data = archive.read(MAX_FEED_BYTES + 1)
        if len(data) > MAX_FEED_BYTES:
            raise ValueError("來源大小超過上限")
        return json.loads(data.decode("utf-8-sig"))
    return data


def records(data):
    data = decode_payload(data)
    if isinstance(data, list):
        if not all(isinstance(row, dict) for row in data):
            raise ValueError("來源陣列須包含資料物件")
        return data
    if isinstance(data, dict):
        if "success" in data and str(data["success"]).lower() in {"false", "0"}:
            raise ValueError("來源回報失敗")
        for key in ("BusInfo", "content", "data", "retVal", "records", "result", "rows"):
            if key in data:
                return records(data[key])
        if data and all(isinstance(row, dict) and "sno" in row for row in data.values()):
            return list(data.values())
    raise ValueError("無法辨識資料清單")


def field(row, *keys):
    for key in keys:
        value = row.get(key)
        if value is not None and value != "":
            return value
    raise KeyError(keys[0])


def location(lon, lat):
    lon, lat = float(lon), float(lat)
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError("無效的經緯度")
    return [lon, lat]


def normalize_route_name(value):
    return "".join(str(value).replace("臺", "台").split())


def normalize_route_map(data):
    names = {}
    for row in records(data):
        try:
            route_id = str(field(row, "Id", "ID", "id", "RouteID"))
            name = normalize_route_name(field(row, "nameZh", "NameZh", "RouteName", "RouteNameZh"))
        except KeyError:
            continue
        names[route_id] = name
    return names


def normalize_buses(payload, route_names, extra_route_ids=()):
    rows = records(payload)
    buses = []
    for row in rows:
        try:
            route_id = str(field(row, "RouteID"))
            route_name = normalize_route_name(route_names.get(route_id, row.get("RouteName") or route_id))
            if route_name not in TARGET_ROUTES and route_id not in extra_route_ids:
                continue
            lon, lat = location(row["Longitude"], row["Latitude"])
            try:
                speed = float(row.get("Speed"))
            except (TypeError, ValueError):
                speed = None
            if speed is not None and (not math.isfinite(speed) or speed < 0):
                speed = None
            buses.append({
                "BusID": str(field(row, "BusID")), "RouteID": route_id, "GoBack": str(row["GoBack"]),
                "Longitude": lon, "Latitude": lat, "Speed": speed,
                "DataTime": parse_timestamp(row["DataTime"]).isoformat(), "route_name": route_name,
            })
        except (KeyError, TypeError, ValueError):
            continue
    if rows and not any("RouteID" in row and "BusID" in row for row in rows):
        raise ValueError("公車來源不含 GPS 欄位")
    return buses


def normalize_etas(payload):
    result = {}
    for row in records(payload):
        try:
            key = (str(field(row, "RouteID")), str(field(row, "GoBack")), str(field(row, "StopID")))
            seconds = int(field(row, "EstimateTime"))
            if seconds >= 0 and key[1] in {"0", "1"}:
                result[key] = min(result.get(key, seconds), seconds)
        except (KeyError, TypeError, ValueError):
            continue
    return result


def point_feature(feature_id, coordinates, **properties):
    return {"type": "Feature", "id": feature_id,
            "geometry": {"type": "Point", "coordinates": coordinates}, "properties": properties}


def map_vehicles(rows, names, city, route_names=None):
    vehicles = {}
    for row in rows:
        try:
            vehicle_id = str(field(row, "BusID"))
            coordinates = location(row["Longitude"], row["Latitude"])
            located_at = parse_timestamp(row["DataTime"]).isoformat()
        except (KeyError, TypeError, ValueError):
            continue
        if not all(coordinates):
            continue
        feature_id = f"{city}:{vehicle_id}"
        previous = vehicles.get(feature_id)
        if previous is None or located_at >= previous["properties"]["located_at"]:
            try:
                azimuth = float(row.get("Azimuth"))
            except (TypeError, ValueError):
                azimuth = None
            route_id = str(row.get("RouteID") or "").strip()
            route_name = names.get(route_id, route_id) if route_id not in {"", "0"} else "公車調度中或離線"
            route_geometry_name = row.get("RouteName") or (route_names or {}).get(route_id) or route_name
            vehicles[feature_id] = point_feature(
                feature_id, coordinates, vehicle_id=vehicle_id, route_name=route_name,
                direction=str(row.get("GoBack", row.get("Direction", ""))),
                city={"taipei": "台北市", "new_taipei": "新北市"}.get(city, city),
                RouteName=route_geometry_name, SubRoute=row.get("SubRoute"),
                SubRouteUID=row.get("SubRouteUID"), route_id=route_id, located_at=located_at,
                heading=azimuth % 360 if azimuth is not None and 0 <= azimuth <= 360 else None)
    return list(vehicles.values())


def stop_positions(payload):
    stops = []
    for row in records(payload):
        try:
            stop_id, route_id = str(field(row, "Id")), str(field(row, "routeId"))
            direction, name = str(field(row, "goBack")), str(field(row, "nameZh"))
            coordinates = location(field(row, "showLon", "longitude"), field(row, "showLat", "latitude"))
        except (KeyError, TypeError, ValueError):
            continue
        if all(coordinates):
            location_id = str(row.get("stopLocationId") or "0")
            if location_id == "0":
                location_id = f"stop:{stop_id}"
            sequence = str(row.get("seqNo", ""))
            stops.append((stop_id, route_id, direction, location_id, name, coordinates,
                          int(sequence) if sequence.isdecimal() else None))
    if not stops:
        raise ValueError("公車來源沒有有效站牌")
    return stops


def map_stops(stops, rows, names, city):
    estimates = {}
    for row in rows:
        try:
            key = (str(field(row, "RouteID")), str(field(row, "StopID")))
            seconds = int(field(row, "EstimateTime"))
        except (KeyError, TypeError, ValueError):
            continue
        previous = estimates.get(key)
        if previous is None or (seconds >= 0 and (previous < 0 or seconds < previous)):
            estimates[key] = seconds

    locations = {}
    services = {}
    sequences = {}
    for stop_id, route_id, direction, location_id, name, coordinates, sequence in stops:
        if location_id not in locations:
            locations[location_id] = point_feature(f"{city}:{location_id}", coordinates, name=name)
            services[location_id] = {}
        seconds = estimates.get((route_id, stop_id))
        service = (route_id, direction)
        arrivals = services[location_id]
        if service not in arrivals or (
            seconds is not None and (arrivals[service] is None or
            (seconds >= 0 and (arrivals[service] < 0 or seconds < arrivals[service])))
        ):
            arrivals[service] = seconds
            sequences[location_id, service] = sequence
    for location_id, feature in locations.items():
        feature["properties"]["arrivals"] = [
            {"route_name": names.get(route_id, route_id), "direction": direction,
             **({"route_id": route_id, "sequence": seq}
                if (seq := sequences[location_id, (route_id, direction)]) is not None else {}),
             "eta_seconds": seconds if seconds is not None and seconds >= 0 else None,
             "status": seconds if seconds is not None and seconds < 0 else None}
            for (route_id, direction), seconds in services[location_id].items()
        ]
    return list(locations.values())


def normalize_bikes(payload, city):
    rows = records(payload)
    stations = {}
    for row in rows:
        try:
            station_id = str(field(row, "sno")).strip()
            lon_lat = location(field(row, "longitude", "lng", "lon"), field(row, "latitude", "lat"))
            total = int(field(row, "quantity", "Quantity", "tot_quantity", "tot"))
            rent = int(field(row, "available_rent_bikes", "sbi_quantity", "sbi"))
            returned = int(field(row, "available_return_bikes", "bemp"))
            if not station_id or min(total, rent, returned) < 0:
                continue
            try:
                updated = parse_timestamp(field(row, "srcUpdateTime", "mday", "updateTime")).isoformat()
            except (KeyError, ValueError):
                updated = None
            key = f"{city}:{station_id}"
            stations[key] = {
                "type": "Feature", "id": key, "geometry": {"type": "Point", "coordinates": lon_lat},
                "properties": {"id": key, "station_id": station_id, "city": city,
                               "name": str(field(row, "sna")), "total": total,
                               "available_rent": rent, "available_return": returned,
                               "active": str(row.get("act", "0")) == "1", "updated_at": updated},
            }
        except (KeyError, TypeError, ValueError):
            continue
    if rows and not stations:
        raise ValueError("YouBike 來源無法正規化任何站點")
    return list(stations.values())


def load_url(url):
    request = Request(url, headers={"User-Agent": "TaipeiTransitDashboard/1.0", "Accept": "*/*"})
    with urlopen(request, timeout=8) as response:
        data = response.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise ValueError("來源大小超過上限")
    return data


async def fetch_bytes(url):
    return await asyncio.to_thread(load_url, url)


async def new_taipei_pages(fetch):
    merged = {}
    for page in range(100):
        url = f"{NEW_TAIPEI_BIKES}?{urlencode({'page': page, 'size': 1000})}"
        rows = records(await fetch(url))
        if not rows:
            return list(merged.values())
        previous_size = len(merged)
        for row in rows:
            merged[str(field(row, "sno"))] = row
        if len(merged) == previous_size:
            raise ValueError("新北資料分頁重複")
        if len(rows) < 1000:
            return list(merged.values())
    raise ValueError("新北資料分頁超過上限")


async def new_taipei_bikes(fetch):
    try:
        stations = normalize_bikes(await new_taipei_pages(fetch), "new_taipei")
        if stations:
            return stations
    except (OSError, ValueError, TypeError, KeyError, EOFError):
        # 市府介接中斷時改用營運方發布的同一批站點。
        pass

    operator = records(await fetch(YOUBIKE_OPERATOR_STATIONS))
    rows = [
        {"sno": row.get("station_no"), "sna": row.get("name_tw"), "lat": row.get("lat"), "lng": row.get("lng"),
         "tot_quantity": row.get("parking_spaces"), "sbi_quantity": row.get("available_spaces"),
         "bemp": row.get("empty_spaces"), "act": row.get("status"), "mday": row.get("updated_at")}
        for row in operator if str(row.get("area_code")) == NEW_TAIPEI_OPERATOR_AREA and str(row.get("type")) == "2"
    ]
    if not rows:
        raise ValueError("營運方資料缺少新北 YouBike 2.0 站點")
    return normalize_bikes(rows, "new_taipei")


class DashboardCollector:
    def __init__(self, route_overrides, fetch=fetch_bytes):
        self.route_overrides = dict(route_overrides)
        self.fetch = fetch
        self.names = {}
        self.map_names = {}
        self.route_geometry_names = {}
        self.next_route_refresh = {}
        self.stops = {}
        self.next_stop_refresh = {}

    async def capture(self, fetch, transform):
        try:
            return FeedSample(transform(await fetch()))
        except (OSError, ValueError, TypeError, KeyError, EOFError) as error:
            return FeedSample(error=type(error).__name__)

    async def refresh_routes(self, city, base, now):
        if now >= self.next_route_refresh.get(city, now):
            routes = await self.capture(lambda: self.fetch(base + "GetRoute.gz"), records)
            if routes.data:
                names = normalize_route_map(routes.data)
                canonical_aliases = {}
                display_aliases = {}
                geometry_names = {}
                for row in routes.data:
                    path_id, name = row.get("pathAttributeId"), row.get("nameZh")
                    if not name:
                        continue
                    try:
                        route_id = str(field(row, "Id", "ID", "id", "RouteID"))
                    except KeyError:
                        pass
                    else:
                        geometry_names[route_id] = str(name)
                    if path_id:
                        canonical_aliases[str(path_id)] = normalize_route_name(name)
                        display_aliases[str(path_id)] = str(row.get("pathAttributeName") or name)
                        geometry_names[str(path_id)] = str(name)
                self.names[city] = {**canonical_aliases, **names}
                self.map_names[city] = {**display_aliases, **names}
                self.route_geometry_names[city] = geometry_names
                self.next_route_refresh[city] = now + timedelta(hours=6)

    async def refresh_stops(self, city, base, now):
        if now < self.next_stop_refresh.get(city, now):
            return FeedSample(self.stops[city])
        sample = await self.capture(lambda: self.fetch(base + "GetStop.gz"), stop_positions)
        if sample.data is not None:
            self.stops[city] = sample.data
            self.next_stop_refresh[city] = now + timedelta(hours=6)
        return FeedSample(self.stops.get(city), sample.error)

    async def bus_network(self, city, prefix, now):
        base = BUS_HOST + prefix
        gps, eta, stops, _ = await asyncio.gather(
            self.capture(lambda: self.fetch(base + "GetBusData.gz"), records),
            self.capture(lambda: self.fetch(base + "GetEstimateTime.gz"), records),
            self.refresh_stops(city, base, now),
            self.refresh_routes(city, base, now),
        )

        def corridor_buses(rows):
            routes = {**self.names.get(city, {}), **self.route_overrides}
            result = normalize_buses(rows, routes, self.route_overrides)
            if not result and not routes:
                raise ValueError("缺少路線 ID 對照或無符合路線")
            return [{**row, "city": city} for row in result]

        names = {**self.map_names.get(city, {}), **self.route_overrides}
        buses = gps
        if gps.data is not None:
            try:
                buses = FeedSample(corridor_buses(gps.data))
            except ValueError as error:
                buses = FeedSample(error=type(error).__name__)
        return (
            buses,
            FeedSample(normalize_etas(eta.data), eta.error) if eta.data is not None else eta,
            FeedSample(map_vehicles(gps.data, names, city, self.route_geometry_names.get(city)), gps.error)
            if gps.data is not None else gps,
            FeedSample(map_stops(stops.data, eta.data or [], names, city), stops.error or eta.error)
            if stops.data is not None else FeedSample(error=stops.error),
        )

    async def __call__(self):
        now = datetime.now(TAIPEI)
        taipei_bus, new_taipei_bus, taipei_bike, new_taipei_bike = await asyncio.gather(
            *(self.bus_network(city, prefix, now) for city, prefix in BUS_NETWORKS.items()),
            self.capture(lambda: self.fetch(TAIPEI_BIKES), lambda data: normalize_bikes(data, "taipei")),
            self.capture(lambda: new_taipei_bikes(self.fetch), lambda data: data),
        )

        def merge(index, combine):
            samples = list(zip(BUS_NETWORKS, (taipei_bus[index], new_taipei_bus[index])))
            errors = [f"{city}: {sample.error}" for city, sample in samples if sample.error]
            available = [sample.data for _, sample in samples if sample.data is not None]
            return FeedSample(combine(available) if available else None, ", ".join(errors) or None)

        def merge_gps(groups):
            return list({(row["city"], row["RouteID"], row["GoBack"], row["BusID"], row["DataTime"]): row
                         for group in groups for row in group}.values())

        def merge_eta(groups):
            result = {}
            for group in groups:
                for key, seconds in group.items():
                    result[key] = min(result.get(key, seconds), seconds)
            return result

        return {"buses": merge(0, merge_gps), "etas": merge(1, merge_eta),
                "bus_vehicles": merge(2, lambda groups: [row for group in groups for row in group]),
                "bus_stops": merge(3, lambda groups: [row for group in groups for row in group]),
                "taipei": taipei_bike, "new_taipei": new_taipei_bike}
