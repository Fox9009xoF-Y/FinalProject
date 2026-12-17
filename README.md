# 雙北交通圖台與 YouBike

## 啟動圖台

在專案根目錄開兩個 PowerShell 視窗。請使用 Python 3.12 或更新版本。

1. 在第一個視窗執行 `python .\youbike_integration.py --watch`。臺北約每 60 秒、新北約每 300 秒更新一次。只抓取一次時省略 `--watch`。
2. 在第二個視窗執行 `python -m http.server 8000 --bind 127.0.0.1`，開啟 [本機圖台](http://127.0.0.1:8000/)。
3. 點選 YouBike 站點查看可借車及可還空位。瀏覽器每 60 秒讀取一次快照。擷取或來源更新時間超過 10 分鐘時，站點仍可定位，車位不作即時顯示。

兩市各自寫入 `data/youbike-runtime/<城市>/`。合併後的 `stations.geojson` 提供圖台和捷運替代查詢，`bike.csv` 提供離線轉乘矩陣。兩份輸出使用相同的站點 ID（例如 `Taipei:001`），保留前導零。即時快照及歷史資料保存在本機。

## 接上既有功能

- **路網與步行時間**：依 [ROUTING.md](ROUTING.md) 建置本機 Valhalla 路網。`build_walking_matrix.py` 可把公車站、YouBike 站及每個捷運出口的全站點有向步行秒數存入 SQLite；後端以 `/api/walking-time` 查詢。公車站及 YouBike 的 `id,lon,lat` 輸入須先有真實站點資料；YouBike 可使用 `data/youbike-runtime/bike.csv`。
- **捷運替代方案**：`mrt_module.py` 的紅級及中斷結果會讀取 `data/youbike-runtime/stations.geojson`，分別在起點與目的地直線 300 公尺內找可借車及可還車的營運站點。兩端都有新鮮資料才回傳 `available`。這是查詢當下的站點狀態，車位可能隨時間改變。
- **離線重建**：若已有兩市的 `latest.json`，可執行 `python .\youbike_integration.py --from-snapshots`。保留原擷取時間，不會把舊快照標成剛更新。
- **原擷取工具**：可繼續單獨執行 `python .\youbike_fetcher.py --city Taipei --once --output data/youbike-runtime/Taipei`。

## 原 YouBike 分支使用說明

# YouBike 即時資料抓取程式

使用縣市政府公開資料來源下載站點狀態，不需要 API 金鑰或第三方 Python 套件。程式預設抓取臺北市；目前內建臺北、新北、桃園、臺中、高雄。

## 執行方式

需要 Python 3.10 或更新版本。開啟 PowerShell，切換到這個資料夾：

```powershell
cd <你的 FinalProject 專案目錄>
```

持續抓取臺北市資料（預設每 60 秒一次）：

```powershell
python .\youbike_fetcher.py
```

抓取其他內建縣市：

```powershell
python .\youbike_fetcher.py --city NewTaipei
python .\youbike_fetcher.py --city Taoyuan
python .\youbike_fetcher.py --city Taichung
python .\youbike_fetcher.py --city Kaohsiung
```

只抓一次後結束，或自行指定抓取頻率：

```powershell
python .\youbike_fetcher.py --city Taipei --once
python .\youbike_fetcher.py --city Taipei --interval 120
```

按 `Ctrl+C` 可停止持續抓取。若 Python 指令無法使用，可改試 `py`。

## 輸出檔案

程式會在 `data` 資料夾建立或更新：

- `latest.json`：最近一次的完整原始回應、擷取時間、來源網址。
- `latest.csv`：最近一次的整理欄位，可用 Excel 開啟。
- `history_YYYYMMDD.csv`：當日每次抓取的站點歷史資料；每天自動換新檔。

CSV 欄位包含擷取時間、城市、站點代碼與名稱、行政區、地址、可借車數、電輔車數、可還空位、總車位、營運狀態、資料更新時間與座標。部分縣市來源未提供的欄位會留白。資料來源本身的更新頻率依縣市不同，抓得更頻繁不代表上游資料更新得更快。

## 官方資料來源

- [臺北市資料大平臺：YouBike2.0 即時資訊](https://data.taipei/dataset/detail?id=c6bc8aed-557d-41d5-bfb1-8da24f78f2fb)
- [新北市：YouBike2.0 即時資料](https://data.gov.tw/dataset/146969)
- [桃園市：公共自行車即時服務資料](https://data.gov.tw/dataset/28228)
- [臺中市：YouBike2.0 租借站與即時車位資料](https://data.gov.tw/dataset/136781)
- [高雄市：YouBike2.0 即時資訊](https://data.gov.tw/dataset/173477)

## 自訂資料來源

可用 `--url` 指定其他縣市的官方 JSON 或 CSV 開放資料網址，並用 `--city` 填寫輸出中的城市名稱：

```powershell
python .\youbike_fetcher.py --city Hsinchu --url "官方資料網址" --interval 300
```
