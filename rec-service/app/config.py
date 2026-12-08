"""rec-service 配置。全部来自环境变量；仓库里不出现任何真实密钥。

非 dev 环境下 ``REC_SERVICE_KEY`` 为空或过短会让进程拒绝启动（和 api / vod-api 的口径一致），
dev 下为空时退回 ``dev-rec-key`` 并打警告，保证一条 ``docker compose up`` 仍能起栈。
"""

import json
import os
from dataclasses import dataclass, field

FEATURES = ("click", "finish", "next", "pay", "heat", "freshness")

# Phase 1 的线性加权：不同场景给同一组特征不同权重。
# score = w_c*p_click + w_f*p_finish + w_n*p_next + w_p*p_pay + w_h*heat' + w_r*freshness
DEFAULT_WEIGHTS = {
    "home": {"click": 1.0, "finish": 0.9, "next": 0.6, "pay": 0.3, "heat": 0.5, "freshness": 0.6},
    "related": {"click": 0.8, "finish": 1.2, "next": 0.8, "pay": 0.4, "heat": 0.3, "freshness": 0.2},
    "next": {"click": 0.5, "finish": 1.5, "next": 1.2, "pay": 0.5, "heat": 0.2, "freshness": 0.3},
}

DEV_SERVICE_KEY = "dev-rec-key"


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    return int(raw)


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    return float(raw)


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _parse_weights(raw: str) -> dict:
    """``REC_WEIGHTS`` 是 JSON：可以只覆盖部分场景 / 部分特征，其余用默认值。"""
    if not raw or not raw.strip():
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("REC_WEIGHTS must be a JSON object")
    out = {}
    for scene, weights in data.items():
        if scene not in DEFAULT_WEIGHTS:
            # 场景名拼错（如 "relatd"）要直接报错：悄悄落到 home 上会改掉首页排序
            raise ValueError(f"REC_WEIGHTS has unknown scene {scene!r}; expected one of {', '.join(DEFAULT_WEIGHTS)}")
        if not isinstance(weights, dict):
            raise ValueError(f"REC_WEIGHTS[{scene}] must be a JSON object")
        for name, value in weights.items():
            if name not in FEATURES:
                raise ValueError(f"REC_WEIGHTS[{scene}] has unknown feature {name!r}")
            out.setdefault(scene, {})[name] = float(value)
    return out


@dataclass(frozen=True)
class Settings:
    env: str = "dev"
    service_key: str = ""
    min_key_length: int = 16

    mysql_host: str = "mysql"
    mysql_port: int = 3306
    mysql_user: str = "vod"
    mysql_password: str = ""
    mysql_db: str = "rec"
    mysql_pool_size: int = 8

    redis_url: str = "redis://redis:6379/0"
    redis_prefix: str = "rec:"

    amqp_url: str = "amqp://guest:guest@rabbitmq:5672/%2F"
    mq_enabled: bool = True
    mq_exchange: str = "rec.events"
    catalog_routing_key: str = "rec.catalog.upsert"
    behavior_routing_key: str = "rec.behavior.v1"

    jobs_interval_seconds: float = 300.0
    heat_half_life_days: float = 3.0
    heat_window_days: int = 7
    i2i_window_days: int = 30
    i2i_fanout: int = 50
    i2i_min_users: int = 2

    tag_channel: str = "auto"
    weights: dict = field(default_factory=lambda: {k: dict(v) for k, v in DEFAULT_WEIGHTS.items()})

    max_limit: int = 50
    default_limit: int = 20
    recall_size: int = 200
    impression_decay: float = 0.45
    freshness_half_life_days: float = 7.0
    completed_downweight: float = 0.15
    continue_boost: float = 1.25
    explore_ratio: float = 0.1
    max_adjacent_same_tag: int = 2
    # 全站行为聚合（排序特征）在进程内缓存多少秒；0 = 每个请求都查库
    stats_cache_seconds: float = 30.0

    @classmethod
    def from_env(cls) -> "Settings":
        weights = {k: dict(v) for k, v in DEFAULT_WEIGHTS.items()}
        for scene, override in _parse_weights(os.environ.get("REC_WEIGHTS", "")).items():
            weights[scene].update(override)
        return cls(
            env=os.environ.get("VOD_ENV", "dev") or "dev",
            service_key=os.environ.get("REC_SERVICE_KEY", "") or "",
            min_key_length=_int("REC_MIN_KEY_LENGTH", 16),
            mysql_host=os.environ.get("MYSQL_HOST", "mysql"),
            mysql_port=_int("MYSQL_PORT", 3306),
            mysql_user=os.environ.get("MYSQL_USER", "vod"),
            mysql_password=os.environ.get("MYSQL_PASSWORD", "") or "",
            mysql_db=os.environ.get("REC_MYSQL_DB", "rec") or "rec",
            mysql_pool_size=_int("REC_MYSQL_POOL_SIZE", 8),
            redis_url=os.environ.get("REDIS_URL", "redis://redis:6379/0"),
            redis_prefix=os.environ.get("REC_REDIS_PREFIX", "rec:") or "rec:",
            amqp_url=os.environ.get("AMQP_URL", "amqp://guest:guest@rabbitmq:5672/%2F"),
            mq_enabled=_bool("REC_MQ_ENABLED", True),
            mq_exchange=os.environ.get("REC_MQ_EXCHANGE", "rec.events") or "rec.events",
            catalog_routing_key=os.environ.get("REC_CATALOG_ROUTING_KEY", "rec.catalog.upsert"),
            behavior_routing_key=os.environ.get("REC_BEHAVIOR_ROUTING_KEY", "rec.behavior.v1"),
            jobs_interval_seconds=_float("REC_JOBS_INTERVAL_SECONDS", 300.0),
            heat_half_life_days=_float("REC_HEAT_HALF_LIFE_DAYS", 3.0),
            heat_window_days=_int("REC_HEAT_WINDOW_DAYS", 7),
            i2i_window_days=_int("REC_I2I_WINDOW_DAYS", 30),
            i2i_fanout=_int("REC_I2I_FANOUT", 50),
            i2i_min_users=_int("REC_I2I_MIN_USERS", 2),
            tag_channel=(os.environ.get("REC_TAG_CHANNEL", "auto") or "auto").strip().lower(),
            weights=weights,
            max_limit=_int("REC_MAX_LIMIT", 50),
            default_limit=_int("REC_DEFAULT_LIMIT", 20),
            recall_size=_int("REC_RECALL_SIZE", 200),
            impression_decay=_float("REC_IMPRESSION_DECAY", 0.45),
            freshness_half_life_days=_float("REC_FRESHNESS_HALF_LIFE_DAYS", 7.0),
            completed_downweight=_float("REC_COMPLETED_DOWNWEIGHT", 0.15),
            continue_boost=_float("REC_CONTINUE_BOOST", 1.25),
            explore_ratio=_float("REC_EXPLORE_RATIO", 0.1),
            max_adjacent_same_tag=_int("REC_MAX_ADJACENT_SAME_TAG", 2),
            stats_cache_seconds=_float("REC_STATS_CACHE_SECONDS", 30.0),
        )

    def weights_for(self, scene: str) -> dict:
        base = dict(self.weights.get("home", DEFAULT_WEIGHTS["home"]))
        if scene in self.weights:
            base.update(self.weights[scene])
        return base

    def resolve_service_key(self, warn=None) -> str:
        """返回真正用于比较的 service key；非 dev 下不合法直接抛错（进程退出）。"""
        key = (self.service_key or "").strip()
        is_dev = (self.env or "dev").strip().lower() in ("dev", "local", "test")
        if key and key.lower() != "dev" and len(key) >= self.min_key_length:
            return key
        if is_dev:
            if warn is not None and key != DEV_SERVICE_KEY:
                warn("REC_SERVICE_KEY missing or weak; dev fallback is in use")
            return DEV_SERVICE_KEY
        raise RuntimeError(
            "REC_SERVICE_KEY must be set to at least "
            f"{self.min_key_length} characters outside dev (VOD_ENV={self.env!r}); "
            "generate one with `openssl rand -hex 32` and put it in .env"
        )
