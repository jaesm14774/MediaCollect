-- ============================================================================
-- MediaCollect 執行紀錄 - 資料庫初始化腳本
-- 放在獨立的 logs 資料庫，可與其他專案共用；資料表以 mediacollect_ 開頭
-- ============================================================================

CREATE DATABASE IF NOT EXISTS logs CHARACTER SET utf8mb4;

USE logs;

-- ============================================================================
-- 1. 執行紀錄 (mediacollect_runs)
-- 每次啟動程式一列：開始時寫入 running，結束時更新為最終狀態
-- ============================================================================
CREATE TABLE IF NOT EXISTS mediacollect_runs (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '執行編號',
    entrypoint VARCHAR(50) NOT NULL COMMENT '執行的程式 (main.py, batch_time_collector.py)',
    mode VARCHAR(20) NOT NULL COMMENT '執行模式 (daily, batch, all, single, hashtag, time_split)',
    arguments JSON COMMENT '命令列參數',
    status VARCHAR(20) NOT NULL DEFAULT 'running'
        COMMENT 'running=執行中, success=成功, partial=部分失敗, failed=失敗, crashed=未預期的例外, interrupted=手動中斷, lost=程式被強制結束',
    error_message TEXT COMMENT '整次執行失敗的原因；個別帳號的錯誤請查 mediacollect_logs',

    success_count INT NOT NULL DEFAULT 0 COMMENT '成功的目標數',
    partial_count INT NOT NULL DEFAULT 0 COMMENT '部分失敗的目標數',
    failed_count INT NOT NULL DEFAULT 0 COMMENT '失敗的目標數',
    post_count INT NOT NULL DEFAULT 0 COMMENT '收集的貼文數',
    story_count INT NOT NULL DEFAULT 0 COMMENT '收集的限時動態數',

    host VARCHAR(100) COMMENT '執行的電腦',
    pid INT COMMENT '主進程 ID',
    started_at DATETIME(3) NOT NULL COMMENT '開始時間（本地時間）',
    last_seen_at DATETIME(3) NOT NULL COMMENT '心跳時間；執行中每 30 秒更新',
    finished_at DATETIME(3) COMMENT '結束時間；NULL 表示執行中或被強制結束',

    INDEX idx_started (started_at),
    INDEX idx_status (status, last_seen_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='MediaCollect 每次執行的紀錄';

-- ============================================================================
-- 2. 執行過程 (mediacollect_logs)
-- 每一行程式日誌一列；不設外鍵，避免寫入日誌時鎖住 mediacollect_runs
-- ============================================================================
CREATE TABLE IF NOT EXISTS mediacollect_logs (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY COMMENT '自增主鍵',
    run_id BIGINT UNSIGNED NOT NULL COMMENT '對應 mediacollect_runs.id',
    logged_at DATETIME(3) NOT NULL COMMENT '發生時間（本地時間）',
    level VARCHAR(10) NOT NULL COMMENT '等級 (DEBUG, INFO, WARNING, ERROR, CRITICAL)',
    component VARCHAR(50) NOT NULL COMMENT '產生日誌的元件 (Apify, Collector, Database...)',
    platform VARCHAR(20) COMMENT '當時正在收集的平台',
    target VARCHAR(200) COMMENT '當時正在收集的使用者或 hashtag',
    message TEXT NOT NULL COMMENT '訊息',
    traceback MEDIUMTEXT COMMENT '例外的完整堆疊',
    source VARCHAR(150) COMMENT '程式位置 (檔名:行號 函式)',
    process_id INT COMMENT '進程 ID',
    thread_name VARCHAR(50) COMMENT '執行緒名稱',

    INDEX idx_run (run_id, id),
    INDEX idx_level (level, logged_at),
    INDEX idx_target (target, logged_at),
    INDEX idx_logged (logged_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='MediaCollect 逐行執行日誌';
