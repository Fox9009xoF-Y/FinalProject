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
