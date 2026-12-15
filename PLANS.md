# 實作計畫

- [x] 公車路況 ETA 第一步｜以離線 JSON 驗證剩餘有向路段的時間加總。以距離及有效車速估算行車秒數，另加中途停站秒數。測試反向、過期、未來時間、零速、零剩餘距離、缺路況的基準耗時，以及路況完全缺漏時的結果。
  - 由專案根目錄執行 `Get-Content -Raw <快照.json> | python -m backend.bus_traffic_eta`，無需新增套件。JSON 須提供含時區的 `now`、到站前剩餘 `sections` 與已對應道路的 `traffic`。路段含 `link_id`、`direction`、`remaining_m`、`baseline_s`、`dwell_after_s`。車速回報含相同道路識別及方向、`speed_kmh` 和含時區的 `observed_at`。`baseline_s` 只包含該段剩餘的基準行車時間。`dwell_after_s` 只包含到達目標站之前的停站時間。
  - 接受五分鐘內的同向車速。缺少有效車速的區段用基準耗時。全部有距離的區段都缺即時車速時，返回空 ETA。輸出路況涵蓋公尺數與總剩餘公尺數，可據此判讀覆蓋程度。測試執行與結果見 TEST.md。
- [ ] 公車路況 ETA 第二步｜挑一條跨橋公車路線核對雙向站序與線形，再對接雙北 VD 或路段即時車速，製作可重跑的路段配對樣本。

- [x] 捷運列車箭頭。歐噴、WebCorner 及班表依行進站序供應地圖角度。停站優先採下一段方向，沿用位置的動畫保留原方向。共用公車的輪廓，保留各路線色及英文代碼。
  - 重新執行 `啟動網站.cmd` 以載入新的方向欄位。回歸及固定資料實機測試見 TEST.md，發布至既有 `1214_MRT_APIver`。

- [x] 修正捷運圓點短暫缺漏及路線標籤。動畫沿用上一段可用位置，抵站或上一筆已停站時原地等待，直到新位置或來源滿 90 秒。同一服務的備援圓點依時效切換。圖層上方使用路線代碼，點擊圓點仍顯示來源及位置待更新。
  - 前端重新整理即可載入。固定序列、回歸測試及瀏覽器驗證見 TEST.md。

- [x] 歐噴啟動與連線提示。雙擊 `啟動網站.cmd` 時自動沿用已載入的 `OPENFUN_API_TOKEN`。互動啟動且未配置時可隱藏輸入本次 token，空白沿用備援。看板區分未設定、驗證或權限失敗、限流、連線失敗、逾時及回應不符。
  - Windows 使用者環境變數已設定。工作環境連線時在取得 HTTP 回應前遭拒，正式倒數的驗證待可連線的 Windows 啟動程序。固定測試及瀏覽器備援結果見 TEST.md。

- [x] 歐噴到站全線接入。每 30 秒集中擷取六線，保留 WebCorner 每 60 秒。以站序、終點及同一車次報告區分共站與橘線分岔。新北投和小碧潭的列車圓點可獨立沿用班表。
  - 在 Windows 使用者環境變數設定 `OPENFUN_API_TOKEN`，再開啟 `啟動網站.cmd`。左側「捷運即時轉乘」可選路線、上車站、終點及到月台時間。固定快照和自動測試見 TEST.md。

- [x] 板南線歐噴即時到站。先測回傳格式、中文編碼、資料新鮮度、重複快照、路線方向、轉乘候車及圖層動畫。後端每 60 秒集中擷取 `/trains/arrival`，按來源時間保留 90 秒。依車次、終點、方向及相鄰站秒數推估位置。缺乏可用位置時依序使用 WebCorner 和班表，避免同一路線重複顯示。
  - 啟用時在 Windows「使用者環境變數」設定 `OPENFUN_API_TOKEN`，重新開啟 `啟動網站.cmd`。左側「板南線即時轉乘」可選上車站、終點及幾分鐘後抵達月台。API 缺少該方向資料時顯示班表候車推估。
  - 固定快照、兩個方向及 23 站已驗證。往南港展覽館的站間動畫缺少同向行車秒數時，使用反向秒數並標示。正式授權輪詢、真實列車跨快照核對和昆陽區間車實測待驗。


- [x] 板南線擁擠輔助定位第一步。同步觀察西門、龍山寺兩站的官方擁擠元件及 WebCorner。記錄三次可辨認的畫面變化。可辨識站級回報，尚缺回報時間與班次配對證據。觀測詳見 TEST.md。
- [x] 板南線擁擠輔助定位第二步。以官方嵌入頁的公開 DOM 產生獨立的站級提示，保留官方 iframe。相同色塊保留首次觀測時間，120 秒後移除提示。驗證歧義回報與 WebCorner 停站不受影響。
  - 沿用 `啟動網站.cmd` 與既有 Playwright。真實來源 DOM、固定資料及網路限制見 TEST.md。特定班次校正與站間推估待來源證據。

- [x] 擁擠程度改用臺北城市儀表板官方 iframe。五線切換同步更新另開連結，移除擁擠後端擷取及地圖回報標記。沿用 `啟動網站.cmd`，驗證結果見 TEST.md。下列上一版擁擠擷取紀錄保留供追溯。

- [x] 接入臺北城市儀表板的五線擁擠資料。左側可選路線，地圖以空心環標出有回報的車站。後端每 60 秒擷取兩個來源的公開畫面，各自獨立重試。WebCorner 保留 90 秒的來源時效，擁擠資料顯示讀取時間、逾 120 秒清除提示。
  - 相關測試及 Chrome 固定資料驗收見 TEST.md。繼續使用原有 `啟動網站.cmd` 及 Playwright，無額外套件。

- [x] 北捷 WebCorner 第一步｜以 Playwright 檢查板南線（BL）公開渲染畫面，對照站點、站間區段、方向、終點及來源時間，抽查車廂提示與點站後顯示的預定到站時刻。實測及缺漏見 TEST.md。
- [x] 北捷 WebCorner 第二步｜接入 BL。站點位置只在來源更新後改變，重複時間保留上次位置。站間標明中點推估。後端每 30 秒讀取公開渲染資料，超時或缺欄位時延長間隔，來源時間逾 60 秒或取得失敗時回到班表。有效空班次不混入班表車。
  - 在專案根目錄以 `python -m pip install --target .webcorner-deps -r requirements-webcorner.txt` 安裝，使用已安裝的 Chrome，依原方式執行 `啟動網站.cmd`。TDD、公開 DOM 及固定快照瀏覽器檢查詳見 TEST.md。本工作環境無法從後端直連北捷。
- [ ] 北捷 WebCorner 第三步｜先驗證文湖線（BR）的雙向位置、終點及時間。依結果決定是否接入。其餘 R（含新北投）、G（含小碧潭）、O（含分岔）和 Y 同樣逐線驗證。

- [x] 以 `捷運資料/捷運每站時刻表/trtc_times.json` 修正看板班表時間。用原有站序及行車時間核對索引，以 JSON 逐班的秒級時序顯示雙向、區間車與支線，環狀線加入估算，文湖線標明班距推算。保留臺北營運日及特殊疏運的資料不足提示。
  - 正式端點測試涵蓋雙向班次、JSON 秒數、文湖線標示、環狀線站序、國定假日和午夜後續班。重啟 `啟動網站.cmd` 即可載入，無新增套件。全量 Python、Node 回歸及前端語法檢查通過，瀏覽器和其他外部依賴的驗證狀況見 TEST.md。

- [x] 捷運多線班表與動畫。以現有班表、站序和有向秒數擴充淡水信義線、松山新店線、中和新蘆線及兩條支線。在看板加上獨立可開關的列車圖層，以相鄰站的地圖座標估算行駛位置，停站時固定。後端啟動時讀取原始 CSV，由本機端點提供時間區間，前端依區間更新位置。保留無法確認的路線和日期的資料不足提示。
  - 先確認多線班表及動畫測試失敗，實作後重跑全量 Python、Node 與前端語法檢查。使用 `啟動網站.cmd` 檢查正式入口，逐項紀錄見 TEST.md。

- [x] 板南線班表估算。先測固定班表的方向、終點、分鐘級發車配對、站間／停站界線、跨午夜、平假日與不確定資料。只估算原始 CSV 有方向秒數的南港展覽館往頂埔或亞東醫院，並跳過無法唯一配對到終點的班次。
  - 本機後端啟動時讀取既有兩份班表、路線站序與原始站間秒數。側欄每五秒取得估算結果。臺北時間 04:00 劃分營運日，生效日前、特殊班表未確認的日期及未核對年份停止估算。路線班表沒有跨站唯一 ID，使用同終點與相鄰站發車時差雙向唯一配對。
  - 沿用 `啟動網站.cmd`，無需新增套件。執行 `python -m unittest discover -s tests -p "test_*.py" -v`、`node --test tests/basemap.test.mjs tests/dashboard.test.mjs`，再以實際側欄檢查位置、停站和自動更新。詳見 `TEST.md`。

- [x] 捷運圖層顯示調整。先測批次檔預設顯示所有圖層、恢復預設、白色站名與純數字出口標籤、關閉路線後依所屬線上色，再補測站名的避讓優先順序。
  - `啟動網站.cmd` 開啟 `/?view=all`，六個圖層預設都開啟。「恢復預設圖層」會還原六個開關。放大後可看到避讓的標籤；出口原始編號仍可在彈窗查看。關閉捷運路線時，轉乘站圓點以上下半色表示兩條線。
  - 使用既有套件重跑 `python -m unittest discover -s tests -p "test_*.py" -v` 和 `node --test tests/*.test.mjs`，以瀏覽器核對標籤、各開關、配色及底圖。詳見 `TEST.md`。

- [x] 第四步補充｜批次檔開啟捷運視圖。先測正式啟動網址、看板前端快取標頭與由網址直接啟用捷運圖層。`啟動網站.cmd` 在服務就緒後開啟 `http://127.0.0.1:8000/?view=metro`；首頁和前端資源要求重新驗證快取，普通根網址仍可使用既有預設畫面。
  - 重啟 `啟動網站.cmd`，確認三種捷運圖層自動開啟及可恢復原圖層。執行全量 Python、Node 測試，逐項紀錄見 `TEST.md`。建構無新增套件。

- [x] 第四步補充｜捷運圖層可見性。先測捷運線覆於即時點位上方、「只看捷運」顯示三個捷運圖層及恢復原選擇，再補測縮放範圍保留圖層面板空間，以及車站和出口隨比例縮小。
  - 重新整理 `啟動網站.cmd` 開啟的看板，在地圖右上方選取「只看捷運」與「恢復原圖層」。這次只調整前端，已啟動的後端可直接提供新版靜態檔。重跑全量 Python、Node 和正式入口瀏覽器驗證，詳見 `TEST.md`。

- [x] 第四步補充｜捷運地圖。先測既有資料產生路線、車站與出口 GeoJSON、三個圖層的獨立開關及可見資料縮放，再補測小出口的點擊範圍。
  - `/api/mrt-map` 使用捷運站序、站間時間及出口座標，不需新增套件。車站採同站出口的平均座標，路線用相鄰站直線示意。預設顯示路線與車站，出口可在「捷運圖層」開啟；即時刷新與回放共用這份靜態資料。
  - 以 `啟動網站.cmd` 重啟看板並重載。執行 `python -m unittest discover -s tests -p "test_*.py" -v`、`node --test tests/basemap.test.mjs tests/dashboard.test.mjs`，並在瀏覽器逐一切換圖層與點選站、出口。逐項結果見 `TEST.md`。

- [x] 第四步補充｜即時公車無路線標籤。先測 `RouteID` 為 `0`、缺欄、空值時仍保留點位並顯示「公車調度中或離線」，以及一般路線與未對照代碼的現有顯示。重啟既有後端後重載看板即可使用。已重跑全量 Python、Node 測試及本機 API 到地圖標籤驗證，詳見 TEST.md。

- [x] 第四步補充｜即時點位圖標。先測 YouBike 可借 0、1、3、4 台及停用、過期庫存的配色，再測雙北公車 GPS 方位經 `/api/live` 傳遞、缺少方位時的圖標，以及白色路線字樣與公車圖層聯動。補測圖例與標籤避讓。
  - YouBike 更新站點配色與圖例。公車保留黃色，使用 GPS `Azimuth` 轉動方塊箭頭，無有效方位時顯示方塊。白色路線標籤始終保持正向，密集處由 MapLibre 避讓重疊文字。
  - 以 `python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000` 或 `啟動網站.cmd` 啟動。如已開啟舊版服務，重新啟動後端並重載頁面。建構無新增套件。執行 `python -m unittest discover -s tests -p "test_*.py" -v` 及 `node --test tests/basemap.test.mjs tests/dashboard.test.mjs`，並在瀏覽器用即時資料與固定回放檢查圖層。逐項結果見 `TEST.md`。

- [x] 第四步補充｜圖台即時點位。先測單輪資料共用、附屬公車路線名稱、依實體站位彙整路線及方向、即時 API 快取，以及三種點位獨立開關和彈窗格式。更新後重跑全量 Python 與 Node 測試。
  - 補測伺服器啟動後的第一個即時 API 回應已有首輪快取，避免新開圖台須等一個輪詢週期才出現點位。
  - 補測 MapLibre 轉成圖磚後的字串 ID。將 ID 放在可供點擊查詢的點位屬性中，用它取回原始站牌 ETA。
  - 雙擊 `啟動網站.cmd` 或執行 `python launch_website.py`。後端完成首輪採集才開放服務，之後每 45 秒更新公車 GPS、ETA 和 YouBike。站牌座標與路線對照先快取六小時，GPS 與 ETA 與既有走廊判定共用下載。
  - 地圖右上角「點位圖層」有即時公車、公車站牌和 YouBike，預設全開。點擊重疊的點位可在同一個彈窗查看各筆資料。已開啟的彈窗跟著快取更新。缺少路線名稱時顯示來源代碼，沒有 ETA 時顯示來源狀態或「暫無預估」。
  - 依原驗收流程重跑全量測試，並在 Windows Chrome 驗證即時資料、操作與輪詢。結果見 TEST.md。

- [x] 第四步補充｜獨立執行的雙北公車即時資料採集。先測兩市 GPS 和 ETA gzip、全路線採集、同站同路線同方向的最早到站秒數、未提供預估的狀態、個別來源失敗，以及 45 秒輪詢間隔。執行 `python -m unittest discover -s tests -p "test_collect_bus.py" -v`。
  - 從專案根目錄執行 `python collect_bus.py`，使用 Python 3.12，無須另外安裝套件。啟動後立即採集，每 45 秒將雙北 GPS、ETA 與來源狀態加寫到 `bus_snapshots.jsonl`，按 Ctrl+C 停止。使用 `--output 路徑` 可指定輸出位置，使用 `--once` 可只採集一輪。
  - 快照依城市分成 `vehicles` 和 `stop_etas`。GPS 保留來源車號、定位時間及經緯度。ETA 按路線、站牌與方向分組，`eta_seconds` 為最短的非負預估秒數，沒有秒數時填 `null` 並保留來源資料。獨立採集不套用看板的路線篩選。來源失敗時記錄錯誤，下一輪會再次擷取。
  - 重跑全量 Python 與 Node 測試，並以四個雙北公開端點實測，結果見 TEST.md。

- [x] Windows 看板啟動。雙擊根目錄的 `啟動網站.cmd`，由 `launch_website.py` 啟動 Uvicorn 並在就緒後開啟瀏覽器。使用 Python 3.12；首次若缺後端套件，執行 `python -m pip install fastapi==0.116.1 uvicorn==0.35.0`。網站使用期間保留命令視窗，按 Ctrl+C 停止。啟動測試及全量自動回歸已通過，實機驗收狀態見 TEST.md。捷運站點及出口圖層另一步處理。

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
- [ ] 第四步｜雙北轉乘卡關看板骨架。先建立公車及 YouBike 正規化、3 分鐘視窗、ETA、庫存與省時邊界、ASGI 快取 API、回放及前端情境測試，再新增後端與前端程式。依 VERIFY.md 的 W1–W4 驗收並重跑先前測試。
  - 補做回放滑桿只有一筆快照、即時位置，以及縮放按鈕與目前可見圖層一致的回歸測試。先執行 `node --test tests/dashboard.test.mjs` 確認新增案例失敗。
  - 區段可以只在走廊結束站填 `corridor_ids`。先測試中途未標註站、明確空陣列與尾端無標註站，確認 1.3 倍只用於已標記的卡關區段，並核對既有 5 分鐘邊界案例。
  - 臺北與新北的公車 GPS、ETA 和路線 ID 是不同發布入口。補測雙來源合併，以及任一城市 GPS 中斷時保留另一城的樣本並在來源狀態回報中斷。
  - 補測 `route_ids.json` 可擴充過濾範圍。正式公車路線仍由使用者的走廊和站序資料決定，空白模板不預填路線對照。
  - [x] 看板程式與自動測試。兩市公車來源分開更新，再合併至快取。歷史滑桿位置 0 為即時，其餘位置對應各快照。縮放按鈕依目前情境的可見資料啟用。
  - 在 Python 3.12 環境執行 `python -m pip install --index-url https://pypi.org/simple fastapi==0.116.1 uvicorn==0.35.0`。從專案根目錄執行 `python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000`，以瀏覽器開啟 `http://127.0.0.1:8000/`。全量 Python 回歸另需 `requirements-routing.txt`。
  - 全量回歸執行 `python -m unittest discover -s tests -p "test_*.py" -v` 及 `node --test tests/basemap.test.mjs tests/dashboard.test.mjs`。Windows 沙箱的非同步測試使用程序內事件迴圈，細節見 TEST.md。
  - W1 已用兩市官方快照驗證欄位及正規化。W2、W3 的正式走廊與替代路線快照，以及 W4 的正式 HTTP 入口驗收仍待執行。看板的走廊、站序、替代路線和回放檔保留空白範本。
  - 補上看板的原有底圖控制。先測三種底圖的 UI、共用模組的 HTTP 入口，以及切換底圖與主題時保留交通圖層，再接回既有地圖切換邏輯。執行 `node --test tests/basemap.test.mjs tests/dashboard.test.mjs`。
  - [x] 看板地圖左上角已接回底圖選單和 NLSC 明暗按鈕。共用切換模組放在 `frontend/basemap.mjs`，原底圖頁也沿用這個模組。執行中的 FastAPI 可直接從靜態目錄載入。已在 `http://127.0.0.1:8000/` 實測切換及即時站點保留。
  - 新北 YouBike 的市府 API 發生連線錯誤時，補測以營運方公開資料替代。驗證新北的行政區與站號、借還庫存、更新時間，以及市府 API 正常時優先使用原資料。
  - [x] 已加入新北 YouBike 營運方備援。Chrome 取得公開 JSON 後，以同一後端解析路徑驗證 1,633 個新北站點。重新啟動既有 Uvicorn 程序後才會讀取更新的 Python 程式。正式 `/api/live` 啟用備援後的連續輪詢待驗。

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
