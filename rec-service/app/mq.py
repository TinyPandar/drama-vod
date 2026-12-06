"""RabbitMQ 消费：``rec.catalog.upsert`` 与 ``rec.behavior.v1``。

和 worker 的做法一致：声明 durable 队列 + 死信，手动 ack，解析失败直接 reject 不重投（坏消息不能堵队）。
消息体就是 HTTP 契约的同一份 JSON，所以 MQ 与 HTTP 两条入口共用 upsert / 入库逻辑。
"""

from __future__ import annotations

import json
import threading

import pika

from .logging import log

Q_CATALOG = "rec.catalog.upsert"
Q_BEHAVIOR = "rec.behavior.v1"


class Consumer:
    def __init__(self, runtime):
        self.runtime = runtime
        self.settings = runtime.settings
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._conn = None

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
        delay = 2.0
        while not self._stop.is_set():
            try:
                conn, channel = self._connect()
                self._conn = conn
                channel.basic_consume(Q_CATALOG, self._on_catalog, auto_ack=False)
                channel.basic_consume(Q_BEHAVIOR, self._on_behavior, auto_ack=False)
                log("rec_mq_connected", exchange=self.settings.mq_exchange)
                delay = 2.0
                while not self._stop.is_set():
                    conn.process_data_events(time_limit=1.0)
                conn.close()
            except Exception as exc:
                log("rec_mq_error", err=str(exc)[:200])
                if self._stop.is_set():
                    break
                self._stop.wait(delay)
                delay = min(delay * 2, 30.0)

    # ---- 回调 ----
    def _on_catalog(self, channel, method, properties, body: bytes) -> None:
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception as exc:
            log("rec_mq_bad_message", queue=Q_CATALOG, err=str(exc)[:200])
            channel.basic_reject(method.delivery_tag, requeue=False)
            return
        try:
            from .models import CatalogUpsert

            self.runtime.ingestor.upsert_catalog(CatalogUpsert(**payload))
            channel.basic_ack(method.delivery_tag)
        except Exception as exc:
            log("rec_mq_handler_failed", queue=Q_CATALOG, err=str(exc)[:300])
            channel.basic_reject(method.delivery_tag, requeue=False)

    def _on_behavior(self, channel, method, properties, body: bytes) -> None:
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception as exc:
            log("rec_mq_bad_message", queue=Q_BEHAVIOR, err=str(exc)[:200])
            channel.basic_reject(method.delivery_tag, requeue=False)
            return
        try:
            from .models import BehaviorEvent

            events = payload.get("events") if isinstance(payload, dict) else None
            if events is None:
                events = [payload]
            parsed = [BehaviorEvent(**event) for event in events]
            self.runtime.ingestor.add_events(parsed)
            channel.basic_ack(method.delivery_tag)
        except Exception as exc:
            log("rec_mq_handler_failed", queue=Q_BEHAVIOR, err=str(exc)[:300])
            channel.basic_reject(method.delivery_tag, requeue=False)
