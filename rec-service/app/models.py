"""对外契约的数据模型。字段名和 docs/decisions.md「推荐域服务」一条保持一致。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

Scene = Literal["home", "related", "next"]
Reason = Literal["hot", "new", "i2i", "tag", "continue", "explore", "fallback"]

EVENT_TYPES = (
    "impression",
    "cover_click",
    "play_start",
    "progress",
    "complete",
    "next_ep",
    "unlock",
    "rec_click",
)


class CatalogUpsert(BaseModel):
    """Demo 聚合出来的剧目投影。``tags`` / ``is_paid`` / ``free_episode_count`` 都是可选投影字段，
    在 Demo 侧由 episode 表汇总，不是 drama 表的列。"""

    drama_id: int = Field(gt=0)
    title: str = ""
    cover_key: str | None = None
    status: str = "ONLINE"
    total_episodes: int = 0
    tags: list[str] = Field(default_factory=list)
    is_paid: bool = False
    free_episode_count: int = 0
    published_at: str | None = None
    updated_at: str | None = None

    @field_validator("tags", mode="before")
    @classmethod
    def _tags(cls, value: Any) -> list[str]:
        # 缺 tags 是常态（Core/Demo 这一轮不给 drama 加 tags 列），空值一律当空列表。
        if value is None:
            return []
        if isinstance(value, str):
            return [t.strip() for t in value.split(",") if t.strip()]
        return [str(t).strip() for t in value if str(t).strip()]

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, value: Any) -> str:
        return str(value or "ONLINE").strip().upper()


class BehaviorEvent(BaseModel):
    event_id: str = Field(min_length=1, max_length=128)
    event_type: str
    user_id: int | None = None
    drama_id: int | None = None
    episode_id: int | None = None
    ts: str | None = None
    props: dict[str, Any] = Field(default_factory=dict)

    @field_validator("event_type")
    @classmethod
    def _type(cls, value: str) -> str:
        if value not in EVENT_TYPES:
            raise ValueError(f"unknown event_type {value!r}; expected one of {', '.join(EVENT_TYPES)}")
        return value


class EventBatch(BaseModel):
    events: list[BehaviorEvent] = Field(default_factory=list)


class RecommendRequest(BaseModel):
    user_id: int | None = None
    scene: Scene = "home"
    seed_drama_id: int | None = None
    limit: int | None = None
    cursor: str | None = None
    exclude_drama_ids: list[int] = Field(default_factory=list)
    request_id: str | None = None

    @field_validator("limit")
    @classmethod
    def _limit(cls, value: int | None) -> int | None:
        if value is not None and value <= 0:
            raise ValueError("limit must be positive")
        return value


class RecommendItem(BaseModel):
    drama_id: int
    score: float
    reason: str
    recall_sources: list[str] = Field(default_factory=list)
    start_episode_no: int | None = None


class RecommendResponse(BaseModel):
    items: list[RecommendItem] = Field(default_factory=list)
    cursor: str | None = None
    degraded: bool = False
    fallback: str | None = None
    request_id: str | None = None
