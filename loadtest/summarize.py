#!/usr/bin/env python3
"""把一次压测目录（loadtest/run.sh 产出）汇总成 Markdown：k6 指标 + 压测期间各容器 CPU / 内存。只用标准库。

  python loadtest/summarize.py data/capacity/results/<run>

CPU% 是 docker stats 的口径：100% = 1 个逻辑核（本机 Docker 共 8 个，满载 800%）。
"""
import glob, json, os, re, statistics, sys

UNITS = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "kB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3}


def mem_mib(s):
    m = re.match(r"([\d.]+)\s*([A-Za-z]+)", s.split("/")[0].strip())
    return float(m.group(1)) * UNITS.get(m.group(2), 1) / 1024 ** 2 if m else 0.0


def service(name):
    # drama-vod-cap-vod-api-1 → vod-api#1（多副本时保留序号）
    m = re.match(r".*?-(api|vod-api|worker|nginx|mysql|redis|rabbitmq|minio|prometheus|lb)-(\d+)$", name)
    return f"{m.group(1)}#{m.group(2)}" if m else name


def k6_rows(run):
    rows = []
    for path in sorted(glob.glob(os.path.join(run, "k6*.json"))):
        d = json.load(open(path))
        m = d["metrics"]
        dur, reqs = m["http_req_duration"]["values"], m["http_reqs"]["values"]
        hit = m.get("cache_status{status:HIT}", {}).get("values", {}).get("count", 0)
        miss = m.get("cache_status{status:MISS}", {}).get("values", {}).get("count", 0)
        rows.append({
            "file": os.path.basename(path), "reqs": reqs["count"], "rps": reqs["rate"],
            "p50": dur["med"], "p95": dur["p(95)"], "p99": dur["p(99)"], "max": dur["max"],
            "err": m["http_req_failed"]["values"]["rate"],
            "vus": m.get("vus_max", {}).get("values", {}).get("max"),
            "secs": d.get("state", {}).get("testRunDurationMs", 0) / 1000,
            "mbps": m.get("data_received", {}).get("values", {}).get("rate", 0) * 8 / 1e6,
            "cache": f"HIT {hit} / MISS {miss}" if hit or miss else "",
        })
    return rows


def cgroup_cores(run):
    """cpu.txt：run.sh 在压测前后读的 cgroup usage_usec。返回 {服务: 平均核数}（精确，不受采样时机影响）。"""
    path = os.path.join(run, "cpu.txt")
    snaps = {"start": {}, "end": {}}
    if not os.path.exists(path):
        return {}
    for line in open(path):
        parts = line.split()
        if len(parts) == 4:
            snaps[parts[0]][service(parts[2])] = (float(parts[1]), int(parts[3]))
    out = {}
    for svc, (t0, u0) in snaps["start"].items():
        if svc in snaps["end"]:
            t1, u1 = snaps["end"][svc]
            if t1 > t0 and u1 >= u0:
                out[svc] = (u1 - u0) / 1e6 / (t1 - t0)
    return out


def stats_rows(run):
    per = {}
    path = os.path.join(run, "stats.jsonl")
    if not os.path.exists(path):
        return []
    for line in open(path):
        try:
            rec = json.loads(line)["s"]
        except (ValueError, KeyError):
            continue
        svc = service(rec["Name"])
        cpu = float(rec["CPUPerc"].rstrip("%") or 0)
        per.setdefault(svc, {"cpu": [], "mem": []})
        per[svc]["cpu"].append(cpu)
        per[svc]["mem"].append(mem_mib(rec["MemUsage"]))
    out = []
    for svc, v in sorted(per.items(), key=lambda kv: -statistics.mean(kv[1]["cpu"])):
        out.append((svc, statistics.mean(v["cpu"]), max(v["cpu"]), max(v["mem"]), len(v["cpu"])))
    return out


def main(run):
    print(f"### {os.path.basename(run.rstrip('/'))}\n")
    env = os.path.join(run, "env.txt")
    if os.path.exists(env):
        print("```\n" + "".join(l for l in open(env) if not l.startswith(("drama", " "))
                                 and ":" in l).strip() + "\n```\n")
    rows = k6_rows(run)
    if rows:
        print("| 文件 | 并发 | 时长 s | 请求数 | QPS | P50 ms | P95 ms | P99 ms | 错误率 | 接收 Mbit/s | 缓存 |")
        print("|---|---|---|---|---|---|---|---|---|---|---|")
        for r in rows:
            print(f"| {r['file']} | {r['vus']} | {r['secs']:.0f} | {r['reqs']} | {r['rps']:.1f} | {r['p50']:.1f} | "
                  f"{r['p95']:.1f} | {r['p99']:.1f} | {r['err'] * 100:.2f}% | {r['mbps']:.0f} | {r['cache']} |")
        if len(rows) > 1:
            tot = sum(r["reqs"] for r in rows)
            secs = sum(r["secs"] for r in rows)
            p95s = ", ".join("%.0f" % r["p95"] for r in rows)
            print(f"\n合计 {len(rows)} 轮：{tot} 请求 / {secs:.1f} 秒 = {tot / secs:.1f} QPS（含每轮启动开销）；"
                  f"P95 各轮 {p95s} ms")
        print()
    tc = glob.glob(os.path.join(run, "transcode.json"))
    if tc:
        d = json.load(open(tc[0]))
        print("```\n" + json.dumps({k: v for k, v in d.items() if k != "jobs"}, ensure_ascii=False, indent=1) + "\n```\n")
    st = stats_rows(run)
    cores = cgroup_cores(run)
    if st:
        print("| 容器 | 平均核数（cgroup，精确） | docker stats 瞬时峰值 % | 内存峰值 MiB | 采样数 |")
        print("|---|---|---|---|---|")
        st.sort(key=lambda s: -cores.get(s[0], 0))
        for svc, avg, mx, mem, n in st:
            c = cores.get(svc)
            print(f"| {svc} | {'%.2f' % c if c is not None else '-'} | {mx:.0f} | {mem:.0f} | {n} |")
        print(f"\n（平均核数 = 压测前后 cgroup usage_usec 之差 / 时间，含首尾几秒空闲，略偏低；本机 Docker 共 8 个逻辑核。"
              f"合计 {sum(cores.values()):.2f} 核）")


if __name__ == "__main__":
    main(sys.argv[1])
