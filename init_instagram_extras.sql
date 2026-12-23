-- ============================================================================
-- Instagram 補充內容：精選限時動態、被標記的貼文，以及整理 raw_data 的檢視表
-- 只新增資料表與檢視表，不會更動既有資料，可以重複執行
-- ============================================================================

USE crawler;

-- ============================================================================
-- 1. 精選限時動態 (social_highlight_stories)
-- 每列是一個精選中的一則限時動態；同一則可以出現在多個精選。
-- post_id 與 social_stories 相同，可用來找出只存在精選、每日收集沒抓到的限時動態。
-- ============================================================================
CREATE TABLE IF NOT EXISTS social_highlight_stories (
    id INT AUTO_INCREMENT PRIMARY KEY COMMENT '自增主鍵',
    platform VARCHAR(20) NOT NULL COMMENT '平台類型',
    username VARCHAR(100) NOT NULL COMMENT '收集目標',
    highlight_id VARCHAR(100) NOT NULL COMMENT '精選 ID',
    highlight_title VARCHAR(200) COMMENT '精選標題',
    post_id VARCHAR(100) NOT NULL COMMENT 'Story ID',

    -- 作者資訊
    author_id VARCHAR(100) COMMENT '作者 ID',
    author_username VARCHAR(100) COMMENT '作者名稱',
    author_display_name VARCHAR(200) COMMENT '作者顯示名稱',

    -- 媒體資訊
    media_type VARCHAR(20) COMMENT '媒體類型 (image, video)',
    video_url TEXT COMMENT '影片 URL',
    image_url TEXT COMMENT '圖片 URL',
    thumbnail_url TEXT COMMENT '縮圖 URL',

    -- 時間資訊
    create_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '爬蟲收集此資料的時間',
    created_at DATETIME COMMENT '限時動態發布時間',
    expires_at DATETIME COMMENT '精選不會過期，固定為 NULL',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新時間',

    raw_data LONGTEXT COMMENT '完整原始 JSON 資料（字串格式）',

    UNIQUE KEY unique_highlight_story (platform, highlight_id, post_id),
    INDEX idx_username (platform, username),
    INDEX idx_post (post_id),
    INDEX idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='精選限時動態表';

-- ============================================================================
-- 2. 被標記的貼文 (social_tagged_posts)
-- 其他帳號發布、標記了收集目標的貼文
-- ============================================================================
CREATE TABLE IF NOT EXISTS social_tagged_posts (
    id INT AUTO_INCREMENT PRIMARY KEY COMMENT '自增主鍵',
    platform VARCHAR(20) NOT NULL COMMENT '平台類型',
    username VARCHAR(100) NOT NULL COMMENT '被標記的帳號（收集目標）',
    post_id VARCHAR(100) NOT NULL COMMENT '貼文 ID',
    content_type VARCHAR(20) COMMENT '內容類型 (post, tweet, reel, thread)',
    
    -- 作者資訊
    author_id VARCHAR(100) COMMENT '作者 ID',
    author_username VARCHAR(100) COMMENT '作者名稱',
    author_display_name VARCHAR(200) COMMENT '作者顯示名稱',
    
    -- 內容資訊
    text TEXT COMMENT '文字內容',
    title TEXT COMMENT '標題',
    language VARCHAR(10) COMMENT '語言',
    
    -- 媒體資訊
    media_count INT DEFAULT 0 COMMENT '媒體數量',
    primary_media_type VARCHAR(20) COMMENT '主要媒體類型 (image, video)',
    primary_media_url TEXT COMMENT '主要媒體 URL',
    sub_image_url TEXT COMMENT '子圖片 URL 列表 (用逗號分隔)',
    sub_video_url TEXT COMMENT '子影片 URL 列表 (用逗號分隔)',
    sub_thumbnail_url TEXT COMMENT '子縮圖 URL 列表 (用逗號分隔)',
    
    -- 互動數據
    like_count INT DEFAULT 0 COMMENT '按讚數',
    comment_count INT DEFAULT 0 COMMENT '留言數',
    share_count INT DEFAULT 0 COMMENT '分享數',
    view_count INT DEFAULT 0 COMMENT '觀看數',
    bookmark_count INT DEFAULT 0 COMMENT '收藏數',
    
    -- 貼文屬性
    is_pinned BOOLEAN DEFAULT FALSE COMMENT '是否置頂',
    is_promoted BOOLEAN DEFAULT FALSE COMMENT '是否為廣告',
    comments_disabled BOOLEAN DEFAULT FALSE COMMENT '是否禁止留言',
    
    -- 位置資訊
    location_name VARCHAR(200) COMMENT '地點名稱',
    location_id VARCHAR(100) COMMENT '地點 ID',
    latitude DECIMAL(10, 8) COMMENT '緯度',
    longitude DECIMAL(11, 8) COMMENT '經度',
    
    -- 標籤與提及
    hashtags TEXT COMMENT '標籤列表 (用逗號分隔)',
    mentions TEXT COMMENT '提及的使用者列表 (用逗號分隔)',
    
    -- 時間資訊
    create_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '爬蟲收集此資料的時間',
    created_at DATETIME COMMENT '貼文發布時間',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新時間',
    expires_at DATETIME COMMENT '過期時間（限時動態）',
    
    -- 連結
    post_url TEXT COMMENT '貼文連結',
    
    -- 原始資料
    raw_data LONGTEXT COMMENT '完整原始 JSON 資料（字串格式），保留所有從 Apify Actor 取得的資料',
    
    -- 索引
    UNIQUE KEY unique_tagged_post (platform, username, post_id),
    INDEX idx_platform (platform),
    INDEX idx_username (username),
    INDEX idx_author (author_id),
    INDEX idx_content_type (content_type),
    INDEX idx_create_time (create_time),
    INDEX idx_created (created_at),
    INDEX idx_like_count (like_count),
    INDEX idx_view_count (view_count)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='被標記的貼文資料表';

-- ============================================================================
-- 3. 檢視表：整理 raw_data 中已經收集到的資訊
-- 早期資料的 raw_data 不是合法 JSON，會自動略過
-- ============================================================================

-- 限時動態中的標註（mention）、連結（link）與分享的貼文（post，值為 shortcode）
CREATE OR REPLACE VIEW v_social_story_stickers AS
SELECT s.platform, s.author_username, s.post_id, s.created_at, 'mention' AS kind, j.value
FROM social_stories s
JOIN JSON_TABLE(IF(JSON_VALID(s.raw_data), s.raw_data, '{}'), '$.stickers.mentions[*]'
    COLUMNS (value VARCHAR(2000) PATH '$')) j
UNION ALL
SELECT s.platform, s.author_username, s.post_id, s.created_at, 'link', j.value
FROM social_stories s
JOIN JSON_TABLE(IF(JSON_VALID(s.raw_data), s.raw_data, '{}'), '$.stickers.links[*]'
    COLUMNS (value VARCHAR(2000) PATH '$.url')) j
UNION ALL
SELECT s.platform, s.author_username, s.post_id, s.created_at, 'post', j.value
FROM social_stories s
JOIN JSON_TABLE(IF(JSON_VALID(s.raw_data), s.raw_data, '{}'), '$.stickers.posts[*]'
    COLUMNS (value VARCHAR(2000) PATH '$')) j;

-- 貼文與 Reels 中標記的人（tagged）與共同作者（coauthor）
CREATE OR REPLACE VIEW v_social_post_people AS
SELECT p.platform, p.author_username, p.post_id, p.created_at, 'tagged' AS role, j.username, j.full_name
FROM social_posts p
JOIN JSON_TABLE(IF(JSON_VALID(p.raw_data), p.raw_data, '{}'), '$.taggedUsers[*]'
    COLUMNS (username VARCHAR(100) PATH '$.username', full_name VARCHAR(200) PATH '$.full_name')) j
WHERE p.platform = 'instagram'
UNION ALL
SELECT p.platform, p.author_username, p.post_id, p.created_at, 'coauthor', j.username, j.full_name
FROM social_posts p
JOIN JSON_TABLE(IF(JSON_VALID(p.raw_data), p.raw_data, '{}'), '$.coauthorProducers[*]'
    COLUMNS (username VARCHAR(100) PATH '$.username', full_name VARCHAR(200) PATH '$.full_name')) j
WHERE p.platform = 'instagram';

-- Reels 使用的音樂
CREATE OR REPLACE VIEW v_social_post_music AS
SELECT p.platform, p.author_username, p.post_id, p.created_at, j.artist_name, j.song_name, j.is_original
FROM social_posts p
JOIN JSON_TABLE(IF(JSON_VALID(p.raw_data), p.raw_data, '{}'), '$.musicInfo'
    COLUMNS (
        artist_name VARCHAR(200) PATH '$.artist_name',
        song_name VARCHAR(300) PATH '$.song_name',
        is_original BOOLEAN PATH '$.uses_original_audio')) j
WHERE p.platform = 'instagram' AND (j.artist_name IS NOT NULL OR j.song_name IS NOT NULL);

-- 每次收集個人檔案時，最近 12 篇貼文當下的讚數與留言數；作者隱藏讚數時 like_count 為 NULL
CREATE OR REPLACE VIEW v_social_post_metric_history AS
SELECT u.platform, u.username, j.post_id, u.create_time AS measured_at,
       NULLIF(j.like_count, -1) AS like_count, j.comment_count
FROM social_users u
JOIN JSON_TABLE(IF(JSON_VALID(u.raw_data), u.raw_data, '{}'), '$.latestPosts[*]'
    COLUMNS (
        post_id VARCHAR(100) PATH '$.shortCode',
        like_count INT PATH '$.likesCount',
        comment_count INT PATH '$.commentsCount')) j
WHERE u.platform = 'instagram';
