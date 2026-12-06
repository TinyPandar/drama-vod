#!/usr/bin/env python3
"""推荐域服务的 Compose live 冒烟（需要整套栈已起来）。

    REC_BASE=http://127.0.0.1:8088 REC_SERVICE_KEY=... python3 scripts/rec_live.py

只打 rec-service 自己的接口和 Demo 的两个兜底接口，不碰播放链路：
1. /healthz
2. /v1/catalog/upsert（幂等：同一份 payload 两次，第二次 created=false）
3. /v1/events（幂等：同一批重投，inserted=0 duplicate=n）
4. /v1/recommend 的 home / related / next，以及 400 / 401 分支
5. 播放兜底接口 /api/rank/hot 仍可用（rec 挂了也不影响播放的旁证）
"""

import json
import os
import sys
import urllib.error
import urllib.request

REC_BASE = os.environ.get("REC_BASE", "http://127.0.0.1:8088").rstrip("/")
DEMO_BASE = os.environ.get("DEMO_BASE", "http://127.0.0.1:8080").rstrip("/")
KEY = os.environ.get("REC_SERVICE_KEY", "dev-rec-key")

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  {detail}" if not ok else ""))
    if not ok:
        failures.append(name)


def call(path, payload=None, headers=None, base=REC_BASE, timeout=5.0, raw=False):
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(
        base + path,
        data=data,
        method="GET" if payload is None and not raw else "POST",
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode()
            try:
                return response.status, json.loads(body)
            except json.JSONDecodeError:
                return response.status, body
    except urllib.error.HTTPError as error:
        body = error.read().decode()
        try:
            return error.code, json.loads(body)
        except json.JSONDecodeError:
            return error.code, body
    except Exception as error:  # 连接不上也算失败
        return 0, str(error)


def main() -> int:
    status, body = call("/healthz")
    check("rec /healthz", status == 200 and body.get("ok") is True, f"{status} {body}")
    if status != 200:
        print("rec-service is not reachable; stopping here")
        return 1

    headers = {"X-Rec-Service-Key": KEY}
    # 每次运行用新的 event_id / request 后缀：脚本要能反复跑，幂等性由「同一批重投」这一步单独验证
    run_id = os.urandom(4).hex()
    catalog = {
        "drama_id": 990001,
        "title": "rec live 冒烟剧",
        "status": "ONLINE",
        "total_episodes": 12,
        "tags": [],
        "is_paid": False,
        "free_episode_count": 12,
        "published_at": "2026-12-01T00:00:00",
        "updated_at": "2026-12-01T00:00:00",
    }
    first = call("/v1/catalog/upsert", catalog, headers)
    check("catalog upsert 200", first[0] == 200, str(first))
    second = call("/v1/catalog/upsert", catalog, headers)
    check("catalog upsert idempotent", second[1].get("created") is False, str(second))

    # 第二部剧：让 related / next 真的有候选可返回，而不是在空目录上「通过」。
    # Demo 还没接目录发布，所以这里由冒烟脚本自己准备数据。
    sibling = {
        "drama_id": 990002,
        "title": "rec live 冒烟剧 2",
        "status": "ONLINE",
        "total_episodes": 8,
        "tags": [],
        "is_paid": False,
        "free_episode_count": 8,
        "published_at": "2026-11-20T00:00:00",
        "updated_at": "2026-11-20T00:00:00",
    }
    check("sibling catalog upsert", call("/v1/catalog/upsert", sibling, headers)[0] == 200)

    events = {
        "events": [
            {
                "event_id": f"rec-live-{run_id}-1",
                "event_type": "play_start",
                "user_id": 424242,
                "drama_id": 990001,
                "props": {"episode_no": 1, "scene": "home"},
            },
            {
                "event_id": f"rec-live-{run_id}-2",
                "event_type": "impression",
                "user_id": None,
                "drama_id": 990001,
                "props": {"scene": "home", "rec_request_id": f"rec-live-{run_id}"},
            },
        ]
    }
    inserted = call("/v1/events", events, headers)
    check("events first insert", inserted[1].get("inserted") == 2, str(inserted))
    replay = call("/v1/events", events, headers)
    check("events replay idempotent", replay[1].get("inserted") == 0 and replay[1].get("duplicate") == 2, str(replay))

    for scene, extra in (("home", {}), ("related", {"seed_drama_id": 990001}), ("next", {"seed_drama_id": 990001})):
        status, body = call("/v1/recommend", {"scene": scene, "limit": 5, **extra}, headers)
        ok = status == 200 and isinstance(body.get("items"), list)
        check(f"recommend {scene} 200", ok, str(status))
        if not ok:
            continue
        print(f"     {scene}: {[(i['drama_id'], i['reason']) for i in body['items']][:5]} degraded={body['degraded']}")
        if scene == "home":
            # 目录里至少刚 upsert 过一部 ONLINE 剧，首页必须有结果
            check("home returns the seeded drama", any(i["drama_id"] == 990001 for i in body["items"]))
        if scene == "related":
            # related 必须排除 seed 自己，并且在目录里还有别的剧时返回候选
            check("related excludes the seed", all(i["drama_id"] != 990001 for i in body["items"]))
            check("related returns a candidate", len(body["items"]) >= 1, str(len(body["items"])))
        if scene == "next":
            # next 的契约是「1 部 + 起始集号」，不允许返回多部
            check("next returns exactly one item", len(body["items"]) == 1, str(len(body["items"])))
            if body["items"]:
                check("next item has start_episode_no", body["items"][0]["start_episode_no"] is not None)

    check("missing key is 401", call("/v1/recommend", {"scene": "home"})[0] == 401)
    check("related without seed is 400", call("/v1/recommend", {"scene": "related"}, headers)[0] == 400)
    check("unknown scene is 422", call("/v1/recommend", {"scene": "episode"}, headers)[0] == 422)

    # 播放兜底：Demo 自己的热榜接口仍然在，rec 出问题时可以退回它。
    # 只跑 rec 时 Demo 通常没起（status == 0），那时记一条跳过而不是失败。
    status, _ = call("/api/rank/hot?top=3", base=DEMO_BASE)
    if status == 0:
        print("SKIP demo /api/rank/hot (demo is not reachable at %s)" % DEMO_BASE)
    else:
        check("demo /api/rank/hot still served (fallback path)", status == 200, str(status))

    print("\n结果：全部通过" if not failures else f"\n结果：{len(failures)} 项失败")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
