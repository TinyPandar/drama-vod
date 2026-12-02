package vod.usage;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.lettuce.core.RedisClient;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

/**
 * 真 Redis 上验证 {@link RedisPlayCounter}：RENAME 快照与并发 HINCRBY 之间不丢不重。
 * 默认跳过；设置 VOD_TEST_REDIS_URL 后运行。用例会清空 vod:usage:play:* 键，请指向专用的库号，
 * 例如 redis://127.0.0.1:16379/15（Compose 里的 vod-api 用 0 号库）。
 */
@EnabledIfEnvironmentVariable(named = "VOD_TEST_REDIS_URL", matches = ".+")
class RedisPlayCounterTest {
    private static final String URL = System.getenv("VOD_TEST_REDIS_URL");
    private RedisPlayCounter counter;

    private static void clear() {
        var client = RedisClient.create(URL);
        try (var conn = client.connect()) {
            var keys = conn.sync().keys("vod:usage:play:*");
            if (!keys.isEmpty()) conn.sync().del(keys.toArray(new String[0]));
        } finally {
            client.shutdown();
        }
    }

    @BeforeEach
    void setUp() {
        clear();
        counter = new RedisPlayCounter(new SimpleMeterRegistry(), true, URL, 1000);
    }

    @AfterEach
    void tearDown() {
        counter.shutdown();
        clear();
    }

    static long sum(List<PlayCounter.Snapshot> snaps, long tenant) {
        return snaps.stream()
                .mapToLong(s -> s.counts().getOrDefault(tenant, 0L))
                .sum();
    }

    @Test
    void snapshotAndAck() {
        assertTrue(counter.enabled());
        for (int i = 0; i < 3; i++) assertTrue(counter.increment(7, "2026-11-24"));
        counter.increment(8, "2026-11-23");
        var snaps = counter.snapshot();
        assertEquals(2, snaps.size());
        assertEquals(3, sum(snaps, 7));
        assertEquals(1, sum(snaps, 8));
        assertEquals(2, counter.snapshot().size(), "没 ack 的快照下一轮还在");
        snaps.forEach(counter::ack);
        assertTrue(counter.snapshot().isEmpty());
    }

    @Test
    void concurrentIncrementsDuringSnapshotsAreNeitherLostNorDuplicated() throws Exception {
        int threads = 8, perThread = 2000;
        var pool = Executors.newFixedThreadPool(threads);
        var running = new AtomicBoolean(true);
        List<Future<Integer>> fs = new ArrayList<>();
        for (int t = 0; t < threads; t++) {
            fs.add(pool.submit(() -> {
                int ok = 0;
                for (int i = 0; i < perThread; i++) if (counter.increment(1, "2026-11-24")) ok++;
                return ok;
            }));
        }
        long seen = 0;
        var snapper = new RedisPlayCounter(new SimpleMeterRegistry(), true, URL, 1000); // 另一个「实例」
        try {
            while (running.get()) {
                for (var s : snapper.snapshot()) {
                    seen += s.counts().getOrDefault(1L, 0L);
                    snapper.ack(s);
                }
                running.set(fs.stream().anyMatch(f -> !f.isDone()));
            }
            for (var s : snapper.snapshot()) {
                seen += s.counts().getOrDefault(1L, 0L);
                snapper.ack(s);
            }
            int ok = 0;
            for (var f : fs) ok += f.get(30, TimeUnit.SECONDS);
            assertEquals(threads * perThread, ok, "Redis 正常时每次都记进 Redis");
            assertEquals(ok, seen, "快照合计 = 累加次数");
        } finally {
            snapper.shutdown();
            pool.shutdownNow();
        }
    }

    @Test
    void unreachableRedisMakesIncrementReturnFalse() {
        var dead = new RedisPlayCounter(new SimpleMeterRegistry(), true, "redis://127.0.0.1:1/0", 100);
        try {
            assertFalse(dead.increment(1, "2026-11-24"), "连不上时调用方改为直接写库");
        } finally {
            dead.shutdown();
        }
    }
}
