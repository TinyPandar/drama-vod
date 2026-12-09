"""MQ 消费逻辑：不连 broker，直接调回调，确认与 HTTP 入口共用同一份入库逻辑。"""

from __future__ import annotations

import json

import pymysql
import pytest

from app.api import Runtime
from app.mq import Consumer, TransientFailure


class FakeChannel:
    def __init__(self):
        self.acked = []
        self.rejected = []
        self.nacked = []
        self.published = []

    def basic_ack(self, tag):
        self.acked.append(tag)

    def basic_reject(self, tag, requeue=False):
        self.rejected.append((tag, requeue))

    def basic_nack(self, tag, requeue=True):
        self.nacked.append((tag, requeue))

    def basic_publish(self, exchange, routing_key, body, properties=None):
        self.published.append((exchange, routing_key, json.loads(body)))


class FakeMethod:
    def __init__(self, tag):
        self.delivery_tag = tag


def _consumer(store, cache, settings) -> Consumer:
    return Consumer(Runtime(settings, store, cache))


def test_catalog_message_upserts(store, cache, settings):
    consumer = _consumer(store, cache, settings)
    channel = FakeChannel()
    body = json.dumps({"drama_id": 5, "title": "MQ 剧", "status": "ONLINE", "total_episodes": 8}).encode()
    consumer._on_catalog(channel, FakeMethod(1), None, body)
    assert channel.acked == [1]
    assert store.get_doc(5).title == "MQ 剧"


def test_behavior_message_is_idempotent(store, cache, settings):
    consumer = _consumer(store, cache, settings)
    body = json.dumps(
        {"events": [{"event_id": "mq-1", "event_type": "play_start", "user_id": 1, "drama_id": 5}]}
    ).encode()
    channel = FakeChannel()
    consumer._on_behavior(channel, FakeMethod(1), None, body)
    consumer._on_behavior(channel, FakeMethod(2), None, body)
    assert channel.acked == [1, 2]
    assert len(store.all_events()) == 1


def test_single_event_object_is_accepted(store, cache, settings):
    consumer = _consumer(store, cache, settings)
    body = json.dumps({"event_id": "mq-single", "event_type": "impression", "drama_id": 5}).encode()
    channel = FakeChannel()
    consumer._on_behavior(channel, FakeMethod(1), None, body)
    assert channel.acked == [1]


def test_bad_json_goes_to_dlq_without_requeue(store, cache, settings):
    consumer = _consumer(store, cache, settings)
    channel = FakeChannel()
    consumer._on_catalog(channel, FakeMethod(7), None, b"{not json")
    assert channel.rejected == [(7, False)]
    assert channel.acked == []


def test_unknown_event_type_goes_to_dlq(store, cache, settings):
    consumer = _consumer(store, cache, settings)
    body = json.dumps({"events": [{"event_id": "x", "event_type": "unknown"}]}).encode()
    channel = FakeChannel()
    consumer._on_behavior(channel, FakeMethod(8), None, body)
    assert channel.rejected == [(8, False)]


def _behavior(*events) -> bytes:
    return json.dumps({"events": list(events)}).encode()


def test_mysql_outage_requeues_instead_of_dead_lettering(store, cache, settings, monkeypatch):
    """库暂时连不上：消息回队列等重试，不能进死信丢掉。"""
    consumer = _consumer(store, cache, settings)

    def down(*_args, **_kwargs):
        raise pymysql.err.OperationalError(2003, "Can't connect to MySQL server")

    monkeypatch.setattr(store, "add_events", down)
    monkeypatch.setattr(store, "upsert_catalog", down)
    channel = FakeChannel()
    with pytest.raises(TransientFailure):  # 让消费循环断开重连、按退避等待
        consumer._on_behavior(channel, FakeMethod(3), None, _behavior({"event_id": "e", "event_type": "play_start"}))
    with pytest.raises(TransientFailure):
        consumer._on_catalog(channel, FakeMethod(4), None, json.dumps({"drama_id": 5}).encode())
    assert channel.nacked == [(3, True), (4, True)]
    assert channel.rejected == []
    assert channel.acked == []


def test_data_error_still_goes_to_dlq(store, cache, settings, monkeypatch):
    """数据本身有问题（重投也不会好）：仍然进死信，不能堵住队列。"""
    consumer = _consumer(store, cache, settings)

    def bad(*_args, **_kwargs):
        raise pymysql.err.DataError(1406, "Data too long for column")

    monkeypatch.setattr(store, "add_events", bad)
    channel = FakeChannel()
    consumer._on_behavior(channel, FakeMethod(5), None, _behavior({"event_id": "e", "event_type": "play_start"}))
    assert channel.rejected == [(5, False)]
    assert channel.nacked == []


def test_one_bad_event_does_not_dead_letter_the_batch(store, cache, settings):
    consumer = _consumer(store, cache, settings)
    channel = FakeChannel()
    body = _behavior(
        {"event_id": "ok-1", "event_type": "play_start", "user_id": 1, "drama_id": 5},
        {"event_id": "bad-1", "event_type": "unknown"},
        {"event_id": "ok-2", "event_type": "complete", "user_id": 1, "drama_id": 5},
    )
    consumer._on_behavior(channel, FakeMethod(9), None, body)
    assert channel.acked == [9]
    assert channel.rejected == []
    assert {e["event_id"] for e in store.all_events()} == {"ok-1", "ok-2"}
    # 坏事件单独投进死信队列，带上原因，方便排查 / 重放
    assert len(channel.published) == 1
    exchange, routing_key, payload = channel.published[0]
    assert (exchange, routing_key) == ("", "rec.behavior.v1.dlq")
    assert [e["event_id"] for e in payload["events"]] == ["bad-1"]
    assert "unknown" in payload["errors"][0]["error"]


def test_non_object_catalog_message_goes_to_dlq(store, cache, settings):
    consumer = _consumer(store, cache, settings)
    channel = FakeChannel()
    consumer._on_catalog(channel, FakeMethod(10), None, b"[1, 2]")
    assert channel.rejected == [(10, False)]
