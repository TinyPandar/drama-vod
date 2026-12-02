package vod.usage;

import io.micrometer.core.instrument.MeterRegistry;
import jakarta.annotation.PreDestroy;
import java.sql.Timestamp;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * plan/capacity：把 {@link PlayCounter} 暂存的开播次数定时写回 vod_usage_daily.play_requests。
 *
 * <p>每个快照一个事务：先 INSERT vod_usage_flush(batch_id)（主键去重），再按租户累加；提交后才删除快照。
 * <ul>
 *   <li>提交后、删除快照前崩溃：下一轮再拿到同一快照，INSERT 撞主键 → 视为已写过，只删快照，不重复累加；</li>
 *   <li>两个 vod-api 实例同时写同一快照：后一个的 INSERT 等前一个事务结束，前一个提交则撞主键跳过，回滚则由它写；</li>
 *   <li>事务失败（MySQL 不可用等）：快照留着，下一轮重试，不丢。</li>
 * </ul>
 * 读用量（GET /api/v1/usage）最多比真实值晚一个写回周期（vod.usage.play-counter.flush-interval-ms）加一次写回耗时。
 */
@Component
public class PlayUsageFlusher {
    private static final Logger log = LoggerFactory.getLogger(PlayUsageFlusher.class);

    private final PlayCounter counter;
    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final MeterRegistry registry;
    private final long flushRetentionSeconds;

    /** flushRetentionSeconds：去重记录保留多久（远大于写回周期即可）。默认值只是开发默认。 */
    public PlayUsageFlusher(
            PlayCounter counter,
            JdbcTemplate jdbc,
            PlatformTransactionManager txManager,
            MeterRegistry registry,
            @org.springframework.beans.factory.annotation.Value(
                            "${vod.usage.play-counter.flush-retention-seconds:86400}")
                    long flushRetentionSeconds) {
        this.counter = counter;
        this.jdbc = jdbc;
        this.tx = new TransactionTemplate(txManager);
        this.registry = registry;
        this.flushRetentionSeconds = Math.max(3600, flushRetentionSeconds);
    }

    @Scheduled(
            fixedDelayString = "${vod.usage.play-counter.flush-interval-ms:10000}",
            initialDelayString = "${vod.usage.play-counter.flush-interval-ms:10000}")
    public void scheduled() {
        try {
            flushOnce();
        } catch (RuntimeException e) {
            log.warn("play usage flush failed, will retry next round: {}", e.toString());
        }
    }

    /** 写回一轮，返回本轮新写进 MySQL 的开播次数（已写过的快照不算）。 */
    public synchronized long flushOnce() {
        if (!counter.enabled()) return 0;
        long applied = 0;
        for (PlayCounter.Snapshot s : counter.snapshot()) {
            Long n = tx.execute(status -> apply(s));
            counter.ack(s);
            applied += n == null ? 0 : n;
        }
        if (applied > 0) registry.counter("vod.usage.play.flushed").increment(applied);
        jdbc.update(
                "DELETE FROM vod_usage_flush WHERE applied_at < ?",
                new Timestamp(System.currentTimeMillis() - flushRetentionSeconds * 1000L));
        return applied;
    }

    /** 在事务里：登记快照 id，累加。已登记过返回 0。 */
    long apply(PlayCounter.Snapshot s) {
        try {
            jdbc.update(
                    "INSERT INTO vod_usage_flush(batch_id, applied_at) VALUES (?, ?)",
                    s.id(),
                    new Timestamp(System.currentTimeMillis()));
        } catch (DuplicateKeyException already) {
            return 0;
        }
        long total = 0;
        for (var e : s.counts().entrySet()) {
            long n = e.getValue();
            if (n <= 0) continue;
            int updated = jdbc.update(
                    "UPDATE vod_usage_daily SET play_requests = play_requests + ? WHERE tenant_id = ? AND usage_day = ?",
                    n,
                    e.getKey(),
                    s.day());
            if (updated == 0) {
                // 同一天的行可能被并发的上传 / 转码记账刚插入：撞主键就整个事务失败，快照留到下一轮重试，不会多算
                jdbc.update(
                        "INSERT INTO vod_usage_daily(tenant_id, usage_day, play_requests) VALUES (?,?,?)",
                        e.getKey(),
                        s.day(),
                        n);
            }
            total += n;
        }
        return total;
    }

    /** 正常停机时把最后一段写回，减少依赖下一个实例接手。 */
    @PreDestroy
    void finalFlush() {
        try {
            flushOnce();
        } catch (RuntimeException e) {
            log.warn("final play usage flush failed; snapshot stays in redis for the next instance: {}", e.toString());
        }
    }
}
