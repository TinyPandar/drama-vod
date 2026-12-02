package vod.auth;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;

import java.sql.Timestamp;
import java.util.Map;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.web.servlet.MockMvc;
import vod.admin.TenantAdminService;

/**
 * plan/capacity：开了 Key 缓存（ttl = {@link #TTL_MS}）以后，撤销 Key、停用租户、Key 到期、删除资产各自多久生效。
 * 「直接改库」模拟别的 vod-api 实例上的管理操作（本实例的缓存不会被通知）。H2 与真 MySQL 各跑一遍。
 */
@SpringBootTest(properties = "vod.auth.key-cache-ttl-ms=" + ApiKeyCacheContract.TTL_MS)
@AutoConfigureMockMvc
@ActiveProfiles("test")
abstract class ApiKeyCacheContract {
    static final long TTL_MS = 3000;
    private static final String KEY = "cache-test-key";

    @Autowired
    MockMvc mvc;

    @Autowired
    JdbcTemplate jdbc;

    @Autowired
    TenantAdminService admin;

    @Autowired
    ApiKeyCache cache;

    @BeforeEach
    void seed() {
        for (String t : new String[] {"vod_media_asset", "vod_api_credential", "vod_tenant"})
            jdbc.update("DELETE FROM " + t);
        jdbc.update("INSERT INTO vod_tenant(id, name, status) VALUES (1, 'A', 'ACTIVE')");
        jdbc.update(
                "INSERT INTO vod_api_credential(id, tenant_id, key_hash, scopes, status) VALUES (11, 1, ?, '*', 'ACTIVE')",
                ApiKeys.sha256(KEY));
        jdbc.update("INSERT INTO vod_media_asset(id, tenant_id, status, source_bucket, source_key, source_size) "
                + "VALUES (5, 1, 'READY', 'b', 'k5', 10)");
        cache.invalidateAll();
    }

    int status() throws Exception {
        return mvc.perform(get("/api/v1/uploads/config").header("X-Api-Key", KEY))
                .andReturn()
                .getResponse()
                .getStatus();
    }

    /** 轮询直到 401，返回从改库到第一次 401 的毫秒数。 */
    long millisUntilDenied(long startedAt) throws Exception {
        while (status() == 200) {
            assertTrue(System.currentTimeMillis() - startedAt < TTL_MS + 2000, "超过 ttl 仍然可用");
            Thread.sleep(50);
        }
        return System.currentTimeMillis() - startedAt;
    }

    @Test
    void revokeThroughAdminOnThisInstanceIsImmediate() throws Exception {
        assertEquals(200, status());
        admin.revokeKey(11);
        assertEquals(401, status());
    }

    @Test
    void disableTenantThroughAdminIsImmediateAndReenableRestores() throws Exception {
        assertEquals(200, status());
        admin.updateTenant(1, Map.of("status", "DISABLED"));
        assertEquals(401, status());
        admin.updateTenant(1, Map.of("status", "ACTIVE"));
        assertEquals(200, status());
    }

    @Test
    void revokedOnAnotherInstanceStopsWorkingWithinTtl() throws Exception {
        assertEquals(200, status()); // 进缓存
        long t0 = System.currentTimeMillis();
        jdbc.update("UPDATE vod_api_credential SET status = 'REVOKED' WHERE id = 11");
        assertEquals(200, status(), "缓存期内本实例还认这把 key（这是有意的延迟）");
        long took = millisUntilDenied(t0);
        assertTrue(took <= TTL_MS + 500, "撤销最多晚 ttl 生效，实际 " + took + " ms");
    }

    @Test
    void tenantDisabledOnAnotherInstanceStopsWorkingWithinTtl() throws Exception {
        assertEquals(200, status());
        long t0 = System.currentTimeMillis();
        jdbc.update("UPDATE vod_tenant SET status = 'DISABLED' WHERE id = 1");
        long took = millisUntilDenied(t0);
        assertTrue(took <= TTL_MS + 500, "停用租户最多晚 ttl 生效，实际 " + took + " ms");
    }

    @Test
    void keyExpiryIsHonouredExactlyNotAfterTtl() throws Exception {
        jdbc.update(
                "UPDATE vod_api_credential SET expires_at = ? WHERE id = 11",
                new Timestamp(System.currentTimeMillis() + 1000));
        assertEquals(200, status()); // 带着 expires_at 进缓存
        Thread.sleep(2200); // 列精度到秒时最多晚约 0.5 秒；仍短于 ttl
        assertEquals(401, status(), "Key 到期不等缓存 ttl");
    }

    @Test
    void unknownKeyIsNotCached() throws Exception {
        String other = "cache-test-new";
        assertEquals(
                401,
                mvc.perform(get("/api/v1/uploads/config").header("X-Api-Key", other))
                        .andReturn()
                        .getResponse()
                        .getStatus());
        jdbc.update(
                "INSERT INTO vod_api_credential(id, tenant_id, key_hash, scopes, status) VALUES (12, 1, ?, '*', 'ACTIVE')",
                ApiKeys.sha256(other));
        assertEquals(
                200,
                mvc.perform(get("/api/v1/uploads/config").header("X-Api-Key", other))
                        .andReturn()
                        .getResponse()
                        .getStatus());
    }

    @Test
    void deletedAssetIsNotPlayableImmediately() throws Exception {
        assertEquals(
                200,
                mvc.perform(post("/api/v1/assets/5/playback-token").header("X-Api-Key", KEY))
                        .andReturn()
                        .getResponse()
                        .getStatus());
        jdbc.update("UPDATE vod_media_asset SET status = 'DELETED' WHERE id = 5");
        assertEquals(
                404,
                mvc.perform(post("/api/v1/assets/5/playback-token").header("X-Api-Key", KEY))
                        .andReturn()
                        .getResponse()
                        .getStatus(),
                "资产没有缓存，删除立即生效");
    }
}
