"""Valhalla 行人模式只接受陸路及可步行的橋梁。"""


def pedestrian_location(lon, lat):
    # 僅排除路徑中的渡輪仍可能將碼頭端點定位到航線。
    return {"lon": lon, "lat": lat, "search_filter": {"exclude_ferry": True}}


def pedestrian_options(accessible=False):
    return {"pedestrian": {"type": "wheelchair" if accessible else "foot",
                           "exclude_ferries": True, "use_ferry": 0}}


def has_ferry(trip):
    if trip.get("summary", {}).get("has_ferry"):
        return True
    for leg in trip.get("legs", []):
        if leg.get("summary", {}).get("has_ferry"):
            return True
        # Valhalla 的上下渡輪指示可補足舊回應缺少的摘要欄位。
        if any(m.get("type") in (28, 29) for m in leg.get("maneuvers", [])):
            return True
    return False