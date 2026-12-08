"""热度口径的唯一来源：离线重算（``jobs.heat_scores``）和在线增量（``RecCache.bump_events``）共用。

两处各写一份权重会慢慢对不上（曾经 cover_click 一边 0.5 一边 0.6），所以只在这里定义。
"""

from __future__ import annotations

# 每种行为对热度的贡献。progress 只用来判断「开播过」，不计热度。
HEAT_EVENT_WEIGHTS: dict[str, float] = {
    "impression": 0.05,
    "cover_click": 0.6,
    "rec_click": 0.6,
    "play_start": 1.0,
    "complete": 2.0,
    "next_ep": 1.0,
    "unlock": 3.0,
}


def decay_factor(age_seconds: float, half_life_days: float) -> float:
    """按事件年龄的指数衰减：年龄等于半衰期时权重减半，未来时间按 0 岁处理。"""
    half_life_seconds = max(0.1, float(half_life_days)) * 86400.0
    return 0.5 ** (max(0.0, float(age_seconds)) / half_life_seconds)
