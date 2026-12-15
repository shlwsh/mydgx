#!/usr/bin/env python3
"""Compact zero-dep concurrency ladder benchmark for Atlas / vLLM / SGLang (Python 3 stdlib)."""
import argparse, concurrent.futures as cf, http.client, itertools, json, statistics, sys, time, urllib.parse

CORPUS = [
    "Distributed consensus protocols balance fault tolerance against network round-trip latency.",
    "Modern GPU memory hierarchies pair high-bandwidth unified pools with fast on-chip scratchpads.",
    "Speculative decoding verifies multi-token draft blocks in parallel to cut memory-bound latency.",
    "Hybrid recurrent-attention models mix linear-time state updates with sparse full-context layers.",
    "Compilers lower tensor graphs into fused kernel schedules that eliminate redundant global reads.",
    "Urban transit planners balance peak headway, dwell time, and transfer friction across corridors.",
    "Acoustic engineers shape concert halls using slatted diffusers and broadband porous absorbers.",
    "Relational optimizers estimate join cardinality via histograms and multi-column sketches.",
]
TOPICS = [
    "a lock-free bounded ring buffer in Rust", "a zero-copy streaming JSON parser",
    "a copy-on-write B-tree index with range iterators", "a per-tenant token-bucket rate limiter",
    "a Chase-Lev work-stealing thread pool", "a compact bloom+cuckoo membership filter",
]
SEQ = itertools.count(1)

def make_prompt(isl, pclass, shared, prefix_blob):
    i = next(SEQ)
    if shared:
        return f"{prefix_blob}\n\n[Q#{i}] Give a detailed technical analysis with concrete examples; never repeat sentences."
    n = max(64, (isl - 24) * 4)
    buf = f"[req-{i:06d}] "
    j = (i * 5) % len(CORPUS)
    while len(buf) < n:
        buf += CORPUS[j % len(CORPUS)] + " "; j += 1
    tail = (f"Implement {TOPICS[(i - 1) % len(TOPICS)]} with complete code, edge cases, and tests."
            if pclass == "code" else
            "Write a richly detailed technical essay with concrete mechanisms and examples. Never repeat sentences.")
    return f"{buf[:n].rstrip()}\n\n{tail}"

def pct(xs, p):
    if not xs: return None
    s = sorted(xs); k = (len(s) - 1) * p / 100.0; f = int(k)
    return s[f] + (s[min(f + 1, len(s) - 1)] - s[f]) * (k - f)

def req_conn(u, timeout):
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    return cls(u.hostname, u.port, timeout=timeout)

def get_model(u):
    c = req_conn(u, 30)
    try:
        c.request("GET", "/v1/models")
        r = c.getresponse(); data = json.loads(r.read())
        return data["data"][0]["id"]
    finally:
        c.close()

def one_stream(u, model, prompt, osl, reasoning, seed, timeout, idx):
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": osl,
            "temperature": 0.0, "seed": seed + idx, "stream": True, "stream_options": {"include_usage": True}}
    if reasoning == "none": body["reasoning_effort"] = "none"
    c = req_conn(u, timeout); t0 = time.perf_counter(); t1 = tl = None; in_t = out_t = chunks = 0; err = None
    try:
        c.request("POST", "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
        r = c.getresponse()
        if r.status != 200: return {"ok": False, "err": f"HTTP {r.status}: {r.read().decode()[:160]}"}
        while raw := r.readline():
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"): continue
            d = line[5:].strip()
            if d == "[DONE]": break
            evt = json.loads(d); now = time.perf_counter()
            delta = (evt.get("choices") or [{}])[0].get("delta") or {}
            if delta.get("content") or delta.get("reasoning_content") or delta.get("reasoning"):
                if t1 is None: t1 = now
                tl = now; chunks += 1
            if uobj := evt.get("usage"):
                in_t = int(uobj.get("prompt_tokens") or in_t)
                out_t = int(uobj.get("completion_tokens") or out_t)
        te = time.perf_counter(); out_t = out_t or chunks; tl = tl or te
        ttft = (t1 - t0) * 1000 if t1 else None
        tpot = ((tl - t1) / (out_t - 1) * 1000) if (t1 and out_t >= 2 and tl > t1) else None
        tps = ((out_t - 1) / (tl - t1)) if (t1 and out_t >= 2 and tl > t1) else None
        return {"ok": out_t > 0, "in": in_t, "out": out_t, "ttft": ttft, "tpot": tpot, "tps": tps, "err": err}
    except Exception as e:
        return {"ok": False, "err": f"{type(e).__name__}: {e}"}
    finally:
        c.close()

def main():
    ap = argparse.ArgumentParser(description="Compact zero-dep concurrency ladder")
    ap.add_argument("--url", default="http://127.0.0.1:8888")
    ap.add_argument("--model", default="")
    ap.add_argument("--levels", default="1,2,4,8,16,32")
    ap.add_argument("--isl", type=int, default=128)
    ap.add_argument("--osl", type=int, default=512)
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--class", dest="pclass", choices=["code", "prose"], default="code")
    ap.add_argument("--reasoning", choices=["none", "on"], default="none")
    ap.add_argument("--shared-prefix", action="store_true")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--timeout", type=float, default=900.0)
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    u = urllib.parse.urlparse(a.url); model = a.model or get_model(u)
    levels = [int(x) for x in a.levels.split(",") if x.strip()]
    prefix = ""
    if a.shared_prefix:
        i = 0
        while len(prefix) < max(128, (a.isl - 48) * 4):
            prefix += f"S{i+1}: {CORPUS[i % len(CORPUS)]}\n"; i += 1
    for w in range(a.warmup):
        one_stream(u, model, make_prompt(a.isl, a.pclass, a.shared_prefix, prefix), min(a.osl, 128),
                   a.reasoning, a.seed + 900000 + w, a.timeout, 0)

    print(f"# {model} | isl={a.isl} osl={a.osl} class={a.pclass} reasoning={a.reasoning} shared={a.shared_prefix}\n")
    print("| C | AggOut Mean (tok/s) | Series | PerReq p50 | TTFT p50 (ms) | TPOT p50 (ms) | Valid |")
    print("|---:|---:|---|---:|---:|---:|:---:|")
    rows = []
    for c in levels:
        aggs, per, ttfts, tpots, ok_tot = [], [], [], [], 0
        for rep in range(1, a.reps + 1):
            ps = [make_prompt(a.isl, a.pclass, a.shared_prefix, prefix) for _ in range(c)]
            t0 = time.perf_counter()
            with cf.ThreadPoolExecutor(max_workers=c) as ex:
                res = list(ex.map(lambda i: one_stream(u, model, ps[i], a.osl, a.reasoning, a.seed + rep*1000, a.timeout, i), range(c)))
            wall = max(time.perf_counter() - t0, 1e-6)
            oks = [r for r in res if r["ok"]]; ok_tot += len(oks)
            aggs.append(round(sum(r["out"] for r in oks) / wall, 1))
            if xs := [r["tps"] for r in oks if r["tps"]]: per.append(pct(xs, 50))
            if xs := [r["ttft"] for r in oks if r["ttft"]]: ttfts.append(pct(xs, 50))
            if xs := [r["tpot"] for r in oks if r["tpot"]]: tpots.append(pct(xs, 50))
        row = {"c": c, "agg_mean": round(statistics.mean(aggs), 1), "series": aggs,
               "per_p50": round(statistics.mean(per), 1) if per else None,
               "ttft_p50_ms": round(statistics.mean(ttfts), 1) if ttfts else None,
               "tpot_p50_ms": round(statistics.mean(tpots), 2) if tpots else None,
               "valid": f"{ok_tot}/{c * a.reps}"}
        rows.append(row)
        print(f"| {c} | **{row['agg_mean']:.1f}** | {' / '.join(map(str, aggs))} | {row['per_p50']} | {row['ttft_p50_ms']} | {row['tpot_p50_ms']} | {row['valid']} |", flush=True)
    if a.out:
        json.dump({"model": model, "args": vars(a), "means": rows}, open(a.out, "w"), indent=2)

if __name__ == "__main__":
    main()
