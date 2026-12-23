# 環境設定指南

需要 Python 3.10 以上、MySQL 8.0.19 以上，以及至少一個 [Apify](https://apify.com) API Token。

## 1. 安裝套件

```bash
pip install -r requirements.txt
```

## 2. 建立 .env

```bash
cp .env.example .env
```

| 變數 | 必填 | 說明 |
|---|---|---|
| `APIFY_TOKEN_1` ~ `APIFY_TOKEN_20` | 至少一個 | 設定多個時，優先使用剩餘額度最多的，用完自動換下一個 |
| `DB_HOST`、`DB_USER`、`DB_PASSWORD` | 是 | MySQL 連線資訊 |
| `DB_PORT` | 否 | 預設 `3306` |
| `DB_NAME` | 否 | 預設 `crawler` |
| `LOG_DB_NAME` | 否 | 執行紀錄的資料庫，預設 `logs`，使用相同的連線資訊；留空表示只寫入檔案 |
| `MEDIA_FOLDER_PATH` | 否 | 媒體儲存位置，預設為專案下的 `media` |
| `DISCORD_WEBHOOK_URL` | 否 | 有帳號收集失敗或部分失敗時，發送一則彙整通知 |

`.env` 請存成 UTF-8。用 PowerShell 的 `>` 產生的檔案可能是 UTF-16，會讀不到設定。

## 3. 建立資料表

```bash
mysql -u your_user -p -e "CREATE DATABASE IF NOT EXISTS crawler CHARACTER SET utf8mb4"
mysql -u your_user -p < init_unified_database.sql
mysql -u your_user -p < init_instagram_extras.sql
mysql -u your_user -p < init_logs_database.sql
```

如果 `DB_NAME` 不是 `crawler`，請一併修改 SQL 檔開頭的 `USE crawler;`。`LOG_DB_NAME` 與 `init_logs_database.sql` 也是如此。

## 4. 設定帳號清單

每日收集（`--mode daily`）會讀取 `accounts.txt`：

```bash
cp accounts.example.txt accounts.txt
```

```ini
[instagram]
nasa
natgeo

[threads]
zuck
```

平台是否啟用、每次抓取的數量，在 [config/platform_config.py](config/platform_config.py) 的 `PLATFORM_SETTINGS` 調整。Facebook 預設未啟用。

## 5. 驗證

先收集一個帳號，確認 Token、資料庫與媒體資料夾都正常（會用掉少量 Apify 額度）：

```bash
python main.py --mode single --platform instagram --username nasa --post-limit 1 --reel-limit 0 --story-limit 0
```

最後一行顯示「收集完成: 成功 1」即表示設定完成。

## 6. 排程

在 Windows 工作排程器建立每日工作，執行：

```powershell
python C:\path\to\MediaCollect\main.py --mode daily
```

不需要設定工作目錄。限時動態 24 小時後就會消失，請至少每天執行一次。

執行結果可從四個地方確認：

- Discord 通知：只在有失敗或部分失敗時發送
- 資料表 `logs.mediacollect_runs` 與 `logs.mediacollect_logs`：每次執行的狀態與完整過程，查詢範例見 [README](README.md#run-log)
- `logs/MediaCollect_YYYY-MM-DD.log`：保留 30 天，MySQL 無法連線時仍會寫入
- 資料表 `collection_history`：`error_message` 有內容就代表有資料沒抓到

## 不要上傳到 Git 的檔案

`.env`（Token 與密碼）和 `accounts.txt`（帳號清單）已列在 `.gitignore`。

## 常見問題

**出現「未設定 Apify Token」**
確認 `.env` 放在專案根目錄、檔案是 UTF-8，而且變數名稱是 `APIFY_TOKEN_1`。

**出現「缺少資料庫設定」**
依訊息列出的名稱，在 `.env` 補上對應的變數。

**只想抓貼文，不抓限時動態**
在 `PLATFORM_SETTINGS` 把 `story_limit` 設為 `0`。任何 limit 設為 `0` 都代表略過該類內容。

其他用法請看 [README](README.md)，程式架構請看 [ARCHITECTURE](ARCHITECTURE.md)。
