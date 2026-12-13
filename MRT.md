# 臺北捷運整合模組

`mrt_module.py` 提供後端查詢、步行路網出口選擇和末班車判斷。只使用 Python 3.12 標準函式庫。要計算戶外步行，沿用 ROUTING.md 的本機 Valhalla，使用 `pedestrian` 模式。下載或匯入站點資料由專案另行處理。

## 資料契約

`data` 內已放三份空白檔案。填入正式資料前，可先執行測試或載入空資料。查詢會回傳 `unknown`。站名、路線識別碼和方向終點必須在各資料檔與查詢中對應。站名會統一「臺／台」及尾端的「站」。路線識別碼由資料來源統一轉換，例如 `G`。

| 檔案 | 格式 |
| --- | --- |
| `mrt_exits.csv` | UTF-8，欄位為 `id,station,exit_id,name,lon,lat,accessible,has_elevator`。使用 WGS84 經度、緯度。 `id` 全檔唯一，可組合站碼與出口編號。 `exit_id` 保留原編號。設施欄位填 `true`、`false` 或留空表示未知。 |
| `mrt_last_trains.json` | `services` 每項包含 `station,line,terminal,weekday,holiday`。兩個時刻欄位填 `HH:MM` 或 `null`。 `day_overrides` 以 `YYYY-MM-DD` 對應 `weekday` 或 `holiday`。 |
| `mrt_travel_times.json` | `station_types` 以站名對應 `large`、`underground` 或 `elevated`。 `segments` 每項含 `line,from_station,to_station,seconds`。 `transfers` 每項含 `station,from_line,to_line,seconds`。兩種時間均為有方向的秒數。 |

來源中的「出入口名稱、編號、經度、緯度、是否為無障礙用」可對應 `name,exit_id,lon,lat,accessible`，另以車站資料填 `station`，透過電梯資料填 `has_elevator`。單靠出口名稱包含數字無法推定電梯。這份 CSV 的 `id,lon,lat` 也相容於 `build_spatial_matrix.py --mrt data/mrt_exits.csv`。 [北捷出入口座標](https://data.taipei/dataset/detail?id=cfa4778c-62c1-497b-b704-756231de348b) · [無障礙電梯與坡道座標](https://data.taipei/dataset/detail?id=0a3bb422-9eb5-459b-a9d4-138456516183)

## 模型與呼叫

```python
from datetime import datetime
from mrt_module import MrtNetwork, check_last_train_risk

mrt = MrtNetwork.from_directory("data")
result = check_last_train_risk(
    mrt,
    now=datetime.fromisoformat("2026-12-04T23:40:00+08:00"),
    bus_arrival=datetime.fromisoformat("2026-12-04T23:53:00+08:00"),
    origin=(121.525, 25.027),
    station="古亭",
    line="G",
    terminal="新店",
)
print(result["level"], result["message"])
```

- `origin` 是下車點或還車站的經度、緯度。YouBike 轉乘可把 `bus_arrival` 參數填成預計還車時間。每個候選出口由 Valhalla 計算步行距離與時間，選擇路網距離最短者。同距時比較時間，再依出口 ID 排序。 `accessible_only=True` 僅比較明確有無障礙設施或電梯的出口，使用 Valhalla 輪椅成本設定。通行品質取決於路網標記及設施資訊。 [Valhalla 行人路由](https://valhalla.github.io/valhalla/api/route/api-reference/)
- `station_access_seconds` 已內建臺北車站 360 秒、忠孝復興 360 秒、西門 330 秒、民權西路 330 秒、古亭 300 秒及大安 300 秒。其他的已標記高架車站為 120 秒，一般地下站及類型尚缺的車站暫用 150 秒。 `travel_seconds` 和 `transfer_seconds` 分別查站間行駛與換線時間。
- 時間一律換算為臺北時間（UTC+8），呼叫端須傳含時區的 `datetime`。模型以 04:00 為營運日分界，`00:05` 與 `24:05` 都表示該營運日跨午夜後的發車。週六、週日預設為假日，國定假日、補班與特殊營運日按正式時刻表填入 `day_overrides`。 [北捷首末班車說明](https://web.metro.taipei/QRCode/TaipeiMetroGuides/TaipeiMetroGuide_Readability.pdf)
- 回傳 `level`、`message`、`exit_id`、`exit_name`、`platform_arrival`、`last_train` 與 `margin_seconds`。綠級餘裕至少 300 秒，黃級為正且低於 300 秒，紅級為零或負值。步行時間及進站時間皆為估算，前端可用 `level` 顯示顏色。
- 紅級回傳兩個替代動作，分別是提前改騎 YouBike 直達及查詢夜間公車。可傳 `destination=(經度,緯度)` 與 `night_bus_lookup(origin,destination)`，查詢器回傳符合路線清單。缺查詢器時夜間公車標為 `pending`，YouBike 可借還狀態標為 `unverified`。

## 即時營運狀態接點

營運狀態轉接器將確認中斷的區段轉成 `Segment(line, from_station, to_station)`，交給 `OperationalStatus.from_provider(fetch_blocked_segments)`。資料來源回應失敗時讓例外交給上層處理。雙向中斷要提供兩筆。重新取得狀態時建立新快照，再隨查詢傳入：

```python
from mrt_module import OperationalStatus, check_last_train_risk

# fetch_blocked_segments 由專案的北捷資料轉接器提供。
# itinerary_segments 是本次搭乘路線涉及的有向區段。
status = OperationalStatus.from_provider(fetch_blocked_segments)
result = check_last_train_risk(
    mrt, now=now, bus_arrival=arrival, origin=boarding_point,
    station=station, line=line, terminal=terminal,
    operational_status=status, planned_segments=itinerary_segments,
    parallel_modes={"bus", "youbike"},
)
```

當行程含中斷區段，結果為 `unavailable`。若呼叫端判定有平行幹線公車或 YouBike 可替代，將相應模式放入 `parallel_modes`，以取得 `1.5` 倍推薦權重。 `MrtNetwork.travel_seconds(segment, operational_status=status)` 也會排除中斷路段。即時 API 的真實回應、認證與更新頻率由後續轉接器設定。 [北捷路線營運資訊](https://tpweb.metro.taipei/)

## 重現

```powershell
python -m unittest discover -s tests -p "test_mrt_module.py" -v
```

實際驗收使用同一版捷運快照、Valhalla 路網與映像 digest、查詢座標、旅次時間與時區。記錄三份資料的 SHA-256，以及步行與時間結果。驗收案例見 VERIFY.md。
