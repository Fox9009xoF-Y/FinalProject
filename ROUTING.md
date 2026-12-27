# 雙北離線自行車路網與時間矩陣

## 1. 下載及裁切路網

以下指令在 Windows PowerShell 的專案根目錄執行。需要 Python 3.12、可用的 Docker Linux 容器環境和 Osmium。若已安裝 Conda，可用下列指令取得 Osmium。

```powershell
conda create -n taipei-osmium -c conda-forge osmium-tool=1.19.1
conda activate taipei-osmium
```

第一次下載原始 PBF；往後重現時沿用同一份檔案。把原始資料留在 `data`，Valhalla 的掛載目錄只放裁切後的 PBF。

```powershell
New-Item -ItemType Directory -Force data, valhalla-data | Out-Null
curl.exe --fail --location --retry 2 --output data/taiwan-latest.osm.pbf https://download.geofabrik.de/asia/taiwan/taiwan-latest.osm.pbf
if ($LASTEXITCODE -ne 0) { throw 'Geofabrik PBF 下載失敗' }
osmium --version
osmium fileinfo data/taiwan-latest.osm.pbf
osmium extract --bbox 121.40,24.95,121.65,25.15 --set-bounds --strategy smart -S types=restriction -o valhalla-data/taipei-bbox.osm.pbf data/taiwan-latest.osm.pbf
if ($LASTEXITCODE -ne 0) { throw 'PBF 裁切失敗' }
osmium fileinfo valhalla-data/taipei-bbox.osm.pbf
Get-FileHash -Algorithm SHA256 data/taiwan-latest.osm.pbf, valhalla-data/taipei-bbox.osm.pbf
```

確認裁切檔的標頭 bbox 為上述西、南、東、北座標。Osmium 保留跨界道路的必要節點及限制關係，因此少數物件座標可能跨出標頭範圍。這個矩形只涵蓋雙北指定區域，區域邊緣的路線可能因裁切而繞行或無法連通。記錄原始快照的時間、兩個檔案的 SHA-256 與 Osmium 版本。[Geofabrik 臺灣 OSM](https://download.geofabrik.de/asia/taiwan/) · [Osmium extract 文件](https://docs.osmcode.org/osmium/latest/osmium-extract.html)

## 2. 建圖與啟動 Valhalla

首次需連網拉取映像及高程資料。`build_elevation=True` 讓容器準備建圖所需 DEM。服務只綁本機 `127.0.0.1:8002`。以下使用官方 Valhalla 3.9.3 映像的固定 digest。

```powershell
$image = 'ghcr.io/valhalla/valhalla-scripted@sha256:d438516425e785442562852d2f38d048478b6895bb15850491b81332f85bc4be'
$graphPath = (Resolve-Path -LiteralPath 'valhalla-data').Path
docker pull $image
if ($LASTEXITCODE -ne 0) { throw 'Valhalla 映像下載失敗' }
docker run -d --name taipei-valhalla --publish 127.0.0.1:8002:8002 --mount "type=bind,source=$graphPath,target=/custom_files" --env build_elevation=True --env use_tiles_ignore_pbf=False --env use_default_speeds_config=False --env server_threads=2 $image
if ($LASTEXITCODE -ne 0) { throw 'Valhalla 容器啟動失敗' }
docker logs --follow taipei-valhalla
```

建圖後按 Ctrl+C 離開日誌追蹤，容器會繼續運作。先確認服務、高程與這組樣本路線均能回應。

```powershell
Invoke-RestMethod 'http://127.0.0.1:8002/status'
$shape = @(@{lon=121.5650; lat=25.0330}, @{lon=121.5716; lat=25.0272})
$heightBody = @{shape=$shape} | ConvertTo-Json -Depth 6 -Compress
$heightResult = Invoke-RestMethod 'http://127.0.0.1:8002/height' -Method Post -ContentType 'application/json' -Body $heightBody
$heightResult.height
Get-ChildItem -LiteralPath 'valhalla-data/elevation_data' -Recurse -File |
    Sort-Object FullName | Get-FileHash -Algorithm SHA256

$locations = @(@{lon=121.5565; lat=25.0355}, @{lon=121.5673; lat=25.0297})
foreach ($hills in @(0, 1)) {
    $request = @{
        costing='bicycle'
        locations=$locations
        costing_options=@{bicycle=@{bicycle_type='hybrid'; use_hills=$hills; use_roads=0.25}}
    } | ConvertTo-Json -Depth 8 -Compress
    $route = Invoke-RestMethod 'http://127.0.0.1:8002/route' -Method Post -ContentType 'application/json' -Body $request
    [pscustomobject]@{UseHills=$hills; Seconds=$route.trip.summary.time; Shape=$route.trip.legs[0].shape}
}
```

- 高程測試應回傳合理且有高度差的數值。若高程只有缺值或建圖日誌顯示未加入高程，先修正 DEM 再重建路網。保存高程檔、`valhalla.json`、路網 tiles、原始 PBF 和映像 digest。
- 上述座標供 API 冒煙測試。R2 的判定須另選一組有平緩及陡坡替代道路的案例，解碼兩條路線並比對；若路線相同，不能據此證明或否定坡度阻力。
- 通行限制依 OSM 路網。以已知有禁行高架橋或快速道路、附近另有合法替代線的起訖點驗收。把解碼折線與同一版 OSM 或明確的自行車通行限制逐段比對。標為可騎的橋梁仍可通行。若現地禁行而 OSM 缺標，先核對當地通行資料並修正本地路網再重建。
- 首次建圖與安裝完成後，批次腳本只向本機 API 查詢。快照建好後，網頁後端直接讀 JSON。整個自架流程不需要路由 API 金鑰。
- 保留原容器時以 `docker start taipei-valhalla` 再啟動。更換 PBF 或補入 DEM 時，以另一個資料目錄及容器重建，留存舊快照以便重現。

[官方映像](https://github.com/valhalla/valhalla/pkgs/container/valhalla-scripted) · [Valhalla Docker 設定](https://github.com/valhalla/valhalla/tree/master/docker) · [自行車 API](https://valhalla.github.io/valhalla/api/route/api-reference/) · [坡度成本](https://valhalla.github.io/valhalla/sif/elevation_costing/)

## 3. 整理三份站點 CSV

把公車、YouBike 2.0 和出口各整理成一份 UTF-8 CSV，支援 UTF-8 BOM，欄位為 `id,lon,lat`。經度及緯度使用 EPSG:4326 十進位度。ID 以文字保存，保留前導零，同檔唯一。合併臺北與新北資料時，若原始 ID 會重複，先加來源前綴。三份檔案例子如下。

公車與 YouBike 2.0 的 CSV 已預留欄位。取得正式座標後，把各站點從第二列開始填入相應檔案，再執行矩陣建置。

| 檔案 | 每列的單位 | ID 選擇 |
| --- | --- | --- |
| `data/bus.csv` | 一支公車站牌 | 站位 ID，同一支站牌跨多條路線時先去重 |
| `data/bike.csv` | 一處 YouBike 2.0 站點 | `sno` 或來源所用的站點代碼 |
| `data/mrt_exits.csv` | 一個臺北捷運出口 | 出入口代碼。若代碼只在站內唯一，組合車站與出口編號 |

原始資料欄名依來源轉成上述欄位。臺北公車位置圖使用 TWD97，請依附帶 CRS 先用 GIS 重投影至 EPSG:4326，再匯出 lon／lat。捷運請選出入口座標。腳本會略過指定 bbox 以外的站點，資料沒有任何範圍內站點時會回報錯誤。請保存三份標準化 CSV 的 SHA-256。`data/mrt_exits.csv` 可直接作為捷運出口輸入；公車與 YouBike 標準 CSV 目前只有標頭，需補上真實座標。

[臺北公車站牌](https://data.gov.tw/dataset/121156) · [新北公車站位](https://data.gov.tw/dataset/123091) · [臺北 YouBike 2.0](https://data.gov.tw/dataset/137993) · [新北 YouBike 2.0](https://data.gov.tw/dataset/146969) · [臺北捷運出口](https://data.gov.tw/dataset/128428)

## 4. 產出靜態查表並重現

```powershell
python -m venv .venv-routing
$py = '.\.venv-routing\Scripts\python.exe'
& $py -m pip install -r requirements-routing.txt
& $py -m unittest discover -s tests -p 'test_*.py' -v
& $py build_spatial_matrix.py --bus data/bus.csv --bike data/bike.csv --mrt data/mrt_exits.csv --output output/matrix-01
if ($LASTEXITCODE -ne 0) { throw '第一份矩陣建置失敗' }
& $py build_spatial_matrix.py --bus data/bus.csv --bike data/bike.csv --mrt data/mrt_exits.csv --output output/matrix-02
if ($LASTEXITCODE -ne 0) { throw '第二份矩陣建置失敗' }
foreach ($name in 'bus_to_bike_pairs.json', 'bike_to_mrt_pairs.json') {
    $first = (Get-FileHash -LiteralPath "output/matrix-01/$name").Hash
    $second = (Get-FileHash -LiteralPath "output/matrix-02/$name").Hash
    if ($first -ne $second) { throw "重跑結果不同：$name" }
    "$name $first"
}
```

每個來源 ID 的目的地集合位於 `pairs[來源 ID]`。查到的配對包含 `distance_m`（WGS84 橢球直線距離）、`duration_seconds`（Valhalla 估算騎乘秒數）與 `polyline`（原生 Polyline6，解碼順序是緯度、經度。轉成 GeoJSON 時使用經度、緯度）。有資格但無自行車路徑的配對標記為 `unroutable`，時間與折線為 `null`。連線、伺服器或回應格式故障會使整次建置失敗。輸出目錄已有相同結果可重跑，有不同結果時請指定新的目錄。只在更新路網、站點或路由參數時重算。

## 5. 建立 1,200 公尺步行矩陣

`build_walking_matrix.py` 使用 Valhalla 的 `/sources_to_targets` 步行矩陣服務，以 `pedestrian` 成本計算；全配對模式每 20 個來源與 20 個目的地分批送出。所有公車站、YouBike 站與捷運出口都放進同一組點位，矩陣包含同類站點配對、跨類別配對、自己到自己的配對，以及 A→B 和 B→A 各自的秒數。捷運 CSV 的每一個出口都是獨立節點。矩陣時間以整數或小數秒儲存；Valhalla 回傳無路徑時存為 SQL `NULL`。

### 使用已擴充的步行矩陣

步行站點範圍依西、南、東、北為 `121.38,24.95,121.65,25.25`。固定直線半徑 1,200 公尺。沿用涵蓋此範圍的本機 Valhalla，與第 1 節原始自行車裁切框不同。不要用較小的框重建現有路網。

- 新下載此分支時，在根目錄執行 `python extend_walking_matrix.py --restore`，即可從 data/walking-archive 還原完整 SQLite，含原始配對，不需呼叫 Valhalla。程式核對分卷與整庫 SHA-256，拒絕覆蓋現有檔案。
- 若已有舊庫，請用 `python extend_walking_matrix.py --restore --output data/walking_extended.sqlite3` 另存。停止網站後備份舊庫，再將驗證完成的新庫換到 `data/walking_times_1200m.sqlite3`，重新啟動網站即可。現有專案本機已完成切換。
- 需要從舊庫增量重現時，準備與原庫相符的 data/bus-stations.csv、data/matrix-bike.csv、data/mrt_exits.csv 和完整本機路網，再執行 `python extend_walking_matrix.py --source data/walking_times_1200m.before-1227.sqlite3 --output data/walking_extended.sqlite3 --workers 4`。此途徑需要原建庫快照，分卷還原無此需求。
- 先核對舊站 ID、座標與簽章，再保留原站點順序追加新站。已存在的有向配對包含 NULL 都不重送；未知起訖點的首末段仍可能即時查路網。中斷時用同一指令續算，僅續寫來源雜湊及輸入簽章相符的未完成副本。驗證配對總數、外鍵及資料庫結構後更新批次進度，才標為完成。

### 從零建置

以下指令只適用於獨立的新資料庫，不能接續前述增量副本。請另外選擇尚未使用的輸出路徑。

準備好三份標準化 CSV 並啟動本機 Valhalla 後，在專案根目錄執行：

```powershell
# 首次建立才更新站點。續跑只執行後面的建置命令，沿用相同 CSV。
& $py build_walking_matrix.py --export-bikes
if ($LASTEXITCODE -ne 0) { throw '雙北站點更新失敗，請勿使用舊資料繼續' }
& $py build_walking_matrix.py --bus data/bus-stations.csv --bike data/matrix-bike.csv --mrt data/mrt_exits.csv --output data/walking_times_1200m.sqlite3 --valhalla http://127.0.0.1:8002 --batch-size 20 --radius 1200
if ($LASTEXITCODE -ne 0) { throw '步行時間矩陣建置失敗' }
```

請先備妥公車站位 data/bus-stations.csv。雙北站點使用網站的臺北 JSON、新北分頁及營運商備援，沿用網站 ID。任何城市在範圍內無站點就停止。網站預設使用 data/walking_times_1200m.sqlite3，請先備份舊檔。建置器會建立 `data/walking_times_1200m.sqlite3`，逐批寫入且能從已完成的批次續跑；輸入站點或批次大小改變時，請改用新的輸出檔。指定 --radius 1200 時，每批一個來源、最多 20 個目標，僅計算直線距離不超過 1,200 公尺的有向配對，保留自身；實際步行距離可更長。半徑改變須換新檔。省略 --radius 時所有有向配對數為 N²，批次呼叫數約為 `ceil(N/20)²`，站點多時會需要較長建置時間及較大的 SQLite 檔。只有全部批次完成後，後端才會標記矩陣可查詢。無路徑結果是 200 且 `status=unreachable`；查無站點配對是 404；矩陣不存在或尚未完成是 503。

後端啟動後可用下列查詢取得單組步行秒數；ID 需帶類別前綴，例如 `bus:001`、`bike:taipei:001` 或 `mrt:古亭:1`：

```text
GET /api/walking-time?origin_id=bus%3A001&destination_id=mrt%3A%E5%8F%A4%E4%BA%AD%3A1
```

這份靜態矩陣反映建立時的 OSM 路網與站點座標，不是即時人流預測。Valhalla `/sources_to_targets` 的多對多矩陣格式及步行成本選項見[官方矩陣 API](https://valhalla.github.io/valhalla/api/matrix/)與[步行成本選項](https://valhalla.github.io/valhalla/api/route/api-reference/#pedestrian-costing-options)。
