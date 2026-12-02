package vod.usage;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import java.sql.Timestamp;
import java.time.LocalDate;
import java.util.Map;
import javax.sql.DataSource;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;

/**
 * 开播用量暂存 + 写回的语义（plan/capacity）。H2（{@link PlayUsageFlusherH2Test}）和真 MySQL（{@link PlayUsageFlusherMysqlTest}）跑同一组用例。
 */
abstract class PlayUsageFlushContract {
    protected JdbcTemplate jdbc;
    protected DataSource ds;
    protected MemoryPlayCounter counter;
    protected UsageService usage;
    protected PlayUsageFlusher flusher;
    protected final String today = LocalDate.now().toString();

    abstract DataSource dataSource();

    @BeforeEach
    void setUp() {
        ds = dataSource();
        jdbc = new JdbcTemplate(ds);
        jdbc.update("DELETE FROM vod_usage_flush");
        jdbc.update("DELETE FROM vod_usage_daily");
        counter = new MemoryPlayCounter();
        usage = new UsageService(jdbc, 0);
        usage.setPlayCounter(counter);
        flusher = newFlusher();
    }

    PlayUsageFlusher newFlusher() {
        return new PlayUsageFlusher(
                counter, jdbc, new DataSourceTransactionManager(ds), new SimpleMeterRegistry(), 86400);
    }

    long plays(long tenant, String day) {
        var rows = jdbc.queryForList(
                "SELECT play_requests FROM vod_usage_daily WHERE tenant_id = ? AND usage_day = ?",
                Long.class,
                tenant,
                day);
        return rows.isEmpty() ? 0 : rows.get(0);
    }

    @Test
    void playsAreBufferedAndWrittenBackOnFlush() {
        for (int i = 0; i < 5; i++) usage.addPlay(1);
        for (int i = 0; i < 2; i++) usage.addPlay(2);
        assertEquals(0, plays(1, today), "开播时不写库");
        assertEquals(7, flusher.flushOnce());
        assertEquals(5, plays(1, today));
        assertEquals(2, plays(2, today));
        assertEquals(0, flusher.flushOnce(), "没有新增量时什么都不写");
        assertEquals(5, plays(1, today));
        assertTrue(counter.snaps.isEmpty(), "写回后快照删除");
    }

    @Test
    void flushAddsToExistingUsageRow() {
        usage.addUpload(1, 100); // 上传先建了当天的行
        usage.addPlay(1);
        usage.addPlay(1);
        flusher.flushOnce();
        assertEquals(2, plays(1, today));
        assertEquals(
                100L, jdbc.queryForObject("SELECT storage_bytes FROM vod_usage_daily WHERE tenant_id = 1", Long.class));
        assertEquals(1, usage.today(1).get("transcode_jobs"));
    }

    @Test
    void crashAfterCommitBeforeAckDoesNotCountTwice() {
        for (int i = 0; i < 3; i++) usage.addPlay(1);
        counter.failAcks = 1;
        assertThrows(IllegalStateException.class, flusher::flushOnce);
        assertEquals(3, plays(1, today), "已提交");
        assertEquals(1, counter.snaps.size(), "快照没删掉，下一轮会再拿到");
        usage.addPlay(1);
        assertEquals(1, flusher.flushOnce(), "旧快照撞主键跳过，只写新的 1 次");
        assertEquals(4, plays(1, today));
        assertTrue(counter.snaps.isEmpty());
    }

    @Test
    void failedTransactionKeepsSnapshotAndRegistersNothing() {
        // day 超过 CHAR(10)：写 vod_usage_daily 失败，整个事务回滚
        counter.put(new PlayCounter.Snapshot("snap:bad", "2026-11-24-too-long", Map.of(1L, 9L)));
        assertThrows(RuntimeException.class, flusher::flushOnce);
        assertEquals(1, counter.snaps.size(), "快照留着，下一轮重试");
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM vod_usage_flush", Integer.class), "去重记录随事务回滚");
    }

    @Test
    void unavailableCounterFallsBackToDirectWrite() {
        counter.available = false;
        usage.addPlay(1);
        usage.addPlay(1);
        assertEquals(2, plays(1, today), "暂存不可用时照旧直接写库，计数不丢");
        counter.available = true;
        usage.addPlay(1);
        flusher.flushOnce();
        assertEquals(3, plays(1, today));
    }

    @Test
    void noCounterMeansDirectWriteAsBefore() {
        var plain = new UsageService(jdbc, 0);
        plain.addPlay(1);
        assertEquals(1, plays(1, today));
    }

    @Test
    void oldFlushRecordsArePruned() {
        jdbc.update(
                "INSERT INTO vod_usage_flush(batch_id, applied_at) VALUES (?, ?)",
                "old",
                new Timestamp(System.currentTimeMillis() - 2 * 86400_000L));
        jdbc.update(
                "INSERT INTO vod_usage_flush(batch_id, applied_at) VALUES (?, ?)",
                "recent",
                new Timestamp(System.currentTimeMillis() - 60_000L));
        flusher.flushOnce();
        assertEquals(
                1,
                jdbc.queryForObject(
                        "SELECT COUNT(*) FROM vod_usage_flush WHERE batch_id IN ('old','recent')", Integer.class));
    }
}
