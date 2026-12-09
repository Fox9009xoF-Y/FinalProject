# YouBike 即時資料抓取程式

使用縣市政府公開資料來源下載站點狀態，不需要 API 金鑰或第三方 Python 套件。程式預設抓取臺北市；目前內建臺北、新北、桃園、臺中、高雄。

## 執行方式

需要 Python 3.9 或更新版本。開啟 PowerShell，切換到這個資料夾：

```powershell
cd C:\Users\wchen\OneDrive\Desktop\youbike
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
