package vod.usage;

import io.lettuce.core.KeyScanCursor;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisCommandExecutionException;
import io.lettuce.core.ScanArgs;
import io.lettuce.core.ScanCursor;
import io.lettuce.core.api.StatefulRedisConnection;
import io.lettuce.core.api.sync.RedisCommands;
import io.micrometer.core.instrument.MeterRegistry;
import jakarta.annotation.PreDestroy;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/**
 * Redis 版 {@link PlayCounter}。键：
 * <ul>
 *   <li>累加中：{@code vod:usage:play:live:{day}}，hash，field = 租户 id，HINCRBY；</li>
 *   <li>快照：{@code vod:usage:play:snap:{day}:{uuid}}，由 RENAME 得到（原子：RENAME 之后的 HINCRBY 落进新的 live 键）。</li>
 * </ul>
 * 多个 vod-api 实例共用同一组键：谁 RENAME 成功谁产生快照；快照可能被多个实例同时读到，写回靠快照 id 去重。
 * Redis 出错时 {@link #increment} 返回 false（调用方直接写库），5 秒内不再尝试。快照不设过期：没写回之前不能丢。
 * 已知边界：Redis 自身重启且没开持久化时，还没写回的计数会丢（最多一个写回周期）。
 */
@Component
public class RedisPlayCounter implements PlayCounter {
    private static final Logger log = LoggerFactory.getLogger(RedisPlayCounter.class);
    static final String LIVE = "vod:usage:play:live:";
    static final String SNAP = "vod:usage:play:snap:";

    private final String redisUrl;
    private final boolean enabled;
    private final long timeoutMs;
    private final MeterRegistry registry;
    private volatile RedisClient client;
    private volatile StatefulRedisConnection<String, String> connection;
    private volatile long retryAt;
    private volatile long lastWarnAt;

    /** 默认值只是开发默认，不是基准或承诺。 */
    public RedisPlayCounter(
            MeterRegistry registry,
            @Value("${vod.usage.play-counter.enabled:true}") boolean enabled,
            @Value("${vod.usage.play-counter.redis-url:}") String redisUrl,
            @Value("${vod.usage.play-counter.redis-timeout-ms:200}") long timeoutMs) {
        this.registry = registry;
        this.redisUrl = redisUrl == null ? "" : redisUrl.trim();
        this.enabled = enabled && !this.redisUrl.isEmpty();
        this.timeoutMs = Math.max(10, timeoutMs);
        if (enabled && this.redisUrl.isEmpty()) {
            log.info("play usage counter has no redis url: play_requests is written to MySQL on every playback");
        }
    }

    @Override
    public boolean enabled() {
        return enabled;
    }

    @Override
    public boolean increment(long tenantId, String day) {
        if (!enabled || System.currentTimeMillis() < retryAt) return false;
        try {
            commands().hincrby(LIVE + day, Long.toString(tenantId), 1);
            return true;
        } catch (RuntimeException e) {
            failed(e);
            registry.counter("vod.usage.play.fallback").increment();
            return false;
        }
    }

    @Override
    public List<Snapshot> snapshot() {
        if (!enabled) return List.of();
        RedisCommands<String, String> redis = commands();
        for (String live : scan(redis, LIVE + "*")) {
            String day = live.substring(LIVE.length());
            try {
                redis.rename(live, SNAP + day + ":" + UUID.randomUUID());
            } catch (RedisCommandExecutionException e) {
                // ERR no such key：别的实例刚 RENAME 走了，没关系
            }
        }
        List<Snapshot> out = new ArrayList<>();
        for (String key : scan(redis, SNAP + "*")) {
            String rest = key.substring(SNAP.length());
            int colon = rest.indexOf(':');
            if (colon <= 0) continue;
            Map<Long, Long> counts = new LinkedHashMap<>();
            for (var e : redis.hgetall(key).entrySet()) {
                try {
                    counts.put(Long.parseLong(e.getKey()), Long.parseLong(e.getValue()));
                } catch (NumberFormatException ignored) {
                    // 不是本程序写的字段，跳过
                }
            }
            out.add(new Snapshot(key, rest.substring(0, colon), counts));
        }
        return out;
    }

    @Override
    public void ack(Snapshot snapshot) {
        commands().del(snapshot.id());
    }

    private static List<String> scan(RedisCommands<String, String> redis, String pattern) {
        List<String> keys = new ArrayList<>();
        ScanCursor cursor = ScanCursor.INITIAL;
        do {
            KeyScanCursor<String> page =
                    redis.scan(cursor, ScanArgs.Builder.matches(pattern).limit(200));
            keys.addAll(page.getKeys());
            cursor = page;
        } while (!cursor.isFinished());
        return keys;
    }

    private void failed(RuntimeException e) {
        long now = System.currentTimeMillis();
        retryAt = now + 5000;
        closeQuietly();
        if (now - lastWarnAt > 60_000) {
            lastWarnAt = now;
            log.warn(
                    "redis play counter unavailable, writing play_requests to MySQL directly: {}",
                    e.getClass().getSimpleName());
        }
    }

    private synchronized RedisCommands<String, String> commands() {
        if (connection == null || !connection.isOpen()) {
            if (client == null) {
                client = RedisClient.create(redisUrl);
                client.setDefaultTimeout(Duration.ofMillis(timeoutMs));
            }
            connection = client.connect();
            connection.setTimeout(Duration.ofMillis(timeoutMs));
        }
        return connection.sync();
    }

    private synchronized void closeQuietly() {
        try {
            if (connection != null) connection.close();
        } catch (RuntimeException ignored) {
            // 连接本来就坏了
        }
        connection = null;
    }

    @PreDestroy
    void shutdown() {
        closeQuietly();
        if (client != null) client.shutdown();
    }
}
