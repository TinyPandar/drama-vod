-- rec-service 自己的 schema（MySQL 里 schema 和 database 是同一个东西）。
-- 只建 rec_* 表，绝不碰 vod / Core 的业务表。本文件由应用启动时的迁移器执行，
-- 因此每句都必须幂等（IF NOT EXISTS），可以反复跑。建库和授权在 sql/initdb/ 里，
-- 由 MySQL 容器的 initdb 以 root 身份执行。
CREATE TABLE IF NOT EXISTS rec_drama_doc (
  drama_id           BIGINT PRIMARY KEY,
  title              VARCHAR(200) NOT NULL DEFAULT '',
  cover_key          VARCHAR(512) NULL,
  status             VARCHAR(16) NOT NULL DEFAULT 'ONLINE',
  total_episodes     INT NOT NULL DEFAULT 0,
  -- tags / is_paid / free_episode_count 是 Demo 汇总后推过来的投影字段，
  -- 不是 drama 表上的列；缺失时按空列表 / false / 0 处理。
  tags               JSON NULL,
  is_paid            TINYINT NOT NULL DEFAULT 0,
  free_episode_count INT NOT NULL DEFAULT 0,
  published_at       DATETIME NULL,
  source_updated_at  DATETIME NULL,
  doc_updated_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_status_published (status, published_at),
  KEY idx_status_drama (status, drama_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 行为事件：事实来源。event_id 是幂等键，Redis 只是缓存，可以随时从这里重建。
CREATE TABLE IF NOT EXISTS rec_behavior_event (
  event_id     VARCHAR(128) PRIMARY KEY,
  event_type   VARCHAR(32) NOT NULL,
  user_id      BIGINT NULL,
  drama_id     BIGINT NULL,
  episode_id   BIGINT NULL,
  episode_no   INT NULL,
  scene        VARCHAR(32) NULL,
  client_ts    DATETIME NULL,
  received_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  props        JSON NULL,
  KEY idx_user_drama (user_id, drama_id),
  KEY idx_type_time (event_type, received_at),
  KEY idx_drama_time (drama_id, received_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 每日统计：离线任务的中间结果。
CREATE TABLE IF NOT EXISTS rec_daily_stat (
  stat_date   DATE NOT NULL,
  drama_id    BIGINT NOT NULL,
  impressions BIGINT NOT NULL DEFAULT 0,
  clicks      BIGINT NOT NULL DEFAULT 0,
  play_starts BIGINT NOT NULL DEFAULT 0,
  completes   BIGINT NOT NULL DEFAULT 0,
  next_eps    BIGINT NOT NULL DEFAULT 0,
  unlocks     BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (stat_date, drama_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 热度快照：Redis 的 rec:heat 是主读，这张表是 Redis 不可用时的兜底。
CREATE TABLE IF NOT EXISTS rec_heat (
  drama_id   BIGINT PRIMARY KEY,
  heat       DOUBLE NOT NULL DEFAULT 0,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 剧-剧共现（简化 Swing）。Redis 的 rec:i2i:{drama} 是主读，这张表是兜底。
CREATE TABLE IF NOT EXISTS rec_i2i (
  drama_id         BIGINT NOT NULL,
  related_drama_id BIGINT NOT NULL,
  score            DOUBLE NOT NULL DEFAULT 0,
  co_users         INT NOT NULL DEFAULT 0,
  updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (drama_id, related_drama_id),
  KEY idx_drama_score (drama_id, score)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 用户画像快照：标签偏好和观看进度。真正的明细仍在 rec_behavior_event 里。
CREATE TABLE IF NOT EXISTS rec_user_profile (
  user_id          BIGINT PRIMARY KEY,
  top_tags         JSON NULL,
  started_dramas   INT NOT NULL DEFAULT 0,
  completed_dramas INT NOT NULL DEFAULT 0,
  last_active_at   DATETIME NULL,
  updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS rec_meta (
  k VARCHAR(64) PRIMARY KEY,
  v VARCHAR(255) NOT NULL DEFAULT ''
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT INTO rec_meta (k, v) VALUES ('schema_version', '1') ON DUPLICATE KEY UPDATE v = '1';
