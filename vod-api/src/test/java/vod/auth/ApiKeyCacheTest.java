package vod.auth;

import org.junit.jupiter.api.Test;

import java.util.concurrent.atomic.AtomicLong;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;

/** {@link ApiKeyCache} 的时间语义（可控时钟）。 */
class ApiKeyCacheTest {
    private final AtomicLong now = new AtomicLong(1_000_000);
    private final TenantPrincipal a = new TenantPrincipal(1, "*");
    private final TenantPrincipal b = new TenantPrincipal(2, "asset");

    @Test
    void hitUntilTtlThenMiss() {
        var cache = new ApiKeyCache(5000, 100, now::get);
        cache.put("h", a, Long.MAX_VALUE);
        now.addAndGet(4999);
        assertEquals(a, cache.get("h"));
        now.addAndGet(1);
        assertNull(cache.get("h"), "到 ttl 就回库");
        assertEquals(0, cache.size());
    }

    @Test
    void keyExpiryIsExactRegardlessOfTtl() {
        var cache = new ApiKeyCache(60_000, 100, now::get);
        cache.put("h", a, now.get() + 1000);
        now.addAndGet(999);
        assertNotNull(cache.get("h"));
        now.addAndGet(1);
        assertNull(cache.get("h"), "Key 到期立即失效，不等 ttl");
    }

    @Test
    void invalidateTenantOnlyDropsThatTenant() {
        var cache = new ApiKeyCache(5000, 100, now::get);
        cache.put("a1", a, Long.MAX_VALUE);
        cache.put("a2", a, Long.MAX_VALUE);
        cache.put("b1", b, Long.MAX_VALUE);
        cache.invalidateTenant(1);
        assertNull(cache.get("a1"));
        assertNull(cache.get("a2"));
        assertEquals(b, cache.get("b1"));
    }

    @Test
    void zeroTtlDisablesCache() {
        var cache = new ApiKeyCache(0, 100, now::get);
        assertFalse(cache.enabled());
        cache.put("h", a, Long.MAX_VALUE);
        assertNull(cache.get("h"));
    }

    @Test
    void overCapacityClearsInsteadOfGrowing() {
        var cache = new ApiKeyCache(5000, 3, now::get);
        for (int i = 0; i < 3; i++) cache.put("k" + i, a, Long.MAX_VALUE);
        cache.put("k3", a, Long.MAX_VALUE);
        assertEquals(1, cache.size());
        assertEquals(a, cache.get("k3"));
    }
}
