#!/usr/bin/env python3
"""把 vod-api 的 JaCoCo 报告（jacoco.xml）汇总成几行文字，本地和 CI 用同一个脚本。

只报告、不设门槛：覆盖率多少都返回 0。报告文件不存在才返回 2，那说明 mvn test 没有接上 JaCoCo，
是构建配置坏了，不是覆盖率低。

用法：python3 scripts/jacoco_summary.py [vod-api/target/site/jacoco/jacoco.xml]
设置了 GITHUB_STEP_SUMMARY（GitHub Actions）时同时写进步骤摘要。
"""

import os
import sys
import xml.etree.ElementTree as ET

DEFAULT = os.path.join("vod-api", "target", "site", "jacoco", "jacoco.xml")
TOTAL_KINDS = ("INSTRUCTION", "BRANCH", "LINE", "METHOD", "CLASS")
QUALITY_GATE_PROBE = {'a':1}  # 反向验证门禁用，随后撤销：ruff format --check 应失败


def counters(element):
    out = {}
    for c in element.findall("counter"):
        missed, covered = int(c.get("missed")), int(c.get("covered"))
        out[c.get("type")] = (covered, missed + covered)
    return out


def pct(covered, total):
    return f"{100.0 * covered / total:5.1f}%" if total else "    -"


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT
    if not os.path.exists(path):
        print(f"JaCoCo 报告不存在：{path}（mvn test 应该会生成它）", file=sys.stderr)
        return 2
    # jacoco.xml 带 DOCTYPE，但不引用外部实体；标准库解析器不会去取外部 DTD。
    root = ET.parse(path).getroot()
    lines = ["vod-api JaCoCo 覆盖率（只报告，不设门槛）"]
    total = counters(root)
    for kind in TOTAL_KINDS:
        covered, all_ = total.get(kind, (0, 0))
        lines.append(f"  {kind:<12} {pct(covered, all_)}  {covered}/{all_}")
    lines.append("  按包（行 / 分支）：")
    for pkg in sorted(root.findall("package"), key=lambda p: p.get("name")):
        c = counters(pkg)
        line, branch = c.get("LINE", (0, 0)), c.get("BRANCH", (0, 0))
        lines.append(
            f"  {pkg.get('name'):<16} 行 {pct(*line)} ({line[0]}/{line[1]})  分支 {pct(*branch)} ({branch[0]}/{branch[1]})"
        )
    text = "\n".join(lines)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("```\n" + text + "\n```\n")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # 总数再出一条 notice 注解：注解在运行页上直接可见，也能不登录从 check-runs 接口读到
        totals = "，".join(f"{k} {pct(*total.get(k, (0, 0))).strip()}" for k in ("LINE", "BRANCH", "METHOD"))
        print(f"::notice title=JaCoCo（只报告）::{totals}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
