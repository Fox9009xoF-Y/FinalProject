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
