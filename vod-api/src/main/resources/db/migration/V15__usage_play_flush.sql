-- plan/capacity：开播用量写回去重。每个 Redis 快照写回一次，batch_id = 快照键（全局唯一）。
-- 和 vod_usage_daily 的累加在同一个事务里；保留 vod.usage.play-counter.flush-retention-seconds 后删除。
CREATE TABLE vod_usage_flush (
  batch_id   VARCHAR(128) NOT NULL PRIMARY KEY,
  applied_at TIMESTAMP NOT NULL,
  KEY idx_usage_flush_applied (applied_at)
);
