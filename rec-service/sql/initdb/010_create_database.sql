-- 只在「全新的 MySQL 数据卷」上执行一次（由 docker-entrypoint-initdb.d 以 root 执行）：
-- 给 rec-service 建库并授权。表结构不在这里，由 rec-service 启动时的迁移器跑
-- sql/001_schema.sql（幂等）。已有数据卷请按 README「已有数据卷」一节手工执行同样的语句。
--
-- 授权前用 mysql.user 判断 vod 用户是否存在：mysql 官方镜像会先建好 MYSQL_USER 再执行本脚本，
-- 但换用户名或用别的镜像时，对不存在的用户 GRANT 会让整个 initdb 失败、容器起不来。
CREATE DATABASE IF NOT EXISTS `rec` DEFAULT CHARACTER SET utf8mb4;

SET @has_vod := (SELECT COUNT(*) FROM mysql.user WHERE user = 'vod' AND host = '%');
SET @grant_rec := IF(@has_vod > 0, 'GRANT ALL PRIVILEGES ON `rec`.* TO ''vod''@''%''', 'DO 0');
PREPARE grant_rec_stmt FROM @grant_rec;
EXECUTE grant_rec_stmt;
DEALLOCATE PREPARE grant_rec_stmt;
FLUSH PRIVILEGES;
