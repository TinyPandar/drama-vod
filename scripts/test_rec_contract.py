"""HTTP 契约快照：请求 / 响应字段与 docs/contracts/rec-service.openapi.yaml 对齐。

不连 MySQL / Redis / RabbitMQ，也不依赖 pytest 夹具，可以直接 `python scripts/test_rec_contract.py` 跑。
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "rec-service"))  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from app.api import create_app  # noqa: E402
from app.config import Settings  # noqa: E402
from app.memory_store import MemoryStore  # noqa: E402
from app.store import DramaDoc  # noqa: E402

KEY = {"X-Rec-Service-Key": "contract-test-key-0123456789"}


class NullCache:
    """rec 的所有 Redis 读都返回空，走 MySQL 兜底分支。"""

    def __init__(self, prefix="rec:"):
        self.prefix = prefix

    def key(self, *parts):
        return self.prefix + ":".join(parts)

    def i2i_key(self, drama_id):
        return self.key("i2i", str(drama_id))

    def imp_key(self, user_id, drama_id):
        return self.key("imp", str(user_id), str(drama_id))

    def set_heat(self, heat):
        return True

    def set_new(self, docs):
        return True

    def set_i2i(self, pairs):
        return True

    def bump_events(self, rows):
        return True

    def mark_impression(self, user_id, drama_id):
        return None

    def mark_impressions(self, user_id, drama_ids):
        return None

    def upsert_new(self, doc):
        return None

    def heat(self, limit):
        return []

    def new(self, limit):
        return []

    def i2i(self, drama_id, limit):
        return []

    def impressions(self, user_ids, drama_ids):
        return {}


def main() -> int:
    store = MemoryStore()
    store.migrate()
    for drama_id in (1, 2, 3):
        store.upsert_catalog(
            DramaDoc(drama_id=drama_id, title=f"剧{drama_id}", status="ONLINE", total_episodes=12, tags=[])
        )
    store.save_heat({1: 30.0, 2: 20.0, 3: 10.0})
    store.save_i2i({1: [(2, 0.5, 3)]})
    settings = Settings(env="test", service_key="contract-test-key-0123456789", mq_enabled=False, explore_ratio=0.0)
    client = TestClient(create_app(settings=settings, store=store, cache=NullCache()))

    failures = []

    def check(name, ok, detail=""):
        print(("PASS " if ok else "FAIL ") + name + (f"  {detail}" if not ok and detail else ""))
        if not ok:
            failures.append(name)

    with client:
        check("healthz", client.get("/healthz").status_code == 200)
        check(
            "recommend requires service key",
            client.post("/v1/recommend", json={"scene": "home"}).status_code == 401,
        )
        home = client.post("/v1/recommend", json={"scene": "home", "limit": 2}, headers=KEY)
        check("home 200", home.status_code == 200)
        body = home.json()
        check(
            "home response keys",
            set(body) == {"items", "cursor", "degraded", "fallback", "request_id"},
            str(sorted(body)),
        )
        item = body["items"][0]
        check(
            "item keys",
            set(item) == {"drama_id", "score", "reason", "recall_sources", "start_episode_no"},
            str(sorted(item)),
        )
        check("home has items", len(body["items"]) == 2)
        check("home not degraded", body["degraded"] is False)
        check("home cursor present", isinstance(body["cursor"], str))

        page2 = client.post("/v1/recommend", json={"scene": "home", "limit": 2, "cursor": body["cursor"]}, headers=KEY)
        check("cursor page 200", page2.status_code == 200)
        check(
            "no overlap between pages",
            not {i["drama_id"] for i in page2.json()["items"]} & {i["drama_id"] for i in body["items"]},
        )

        check(
            "related without seed is 400",
            client.post("/v1/recommend", json={"scene": "related"}, headers=KEY).status_code == 400,
        )
        related = client.post("/v1/recommend", json={"scene": "related", "seed_drama_id": 1}, headers=KEY)
        check("related 200", related.status_code == 200)
        check("related excludes seed", all(i["drama_id"] != 1 for i in related.json()["items"]))

        nxt = client.post("/v1/recommend", json={"scene": "next", "seed_drama_id": 1}, headers=KEY)
        check("next 200", nxt.status_code == 200)
        check("next returns one item", len(nxt.json()["items"]) == 1)
        check("next has start_episode_no", nxt.json()["items"][0]["start_episode_no"] is not None)

        events = {
            "events": [
                {
                    "event_id": "c-1",
                    "event_type": "play_start",
                    "user_id": None,
                    "drama_id": 1,
                    "episode_id": 10,
                    "ts": "2026-12-01T00:00:00",
                    "props": {"scene": "home", "rec_request_id": "req-1", "position": 0},
                }
            ]
        }
        first = client.post("/v1/events", json=events, headers=KEY).json()
        again = client.post("/v1/events", json=events, headers=KEY).json()
        check("events first insert", first == {"received": 1, "inserted": 1, "duplicate": 0}, json.dumps(first))
        check("events replay is idempotent", again == {"received": 1, "inserted": 0, "duplicate": 1}, json.dumps(again))

        catalog = {"drama_id": 9, "title": "新剧", "status": "ONLINE", "total_episodes": 6, "updated_at": "2026-12-01"}
        up1 = client.post("/v1/catalog/upsert", json=catalog, headers=KEY).json()
        up2 = client.post("/v1/catalog/upsert", json=catalog, headers=KEY).json()
        check("catalog created", up1 == {"drama_id": 9, "created": True}, json.dumps(up1))
        check("catalog idempotent", up2 == {"drama_id": 9, "created": False}, json.dumps(up2))

    print(f"\n{len(failures)} failed" if failures else "\nrec contract check ok")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
