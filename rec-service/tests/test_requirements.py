"""依赖清单的静态检查。不需要装包，只读 requirements 文件。

这一组检查存在的理由：pymysql 连 MySQL 8 的默认认证方式（caching_sha2_password）需要
``cryptography``，缺了它 rec-service 在 compose 里一启动就退出，而单测全过（测试用内存 store）。
同样的依赖 api/、worker/ 也有；这是 Compose live 里真的踩到过的坑，所以在这里钉住。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REC_REQ = ROOT / "rec-service" / "requirements.txt"


def _packages(path: Path) -> dict[str, str]:
    out = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        name, _, version = line.partition("==")
        out[name.strip().lower()] = version.strip()
    return out


def test_mysql_driver_has_sha2_support():
    packages = _packages(REC_REQ)
    assert "pymysql" in packages
    assert "cryptography" in packages, "pymysql needs cryptography for MySQL 8 caching_sha2_password"


def test_same_pinned_versions_as_api_and_worker():
    """和 api/、worker/ 共用同一批版本，避免同一个栈里三个 Python 服务各跑一套。"""
    rec = _packages(REC_REQ)
    for rel in ("api", "worker"):
        other = _packages(ROOT / rel / "requirements.txt")
        for name in ("pymysql", "redis", "pika", "cryptography", "prometheus-client"):
            assert rec[name] == other[name], f"{rel} pins {name} {other[name]}, rec-service pins {rec[name]}"


def test_runtime_requirements_include_what_the_app_imports():
    packages = _packages(REC_REQ)
    for name in ("fastapi", "uvicorn", "pydantic", "pymysql", "redis", "pika", "prometheus-client"):
        assert name in packages, name


def test_dev_requirements_extend_runtime():
    text = (ROOT / "rec-service" / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "-r requirements.txt" in text
    assert "httpx" in text and "pytest" in text
