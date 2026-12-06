#!/usr/bin/env python3
"""Phase 0 契约检查。不启动 Docker。只核对仓库里的 schema 和发布代码没有分叉。"""

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "docs" / "contracts" / "transcode-message.v1.schema.json"
OPENAPI = ROOT / "docs" / "contracts" / "openapi.yaml"
errors = []


def fail(msg):
    errors.append(msg)
    print("FAIL", msg)


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        errors.append(name)


def matches(value, schema):
    if "const" in schema and value != schema["const"]:
        return False
    types = schema.get("type")
    if isinstance(types, str):
        types = [types]
    if types:
        ok = False
        for t in types:
            if t == "integer" and type(value) is int:
                ok = True
            elif t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
                ok = True
            elif t == "boolean" and isinstance(value, bool):
                ok = True
            elif t == "string" and isinstance(value, str):
                ok = True
            elif t == "null" and value is None:
                ok = True
            elif t == "object" and isinstance(value, dict):
                ok = True
            elif t == "array" and isinstance(value, list):
                ok = True
        if not ok:
            return False
    if schema.get("type") == "integer" and "minimum" in schema and value < schema["minimum"]:
        return False
    if schema.get("type") == "array":
        if not isinstance(value, list):
            return False
        items = schema.get("items")
        if items and not all(matches(entry, items) for entry in value):
            return False
    if schema.get("type") == "object":
        if not isinstance(value, dict):
            return False
        for key in schema.get("required", []):
            if key not in value:
                return False
        props = schema.get("properties", {})
        for key, sub in props.items():
            if key in value and not matches(value[key], sub):
                return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    return True


schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
for i, example in enumerate(schema["examples"]):
    check(f"message example {i} matches publisher schema", matches(example, schema))

legacy = {"job_id": 1, "asset_id": 2, "trace_id": None}
check("legacy message without schema_version is not a publisher example", "schema_version" not in legacy)

fn = re.compile(r"def transcode_message\(.*?\n(?:.*\n)*?    return \{.*?\}\n", re.M)
bodies = []
for rel in ("api/common.py", "worker/common.py"):
    text = (ROOT / rel).read_text(encoding="utf-8")
    found = fn.search(text)
    check(f"{rel} defines transcode_message", found is not None)
    if found:
        bodies.append(found.group(0))
check("api/common.py and worker/common.py emit the same message helper", len(bodies) == 2 and bodies[0] == bodies[1])

api = (ROOT / "api" / "main.py").read_text(encoding="utf-8")
worker = (ROOT / "worker" / "worker.py").read_text(encoding="utf-8")
# 路线 C：Demo 不再自己建转码任务、发 MQ 消息，上传一律经视频云（Core 用 outbox 发同一个 v1 消息）
check(
    "api no longer publishes transcode messages (Demo goes through Core)",
    "publish(ch, Q_MAIN" not in api and "INSERT IGNORE INTO transcode_job" not in api,
)
check(
    "worker sweeper publishes transcode_message",
    'transcode_message(row["id"], row["asset_id"], row["trace_id"])' in worker,
)
handler = worker.split("def on_message", 1)[-1].split("def sweeper", 1)[0]
check(
    "worker does not read schema_version",
    'msg["schema_version"]' not in handler and 'msg.get("schema_version")' not in handler,
)

openapi = OPENAPI.read_text(encoding="utf-8")
for path in (
    "/api/episodes/{episode_id}/upload-url",
    "/api/assets/{asset_id}/complete",
    "/api/episodes/{episode_id}/play",
    "/keys/{asset_id}",
):
    check(f"openapi freezes {path}", path in openapi)

# 推荐域服务（rec-service）的契约：Demo 发出去的两份消息与 rec 的 OpenAPI 都在这份检查里，
# 免得 docs/contracts 下的 schema 和代码悄悄分叉。
REC_OPENAPI = ROOT / "docs" / "contracts" / "rec-service.openapi.yaml"
REC_CATALOG = ROOT / "docs" / "contracts" / "rec-catalog-upsert.v1.schema.json"
REC_BEHAVIOR = ROOT / "docs" / "contracts" / "rec-behavior.v1.schema.json"

rec_openapi = REC_OPENAPI.read_text(encoding="utf-8")
for path in ("/v1/recommend", "/v1/events", "/v1/catalog/upsert", "/healthz"):
    check(f"rec openapi declares {path}", path in rec_openapi)
check("rec openapi uses the service key header", "X-Rec-Service-Key" in rec_openapi)
check(
    "rec openapi declares no bearer viewer session scheme",
    "securitySchemes" not in rec_openapi and "bearerFormat" not in rec_openapi,
)

catalog_schema = json.loads(REC_CATALOG.read_text(encoding="utf-8"))
for name in ("drama_id", "status", "total_episodes", "tags", "is_paid", "free_episode_count"):
    check(f"rec catalog schema documents {name}", name in catalog_schema["properties"])
check(
    "rec catalog requires only drama_id (tags / paid fields stay optional)",
    catalog_schema["required"] == ["drama_id"],
)
for i, example in enumerate(catalog_schema["examples"]):
    check(f"rec catalog example {i} matches schema", matches(example, catalog_schema))

behavior_schema = json.loads(REC_BEHAVIOR.read_text(encoding="utf-8"))
event_types = behavior_schema["properties"]["events"]["items"]["properties"]["event_type"]["enum"]
expected = {
    "impression",
    "cover_click",
    "play_start",
    "progress",
    "complete",
    "next_ep",
    "unlock",
    "rec_click",
}
check("rec behavior schema lists the frozen event types", set(event_types) == expected)
for i, example in enumerate(behavior_schema["examples"]):
    check(f"rec behavior example {i} matches schema", matches(example, behavior_schema))
check(
    "rec behavior schema requires event_id (idempotency key)",
    behavior_schema["properties"]["events"]["items"]["required"] == ["event_id", "event_type"],
)

print(f"\n{len(errors)} failed" if errors else "\ncontract check ok")
sys.exit(1 if errors else 0)
