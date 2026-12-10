# 實作計畫

- [x] 第一步｜免費底圖與地圖操作。先用 Node 的測試驗證圖磚樣式、署名、路橋水系、單一圖層可見性、主題切換、疊圖保留及互動設定，再建置最小 MapLibre 頁面。執行 `node --test tests/basemap.test.mjs` 並依 VERIFY.md 在瀏覽器驗收。
  - 已新增 `basemap.style.json`、`basemap.mjs` 與 `index.html`。預設採 OpenFreeMap 深色向量，NLSC 兩種底圖可使用同一顆按鈕切換原色與深色。驗收公車線可透過 `/?verify=1` 顯示。
  - 四項自動測試及 Windows Chrome 暫存單頁的實機操作通過。使用者在下一輪確認第一步驗收完成，細節見 TEST.md。
- [ ] 第二步｜離線自行車路網與時間矩陣。先寫半徑邊界、多筆配對、方向、Polyline、引擎故障及可重現性測試，再新增裁切及 Docker 說明與 `build_spatial_matrix.py`。完成後重跑第一步全部驗收。
  - 補充自動測試使用 WGS84 橢球距離檢查 100／150 公尺邊界、CSV 驗證、Valhalla POST 內容、無路徑與 API 故障的差別，以及兩個 JSON 的一致性。執行 `python -m unittest discover -s tests -p "test_*.py" -v`。
  - 已新增 `build_spatial_matrix.py`、`requirements-routing.txt` 及 `ROUTING.md`。路網遵照固定映像 digest、明確 bbox 和高程資料建構步驟。矩陣採來源及目的 ID 查表，兩個檔案共同輸出到一次建置的快照目錄。
  - 路由 5 項及前端回歸 4 項自動測試通過。R1–R4 的真實資料及 Docker 驗收仍待執行，詳細結果見 TEST.md。
  - 公車與 YouBike 2.0 站點先預留 CSV。以 Python `csv.reader` 驗證 `data/bus.csv` 與 `data/bike.csv` 各只有一列 `id,lon,lat`。此項檢查只用於交付空白模板。
  - [x] 交付兩份空白 CSV，並更新資料填入說明。正式站點資料與真實矩陣驗收待後續執行。
- [ ] 第三步｜臺北捷運整合。先以固定站點及時間測試步行路網出口選擇、進站及換線時間、末班車邊界與跨日、替代交通及營運中斷，再建立 `mrt_module.py` 與三份空白資料。以 `python -m unittest discover -s tests -p "test_mrt_module.py" -v` 驗證。
  - 已建立出口與時間查詢、末班車風險及營運狀態介面。資料格式、載入方式及驗收指令見 MRT.md。
  - 捷運 8 項自動測試、既有 9 項回歸測試及三份空白資料載入檢查通過。官方時刻快照、Valhalla 實際步行路網及即時狀態／夜間公車來源待驗證。

### 第三步補充：匯入捷運出口

- [x] 先測試 CP950 CSV 的出口編號、電梯與坡道，再匯入正式出口和設施資料。Python 與 Node 全量回歸結果見 TEST.md。

```powershell
python import_mrt_exits.py "捷運資料/臺北捷運車站出入口座標_1150804.csv" "捷運資料/臺北捷運車站出入口無障礙電梯、無障礙坡道GPS座標.csv" "data/mrt_exits.csv"
```

- [x] 使用營運路線車站表匯入末班車。先測站碼、方向、跨日及非每日資料的處理，再執行下列指令。來源標示每日營運的 245 筆均寫入平日與假日欄位，特殊日期待有正式資料再填。回歸結果見 TEST.md。

```powershell
$lastTrainCsv = Get-ChildItem -LiteralPath '捷運資料' -File -Filter '*FirstLast*.csv'
$stationCodesCsv = Get-ChildItem -LiteralPath '捷運資料' -File -Filter '*_NEW_fixed.csv'
python import_mrt_timetable.py $lastTrainCsv.FullName $stationCodesCsv.FullName 'data/mrt_last_trains.json'
```

- [x] 匯入站間行駛時間。先測相同秒數去重、不同秒數拒絕、有向路段及既有站型和換線資料保留，再執行下列指令。只將來源的行駛秒數寫入 `segments`。停靠時間保留在原始 CSV，換線時間和站型待有效資料補齊。

```powershell
$travelCsv = Get-ChildItem -LiteralPath '捷運資料' -File -Filter '*1150830*.csv'
python import_mrt_travel_times.py $travelCsv.FullName 'data/mrt_travel_times.json'
```

### 雙北 YouBike 整合

- [x] 沿用 `Youbike` 擷取程式。驗證兩市快照與欄位轉換、錯誤時保留上一份快照、站點識別與資料時效、地圖切換底圖時保留車站圖層，以及捷運替代方案的借還狀態。
- 依序執行 `python -m unittest discover -s tests -p "test_*.py" -v`、`node --test tests/*.test.mjs` 與 VERIFY.md 的既有項目，記錄實機與自動測試結果。

- 雙北擷取分目錄保留原始及歷史資料，從同一批站點產出圖台 GeoJSON 和路網 CSV。紅級及捷運中斷情境共用 GeoJSON，確認借車站與還車站的即時狀態。
- 執行 `python youbike_integration.py --watch` 後，另執行 `python -m http.server 8000 --bind 127.0.0.1`。用 `--from-snapshots` 可從既有快照離線重建。即時連線、瀏覽器及 Valhalla 實機項目仍待驗收，詳見 TEST.md。
