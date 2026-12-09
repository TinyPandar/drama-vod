"""``python -m app.main`` 的入口；compose 里用 uvicorn 直接跑这个模块的 app 实例。"""

from __future__ import annotations

from .api import create_app

app = create_app()
