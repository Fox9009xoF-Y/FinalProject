# 雙北轉乘服務網站

在地圖上選擇起點與終點，比較步行、公車、捷運和 YouBike 組成的行程。選定路線後，可沿途查看下車倒數、捷運出口和下一段步行時間，抵達轉乘點時再確認下一步。

## 在本機啟動

使用 Windows PowerShell，在專案根目錄執行以下指令。建議使用 Python 3.12 和支援 WebGL 的瀏覽器。底圖與即時交通資料需要網路連線。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install fastapi==0.116.1 uvicorn==0.35.0 opencc-python-reimplemented==0.1.7
python .\launch_website.py
```

啟動後會自動開啟 [雙北轉乘服務網站](http://127.0.0.1:8000/)。使用期間請保留終端機視窗，按 `Ctrl+C` 停止服務。下次啟動只需重新啟用虛擬環境並執行最後一行。

網站由 FastAPI 同時提供前端與交通 API。直接開啟根目錄的 `index.html` 只能使用獨立圖台。完整網站會自行更新公車與 YouBike 資料，無須另外啟動抓取器。

## 第一次查路線

起終點可輸入簡體或繁體、全形或半形，例如「北车」、「捷運台北101站」、「信义区市府路４５」。一般搜尋查無結果時，系統會嘗試比對差一個字的名稱，並在選單標示「相近名稱」。請確認地點後再選取。門牌號碼不會自動更正。既有地點資料庫無需重建。

1. 等地圖載入，在「最快路線」按 **在地圖選起點**，再點地圖上的出發位置。按 **在地圖選終點**，點選目的地。
2. 按 **搜尋**。方案會陸續出現，點選各方案可對照地圖走向、預估時間和轉乘順序。搜尋期間若出現更快的方案，畫面會提示並保留目前選擇。
3. 按 **選擇該路線** 開始導航。每到一個提示地點，按 **我到了，下一步** 推進行程。若出現新方案，可選擇續走原路線或接受重新推薦。
4. 按 **清除** 結束本次行程，重新選點。

也可以直接在地圖上點選公車、站牌或 YouBike 站，查看路線、到站預估或可借車數與可還空位。按 **只看捷運** 可集中查看捷運路線、車站、出口與列車。底圖可切換 OpenFreeMap 深色向量圖、國土測繪中心通用電子地圖（EMAP）與正射影像（PHOTO2）。

### 地點庫與政府門牌

啟動網站前，請在專案根目錄選擇符合目前狀態的操作。使用 Python 3.12 即可，還原時不必連網。

| 目前狀態 | 操作 |
| --- | --- |
| 尚無 `data/places.sqlite3` | 執行 `python places_archive.py`，還原時會自動補入門牌。 |
| 使用原始 3,120,740 筆分卷還原的資料庫 | 先關閉網站，執行一次 `python places_archive.py --upgrade`。 |
| 已升級或有自行修改的資料庫 | 不要重複升級。工具會拒絕與原始 SHA-256 不同的檔案。 |

本版將 12,709 筆門牌附加至原庫，保留舊地點 ID、別名及座標。來源為臺北市政府民政局的[臺北市門牌位置數值資料](https://data.gov.tw/dataset/155472)與新北市政府民政局的[新北市門牌位置數值資料](https://data.gov.tw/dataset/168887)，兩者均採[政府資料開放授權條款第 1 版](https://data.gov.tw/licenses)。門牌補充檔依行政區與路段巷弄整併樓層、排除既有地址並轉換為 WGS84 經緯度，非政府原始檔。門牌點不保證是建築物的出入口。

若要重建補充檔，另備原始未升級地點庫，執行 `python -m pip install pyproj==3.7.2`，下載兩市原始 CSV 後執行 `python build_doors.py taipei.csv new_taipei.csv --base 原始地點庫.sqlite3`。指令會寫入 `data/places-archive/doors.json.gz` 並更新分卷清單。各版 CSV 的 SHA-256 與計數記錄於 `manifest.json`，來源更新後數量可能改變。

### 近期搜尋與快取

點選空白起點或終點可看到最近選過的 8 個地點，支援滑鼠、觸控與方向鍵加 Enter。兩欄共用紀錄，重選會移到最上方。紀錄只存於目前網站的瀏覽器本機儲存區，包含地點名稱、地址與座標。若瀏覽器禁止儲存，紀錄僅保留在目前頁面。使用共用裝置時，可按「清除近期紀錄」移除紀錄與當頁查詢快取。原本的「清除」只清除行程與選點。

同一頁最多保留 32 組查詢結果，每組 30 秒。命中時直接顯示，不必再等 300 毫秒或發出請求。FastAPI 各執行程序使用最多 256 組的記憶體快取，每 5 分鐘切換一個有效時段。關鍵字、參考座標、筆數上限及資料檔版本都會影響快取。若剛換資料庫，重新整理頁面可略過瀏覽器內尚未到期的結果。

在已還原地點庫並安裝測試相依套件的環境執行 `python benchmark_place_search.py` 可量測 24 組關鍵字。加上 `--bulk` 會從實庫增加名稱及門牌樣本，共執行 1,024 次查詢。測量使用本機 FastAPI TestClient，包含回應序列化，不含外部網路及前端輸入等待。

### 搜尋排序與分店

在起終點輸入「信義區星巴克」或「星巴克信義區」即可查該區的店家。也可以輸入「星巴克許昌」，從選單確認分店名稱。排序會考慮文字吻合程度、地點類型和直線距離。起點以地圖中心為參考，終點優先參考已選起點。查詢 API 仍為 `GET /api/places/search`，結果保留原始 `name`，另提供 `district` 和 `branch`，未知時為 `null`。

同名、同區、同門牌且相距 40 公尺內的結果會合併。不同分店名、樓層、門牌與站牌 ID 會保留。沒有完整門牌時，合併要求座標一致。沒有分店標籤的店家會顯示地址，沒有地址時顯示行政區與座標。

隨附的 `data/places.details.sqlite3` 取自同版 [OpenStreetMap](https://www.openstreetmap.org/copyright) 行政區界線及門市標籤（© OpenStreetMap contributors，ODbL 1.0）。原地點庫不必重建。缺檔或版本不符時，仍能依既有地址判斷行政區。若需重建補充表，在原 PBF 建庫環境安裝 `pyproj==3.7.2`，執行 `python build_place_details.py`。

### 地點別名

輸入 `Taipei Fine Arts Museum` 可找到臺北市立美術館。別名支援完整比對與兩字以上的前綴比對，選取時使用地點庫的原名與座標。資料來自 [OpenStreetMap 貢獻者](https://www.openstreetmap.org/copyright)（ODbL 1.0）與既有站點，排除 `old_name` 與其變體。

已附 `data/places.aliases.sqlite3`。伺服器以唯讀方式載入同版本的別名表。缺檔或版本不符時仍可使用原搜尋。只有重新產生別名時才需要在原建庫環境安裝 `osmium==4.4.0`，備妥與地點庫相同的 `data/taiwan-latest.osm.pbf`，在根目錄執行 `python build_place_aliases.py`。腳本先核對 PBF 雜湊，完成檢查後替換別名檔。

## 即時資料與估算限制

| 資訊 | 如何解讀 |
| --- | --- |
| 公車與 YouBike | 後端每 45 秒嘗試更新一次。上游資料可能延遲，請留意頁面顯示的更新時間與錯誤訊息。借還車數量可能在抵達前改變。 |
| 捷運列車 | 設定歐噴權杖後，後端每 30 秒查詢到站資訊，依車次與行進路徑推估位置。資料不足時可由班表備援。地圖箭頭代表推估位置。 |
| 步行與騎乘 | 本機路網或矩陣缺漏時，部分路段會使用估算值。請依現場出入口、道路通行狀況與號誌調整行程。 |

## 選配服務

基本啟動可略過以下設定。若要在啟動時輸入歐噴權杖並檢查本機路網，請在已安裝相依套件的 PowerShell 環境執行：

```powershell
.\啟動網站.cmd
```

- **歐噴即時到站**　啟動器會沿用環境變數 `OPENFUN_API_TOKEN`。未設定時可隱藏輸入本次使用的權杖，或直接按 Enter 略過。請勿將權杖寫入版本庫。
- **Valhalla 路網**　首次使用請依 [路網與時間矩陣建置指南](ROUTING.md) 準備圖資、建立 Docker 容器與步行矩陣。啟動器會嘗試開啟 Docker Desktop 並啟動既有的 `taipei-valhalla` 容器。預設服務位址為 `http://127.0.0.1:8002`，最多等待 60 秒，逾時後網站會先以估算模式啟動。

## 開發與資料工具

- [前端](frontend/) 使用 MapLibre GL JS 與 Turf 繪製圖層、顯示路線與導航提示。[後端](backend/) 負責交通資料快取、行程搜尋與途中重算。啟動後可查閱 [FastAPI 互動文件](http://127.0.0.1:8000/docs)。
- [捷運模組說明](MRT.md) 涵蓋出口選擇、站間時間與末班車風險判定。
- 若只想收集雙北 YouBike 資料，執行 `python .\youbike_integration.py --watch`。合併的站點圖層 `stations.geojson` 與矩陣輸入檔 `bike.csv` 位於 `data/youbike-runtime/`。資料來自 [臺北市](https://data.taipei/dataset/detail?id=c6bc8aed-557d-41d5-bfb1-8da24f78f2fb) 與 [新北市](https://data.gov.tw/dataset/146969) 開放資料。

### 執行測試

完整測試另需 Node.js、HTTPX 與路網工具套件。在已啟用的虛擬環境執行：

```powershell
python -m pip install httpx -r requirements-routing.txt
python -m unittest discover -s tests -p "test_*.py"
node --test tests/*.test.mjs
```

[驗收清單](VERIFY.md) 包含實機與固定資料驗證。各次測試結果及未驗證項目請見 [測試紀錄](TEST.md)。
