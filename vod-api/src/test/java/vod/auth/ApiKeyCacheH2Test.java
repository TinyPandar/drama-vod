package vod.auth;

import org.springframework.test.context.TestPropertySource;

/** H2 上跑 {@link ApiKeyCacheContract}。用独立的内存库，清表不影响共用 jdbc:h2:mem:vod 的其他用例。 */
@TestPropertySource(
        properties =
                "spring.datasource.url=jdbc:h2:mem:vod_keycache;MODE=MySQL;DB_CLOSE_DELAY=-1;DATABASE_TO_LOWER=TRUE")
class ApiKeyCacheH2Test extends ApiKeyCacheContract {}
