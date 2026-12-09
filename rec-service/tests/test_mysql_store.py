"""MySqlStore 里不依赖真实 MySQL 的部分：连接池记账、时区换算、离线结果整表替换。"""

from __future__ import annotations

from datetime import datetime

import pymysql
import pytest

from app.config import Settings
from app.mysql_store import MySqlStore, _dt


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.conn.executed.append((" ".join(sql.split()), params))
        if self.conn.fail_with is not None:
            raise self.conn.fail_with


class FakeConn:
    def __init__(self, fail_with=None):
        self.fail_with = fail_with
        self.closed = False
        self.executed = []

    def cursor(self):
        return FakeCursor(self)

    def close(self):
        self.closed = True


def _store(pool_size=2, fail_with=None):
    store = MySqlStore(Settings(env="test", mysql_pool_size=pool_size))
    conns = []

    def connect(use_db=True):
        conn = FakeConn(fail_with)
        conns.append(conn)
        return conn

    store._connect = connect
    return store, conns


@pytest.mark.parametrize(
    "error",
    [
        pymysql.err.ProgrammingError(1064, "syntax"),
        pymysql.err.IntegrityError(1062, "dup"),
        pymysql.err.DataError(1406, "too long"),
        RuntimeError("bug inside fn"),
    ],
)
def test_non_connection_errors_do_not_leak_pool_slots(error):
    store, conns = _store(pool_size=2, fail_with=error)
    for _ in range(5):
        with pytest.raises(type(error)):
            store._run(lambda cur: cur.execute("SELECT 1"))
    assert store._created == 0  # 名额全部还回去了
    assert all(conn.closed for conn in conns)  # 出错的连接都关掉了，不会挂在服务端

    # 之后的正常请求还能从池里拿连接、用完放回池里复用
    for conn in conns:
        conn.fail_with = None
    store._connect = lambda use_db=True: FakeConn()
    store._run(lambda cur: cur.execute("SELECT 1"))
    store._run(lambda cur: cur.execute("SELECT 1"))
    assert store._created == 1
    assert store._pool.qsize() == 1


def test_connection_error_retries_once_on_a_fresh_connection():
    store, conns = _store(pool_size=2)
    calls = []

    def flaky(cur):
        calls.append(cur.conn)
        if len(calls) == 1:
            raise pymysql.err.OperationalError(2013, "Lost connection")
        return "ok"

    assert store._run(flaky) == "ok"
    assert len(conns) == 2 and conns[0].closed and not conns[1].closed
    assert store._created == 1  # 坏连接的名额已还，新连接占一个


def test_failed_connect_does_not_consume_a_slot():
    store = MySqlStore(Settings(env="test", mysql_pool_size=2))

    def refuse(use_db=True):
        raise pymysql.err.OperationalError(2003, "refused")

    store._connect = refuse
    for _ in range(3):
        with pytest.raises(pymysql.err.OperationalError):
            store._run(lambda cur: None, retry=False)
    assert store._created == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-01T10:00:00+08:00", datetime(2026, 12, 1, 2, 0, 0)),
        ("2026-12-01T10:00:00Z", datetime(2026, 12, 1, 10, 0, 0)),
        ("2026-12-01T10:00:00-05:00", datetime(2026, 12, 1, 15, 0, 0)),
        ("2026-12-01T10:00:00", datetime(2026, 12, 1, 10, 0, 0)),  # 无时区按 UTC
        ("not a date", None),
        (None, None),
    ],
)
def test_dt_converts_to_utc_before_dropping_tz(raw, expected):
    assert _dt(raw) == expected


def test_dt_converts_aware_datetime_objects():
    from datetime import timedelta, timezone

    aware = datetime(2026, 12, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    assert _dt(aware) == datetime(2026, 12, 1, 2, 0)


def test_save_i2i_empty_clears_table():
    store, conns = _store()
    store.save_i2i({})
    assert [sql for sql, _ in conns[0].executed] == ["DELETE FROM rec_i2i"]


def test_save_heat_replaces_whole_table():
    store, conns = _store()
    store.save_heat({1: 2.0, 3: 4.0})
    statements = [sql for sql, _ in conns[0].executed]
    assert statements[-1] == "DELETE FROM rec_heat WHERE drama_id NOT IN (%s,%s)"
    assert conns[0].executed[-1][1] == [1, 3]

    store.save_heat({})
    assert conns[0].executed[-1][0] == "DELETE FROM rec_heat"
