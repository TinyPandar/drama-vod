"""MQ 消费逻辑：不连 broker，直接调回调，确认与 HTTP 入口共用同一份入库逻辑。"""

from __future__ import annotations

import json

from app.api import Runtime
from app.mq import Consumer


class FakeChannel:
    def __init__(self):
        self.acked = []
        self.rejected = []

    def basic_ack(self, tag):
        self.acked.append(tag)

    def basic_reject(self, tag, requeue=False):
        self.rejected.append((tag, requeue))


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
