#!/usr/bin/env python3
"""压测辅助（plan/capacity）：准备压测数据、刷新签名地址、跑上传 + 转码吞吐。

在 Compose 网络里、用 worker 镜像运行（镜像里有 Python 3.12 和 ffmpeg；不需要宿主机装任何东西）：

  docker compose run --rm --no-deps -v "$PWD/loadtest:/loadtest:ro" -v "$PWD/data/capacity:/data" \
      worker python /loadtest/vodload.py fixtures --assets 24 --seconds 30
  ... vodload.py urls             # 重新签 HLS 地址（签名有效期最长 1 小时，每轮压测前刷新）
  ... vodload.py transcode --count 8 --seconds 30

loadtest/run.sh 会替你拼好这些命令。只用标准库。不读也不打印任何口令：租户 Key 用的是 Compose 里的开发默认
VOD_DEV_API_KEY（缺省 dev-demo-key，仓库里公开的开发值），上传网关地址按 Compose 服务名访问。
输出写到 /data（宿主机 data/capacity/，被 .gitignore 忽略）。
"""
import argparse, json, os, statistics, subprocess, sys, tempfile, threading, time, urllib.error, urllib.parse, urllib.request

BASE = os.environ.get("LOAD_BASE", "http://nginx:8080")
UPLOAD_GW = os.environ.get("LOAD_UPLOAD_GW", "http://nginx:9000")
KEY = os.environ.get("VOD_DEV_API_KEY") or "dev-demo-key"
OUT = os.environ.get("LOAD_OUT", "/data")
ACTIVE_JOB_STATES = ("PENDING", "RETRYING", "RUNNING")  # 与 vod/asset/AssetLifecycle.ACTIVE_JOBS 一致


def http(method, path, body=None, key=KEY, headers=None, data=None, timeout=60):
    url = path if path.startswith("http") else BASE + path
    headers = dict(headers or {})
    if key:
        headers["X-Api-Key"] = key
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def js(raw):
    try:
        return json.loads(raw or b"{}")
    except ValueError:
        return {}


def make_source(seconds, path):
    """固定规格片源：720x1280 竖屏 30fps testsrc2 + 440Hz 正弦音，x264 默认参数。内容确定，不依赖外部素材。"""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", str(seconds),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path], check=True)


def put_presigned(put_url, path):
    """预签名地址里的 host 是浏览器看到的（localhost:<UPLOAD_PORT>）。在 Compose 网络里改连 nginx:9000，
    但 Host 头保持原值：上传网关原样转发 Host，MinIO 的 V4 签名要用它。"""
    u = urllib.parse.urlsplit(put_url)
    gw = urllib.parse.urlsplit(UPLOAD_GW)
    target = urllib.parse.urlunsplit((gw.scheme, gw.netloc, u.path, u.query, ""))
    with open(path, "rb") as f:
        body = f.read()
    req = urllib.request.Request(target, data=body, method="PUT",
                                 headers={"Host": u.netloc, "Content-Type": "video/mp4"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"PUT {resp.status}")


def core_upload(src):
    """开会话 → PUT → complete，返回 (asset_id, job_id, complete 时刻)。"""
    st, raw = http("POST", "/api/v1/uploads", {"encrypted": False, "filename": "load.mp4"})
    opened = js(raw)
    if st != 200:
        raise RuntimeError(f"open upload {st} {raw[:200]!r}")
    put_presigned(opened["put_url"], src)
    st, raw = http("POST", f"/api/v1/uploads/{opened['session_id']}/complete")
    if st != 200:
        raise RuntimeError(f"complete {st} {raw[:200]!r}")
    return opened["asset_id"], js(raw).get("job_id"), time.time()


def wait_status(path, field, done, timeout, key=KEY):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st, raw = http("GET", path, key=key)
        v = js(raw).get(field)
        if v in done:
            return v
        time.sleep(1)
    return None


def first_uris(text):
    return [l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")]


def hls_urls(asset_id):
    """签一个 1 小时的 token，展开 master → 子列表 → 分片，返回全部路径（相对 BASE）。"""
    st, raw = http("POST", f"/api/v1/assets/{asset_id}/playback-token", {"ttl_seconds": 3600})
    tok = js(raw)
    if st != 200:
        raise RuntimeError(f"playback-token {asset_id}: {st}")
    master = tok["master_url"]
    base = master.rsplit("/", 1)[0] + "/"
    urls = [master]
    st, body = http("GET", master, key=None)
    for variant in first_uris(body.decode()):
        vurl = base + variant
        urls.append(vurl)
        vbase = vurl.rsplit("/", 1)[0] + "/"
        st, media = http("GET", vurl, key=None)
        urls.extend(vbase + seg for seg in first_uris(media.decode()))
    return urls


def cmd_fixtures(a):
    os.makedirs(OUT, exist_ok=True)
    src = os.path.join(tempfile.mkdtemp(), "src.mp4")
    make_source(a.seconds, src)
    assets = []
    for i in range(a.assets):
        asset_id, _, _ = core_upload(src)
        assets.append(asset_id)
        print(f"core asset {i + 1}/{a.assets}: {asset_id}", flush=True)
    # Demo：一部剧两集免费集，play 第 1 集时 Demo 会顺带为第 2 集签一次（真实的「预加载下一集」路径）
    st, raw = http("POST", "/api/dramas", {"title": "capacity-load"}, key=None)
    drama = js(raw)["drama_id"]
    episodes = []
    for ep_no in (1, 2):
        st, raw = http("POST", f"/api/dramas/{drama}/episodes", {"ep_no": ep_no, "title": f"load {ep_no}"}, key=None)
        eid = js(raw)["episode_id"]
        st, raw = http("POST", f"/api/episodes/{eid}/upload-url", key=None)
        up = js(raw)
        put_presigned(up["put_url"], src)
        st, raw = http("POST", f"/api/assets/{up['asset_id']}/complete", key=None)
        if st != 200:
            raise RuntimeError(f"demo complete {st}")
        episodes.append({"episode_id": eid, "asset_id": up["asset_id"]})
    print("waiting READY ...", flush=True)
    for asset_id in assets:
        s = wait_status(f"/api/v1/assets/{asset_id}", "status", ("READY", "FAILED"), a.timeout)
        if s != "READY":
            raise SystemExit(f"core asset {asset_id} not READY: {s}")
    for ep in episodes:
        deadline = time.time() + a.timeout
        s = None
        while time.time() < deadline:
            http("GET", f"/api/assets/{ep['asset_id']}", key=None)  # 顺带让 Demo 同步这一集的状态
            s = js(http("GET", f"/api/episodes/{ep['episode_id']}", key=None)[1]).get("episode", {}).get("status")
            if s in ("READY", "FAILED"):
                break
            time.sleep(1)
        if s != "READY":
            raise SystemExit(f"demo episode {ep} not READY: {s}")
    fx = {"created_at": int(time.time()), "source_seconds": a.seconds, "core_assets": assets,
          "demo_drama": drama, "demo_episodes": episodes}
    with open(os.path.join(OUT, "fixtures.json"), "w") as f:
        json.dump(fx, f, indent=1)
    print(f"fixtures: {len(assets)} core assets, demo episodes {[e['episode_id'] for e in episodes]}")
    cmd_urls(a)


def cmd_urls(a):
    with open(os.path.join(OUT, "fixtures.json")) as f:
        fx = json.load(f)
    urls = []
    for asset_id in fx["core_assets"]:
        urls.extend(hls_urls(asset_id))
    with open(os.path.join(OUT, "hls_urls.json"), "w") as f:
        json.dump({"signed_at": int(time.time()), "urls": urls}, f)
    kinds = {"m3u8": sum(u.endswith(".m3u8") for u in urls)}
    kinds["segments"] = len(urls) - kinds["m3u8"]
    print(f"hls urls: {len(urls)} ({kinds})")


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def cmd_transcode(a):
    """一批 count 个同规格片源同时上传并 complete，之后每 0.5 秒轮询任务状态：
    排队时间 = 首次看到 RUNNING − complete；转码时间 = 终态 − 首次 RUNNING；端到端 = 终态 − complete。
    时间分辨率受轮询间隔限制（±0.5 秒）。"""
    os.makedirs(OUT, exist_ok=True)
    src = os.path.join(tempfile.mkdtemp(), "src.mp4")
    make_source(a.seconds, src)
    jobs, lock, errors = [], threading.Lock(), []

    def one():
        try:
            asset_id, job_id, t0 = core_upload(src)
            with lock:
                jobs.append({"asset_id": asset_id, "job_id": job_id, "t_complete": t0})
        except Exception as e:  # noqa: BLE001 — 记下来如实报告
            with lock:
                errors.append(repr(e)[:200])

    t_start = time.time()
    threads = [threading.Thread(target=one) for _ in range(a.count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    pending = {j["job_id"]: j for j in jobs}
    deadline = time.time() + a.timeout
    while pending and time.time() < deadline:
        for job_id, j in list(pending.items()):
            st, raw = http("GET", f"/api/v1/jobs/{job_id}")
            s = js(raw).get("status")
            now = time.time()
            if s == "RUNNING" and "t_running" not in j:
                j["t_running"] = now
            if s and s not in ACTIVE_JOB_STATES:  # 终态（成功 / 失败 / 取消），成功与否最后按资产 READY 判断
                j["t_done"], j["final"] = now, s
                j.setdefault("t_running", now)  # 两次轮询之间就跑完的短任务：排队时间按上界算
                del pending[job_id]
        time.sleep(0.5)
    t_end = max([j.get("t_done", time.time()) for j in jobs] or [time.time()])
    for j in jobs:
        if "t_done" in j:
            j["asset_status"] = js(http("GET", f"/api/v1/assets/{j['asset_id']}")[1]).get("status")
    ok = [j for j in jobs if j.get("asset_status") == "READY"]
    queue = [j["t_running"] - j["t_complete"] for j in ok]
    work = [j["t_done"] - j["t_running"] for j in ok]
    e2e = [j["t_done"] - j["t_complete"] for j in ok]
    span = t_end - t_start
    res = {"count": a.count, "source_seconds": a.seconds, "succeeded": len(ok),
           "failed_or_timeout": a.count - len(ok), "upload_errors": errors, "wall_seconds": round(span, 1),
           "jobs_per_minute": round(len(ok) / span * 60, 2) if span else None,
           "source_minutes_per_minute": round(len(ok) * a.seconds / 60 / span * 60, 3) if span else None,
           "queue_s": {"p50": pct(queue, 50), "p95": pct(queue, 95), "max": max(queue, default=None)},
           "transcode_s": {"p50": pct(work, 50), "p95": pct(work, 95), "mean": statistics.mean(work) if work else None},
           "e2e_s": {"p50": pct(e2e, 50), "p95": pct(e2e, 95), "max": max(e2e, default=None)},
           "jobs": jobs}
    name = a.name or f"transcode_{int(t_start)}"
    with open(os.path.join(OUT, name + ".json"), "w") as f:
        json.dump(res, f, indent=1)
    print(json.dumps({k: v for k, v in res.items() if k != "jobs"}, indent=1))
    if len(ok) != a.count:
        sys.exit(1)


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fixtures")
    f.add_argument("--assets", type=int, default=24)
    f.add_argument("--seconds", type=int, default=30)
    f.add_argument("--timeout", type=int, default=1800)
    sub.add_parser("urls")
    t = sub.add_parser("transcode")
    t.add_argument("--count", type=int, default=8)
    t.add_argument("--seconds", type=int, default=30)
    t.add_argument("--timeout", type=int, default=3600)
    t.add_argument("--name", default="")
    a = p.parse_args()
    {"fixtures": cmd_fixtures, "urls": cmd_urls, "transcode": cmd_transcode}[a.cmd](a)


if __name__ == "__main__":
    main()
