package vod.auth;

import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

/**
 * 真 MySQL 8.4 上跑 {@link ApiKeyCacheContract}（整套 Spring 上下文连 MySQL，Flyway V1..Vn）。
 * 默认跳过；设置 VOD_TEST_MYSQL_URL 后运行，新建并删除 vod_keycache_test 库。
 */
@EnabledIfEnvironmentVariable(named = "VOD_TEST_MYSQL_URL", matches = ".+")
class ApiKeyCacheMysqlTest extends ApiKeyCacheContract {
    private static final String DB = "vod_keycache_test";

    static DriverManagerDataSource ds(String database) {
        String base = System.getenv("VOD_TEST_MYSQL_URL").replaceAll("/+$", "");
        return new DriverManagerDataSource(
                base + "/" + database + "?allowPublicKeyRetrieval=true&useSSL=false",
                System.getenv().getOrDefault("VOD_TEST_MYSQL_USER", "root"),
                System.getenv().getOrDefault("VOD_TEST_MYSQL_PASSWORD", ""));
    }

    @DynamicPropertySource
    static void mysql(DynamicPropertyRegistry r) {
        var admin = new JdbcTemplate(ds(""));
        admin.execute("DROP DATABASE IF EXISTS " + DB);
        admin.execute("CREATE DATABASE " + DB + " CHARACTER SET utf8mb4");
        String base = System.getenv("VOD_TEST_MYSQL_URL").replaceAll("/+$", "");
        r.add("spring.datasource.url", () -> base + "/" + DB + "?allowPublicKeyRetrieval=true&useSSL=false");
        r.add("spring.datasource.driver-class-name", () -> "com.mysql.cj.jdbc.Driver");
        r.add("spring.datasource.username", () -> System.getenv().getOrDefault("VOD_TEST_MYSQL_USER", "root"));
        r.add("spring.datasource.password", () -> System.getenv().getOrDefault("VOD_TEST_MYSQL_PASSWORD", ""));
    }

    @AfterAll
    static void drop() {
        if (!"1".equals(System.getenv("VOD_TEST_MYSQL_KEEP"))) {
            new JdbcTemplate(ds("")).execute("DROP DATABASE IF EXISTS " + DB);
        }
    }
}
