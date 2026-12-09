"""内存实现：测试和本地无依赖冒烟用。行为与 MySqlStore 对齐（幂等 upsert、event_id 去重）。"""

from __future__ import annotations

import copy
from datetime import datetime, timezone

from .heat import decay_factor
from .mysql_store import _build_user_state, _dt
from .store import DramaAggregate, DramaDoc, UserState


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class MemoryStore:
    def __init__(self):
        self.docs: dict[int, DramaDoc] = {}
        self.events: dict[str, dict] = {}
        self.heat: dict[int, float] = {}
        self._i2i: dict[int, list[tuple[int, float, int]]] = {}
        self.profiles: dict[int, dict] = {}
        self.migrated = False

    def migrate(self) -> None:
        self.migrated = True

    def ping(self) -> bool:
        return True

    def upsert_catalog(self, doc: DramaDoc) -> bool:
        existed = doc.drama_id in self.docs
        current = self.docs.get(doc.drama_id)
        stored = copy.deepcopy(doc)
        if current is not None:
            stored.published_at = stored.published_at or current.published_at
            stored.source_updated_at = stored.source_updated_at or current.source_updated_at
        self.docs[doc.drama_id] = stored
        return not existed

    def get_doc(self, drama_id: int) -> DramaDoc | None:
        return copy.deepcopy(self.docs.get(drama_id))

    def list_online(self, limit: int) -> list[DramaDoc]:
        docs = [d for d in self.docs.values() if d.is_online]
        docs.sort(key=lambda d: (d.published_at is not None, d.published_at or datetime.min, d.drama_id), reverse=True)
        return [copy.deepcopy(d) for d in docs[:limit]]

    def online_docs(self) -> list[DramaDoc]:
        return self.list_online(5000)

    def add_events(self, events: list[dict]) -> tuple[list[dict], int]:
        fresh = []
        for ev in events:
            if ev["event_id"] in self.events:
                continue
            props = ev.get("props") or {}
            stored = {
                "event_id": ev["event_id"],
                "event_type": ev["event_type"],
                "user_id": ev.get("user_id"),
                "drama_id": ev.get("drama_id"),
                "episode_id": ev.get("episode_id"),
                "episode_no": _as_int(props.get("episode_no")),
                "scene": ev.get("scene") or props.get("scene"),
                "reported_at": _dt(ev.get("ts")) or _now(),
                "props": props,
            }
            self.events[ev["event_id"]] = stored
            fresh.append({**ev, "props": props})
        return fresh, len(events) - len(fresh)

    def all_events(self) -> list[dict]:
        return list(self.events.values())

    def aggregates(self, since: datetime) -> dict[int, DramaAggregate]:
        return self._aggregate(since, lambda _ev: 1)

    def decayed_aggregates(self, since: datetime, half_life_days: float, now: datetime) -> dict[int, DramaAggregate]:
        return self._aggregate(
            since,
            lambda ev: decay_factor((now - ev["reported_at"]).total_seconds(), half_life_days),
        )

    def _aggregate(self, since: datetime, weight) -> dict[int, DramaAggregate]:
        out: dict[int, DramaAggregate] = {}
        for ev in self.events.values():
            if ev["drama_id"] is None or ev["reported_at"] < since:
                continue
            agg = out.setdefault(int(ev["drama_id"]), DramaAggregate())
            etype = ev["event_type"]
            w = weight(ev)
            if etype == "impression":
                agg.impressions += w
            elif etype in ("cover_click", "rec_click"):
                agg.clicks += w
            elif etype == "play_start":
                agg.play_starts += w
            elif etype == "complete":
                agg.completes += w
            elif etype == "next_ep":
                agg.next_eps += w
            elif etype == "unlock":
                agg.unlocks += w
        return out

    def user_state(self, user_id: int, since: datetime) -> UserState:
        rows = [
            {
                "event_type": ev["event_type"],
                "drama_id": ev["drama_id"],
                "episode_id": ev["episode_id"],
                "episode_no": ev["episode_no"],
                "props": ev["props"],
                "received_at": ev["reported_at"],
            }
            for ev in self.events.values()
            if ev["user_id"] == user_id and ev["drama_id"] is not None and ev["reported_at"] >= since
        ]
        rows.sort(key=lambda r: r["received_at"])
        return _build_user_state(user_id, rows)

    def i2i(self, drama_id: int, limit: int) -> list[tuple[int, float]]:
        pairs = sorted(self._i2i.get(drama_id, []), key=lambda p: p[1], reverse=True)
        return [(other, score) for other, score, _ in pairs[:limit]]

    def started_pairs(self, since: datetime) -> list[tuple[int, int]]:
        seen = set()
        for ev in self.events.values():
            if ev["user_id"] is None or ev["drama_id"] is None or ev["reported_at"] < since:
                continue
            if ev["event_type"] in ("play_start", "progress", "complete", "next_ep"):
                seen.add((int(ev["user_id"]), int(ev["drama_id"])))
        return sorted(seen)

    def user_activity(self, since: datetime) -> list[tuple[int, int, int, datetime | None]]:
        started: dict[int, set[int]] = {}
        completed: dict[int, set[int]] = {}
        last: dict[int, datetime] = {}
        for ev in self.events.values():
            if ev["user_id"] is None or ev["drama_id"] is None or ev["reported_at"] < since:
                continue
            uid, did = int(ev["user_id"]), int(ev["drama_id"])
            started.setdefault(uid, set()).add(did)
            if ev["event_type"] == "complete":
                completed.setdefault(uid, set()).add(did)
            last[uid] = max(last.get(uid, datetime.min), ev["reported_at"])
        return [(uid, len(dramas), len(completed.get(uid, set())), last[uid]) for uid, dramas in started.items()]

    def save_heat(self, heat: dict[int, float]) -> None:
        # 整表替换，和 MySqlStore / Redis 的全量重建口径一致
        self.heat = {int(k): float(v) for k, v in heat.items()}

    def save_i2i(self, pairs: dict[int, list[tuple[int, float, int]]]) -> None:
        self._i2i = {int(k): list(v) for k, v in pairs.items()}

    def save_profiles(self, profiles: dict[int, dict]) -> None:
        self.profiles.update(profiles)

    def heat_map(self) -> dict[int, float]:
        return dict(self.heat)

    def close(self) -> None:
        pass


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
