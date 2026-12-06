"""Demo 调 rec-service 的最小客户端示例（只用标准库）。

这是给 `api/` 那位 owner 的参考实现，不是 Demo 的一部分：本 PR 不改 `api/`。
用法：

    client = RecClient("http://rec-service:8088", os.environ["REC_SERVICE_KEY"])
    client.upsert_catalog(drama_id=12, title="短剧", status="ONLINE", total_episodes=24,
                          is_paid=True, free_episode_count=3)
    client.send_events([{"event_id": "…", "event_type": "play_start", "user_id": uid,
                         "drama_id": 12, "episode_id": 1201, "props": {"scene": "home"}}])
    page = client.recommend(user_id=uid, scene="home", limit=20)

约定：
- 服务 token 只放在 ``X-Rec-Service-Key`` 头里，**不要**把观众会话（dsess1.…）发给 rec。
- 匿名观众传 ``user_id=None``。
- rec 返回 ``degraded=True`` 或空 items 时，调用方退回 ``/api/rank/hot``，再退 ``/api/dramas``。
- 任何异常都只记日志：推荐与埋点不参与播放链路，不能影响开播。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request


class RecClient:
    def __init__(self, base_url: str, service_key: str, timeout: float = 1.5):
        self.base_url = base_url.rstrip("/")
        self.service_key = service_key
        self.timeout = timeout

    def _post(self, path: str, payload: dict) -> dict | None:
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "X-Rec-Service-Key": self.service_key},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ValueError):
            # rec 挂了 / 超时 / 返回非 JSON：返回 None，由调用方走旧接口
            return None

    def recommend(
        self,
        user_id: int | None,
        scene: str = "home",
        limit: int = 20,
        seed_drama_id: int | None = None,
        cursor: str | None = None,
        exclude_drama_ids: list[int] | None = None,
        request_id: str | None = None,
    ) -> dict | None:
        payload = {
            "user_id": user_id,
            "scene": scene,
            "limit": limit,
            "seed_drama_id": seed_drama_id,
            "cursor": cursor,
            "exclude_drama_ids": exclude_drama_ids or [],
            "request_id": request_id,
        }
        return self._post("/v1/recommend", payload)

    def send_events(self, events: list[dict]) -> dict | None:
        return self._post("/v1/events", {"events": events})

    def upsert_catalog(
        self,
        drama_id: int,
        title: str = "",
        status: str = "ONLINE",
        total_episodes: int = 0,
        cover_key: str | None = None,
        tags: list[str] | None = None,
        is_paid: bool = False,
        free_episode_count: int = 0,
        published_at: str | None = None,
        updated_at: str | None = None,
    ) -> dict | None:
        payload = {
            "drama_id": drama_id,
            "title": title,
            "status": status,
            "total_episodes": total_episodes,
            "cover_key": cover_key,
            "tags": tags or [],
            "is_paid": is_paid,
            "free_episode_count": free_episode_count,
            "published_at": published_at,
            "updated_at": updated_at,
        }
        return self._post("/v1/catalog/upsert", payload)


if __name__ == "__main__":  # pragma: no cover - 手工冒烟
    import os

    rec = RecClient(
        os.environ.get("REC_BASE", "http://localhost:8088"), os.environ.get("REC_SERVICE_KEY", "dev-rec-key")
    )
    rec.upsert_catalog(drama_id=1, title="测试剧", total_episodes=12, published_at="2026-12-01T00:00:00")
    print(json.dumps(rec.recommend(user_id=None, scene="home", limit=5), ensure_ascii=False, indent=2))
