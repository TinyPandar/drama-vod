#!/usr/bin/env python3
"""用真实浏览器打开短剧播放页，确认 hls.js 真的在播（Playwright + Chromium，需要 compose 栈）。

  python3 scripts/browser_check.py [URL]        # 默认 http://localhost:8080/?ep=1&uid=7（e2e.py 建的第 1 集，免费）
  CHROME_BIN=/path/to/chrome python3 scripts/browser_check.py   # 改用本机 Chrome / Chromium / Edge
  BROWSER_CHECK_TIMEOUT=90 python3 scripts/browser_check.py     # 等待上限（秒），默认 60

依赖播放页（nginx/html/index.html）的约定：#v、#log、#gate、window.vodState，带 ?ep= 时自动 play()。
播放进度超过 1 秒才算通过；播放页弹出拦截层（要登录 / 要解锁 / 还在转码 / 播放中断）或超时都算失败，
失败时打印原因、vodState、播放进度和页面日志末尾。

以前这里直接起 google-chrome 手动走 CDP：固定 9333 端口和 /tmp/cdp 配置目录，只等 10 秒调试端口，
再固定睡 12 秒，最后不做任何判断。Chrome 起得慢就因为 `tabs` 未定义退出 1（CI 上时好时坏），
真播不了反而照样退出 0。现在和 player_live.py 一样由 Playwright 启动浏览器，轮询等播放推进。
"""

import json
import os
import sys

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080/?ep=1&uid=7"
# 首帧前要拿签名地址、拉 master 和分片，CI 上整套栈同时在跑，给足上限；条件一满足就返回，不会白等
TIMEOUT_MS = int(float(os.environ.get("BROWSER_CHECK_TIMEOUT", "60")) * 1000)

# 'playing'：播放进度超过 1 秒，真的在播；'gate'：播放页弹出了拦截层，已经放弃播放
OUTCOME_JS = """() => {
  const v = document.getElementById('v');
  if (v && v.currentTime > 1) return 'playing';
  const gate = document.getElementById('gate');
  if (gate && !gate.hidden) return 'gate';
  return false;
}"""

SNAPSHOT_JS = """() => {
  const v = document.getElementById('v');
  const gate = document.getElementById('gate');
  const text = id => { const el = document.getElementById(id); return el ? el.textContent.trim() : ''; };
  return {
    state: window.vodState || null,
    t: v ? Math.round(v.currentTime * 100) / 100 : null,
    paused: v ? v.paused : null,
    readyState: v ? v.readyState : null,
    hlsLoaded: !!window.Hls,
    gate: gate && !gate.hidden ? (text('gate-title') + ' ' + text('gate-sub')).trim() : null,
    log: text('log'),
  };
}"""


def run() -> tuple[str, dict, list[str]]:
    page_errors: list[str] = []
    with sync_playwright() as pw:
        launch = {"headless": True, "args": ["--autoplay-policy=no-user-gesture-required"]}
        if os.environ.get("CHROME_BIN"):
            launch["executable_path"] = os.environ["CHROME_BIN"]
        browser = pw.chromium.launch(**launch)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            # 不等 load：页面上的视频会一直在加载；DOMContentLoaded 时页面脚本已经调用了 play()
            page.goto(URL, wait_until="domcontentloaded", timeout=TIMEOUT_MS)
            try:
                outcome = page.wait_for_function(OUTCOME_JS, timeout=TIMEOUT_MS).json_value()
            except PlaywrightTimeout:
                outcome = "timeout"
            try:
                snapshot = page.evaluate(SNAPSHOT_JS)
            except Exception as exc:  # 页面崩了也要把判定结果带出去，别让这里的异常盖掉真正的原因
                snapshot = {"snapshotError": f"{type(exc).__name__}: {str(exc).strip()[:300]}"}
        finally:
            browser.close()
    return outcome, snapshot, page_errors


def fail(reason: str) -> int:
    print(f"\n== 结果：失败，{reason}", flush=True)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # Actions 的日志要登录才能看，注解是公开的：把原因写成注解，不登录也能知道为什么红
        message = reason.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::error title=browser_check.py::{message}", flush=True)
    return 1


def main() -> int:
    print("打开", URL, flush=True)
    try:
        outcome, snapshot, page_errors = run()
    except Exception as exc:  # 浏览器起不来 / 页面打不开
        detail = str(exc).strip()
        print(detail, flush=True)  # 完整报错（含 Playwright 的 call log）；结论行只放第一行
        first_line = detail.splitlines()[0] if detail else ""
        return fail(f"浏览器或页面没起来：{type(exc).__name__}: {first_line[:300]}")

    log_lines = (snapshot.pop("log", "") or "").splitlines()
    print(json.dumps(snapshot, ensure_ascii=False), flush=True)
    if log_lines:
        print("页面日志（末尾）：\n  " + "\n  ".join(log_lines[-15:]), flush=True)
    if page_errors:
        print("页面脚本错误：\n  " + "\n  ".join(page_errors[:5]), flush=True)

    state = snapshot.get("state") or {}
    if outcome == "playing":
        level = f"{state['level']}p" if state.get("level") else "未知"
        print(
            f"\n== 结果：通过，首帧 {state.get('firstFrameMs')} ms，播放到 {snapshot.get('t')} 秒，档位 {level}",
            flush=True,
        )
        return 0

    last = log_lines[-1] if log_lines else "（页面日志为空）"
    detail = f"vodState.errors={state.get('errors')}；最后一条日志：{last}"
    if snapshot.get("snapshotError"):
        detail += f"；读取页面状态失败：{snapshot['snapshotError']}"
    if outcome == "gate":
        return fail(f"播放页弹出拦截：{snapshot.get('gate')}；{detail}")
    hls = "已加载" if snapshot.get("hlsLoaded") else "没加载"
    return fail(
        f"{TIMEOUT_MS // 1000} 秒内没有开始播放：t={snapshot.get('t')} readyState={snapshot.get('readyState')} "
        f"paused={snapshot.get('paused')} hls.js={hls}；{detail}"
    )


if __name__ == "__main__":
    sys.exit(main())
