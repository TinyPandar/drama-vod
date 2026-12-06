"""写入口：目录 upsert 与行为事件。

两条路径都幂等：
- 目录：按 drama_id upsert，重复推送就是覆盖同一行。
- 事件：``event_id`` 主键 + INSERT IGNORE；Redis 写失败只记日志，不回滚 MySQL。
"""

from __future__ import annotations

from datetime import datetime, timezone

from .cache import RecCache
from .logging import log
from .models import BehaviorEvent, CatalogUpsert
from .mysql_store import _dt
from .store import DramaDoc


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_doc(payload: CatalogUpsert) -> DramaDoc:
    # published_at 是 Demo 的上架时间；没有就用 updated_at，再没有就留空（R2 用 drama_id 兜底排序）
    published = _dt(payload.published_at) or _dt(payload.updated_at)
    return DramaDoc(
        drama_id=payload.drama_id,
        title=payload.title,
        cover_key=payload.cover_key,
        status=payload.status,
        total_episodes=payload.total_episodes,
        tags=payload.tags,
        is_paid=payload.is_paid,
        free_episode_count=payload.free_episode_count,
        published_at=published,
        source_updated_at=_dt(payload.updated_at) or _now(),
    )


class Ingestor:
    def __init__(self, store, cache: RecCache, settings):
        self.store = store
        self.cache = cache
        self.settings = settings

    # ---- 目录 ----
    def upsert_catalog(self, payload: CatalogUpsert) -> dict:
        doc = to_doc(payload)
        created = self.store.upsert_catalog(doc)
        # R2 New 只补这一个成员：全量重建由离线任务负责，这里不扫目录
        self.cache.upsert_new(doc)
        log("catalog_upsert", drama_id=doc.drama_id, created=created, status=doc.status, tags=len(doc.tags))
        return {"drama_id": doc.drama_id, "created": created}

    # ---- 行为 ----
    def add_events(self, events: list[BehaviorEvent]) -> dict:
        rows = []
        seen: set[str] = set()
        duplicates_in_batch = 0
        for event in events:
            if event.event_id in seen:
                duplicates_in_batch += 1
                continue
            seen.add(event.event_id)
            props = dict(event.props or {})
            if event.event_type == "progress":
                # progress 带 watch_ms / duration_ms，用来判断「看完」；也允许直接带 episode_no
                props.setdefault("episode_no", event.props.get("episode_no"))
            rows.append(
                {
                    "event_id": event.event_id,
                    "event_type": event.event_type,
                    "user_id": event.user_id,
                    "drama_id": event.drama_id,
                    "episode_id": event.episode_id,
                    "props": props,
                    "scene": props.get("scene"),
                    "ts": event.ts,
                }
            )
        inserted, duplicates = self.store.add_events(rows)
        if inserted:
            self._refresh_hot_after(rows)
        log(
            "behavior_ingest",
            received=len(events),
            inserted=inserted,
            duplicate=duplicates + duplicates_in_batch,
        )
        return {
            "received": len(events),
            "inserted": inserted,
            "duplicate": duplicates + duplicates_in_batch,
        }

    def _refresh_hot_after(self, rows: list[dict]) -> None:
        """事件落地后把热度增量和曝光/点击计数写进 Redis；Redis 挂了只记日志。"""
        drama_ids = {r["drama_id"] for r in rows if r.get("drama_id")}
        if not drama_ids:
            return
        self.cache.bump_events(rows)
