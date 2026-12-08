"""MySQL 实现（rec 库）。所有查询都只读 rec_* 表，不碰 Demo/Core 的业务表。"""

from __future__ import annotations

import json
import queue
import threading
from datetime import datetime, timezone
from pathlib import Path

import pymysql

from .logging import log
from .store import DramaAggregate, DramaDoc, UserState

SQL_DIR = Path(__file__).resolve().parents[1] / "sql"

# 连接本身坏掉（断线、超时、服务端重启）的错误：换一条连接重试有意义。
CONNECTION_ERRORS = (pymysql.err.OperationalError, pymysql.err.InterfaceError)


def _dt(value) -> datetime | None:
    """统一成「UTC 的 naive datetime」：库里所有时间列都按 UTC 存、按 UTC 比较。

    带时区的值先换算到 UTC 再去掉 tzinfo；直接丢 tzinfo 会让 ``+08:00`` 的时间整整偏 8 小时。
    不带时区的值按 UTC 理解，原样返回。
    """
    if value is None:
        return None
    if not isinstance(value, datetime):
        try:
            value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


class MySqlStore:
    def __init__(self, settings):
        self.settings = settings
        self._pool: queue.LifoQueue = queue.LifoQueue(maxsize=settings.mysql_pool_size)
        self._lock = threading.Lock()
        self._created = 0

    # ---- 连接池：够小、够简单；拿不到连接时退回新建 ----
    def _connect(self, use_db: bool = True):
        return pymysql.connect(
            host=self.settings.mysql_host,
            port=self.settings.mysql_port,
            user=self.settings.mysql_user,
            password=self.settings.mysql_password,
            database=self.settings.mysql_db if use_db else None,
            autocommit=True,
            cursorclass=pymysql.cursors.DictCursor,
            charset="utf8mb4",
        )

    def _acquire(self):
        """返回 ``(conn, pooled)``。pooled=True 的连接占着池里的一个名额，用完必须归还或作废。"""
        try:
            return self._pool.get_nowait(), True
        except queue.Empty:
            pass
        with self._lock:
            reserve = self._created < self.settings.mysql_pool_size
            if reserve:
                self._created += 1
        if not reserve:
            # 池满但都被占用：新建一个临时连接，用完关闭
            return self._connect(), False
        try:
            return self._connect(), True
        except BaseException:
            self._forget_slot()  # 建连失败不能白占一个名额
            raise

    def _release(self, conn, pooled: bool) -> None:
        if not pooled:
            _close_quietly(conn)
            return
        try:
            self._pool.put_nowait(conn)
        except queue.Full:  # 理论上不会发生；兜底时也要把名额还回去
            _close_quietly(conn)
            self._forget_slot()

    def _discard(self, conn, pooled: bool) -> None:
        """连接不再可信（出错了）：关掉，并把它占的名额还给池。"""
        _close_quietly(conn)
        if pooled:
            self._forget_slot()

    def _forget_slot(self) -> None:
        with self._lock:
            self._created = max(0, self._created - 1)

    def _run(self, fn, retry: bool = True):
        attempts = 2 if retry else 1
        for attempt in range(attempts):
            conn, pooled = self._acquire()
            try:
                with conn.cursor() as cur:
                    result = fn(cur)
            except CONNECTION_ERRORS:
                self._discard(conn, pooled)
                if attempt + 1 >= attempts:
                    raise
                continue
            except BaseException:
                # 业务错误（IntegrityError / DataError / 代码异常……）：连接可能停在半截结果上，
                # 作废它但一定要把名额还回去，否则池子会被慢慢漏光。
                self._discard(conn, pooled)
                raise
            self._release(conn, pooled)
            return result
        raise AssertionError("unreachable")  # pragma: no cover

    def _ensure_database(self) -> None:
        """已有数据卷不会重跑 initdb：这里补一次建库。

        三种情况要能分清，否则日志会把人带偏：
        - 连不上 MySQL（网络 / 认证）→ 直接报连接错误，别提「库不存在」；
        - 连得上但没有 CREATE DATABASE 权限、且 initdb 已经建过库 → 正常继续；
        - 连得上、没权限、库也确实不存在 → 报一句能照着做的提示。
        """
        try:
            conn = self._connect(use_db=False)
        except Exception as exc:
            raise RuntimeError(
                f"cannot connect to MySQL at {self.settings.mysql_host}:{self.settings.mysql_port} "
                f"as {self.settings.mysql_user!r}: {exc}"
            ) from exc

        try:
            with conn.cursor() as cur:
                cur.execute(f"CREATE DATABASE IF NOT EXISTS `{self.settings.mysql_db}` DEFAULT CHARACTER SET utf8mb4")
            return
        except Exception as exc:
            log("rec_migrate_db", detail=f"cannot create database: {str(exc)[:160]}")
        finally:
            conn.close()

        try:
            connect = self._connect()
        except Exception as exc:
            raise RuntimeError(
                f"rec database {self.settings.mysql_db!r} is missing and cannot be created with "
                f"MYSQL_USER={self.settings.mysql_user!r}: {exc}. On an existing MySQL data volume run "
                f"`CREATE DATABASE {self.settings.mysql_db}; GRANT ALL PRIVILEGES ON {self.settings.mysql_db}.* "
                "TO 'vod'@'%';` as root once (see rec-service/README.md)."
            ) from exc
        connect.close()

    def migrate(self) -> None:
        """执行 sql/*.sql。每句都带 IF NOT EXISTS，可以反复跑。"""
        self._ensure_database()
        statements = []
        for path in sorted(SQL_DIR.glob("*.sql")):
            text = path.read_text(encoding="utf-8")
            statements.extend(s.strip() for s in _split_sql(text) if s.strip())
        for stmt in statements:
            self._run(lambda cur, s=stmt: cur.execute(s), retry=False)
        self.ping()

    def ping(self) -> bool:
        try:
            self._run(lambda cur: cur.execute("SELECT 1"))
            return True
        except Exception:
            return False

    # ---- 目录 ----
    def upsert_catalog(self, doc: DramaDoc) -> bool:
        def run(cur):
            cur.execute("SELECT drama_id FROM rec_drama_doc WHERE drama_id=%s", (doc.drama_id,))
            existed = cur.fetchone() is not None
            # ``VALUES(col)`` 在 MySQL 8.0.20+ 有废弃提示但全版本可用（含 8.4 与 MariaDB），
            # 比 ``AS new`` 行别名兼容性更好，这里保留它。
            cur.execute(
                """
                INSERT INTO rec_drama_doc
                    (drama_id, title, cover_key, status, total_episodes, tags,
                     is_paid, free_episode_count, published_at, source_updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE
                    title=VALUES(title), cover_key=VALUES(cover_key), status=VALUES(status),
                    total_episodes=VALUES(total_episodes), tags=VALUES(tags), is_paid=VALUES(is_paid),
                    free_episode_count=VALUES(free_episode_count),
                    published_at=COALESCE(VALUES(published_at), published_at),
                    source_updated_at=COALESCE(VALUES(source_updated_at), source_updated_at)
                """,
                (
                    doc.drama_id,
                    doc.title,
                    doc.cover_key,
                    doc.status,
                    doc.total_episodes,
                    json.dumps(doc.tags, ensure_ascii=False),
                    int(doc.is_paid),
                    doc.free_episode_count,
                    doc.published_at,
                    doc.source_updated_at,
                ),
            )
            return not existed

        return bool(self._run(run))

    def get_doc(self, drama_id: int) -> DramaDoc | None:
        rows = self._run(lambda cur: _fetch_all(cur, "SELECT * FROM rec_drama_doc WHERE drama_id=%s", (drama_id,)))
        return _to_doc(rows[0]) if rows else None

    def list_online(self, limit: int) -> list[DramaDoc]:
        rows = self._run(
            lambda cur: _fetch_all(
                cur,
                "SELECT * FROM rec_drama_doc WHERE status='ONLINE' "
                "ORDER BY published_at IS NULL, published_at DESC, drama_id DESC LIMIT %s",
                (int(limit),),
            )
        )
        return [_to_doc(r) for r in rows]

    def online_docs(self) -> list[DramaDoc]:
        return self.list_online(5000)

    # ---- 行为 ----
    def add_events(self, events: list[dict]) -> tuple[list[dict], int]:
        """返回（真正新写入的事件, 重复条数）。event_id 是幂等键，重复的不会重复计分。"""
        if not events:
            return [], 0

        def run(cur):
            fresh = []
            for ev in events:
                props = ev.get("props") or {}
                cur.execute(
                    """
                    INSERT IGNORE INTO rec_behavior_event
                        (event_id, event_type, user_id, drama_id, episode_id, episode_no,
                         scene, client_ts, props)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (
                        ev["event_id"],
                        ev["event_type"],
                        ev.get("user_id"),
                        ev.get("drama_id"),
                        ev.get("episode_id"),
                        _as_int(props.get("episode_no")),
                        ev.get("scene") or props.get("scene"),
                        _dt(ev.get("ts")),
                        json.dumps(props, ensure_ascii=False),
                    ),
                )
                if cur.rowcount:
                    fresh.append(ev)
            return fresh, len(events) - len(fresh)

        return self._run(run)

    def aggregates(self, since: datetime) -> dict[int, DramaAggregate]:
        rows = self._run(
            lambda cur: _fetch_all(
                cur,
                """
                SELECT drama_id,
                       SUM(event_type='impression') AS impressions,
                       SUM(event_type IN ('cover_click','rec_click')) AS clicks,
                       SUM(event_type='play_start') AS play_starts,
                       SUM(event_type='complete') AS completes,
                       SUM(event_type='next_ep') AS next_eps,
                       SUM(event_type='unlock') AS unlocks
                FROM rec_behavior_event
                WHERE received_at >= %s AND drama_id IS NOT NULL
                GROUP BY drama_id
                """,
                (since,),
            )
        )
        out = {}
        for row in rows:
            out[int(row["drama_id"])] = DramaAggregate(
                impressions=int(row["impressions"] or 0),
                clicks=int(row["clicks"] or 0),
                play_starts=int(row["play_starts"] or 0),
                completes=int(row["completes"] or 0),
                next_eps=int(row["next_eps"] or 0),
                unlocks=int(row["unlocks"] or 0),
            )
        return out

    def decayed_aggregates(self, since: datetime, half_life_days: float, now: datetime) -> dict[int, DramaAggregate]:
        """和 ``aggregates`` 同样的计数，但每条事件按自己的年龄衰减后再求和（结果是浮点数）。

        给离线热度用：同样 100 次开播，6 天前的要比今天的轻得多。
        """
        half_life_seconds = max(0.1, float(half_life_days)) * 86400.0
        rows = self._run(
            lambda cur: _fetch_all(
                cur,
                """
                SELECT drama_id,
                       SUM(CASE WHEN event_type='impression' THEN w ELSE 0 END) AS impressions,
                       SUM(CASE WHEN event_type IN ('cover_click','rec_click') THEN w ELSE 0 END) AS clicks,
                       SUM(CASE WHEN event_type='play_start' THEN w ELSE 0 END) AS play_starts,
                       SUM(CASE WHEN event_type='complete' THEN w ELSE 0 END) AS completes,
                       SUM(CASE WHEN event_type='next_ep' THEN w ELSE 0 END) AS next_eps,
                       SUM(CASE WHEN event_type='unlock' THEN w ELSE 0 END) AS unlocks
                FROM (
                    SELECT drama_id, event_type,
                           POW(0.5, GREATEST(0, TIMESTAMPDIFF(SECOND, received_at, %s)) / %s) AS w
                    FROM rec_behavior_event
                    WHERE received_at >= %s AND drama_id IS NOT NULL
                ) AS weighted
                GROUP BY drama_id
                """,
                (now, half_life_seconds, since),
            )
        )
        out = {}
        for row in rows:
            out[int(row["drama_id"])] = DramaAggregate(
                impressions=float(row["impressions"] or 0),
                clicks=float(row["clicks"] or 0),
                play_starts=float(row["play_starts"] or 0),
                completes=float(row["completes"] or 0),
                next_eps=float(row["next_eps"] or 0),
                unlocks=float(row["unlocks"] or 0),
            )
        return out

    def user_state(self, user_id: int, since: datetime) -> UserState:
        rows = self._run(
            lambda cur: _fetch_all(
                cur,
                """
                SELECT event_type, drama_id, episode_id, episode_no, props, received_at
                FROM rec_behavior_event
                WHERE user_id=%s AND received_at >= %s AND drama_id IS NOT NULL
                ORDER BY received_at
                """,
                (user_id, since),
            )
        )
        return _build_user_state(user_id, rows)

    # ---- 离线结果 ----
    def i2i(self, drama_id: int, limit: int) -> list[tuple[int, float]]:
        rows = self._run(
            lambda cur: _fetch_all(
                cur,
                "SELECT related_drama_id, score FROM rec_i2i WHERE drama_id=%s ORDER BY score DESC LIMIT %s",
                (drama_id, int(limit)),
            )
        )
        return [(int(r["related_drama_id"]), float(r["score"])) for r in rows]

    def started_pairs(self, since: datetime) -> list[tuple[int, int]]:
        """离线 I2I 的输入：窗口内每个用户的去重剧目集合。"""
        rows = self._run(
            lambda cur: _fetch_all(
                cur,
                """
                SELECT DISTINCT user_id, drama_id
                FROM rec_behavior_event
                WHERE received_at >= %s AND user_id IS NOT NULL AND drama_id IS NOT NULL
                  AND event_type IN ('play_start','progress','complete','next_ep')
                """,
                (since,),
            )
        )
        return [(int(r["user_id"]), int(r["drama_id"])) for r in rows]

    def user_activity(self, since: datetime) -> list[tuple[int, int, int, datetime | None]]:
        rows = self._run(
            lambda cur: _fetch_all(
                cur,
                """
                SELECT user_id,
                       COUNT(DISTINCT drama_id) AS started,
                       COUNT(DISTINCT CASE WHEN event_type='complete' THEN drama_id END) AS completed,
                       MAX(received_at) AS last_seen
                FROM rec_behavior_event
                WHERE received_at >= %s AND user_id IS NOT NULL AND drama_id IS NOT NULL
                GROUP BY user_id
                """,
                (since,),
            )
        )
        return [
            (int(r["user_id"]), int(r["started"] or 0), int(r["completed"] or 0), _dt(r["last_seen"])) for r in rows
        ]

    def save_heat(self, heat: dict[int, float]) -> None:
        """整表替换成这一轮的结果，和 Redis 的 ``rec:heat`` 全量重建保持一致。

        先 upsert 再删掉这轮没有的剧，而不是先清空：读者不会看到一张空表。
        """

        def run(cur):
            for drama_id, value in heat.items():
                cur.execute(
                    "INSERT INTO rec_heat (drama_id, heat) VALUES (%s,%s) ON DUPLICATE KEY UPDATE heat=VALUES(heat)",
                    (int(drama_id), float(value)),
                )
            if heat:
                ids = [int(k) for k in heat]
                placeholders = ",".join(["%s"] * len(ids))
                cur.execute(f"DELETE FROM rec_heat WHERE drama_id NOT IN ({placeholders})", ids)
            else:
                cur.execute("DELETE FROM rec_heat")

        self._run(run)

    def heat_map(self) -> dict[int, float]:
        rows = self._run(lambda cur: _fetch_all(cur, "SELECT drama_id, heat FROM rec_heat"))
        return {int(r["drama_id"]): float(r["heat"]) for r in rows}

    def save_i2i(self, pairs: dict[int, list[tuple[int, float, int]]]) -> None:
        """整表替换。结果为空时也要清表：否则 Redis 已经清空、MySQL 兜底却一直返回过期的相关剧。"""

        def run(cur):
            cur.execute("DELETE FROM rec_i2i")
            for drama_id, related in pairs.items():
                for other, score, co_users in related:
                    cur.execute(
                        "INSERT INTO rec_i2i (drama_id, related_drama_id, score, co_users) "
                        "VALUES (%s,%s,%s,%s) ON DUPLICATE KEY UPDATE "
                        "score=VALUES(score), co_users=VALUES(co_users)",
                        (int(drama_id), int(other), float(score), int(co_users)),
                    )

        self._run(run)

    def save_profiles(self, profiles: dict[int, dict]) -> None:
        if not profiles:
            return

        def run(cur):
            for user_id, profile in profiles.items():
                cur.execute(
                    "INSERT INTO rec_user_profile (user_id, top_tags, started_dramas, completed_dramas, last_active_at) "
                    "VALUES (%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE top_tags=VALUES(top_tags), "
                    "started_dramas=VALUES(started_dramas), completed_dramas=VALUES(completed_dramas), "
                    "last_active_at=VALUES(last_active_at)",
                    (
                        int(user_id),
                        json.dumps(profile.get("top_tags", {}), ensure_ascii=False),
                        int(profile.get("started_dramas", 0)),
                        int(profile.get("completed_dramas", 0)),
                        profile.get("last_active_at"),
                    ),
                )

        self._run(run)

    def close(self) -> None:
        while True:
            try:
                conn = self._pool.get_nowait()
            except queue.Empty:
                break
            self._discard(conn, True)


def _close_quietly(conn) -> None:
    try:
        conn.close()
    except Exception:  # 已经断开的连接再 close 会抛错，不影响后续
        pass


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _fetch_all(cur, sql, params=None):
    cur.execute(sql, params or ())
    return list(cur.fetchall())


def _to_doc(row) -> DramaDoc:
    tags = row.get("tags")
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except json.JSONDecodeError:
            tags = []
    return DramaDoc(
        drama_id=int(row["drama_id"]),
        title=row.get("title") or "",
        cover_key=row.get("cover_key"),
        status=(row.get("status") or "ONLINE"),
        total_episodes=int(row.get("total_episodes") or 0),
        tags=[str(t) for t in (tags or [])],
        is_paid=bool(row.get("is_paid")),
        free_episode_count=int(row.get("free_episode_count") or 0),
        published_at=_dt(row.get("published_at")),
        source_updated_at=_dt(row.get("source_updated_at")),
    )


def _build_user_state(user_id: int, rows) -> UserState:
    state = UserState(user_id=user_id)
    for row in rows:
        drama_id = int(row["drama_id"])
        props = row.get("props")
        if isinstance(props, str):
            try:
                props = json.loads(props)
            except json.JSONDecodeError:
                props = {}
        props = props or {}
        ep_no = _as_int(row.get("episode_no")) or _as_int(props.get("episode_no"))
        etype = row.get("event_type")
        if etype in ("play_start", "progress", "complete", "next_ep"):
            state.started.add(drama_id)
            if ep_no is not None:
                state.max_episode[drama_id] = max(state.max_episode.get(drama_id, 0), ep_no)
                state.last_episode[drama_id] = ep_no
        if etype == "complete":
            # 集号未知时退回 episode_id：只能用来判断「看过」，不能用来判断「看完整部」
            state.completed_episodes.setdefault(drama_id, set()).add(
                ep_no if ep_no is not None else row.get("episode_id")
            )
    return state


def _split_sql(text: str) -> list[str]:
    """按分号切语句，跳过注释行。rec 的 schema 里没有存储过程，够用。"""
    lines = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("--") or not stripped:
            continue
        lines.append(raw)
    return "".join(lines).split(";")
