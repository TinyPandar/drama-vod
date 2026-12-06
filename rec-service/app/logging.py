"""一行一条 JSON 日志，风格与 api/common.py 的 log() 一致，方便同一个栈里一起 grep。"""

import json
import sys
import time


def log(event: str, **kw) -> None:
    print(
        json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "svc": "rec", "event": event, **kw}, ensure_ascii=False),
        file=sys.stdout,
        flush=True,
    )
