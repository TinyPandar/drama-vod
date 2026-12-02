package vod.usage;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import javax.sql.DataSource;
import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;

/**
 * 真 MySQL 8.4 上跑 {@link PlayUsageFlushContract}，外加：两个 vod-api 实例同时写回同一个快照只算一次。
 * 默认跳过；设置 VOD_TEST_MYSQL_URL 后运行（同 vod.job.MysqlSemanticsTest），新建并删除 vod_play_usage_test 库。
 */
@EnabledIfEnvironmentVariable(named = "VOD_TEST_MYSQL_URL", matches = ".+")
class PlayUsageFlusherMysqlTest extends PlayUsageFlushContract {
    private static final String DB = "vod_play_usage_test";
    private static DataSource mysql;

    static DriverManagerDataSource ds(String database) {
        String base = System.getenv("VOD_TEST_MYSQL_URL").replaceAll("/+$", "");
        return new DriverManagerDataSource(
                base + "/" + database + "?allowPublicKeyRetrieval=true&useSSL=false",
                System.getenv().getOrDefault("VOD_TEST_MYSQL_USER", "root"),
                System.getenv().getOrDefault("VOD_TEST_MYSQL_PASSWORD", ""));
    }

    @Override
    DataSource dataSource() {
        if (mysql == null) {
            var admin = new JdbcTemplate(ds(""));
            admin.execute("DROP DATABASE IF EXISTS " + DB);
            admin.execute("CREATE DATABASE " + DB + " CHARACTER SET utf8mb4");
            mysql = ds(DB);
            Flyway.configure().dataSource(mysql).load().migrate();
        }
        return mysql;
    }

    @AfterAll
    static void drop() {
        if (mysql != null && !"1".equals(System.getenv("VOD_TEST_MYSQL_KEEP"))) {
            new JdbcTemplate(ds("")).execute("DROP DATABASE IF EXISTS " + DB);
        }
    }

    @Test
    void twoInstancesFlushingTheSameSnapshotCountOnce() throws Exception {
        var snap = new PlayCounter.Snapshot("snap:" + today + ":shared", today, Map.of(1L, 40L, 2L, 2L));
        // 两个实例各自的计数器都读到了同一个快照（Redis 版里 SCAN 会让两个实例看到同一个 snap 键）
        var a = new MemoryPlayCounter();
        var b = new MemoryPlayCounter();
        a.put(snap);
        b.put(snap);
        var fa = new PlayUsageFlusher(
                a,
                jdbc,
                new org.springframework.jdbc.datasource.DataSourceTransactionManager(ds),
                new io.micrometer.core.instrument.simple.SimpleMeterRegistry(),
                86400);
        var fb = new PlayUsageFlusher(
                b,
                jdbc,
                new org.springframework.jdbc.datasource.DataSourceTransactionManager(ds),
                new io.micrometer.core.instrument.simple.SimpleMeterRegistry(),
                86400);
        var pool = Executors.newFixedThreadPool(2);
        var go = new CountDownLatch(1);
        try {
            List<Future<Long>> results = new ArrayList<>();
            results.add(pool.submit(() -> {
                go.await(5, TimeUnit.SECONDS);
                return fa.flushOnce();
            }));
            results.add(pool.submit(() -> {
                go.await(5, TimeUnit.SECONDS);
                return fb.flushOnce();
            }));
            go.countDown();
            long applied = 0;
            for (var f : results) applied += f.get(30, TimeUnit.SECONDS);
            assertEquals(42, applied, "两个实例合计只写进一次");
        } finally {
            pool.shutdownNow();
        }
        assertEquals(40, plays(1, today));
        assertEquals(2, plays(2, today));
        assertEquals(0, a.snaps.size() + b.snaps.size(), "两边都确认删除了快照");
    }
}
