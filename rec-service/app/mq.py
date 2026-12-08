"""RabbitMQ 消费：``rec.catalog.upsert`` 与 ``rec.behavior.v1``。

和 worker 的做法一致：声明 durable 队列 + 死信，手动 ack，解析失败直接 reject 不重投（坏消息不能堵队）。
库暂时不可用时消息 nack 回队列并退避重连，不进死信；批量事件里的坏事件单独进死信，好事件照常入库。
消息体就是 HTTP 契约的同一份 JSON，所以 MQ 与 HTTP 两条入口共用 upsert / 入库逻辑。
"""

from __future__ import annotations

import json
import threading

import pika

from .logging import log

Q_CATALOG = "rec.catalog.upsert"
Q_BEHAVIOR = "rec.behavior.v1"
MIN_BACKOFF_SECONDS = 2.0
MAX_BACKOFF_SECONDS = 30.0


class Consumer:
    def __init__(self, runtime):
        self.runtime = runtime
        self.settings = runtime.settings
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._conn = None
        self._delay = MIN_BACKOFF_SECONDS

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="rec-mq", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            if self._conn is not None and self._conn.is_open:
                self._conn.add_callback_threadsafe(self._conn.close)
        except Exception as exc:  # 关闭时连接已经断了不算错误
            log("rec_mq_close_error", err=str(exc)[:200])

    # ---- 连接 ----
    def _connect(self):
        params = pika.URLParameters(self.settings.amqp_url)
        params.heartbeat = 30
        params.blocked_connection_timeout = 10
        conn = pika.BlockingConnection(params)
        channel = conn.channel()
        channel.exchange_declare(self.settings.mq_exchange, exchange_type="topic", durable=True)
        for queue, routing in (
            (Q_CATALOG, self.settings.catalog_routing_key),
            (Q_BEHAVIOR, self.settings.behavior_routing_key),
        ):
            # 先声明死信队列：没有它，被 reject 的消息会被默认交换机直接丢掉
            channel.queue_declare(f"{queue}.dlq", durable=True)
            channel.queue_declare(
                queue,
                durable=True,
                arguments={"x-dead-letter-exchange": "", "x-dead-letter-routing-key": f"{queue}.dlq"},
            )
            channel.queue_bind(queue, self.settings.mq_exchange, routing)
        channel.basic_qos(prefetch_count=100)
        return conn, channel

    def _run(self) -> None:
        while not self._stop.is_set():
            conn = None
            try:
                conn, channel = self._connect()
                self._conn = conn
                channel.basic_consume(Q_CATALOG, self._on_catalog, auto_ack=False)
                channel.basic_consume(Q_BEHAVIOR, self._on_behavior, auto_ack=False)
                log("rec_mq_connected", exchange=self.settings.mq_exchange)
                while not self._stop.is_set():
                    conn.process_data_events(time_limit=1.0)
            except TransientFailure as exc:
                # 下游（MySQL）暂时不可用：消息已经 nack 回队列。断开连接让预取的消息也回队，
                # 按退避等一会儿再连，别在库挂着的时候空转重投。
                log("rec_mq_backoff", err=str(exc)[:200], wait=self._delay)
            except Exception as exc:
                log("rec_mq_error", err=str(exc)[:200])
            finally:
                _close_quietly(conn)
            if self._stop.is_set():
                break
            self._stop.wait(self._delay)
            # 退避只在「成功处理过一条消息」后才重置（见 _handle）：连上 broker 不代表库恢复了
            self._delay = min(self._delay * 2, MAX_BACKOFF_SECONDS)

    # ---- 回调 ----
    def _on_catalog(self, channel, method, properties, body: bytes) -> None:
        from pydantic import ValidationError

        from .models import CatalogUpsert

        try:
            payload = json.loads(body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("catalog message must be a JSON object")
            doc = CatalogUpsert(**payload)
        except (ValueError, ValidationError) as exc:  # JSONDecodeError / UnicodeDecodeError 都是 ValueError
            log("rec_mq_bad_message", queue=Q_CATALOG, err=str(exc)[:200])
            channel.basic_reject(method.delivery_tag, requeue=False)
            return
        self._handle(channel, method, Q_CATALOG, lambda: self.runtime.ingestor.upsert_catalog(doc))

    def _on_behavior(self, channel, method, properties, body: bytes) -> None:
        from pydantic import ValidationError

        from .models import BehaviorEvent

        try:
            payload = json.loads(body.decode("utf-8"))
        except ValueError as exc:
            log("rec_mq_bad_message", queue=Q_BEHAVIOR, err=str(exc)[:200])
            channel.basic_reject(method.delivery_tag, requeue=False)
            return

        events = payload.get("events") if isinstance(payload, dict) else None
        if events is None:
            events = [payload]
        if not isinstance(events, list):
            events = [events]
        # 逐条校验：一条坏事件（比如未知 event_type）不能把同批的好事件一起送进死信
        parsed, invalid = [], []
        for event in events:
            try:
                if not isinstance(event, dict):
                    raise ValueError("event must be a JSON object")
                parsed.append(BehaviorEvent(**event))
            except (ValueError, ValidationError) as exc:
                invalid.append({"event": event, "error": str(exc)[:300]})
        if not parsed:
            log("rec_mq_bad_message", queue=Q_BEHAVIOR, err=invalid[0]["error"] if invalid else "empty batch")
            channel.basic_reject(method.delivery_tag, requeue=False)
            return

        def handle():
            self.runtime.ingestor.add_events(parsed)
            if invalid:
                # 好事件入库之后再把坏的单独投进死信，方便排查和重放；
                # 入库失败重投时不会重复投死信
                channel.basic_publish(
                    exchange="",
                    routing_key=f"{Q_BEHAVIOR}.dlq",
                    body=json.dumps({"events": [i["event"] for i in invalid], "errors": invalid}, ensure_ascii=False),
                    properties=pika.BasicProperties(delivery_mode=2, content_type="application/json"),
                )
                log("rec_mq_partial_batch", queue=Q_BEHAVIOR, ok=len(parsed), dead_lettered=len(invalid))

        self._handle(channel, method, Q_BEHAVIOR, handle)

    def _handle(self, channel, method, queue: str, fn) -> None:
        """跑入库逻辑并决定 ack / 重投 / 死信。

        - 成功 → ack；
        - 连不上库 / 超时（暂时性）→ nack 回队列，并抛 ``TransientFailure`` 让消费循环退避重连；
        - 其它错误（数据本身有问题，重投也不会好）→ reject 进死信，坏消息不能堵队。
        """
        try:
            fn()
        except Exception as exc:
            if _is_transient(exc):
                log("rec_mq_handler_retry", queue=queue, err=str(exc)[:300])
                channel.basic_nack(method.delivery_tag, requeue=True)
                raise TransientFailure(str(exc)) from exc
            log("rec_mq_handler_failed", queue=queue, err=str(exc)[:300])
            channel.basic_reject(method.delivery_tag, requeue=False)
            return
        channel.basic_ack(method.delivery_tag)
        self._delay = MIN_BACKOFF_SECONDS


class TransientFailure(Exception):
    """下游暂时不可用，消息已经放回队列。"""


def _is_transient(exc: BaseException) -> bool:
    import pymysql

    return isinstance(exc, (pymysql.err.OperationalError, pymysql.err.InterfaceError, ConnectionError, TimeoutError))


def _close_quietly(conn) -> None:
    if conn is None:
        return
    try:
        if conn.is_open:
            conn.close()
    except Exception:  # 连接已经断了，关不掉不算错误
        pass
