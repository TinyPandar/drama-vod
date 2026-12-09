package vod.auth;

import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.LongSupplier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;

/**
 * plan/capacity：{@link ApiKeyFilter} 的进程内 Key 缓存（键 = Key 的 SHA-256，只缓存校验通过的结果）。
 *
 * <p>一致性边界（ttl = vod.auth.key-cache-ttl-ms）：
 * <ul>
 *   <li>Key 到期（expires_at）：精确生效——命中时先比对缓存里记下的 expires_at，过了就当未命中、回库，不受 ttl 影响；</li>
 *   <li>Key 撤销 / 轮换、租户停用：由本实例的管理接口操作时，提交后立即清掉该租户的缓存；
 *       别的 vod-api 实例（或直接改库）最多晚 ttl 生效；</li>
 *   <li>未知 / 无效 Key 不缓存，每次都查库（与原行为一致）。</li>
 * </ul>
 * ttl &lt;= 0 关闭缓存（每个请求查库，原行为）。容量超过 max-entries 时整个清空（只会让命中率暂时下降）。
 * 基线依据见 docs/history.md「ApiKeyFilter 缓存」：鉴权（查 Key 表 + 限流）把 vod-api 的上限从约 1.27 万 QPS 拉到约 4400 QPS。
 */
@Component
public class ApiKeyCache {
    record Entry(TenantPrincipal principal, long keyExpiresAtMillis, long loadedAtMillis) {}

    private final long ttlMillis;
    private final int maxEntries;
    private final LongSupplier clock;
    private final Map<String, Entry> entries = new ConcurrentHashMap<>();

    @org.springframework.beans.factory.annotation.Autowired
    public ApiKeyCache(
            @Value("${vod.auth.key-cache-ttl-ms:5000}") long ttlMillis,
            @Value("${vod.auth.key-cache-max-entries:10000}") int maxEntries) {
        this(ttlMillis, maxEntries, System::currentTimeMillis);
    }

    /** 测试用：注入时钟。 */
    ApiKeyCache(long ttlMillis, int maxEntries, LongSupplier clock) {
        this.ttlMillis = ttlMillis;
        this.maxEntries = Math.max(1, maxEntries);
        this.clock = clock;
    }

    public boolean enabled() {
        return ttlMillis > 0;
    }

    long now() {
        return clock.getAsLong();
    }

    /** 命中且没过 ttl、Key 没到期时返回，否则 null（调用方回库）。 */
    public TenantPrincipal get(String keyHash) {
        if (!enabled()) return null;
        Entry e = entries.get(keyHash);
        if (e == null) return null;
        long now = now();
        if (now - e.loadedAtMillis() >= ttlMillis || now >= e.keyExpiresAtMillis()) {
            entries.remove(keyHash, e);
            return null;
        }
        return e.principal();
    }

    /** keyExpiresAtMillis：Key 的 expires_at，不过期传 Long.MAX_VALUE。 */
    public void put(String keyHash, TenantPrincipal principal, long keyExpiresAtMillis) {
        if (!enabled()) return;
        if (entries.size() >= maxEntries) entries.clear();
        entries.put(keyHash, new Entry(principal, keyExpiresAtMillis, now()));
    }

    /** 清掉某租户的全部缓存；在事务里调用时等提交后再清，避免并发请求把提交前的旧行又读回缓存。 */
    public void invalidateTenant(long tenantId) {
        Runnable evict = () -> entries.values().removeIf(e -> e.principal().tenantId() == tenantId);
        if (TransactionSynchronizationManager.isSynchronizationActive()) {
            evict.run(); // 提交前也清一次，缩短窗口
            TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
                @Override
                public void afterCommit() {
                    evict.run();
                }
            });
        } else {
            evict.run();
        }
    }

    public void invalidateAll() {
        entries.clear();
    }

    int size() {
        return entries.size();
    }
}
