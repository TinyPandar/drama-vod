"""rec-service HTTP 入口。

只给 Demo 内部调用：鉴权只有 ``X-Rec-Service-Key``（服务 token，来自环境变量），不接受观众会话。
不暴露在 nginx 的播放路径上；播放链路（play token / HLS / key）完全不经过本服务。
"""

from __future__ import annotations

import hmac
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

from . import jobs as job_runner
from .cache import RecCache
from .config import Settings
from .ingest import Ingestor
from .logging import log
from .models import CatalogUpsert, EventBatch, RecommendRequest, RecommendResponse
from .service import RecommendService

HTTP_LAT = Histogram("rec_http_request_seconds", "rec-service latency", ["method", "route", "status"])
REC_REQ = Counter("rec_recommend_requests_total", "recommend requests", ["scene", "degraded"])
INGEST = Counter("rec_ingest_total", "ingest calls", ["kind", "result"])


class Runtime:
    """把 store / cache / settings 组装在一起；测试里可以直接替换成内存实现。"""

    def __init__(self, settings: Settings, store, cache: RecCache):
        self.settings = settings
        self.store = store
        self.cache = cache
        self.ingestor = Ingestor(store, cache, settings)
        self.service = RecommendService(store, cache, settings)
        self.service_key = settings.resolve_service_key(warn=lambda m: log("rec_config", detail=m))


runtime: Runtime | None = None


def get_runtime() -> Runtime:
    if runtime is None:  # pragma: no cover - 只有漏跑 create_app 才会走到
        raise HTTPException(503, "rec-service not initialised")
    return runtime


async def require_service_key(x_rec_service_key: str | None = Header(default=None)) -> None:
    rt = get_runtime()
    if not x_rec_service_key or not hmac.compare_digest(x_rec_service_key.encode(), rt.service_key.encode()):
        # 只接受服务 token；观众会话（Authorization: Bearer dsess1.…）不在这里处理
        raise HTTPException(401, "invalid rec service key")


def create_app(settings: Settings | None = None, store=None, cache: RecCache | None = None) -> FastAPI:
    global runtime

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        global runtime
        settings_ = settings or Settings.from_env()
        store_ = store or _mysql_store(settings_)
        cache_ = cache or _redis_cache(settings_)
        store_.migrate()
        runtime = Runtime(settings_, store_, cache_)
        log("rec_started", env=settings_.env, db=settings_.mysql_db, mq=settings_.mq_enabled)
        if settings_.mq_enabled:
            start_mq(runtime)
        if _jobs_enabled():
            start_jobs(runtime)
        try:
            yield
        finally:
            # 先停写入方（MQ 消费、离线任务），再关库连接
            stop_mq()
            stop_jobs()
            store_.close()

    app = FastAPI(title="drama-vod rec-service", version="0.1.0", lifespan=lifespan)
    app.state.settings_ref = settings

    @app.middleware("http")
    async def metrics_mw(request: Request, call_next):
        t0 = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        HTTP_LAT.labels(request.method, getattr(route, "path", "other"), response.status_code).observe(
            time.perf_counter() - t0
        )
        return response

    @app.get("/healthz")
    def healthz():
        rt = runtime
        ok = rt is not None and rt.store.ping()
        return JSONResponse({"ok": bool(ok), "service": "rec", "redis": _redis_ok(rt)}, status_code=200 if ok else 503)

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post(
        "/v1/recommend",
        response_model=RecommendResponse,
        dependencies=[Depends(require_service_key)],
    )
    def recommend(req: RecommendRequest):
        rt = get_runtime()
        try:
            result = rt.service.recommend(req)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        REC_REQ.labels(req.scene, str(result.degraded).lower()).inc()
        return result

    @app.post("/v1/events", dependencies=[Depends(require_service_key)])
    def ingest_events(batch: EventBatch):
        rt = get_runtime()
        result = rt.ingestor.add_events(batch.events)
        INGEST.labels("events", "ok").inc()
        return result

    @app.post("/v1/catalog/upsert", dependencies=[Depends(require_service_key)])
    def upsert_catalog(payload: CatalogUpsert):
        rt = get_runtime()
        result = rt.ingestor.upsert_catalog(payload)
        INGEST.labels("catalog", "ok").inc()
        return result

    return app


def _mysql_store(settings: Settings):
    from .mysql_store import MySqlStore

    return MySqlStore(settings)


def _redis_cache(settings: Settings) -> RecCache:
    import redis

    return RecCache(redis.Redis.from_url(settings.redis_url, decode_responses=True), settings.redis_prefix)


def _redis_ok(rt) -> bool:
    if rt is None:
        return False
    client = getattr(rt.cache, "client", None)
    if client is None:
        return False  # 内存 / 测试用的 cache：没有真实连接可探活
    try:
        return bool(client.ping())
    except Exception:
        return False


def _jobs_enabled() -> bool:
    import os

    return (os.environ.get("REC_JOBS_ENABLED", "0") or "0").strip().lower() in ("1", "true", "yes", "on")


# ---- MQ 与定时任务的线程（懒加载，测试里不启动） ----
_mq = None
_jobs = None


def start_mq(rt: Runtime) -> None:
    global _mq
    from .mq import Consumer

    _mq = Consumer(rt)
    _mq.start()


def stop_mq() -> None:
    global _mq
    if _mq is not None:
        _mq.stop()
        _mq = None


def start_jobs(rt: Runtime) -> None:
    global _jobs

    _jobs = job_runner.Scheduler(rt.store, rt.cache, rt.settings)
    _jobs.start()


def stop_jobs() -> None:
    global _jobs
    if _jobs is not None:
        _jobs.stop()
        _jobs = None


def _run_jobs_once() -> dict:  # pragma: no cover - 给运维手工调用
    rt = get_runtime()
    return job_runner.run_once(rt.store, rt.cache, rt.settings)
