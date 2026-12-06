"""SQL 迁移文件的静态检查（不连数据库）：语句可切分、幂等、不碰 vod 的表。

CI 里没有 MySQL 服务给 rec-service 用，所以这里只做文本层面的检查；真正执行一次
``python -m app.jobs --once`` 的冒烟放在 compose 里的 ``docker compose up`` 之后手工做。
"""

from __future__ import annotations

import re
from pathlib import Path

from app.mysql_store import SQL_DIR, _split_sql

SCHEMA = SQL_DIR / "001_schema.sql"
INITDB = SQL_DIR / "initdb" / "010_create_database.sql"


def _statements(path: Path) -> list[str]:
    return [s.strip() for s in _split_sql(path.read_text(encoding="utf-8")) if s.strip()]


def test_schema_statements_are_idempotent():
    statements = _statements(SCHEMA)
    assert statements, "schema file is empty"
    for stmt in statements:
        head = stmt.lstrip().upper()
        assert head.startswith("CREATE TABLE IF NOT EXISTS") or head.startswith("INSERT INTO REC_META"), head[:60]
        assert "DROP " not in head
    tables = {m.group(1) for stmt in statements for m in re.finditer(r"CREATE TABLE IF NOT EXISTS (\w+)", stmt)}
    assert tables == {
        "rec_drama_doc",
        "rec_behavior_event",
        "rec_daily_stat",
        "rec_heat",
        "rec_i2i",
        "rec_user_profile",
        "rec_meta",
    }


def test_schema_never_touches_core_tables():
    text = SCHEMA.read_text(encoding="utf-8")
    for table in ("drama", "episode", "video_asset", "vod_media_asset", "user_unlock", "transcode_job"):
        # 只允许 rec_ 前缀；出现裸表名（CREATE / ALTER / INSERT INTO / UPDATE / DELETE FROM）就算越界
        pattern = rf"(CREATE TABLE|ALTER TABLE|INSERT INTO|UPDATE|DELETE FROM)\s+`?{table}`?\b"
        assert not re.search(pattern, text, re.IGNORECASE), table


def test_schema_documents_projection_fields():
    """tags / is_paid / free_episode_count 在 rec 里是投影字段，注释要写清楚不是 drama 表的列。"""
    text = SCHEMA.read_text(encoding="utf-8")
    assert "tags" in text and "is_paid" in text and "free_episode_count" in text
    assert "不是 drama 表上的列" in text


def test_initdb_only_creates_database_and_grants():
    text = INITDB.read_text(encoding="utf-8")
    statements = _statements(INITDB)
    assert len(statements) == 7
    assert statements[0].upper().startswith("CREATE DATABASE IF NOT EXISTS `REC`")
    assert statements[1].upper().startswith("SET @HAS_VOD")
    # 授权语句是动态拼出来的：对不存在的用户 GRANT 会让 initdb 整个失败
    assert "GRANT ALL PRIVILEGES ON `rec`.* TO ''vod''@''%''" in text
    assert statements[-1].upper().startswith("FLUSH PRIVILEGES")
    assert "CREATE TABLE" not in text.upper()
