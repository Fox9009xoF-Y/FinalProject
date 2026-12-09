# 驗收紀錄

## 執行環境

- Python 3.14.7
- 作業系統：Windows
- 日期：2026-12-10（Asia/Taipei）

## TDD 與自動測試

- 紅燈：新增測試後、尚未加入 `youbike_fetcher.py` 時執行 `python -m unittest -v`，以 `ModuleNotFoundError: No module named 'youbike_fetcher'` 失敗，確認測試依賴實作。
- 綠燈：加入程式後執行 `python -m unittest -v`，5 項測試全部通過。
- 測試涵蓋 JSON `retVal` 包裝、以站點代碼為鍵的 JSON、空資料拒絕、臺北欄位正規化及 CSV 下載解析。

## 實際連線

- 執行 `python .\youbike_fetcher.py --once` 成功，時間 `2026-12-10T01:28:40+08:00`，取得 1,829 個臺北站點。
- `latest.json`、`latest.csv`、`history_20261210.csv` 寫入 `data/`；`git status --short --ignored data` 顯示 `!! data/`，確認資料輸出已忽略，不會提交。
- 臺北來源已實際連線驗證；其他內建縣市來源本次未逐一連線驗證。

## 提交前檢查

- `git diff --check`：通過，無空白錯誤。
- 遠端分支提交核對通過：本機與 `origin/Youbike` 均為 `19d579e5cd6a6eeda721a4d45eb4449537534f3d`。
- 推送包含 TDD 測試提交 `6098f6c` 與程式提交 `19d579e`；`data/` 未納入提交。
