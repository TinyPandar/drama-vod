"""配置：权重覆盖、service key 的 dev 兜底与生产拒绝启动。"""

from __future__ import annotations

import pytest

from app.config import DEV_SERVICE_KEY, Settings


def test_service_key_dev_fallback():
    settings = Settings(env="dev", service_key="")
    assert settings.resolve_service_key() == DEV_SERVICE_KEY


def test_service_key_requires_strong_value_outside_dev():
    for weak in ("", "dev", "short"):
        with pytest.raises(RuntimeError) as ctx:
            Settings(env="prod", service_key=weak, min_key_length=16).resolve_service_key()
        assert "REC_SERVICE_KEY" in str(ctx.value)
        assert "openssl rand -hex 32" in str(ctx.value)


def test_service_key_accepts_strong_value():
    key = "0123456789abcdef0123456789abcdef"
    assert Settings(env="prod", service_key=key).resolve_service_key() == key


def test_weights_partial_override_from_env(monkeypatch):
    monkeypatch.setenv("REC_WEIGHTS", '{"home": {"heat": 9.0}, "next": {"freshness": 0.0}}')
    settings = Settings.from_env()
    assert settings.weights_for("home")["heat"] == 9.0
    assert settings.weights_for("home")["click"] == 1.0  # 没覆盖的保留默认
    assert settings.weights_for("next")["freshness"] == 0.0


def test_weights_reject_unknown_feature(monkeypatch):
    monkeypatch.setenv("REC_WEIGHTS", '{"home": {"magic": 1.0}}')
    with pytest.raises(ValueError):
        Settings.from_env()


def test_weights_reject_unknown_scene(monkeypatch):
    # 拼错的场景名不能悄悄改到 home 的权重上
    monkeypatch.setenv("REC_WEIGHTS", '{"relatd": {"heat": 0.0}}')
    with pytest.raises(ValueError, match="relatd"):
        Settings.from_env()


def test_settings_from_env_defaults(monkeypatch):
    for name in ("REC_MQ_ENABLED", "REC_TAG_CHANNEL", "REC_REDIS_PREFIX", "REC_WEIGHTS"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings.from_env()
    assert settings.mq_enabled is True
    assert settings.tag_channel == "auto"
    assert settings.redis_prefix == "rec:"
    assert settings.weights_for("home")["click"] == 1.0
