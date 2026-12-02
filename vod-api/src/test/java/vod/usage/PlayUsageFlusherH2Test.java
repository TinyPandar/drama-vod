package vod.usage;

import javax.sql.DataSource;
import org.flywaydb.core.Flyway;
import org.springframework.jdbc.datasource.DriverManagerDataSource;

/** H2（MySQL 模式）+ Flyway V1..Vn 上跑 {@link PlayUsageFlushContract}。 */
class PlayUsageFlusherH2Test extends PlayUsageFlushContract {
    private static DataSource h2;

    @Override
    DataSource dataSource() {
        if (h2 == null) {
            h2 = new DriverManagerDataSource(
                    "jdbc:h2:mem:vod_play_usage;MODE=MySQL;DB_CLOSE_DELAY=-1;DATABASE_TO_LOWER=TRUE", "sa", "");
            Flyway.configure().dataSource(h2).load().migrate();
        }
        return h2;
    }
}
