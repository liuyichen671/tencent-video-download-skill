#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
腾讯视频全片下载器 v3 (Async HTTP/2 引擎)
1. 默认 platform=4100201：绕开 920 B/s LEGO_LMT 滴水限速，整段 HTTP/2 并发 (20~44 MiB/s)
2. 兜底 LEGO_LMT 限速：HTTP/2 多路复用 + <=8000 B 首包突发 (3.8~4.85 MiB/s)，内存拼装整段落盘
3. 本地 SSD 缓存下载与 ffmpeg 无损封装，最终原子写入目标 MP4

用法:
    python qq_dl.py download --url <URL> [--out output.mp4] [--defn fhd]
    python qq_dl.py merge    --cache <缓存目录> --out <output.mp4>
    python qq_dl.py status   --cache <缓存目录>
    python qq_dl.py --smoke-test [--url <URL>]
"""
import argparse
import asyncio
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

import httpx

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qq_drm as drm
import qq_getvinfo as q

OUT_DIR = os.path.join(os.environ.get("LOCALAPPDATA", r"C:\Temp"), "qq_dl_cache", "single")
CHUNK_DIR = os.path.join(OUT_DIR, "chunks_v2")
SEG_DIR = os.path.join(OUT_DIR, "segments")
FINAL_MP4 = os.path.join(".", "output_1080P.mp4")

FFMPEG = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = os.environ.get("FFPROBE_BIN") or shutil.which("ffprobe") or "ffprobe"

DEFN = "best"                   # 默认自动选择最高可用画质
FAST_WORKERS = max(1, int(os.environ.get("QQ_FAST_WORKERS", "48")))  # platform=4100201 整段 HTTP/2 并发
FAST_CONNS = max(1, int(os.environ.get("QQ_FAST_CONNS", "6")))       # 独立 HTTP/2 连接池数
H2_CONNS = 12                   # LEGO_LMT 兜底：H2 连接数
H2_STREAMS = 256                # LEGO_LMT 兜底：总并发流
H2_CHUNK = 8000                 # 严格 <=8000 B（<=8100 B 突发阈值内无 7s 限速）
RETRY = 6
FAST_TIMEOUT = 15.0
H2_TIMEOUT = 5.0
REQUIRE_VIP = True
USE_HEVC = False                # 默认请求 H.264/AVC；设 True 时优先请求 H.265/HEVC
REQUIRE_HEVC = False

CHUNK = H2_CHUNK
WORKERS = FAST_WORKERS
TIMEOUT = 240
PROGRESS = os.path.join(OUT_DIR, "progress.json")

_stat = {"ok": 0, "skip": 0, "fail": 0, "bytes": 0, "dl_bytes": 0, "start": time.time()}
_failed = []
_COOKIE = None
_OPENER = None


class ProtectedStream(RuntimeError):
    """检测到受保护分发（AES-128 / SAMPLE-AES / Widevine / FairPlay / PlayReady / master fMP4），
    需转 qq_protected.py 的通用标准化封装流程。"""

    def __init__(self, msg, defn="fhd", vinfo=None):
        super().__init__(msg)
        self.defn = defn
        self.vinfo = vinfo


def ensure_dirs():
    for d in (OUT_DIR, SEG_DIR):
        os.makedirs(d, exist_ok=True)


def init_net():
    """加载会员 Cookie 并建立直连（显式禁用代理）。"""
    global _COOKIE, _OPENER
    if _OPENER is None:
        _COOKIE, _ = q.load_cookies()
        _OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _req_headers():
    h = {
        "User-Agent": q.UA,
        "Referer": q.PAGE_URL or "https://v.qq.com/",
        "Origin": "https://v.qq.com",
        "Accept": "*/*",
    }
    if _COOKIE:
        h["Cookie"] = _COOKIE
    return h


def _fetch_m3u8(url):
    with httpx.Client(http2=True, follow_redirects=True, trust_env=False, timeout=15.0) as c:
        r = c.get(url, headers=_req_headers())
        r.raise_for_status()
        return r.text


def _probe_seg_size(url):
    with httpx.Client(http2=True, follow_redirects=True, trust_env=False, timeout=10.0) as c:
        r = c.get(url, headers={**_req_headers(), "Range": "bytes=0-0"})
        cr = r.headers.get("content-range", "")
        if "/" in cr:
            return int(cr.split("/")[-1])
        cl = r.headers.get("content-length")
        if r.status_code == 200 and cl:
            return int(cl)
    raise RuntimeError(f"无法探测分片大小: {url[:120]}")


def _order_bases(bases):
    """优先使用直出 200/206 的节点，把 302 的 apdcdn 放到重试末尾。"""
    primary = [b for b in bases if "apdcdn" not in b and "defaultts" not in b]
    return primary or bases, bases


def build_tasks(max_segments=None, prefetched_vinfo=None):
    """请求 getvinfo，校验 VIP 与编码，生成分片元数据与 manifest.json。

    检测到受保护分发时抛 ProtectedStream，由 qq_batch.py 转 qq_protected.py 流程。
    """
    if prefetched_vinfo is not None:
        d = prefetched_vinfo
        actual_defn = d.get("_defn_used") or DEFN
    elif (DEFN or "").lower() == "best":
        d, _, actual_defn = q.getvinfo_best(hevc=USE_HEVC)
    else:
        d, _ = q.getvinfo(DEFN, hevc=USE_HEVC)
        actual_defn = DEFN
    if REQUIRE_VIP:
        ok, reason = q.check_vip(d, actual_defn)
        if not ok:
            raise RuntimeError(f"Cookie 已失效或非 VIP 态 ({reason})，请重新导出 cookie.txt")

    vi = d["vl"]["vi"][0]
    uis = vi["ul"]["ui"]
    bases = [ui["url"] for ui in uis if ui.get("url")]
    if not bases:
        raise RuntimeError("getvinfo 未返回可用 CDN URL")

    text = vi["ul"].get("m3u8") or ""
    if not text:
        pt = (uis[0].get("hls") or {}).get("pt") or ""
        if not pt:
            raise RuntimeError("getvinfo 未返回 m3u8 播放列表")
        text = _fetch_m3u8(urllib.parse.urljoin(bases[0], pt))

    segs = [l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")]
    if REQUIRE_VIP and max_segments is None:
        # 受保护分发优先判定：这类流通常只下发 H.264，若先做 HEVC 校验会被误判为「非 H.265」
        # 信号集合覆盖 AES-128 / SAMPLE-AES(CTR/CBC) / Widevine / FairPlay / PlayReady /
        # master 多变体 / #EXT-X-MAP fMP4 / #EXT-X-SESSION-KEY / data: 与 skd: URI
        vinfo_signal = bool(vi.get("ckc") or vi.get("drm") or vi.get("encrypt") or
                            vi.get("drm_type") or d.get("drm"))
        fmp4_hint = any(x in text for x in ("#EXT-X-MAP", "#EXT-X-STREAM-INF", ".mp4", ".m4s"))
        if drm.is_protected(text) or (vinfo_signal and fmp4_hint):
            sysflag = ",".join(sorted({drm.parse_key_line(l).system
                                      for l in text.splitlines()
                                      if l.strip().startswith("#EXT-X-KEY")})) or "DRM"
            shape = "master" if drm.parse_master(text)["is_master"] else "media"
            raise ProtectedStream(
                f"当前视频为受保护分发（{sysflag} / {shape}），转通用标准化封装流程",
                defn=actual_defn, vinfo=d)
        if REQUIRE_HEVC and vi.get("hevc") == 0:
            raise RuntimeError("当前视频流为非 H.265/HEVC (hevc=0)，按规则跳过")
        td = float(vi.get("td") or 0)
        if td > 400:
            m3u8_dur = sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+)", text))
            if m3u8_dur < td * 0.85:
                raise RuntimeError(f"Cookie 非完整播放态，m3u8 时长仅 {m3u8_dur:.1f}s/{td:.1f}s")
    if max_segments:
        segs = segs[:max_segments]

    meta = []
    for si, s in enumerate(segs):
        m = re.search(r"brs=(\d+)&bre=(\d+)", s)
        if m:
            size = int(m.group(2)) - int(m.group(1)) + 1
        else:
            size = _probe_seg_size(urllib.parse.urljoin(bases[0], s))
        meta.append({"index": si, "size": size, "rel": s})

    with open(os.path.join(OUT_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump({
            "defn": actual_defn,
            "platform": d.get("_platform_used", q.PLATFORM),
            "title": vi.get("ti"),
            "duration": vi.get("td"),
            "width": vi.get("vw"),
            "height": vi.get("vh"),
            "segments": len(segs),
            "total_bytes": sum(x["size"] for x in meta),
            "meta": meta,
        }, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "playlist_original.m3u8"), "w", encoding="utf-8") as f:
        f.write(text)
    return vi, bases, segs, meta, text


def seg_path(si):
    return os.path.join(SEG_DIR, f"seg_{si:04d}.ts")


def _seg_done(si, expect):
    p = seg_path(si)
    if not os.path.exists(p) or os.path.getsize(p) != expect:
        return False
    with open(p, "rb") as f:
        return f.read(1) == b"\x47"


def _write_seg_atomic(si, data):
    p = seg_path(si)
    tmp = p + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, p)


def _save_progress(mode, done, total, total_bytes, t0):
    el = max(time.time() - t0, 1e-6)
    ok, sk, fl, by = _stat["ok"], _stat["skip"], _stat["fail"], _stat["bytes"]
    dl_by = _stat.get("dl_bytes", 0)
    dl_rate = dl_by / el
    rate_kib = dl_rate / 1024
    remain = max(total_bytes - by, 0)
    eta_min = (remain / dl_rate / 60) if dl_rate > 0 else 0.0
    print(
        f"[进度:{mode}] {done}/{total} 段 完成={ok} 跳过={sk} 失败={fl} "
        f"{by/1024/1024:.1f}/{total_bytes/1024/1024:.1f} MiB "
        f"{rate_kib/1024:.2f} MiB/s 已用 {el/60:.1f}min 预计剩余 {eta_min:.1f}min",
        flush=True,
    )
    with open(PROGRESS, "w", encoding="utf-8") as f:
        json.dump({
            "mode": mode, "done": done, "total": total,
            "ok": ok, "skip": sk, "fail": fl,
            "bytes": by, "total_bytes": total_bytes,
            "elapsed": round(el, 1),
            "rate_kib": round(rate_kib, 1),
            "eta_min": round(eta_min, 1),
            "failed": _failed[:50],
        }, f, ensure_ascii=False, indent=1)


async def _probe_mode(bases, seg0_rel, seg0_size):
    """探测 64 KiB 首段耗时：<4.5s 走 fast 整段并发，否则降级 h2_burst。"""
    probe_end = min(65535, seg0_size - 1)
    want = probe_end + 1
    async with httpx.AsyncClient(http2=True, follow_redirects=True, trust_env=False, timeout=5.0) as c:
        for base in bases[:2]:
            url = urllib.parse.urljoin(base, seg0_rel)
            try:
                t0 = time.perf_counter()
                r = await c.get(url, headers={**_req_headers(), "Range": f"bytes=0-{probe_end}"})
                dt = time.perf_counter() - t0
                if r.status_code in (200, 206) and len(r.content) >= want and dt < 4.5:
                    return "fast", dt
            except Exception:
                pass
    return "h2_burst", None


async def _download_fast(bases, meta, total_bytes, t0):
    primary, all_bases = _order_bases(bases)
    total = len(meta)
    pending = []
    done = 0
    for item in meta:
        si, expect = item["index"], item["size"]
        if _seg_done(si, expect):
            _stat["skip"] += 1
            _stat["bytes"] += expect
            done += 1
        else:
            pending.append(item)

    if not pending:
        _save_progress("fast", done, total, total_bytes, t0)
        return

    conns = min(FAST_CONNS, FAST_WORKERS)
    per_conn = max(8, FAST_WORKERS // conns + 4)
    limits = httpx.Limits(max_connections=per_conn, max_keepalive_connections=per_conn)
    sem = asyncio.Semaphore(FAST_WORKERS)
    ssl_ctx = ssl.create_default_context()
    clients = [
        httpx.AsyncClient(http2=True, follow_redirects=True, trust_env=False,
                          verify=ssl_ctx, limits=limits, timeout=FAST_TIMEOUT)
        for _ in range(conns)
    ]

    async def fetch_seg(item):
        nonlocal done
        si, expect, rel = item["index"], item["size"], item["rel"]
        last = ""
        async with sem:
            for attempt in range(RETRY):
                pool = primary if attempt < len(primary) else all_bases
                base = pool[(si + attempt) % len(pool)]
                client = clients[(si + attempt) % conns]
                url = urllib.parse.urljoin(base, rel)
                try:
                    r = await client.get(url, headers=_req_headers())
                    if r.status_code in (200, 206) and len(r.content) == expect and r.content[:1] == b"\x47":
                        _write_seg_atomic(si, r.content)
                        _stat["ok"] += 1
                        _stat["bytes"] += expect
                        _stat["dl_bytes"] += expect
                        done += 1
                        if done % 20 == 0 or done == total:
                            _save_progress("fast", done, total, total_bytes, t0)
                        return
                    last = f"HTTP {r.status_code} len={len(r.content)}/{expect}"
                except Exception as e:
                    last = f"{type(e).__name__}: {str(e)[:80]}"
                await asyncio.sleep(0.2 + attempt * 0.3)
        _stat["fail"] += 1
        _failed.append({"seg": si, "error": last})
        done += 1
        if done % 20 == 0 or done == total:
            _save_progress("fast", done, total, total_bytes, t0)

    try:
        await asyncio.gather(*(fetch_seg(it) for it in pending))
    finally:
        await asyncio.gather(*(c.aclose() for c in clients), return_exceptions=True)


async def _download_h2_burst(bases, meta, total_bytes, t0):
    _, all_bases = _order_bases(bases)
    h2_primary = []
    async with httpx.AsyncClient(http2=True, follow_redirects=False, trust_env=False, timeout=2.5) as pc:
        for b in bases[:3]:
            try:
                r = await pc.get(urllib.parse.urljoin(b, meta[0]["rel"]),
                                 headers={**_req_headers(), "Range": "bytes=0-7167"})
                if r.status_code == 206 and r.http_version == "HTTP/2":
                    h2_primary.append(b)
            except Exception:
                pass
    primary = h2_primary or [bases[0]]
    total = len(meta)
    pending = []
    done = 0
    for item in meta:
        si, expect = item["index"], item["size"]
        if _seg_done(si, expect):
            _stat["skip"] += 1
            _stat["bytes"] += expect
            done += 1
        else:
            pending.append(item)

    if not pending:
        _save_progress("h2_burst", done, total, total_bytes, t0)
        return

    clients = [
        httpx.AsyncClient(
            http2=True, follow_redirects=False, trust_env=False,
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
            timeout=H2_TIMEOUT,
        )
        for _ in range(H2_CONNS)
    ]
    client_bases = [primary[k % len(primary)] for k in range(H2_CONNS)]
    client_sems = [asyncio.Semaphore(16) for _ in range(H2_CONNS)]
    fallback_client = httpx.AsyncClient(
        http2=True, follow_redirects=True, trust_env=False,
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=16),
        timeout=8.0,
    )
    fallback_sem = asyncio.Semaphore(16)
    hdrs = _req_headers()

    async def fetch_seg_burst(item):
        nonlocal done
        si, expect, rel = item["index"], item["size"], item["rel"]
        ranges = [(off, min(off + H2_CHUNK - 1, expect - 1)) for off in range(0, expect, H2_CHUNK)]
        parts = [None] * len(ranges)

        async def fetch_chunk(ci, st, en):
            want = en - st + 1
            last = ""
            for attempt in range(RETRY):
                if attempt < RETRY - 1 or h2_primary:
                    k = (si * 17 + ci + attempt) % H2_CONNS
                    base = client_bases[k]
                    c, c_sem = clients[k], client_sems[k]
                else:
                    base = all_bases[(si + attempt) % len(all_bases)]
                    c, c_sem = fallback_client, fallback_sem
                url = urllib.parse.urljoin(base, rel)
                wall_t = 2.5 if attempt < 2 else (4.0 if attempt < RETRY - 1 else 6.0)
                try:
                    async with c_sem:
                        r = await asyncio.wait_for(
                            c.get(url, headers={**hdrs, "Range": f"bytes={st}-{en}"}),
                            timeout=wall_t,
                        )
                    if r.status_code == 206 and len(r.content) == want:
                        parts[ci] = r.content
                        return True
                    last = f"HTTP {r.status_code} len={len(r.content)}/{want}"
                except Exception as e:
                    last = f"{type(e).__name__}: {str(e)[:60]}"
                await asyncio.sleep(0.03 * (attempt + 1))
            return last

        results = await asyncio.gather(*(fetch_chunk(ci, st, en) for ci, (st, en) in enumerate(ranges)))
        if all(p is not None for p in parts):
            blob = b"".join(parts)
            if len(blob) == expect and blob[:1] == b"\x47":
                _write_seg_atomic(si, blob)
                _stat["ok"] += 1
                _stat["bytes"] += expect
                _stat["dl_bytes"] += expect
                done += 1
                if done % 10 == 0 or done == total:
                    _save_progress("h2_burst", done, total, total_bytes, t0)
                return
        err = next((x for x in results if isinstance(x, str)), "chunk incomplete")
        _stat["fail"] += 1
        _failed.append({"seg": si, "error": err})
        done += 1
        if done % 10 == 0 or done == total:
            _save_progress("h2_burst", done, total, total_bytes, t0)

    seg_sem = asyncio.Semaphore(12)

    async def _run_seg(it):
        async with seg_sem:
            await fetch_seg_burst(it)

    try:
        await asyncio.gather(*(_run_seg(it) for it in pending))
    finally:
        await asyncio.gather(*(c.aclose() for c in clients), fallback_client.aclose(), return_exceptions=True)


async def _run_download(bases, meta, total_bytes, t0):
    mode, probe_dt = await _probe_mode(bases, meta[0]["rel"], meta[0]["size"])
    print(f"[引擎] 自动探测模式={mode}" + (f" (64KiB={probe_dt:.3f}s)" if probe_dt else " (命中限速，启用 H2 8KB 突发)"),
          flush=True)
    if mode == "fast":
        await _download_fast(bases, meta, total_bytes, t0)
    else:
        await _download_h2_burst(bases, meta, total_bytes, t0)


def download(max_segments=None, prefetched_vinfo=None, do_merge=True):
    global _stat, _failed
    _stat = {"ok": 0, "skip": 0, "fail": 0, "bytes": 0, "dl_bytes": 0, "start": time.time()}
    _failed = []
    ensure_dirs()
    init_net()
    vi, bases, segs, meta, _ = build_tasks(max_segments=max_segments, prefetched_vinfo=prefetched_vinfo)
    total_bytes = sum(x["size"] for x in meta)
    print(
        f"[任务] {vi.get('ti')} | {vi.get('vw')}x{vi.get('vh')} | {vi.get('td')}s | "
        f"{len(segs)} 分片 | {total_bytes/1024/1024:.1f} MiB | 并发 {FAST_WORKERS}",
        flush=True,
    )
    print(f"[缓存] {OUT_DIR}", flush=True)
    print(f"[输出] {FINAL_MP4}", flush=True)
    t0 = time.time()
    asyncio.run(_run_download(bases, meta, total_bytes, t0))
    if _failed:
        print(f"[注意] {len(_failed)} 分片失败，重跑即可续传", flush=True)
        return False
    if not do_merge:
        print("[下载完成] 分片已就绪，转交后台合并", flush=True)
        return True
    print("[下载完成] 开始合并", flush=True)
    return merge()


def merge_dir(wd, final_mp4):
    """无状态合并指定缓存目录的 TS 分片到 final_mp4（可供后台流水线线程安全调用）。"""
    seg_dir = os.path.join(wd, "segments")
    os.makedirs(seg_dir, exist_ok=True)
    mf = os.path.join(wd, "manifest.json")
    if not os.path.exists(mf):
        raise RuntimeError("缺少 manifest.json，请先运行 download")
    m = json.load(open(mf, encoding="utf-8"))
    for item in m["meta"]:
        si, expect = item["index"], item["size"]
        p = os.path.join(seg_dir, f"seg_{si:04d}.ts")
        if not os.path.exists(p) or os.path.getsize(p) != expect:
            raise RuntimeError(f"分片缺失或长度不符 {p}")

    nseg = len(m["meta"])
    lst = os.path.join(wd, "concat.txt")
    with open(lst, "w", encoding="utf-8") as f:
        for si in range(nseg):
            p = os.path.join(seg_dir, f"seg_{si:04d}.ts").replace("\\", "/")
            f.write(f"file '{p}'\n")

    mux_tmp = os.path.join(wd, "_mux_tmp.mp4")
    cmd = [
        FFMPEG, "-y", "-hide_banner", "-loglevel", "warning",
        "-fflags", "+genpts", "-f", "concat", "-safe", "0", "-i", lst,
        "-c", "copy", "-bsf:a", "aac_adtstoasc", mux_tmp,
    ]
    print("[合并] ffmpeg concat (无损直出) ...", flush=True)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("[ffmpeg stderr]", r.stderr[-3000:], flush=True)
        raise RuntimeError(f"ffmpeg 失败 code={r.returncode}")

    v = subprocess.run([
        FFPROBE, "-v", "error", "-show_entries",
        "format=duration,size:stream=codec_name,width,height,codec_type",
        "-of", "json", mux_tmp,
    ], capture_output=True, text=True)
    print("[ffprobe]", v.stdout[:1200], flush=True)

    os.makedirs(os.path.dirname(os.path.abspath(final_mp4)), exist_ok=True)
    if os.path.abspath(mux_tmp) != os.path.abspath(final_mp4):
        part = final_mp4 + ".part"
        try:
            os.replace(mux_tmp, final_mp4)
        except OSError:
            shutil.copy2(mux_tmp, part)
            os.replace(part, final_mp4)
            os.remove(mux_tmp)
    print(f"[完成] {final_mp4}  {os.path.getsize(final_mp4)/1024/1024:.1f} MiB", flush=True)
    return True


def merge():
    ensure_dirs()
    return merge_dir(OUT_DIR, FINAL_MP4)


def status():
    n = len(os.listdir(SEG_DIR)) if os.path.isdir(SEG_DIR) else 0
    print("已落盘分片:", n)
    if os.path.exists(PROGRESS):
        print(json.dumps(json.load(open(PROGRESS, encoding="utf-8")), ensure_ascii=False, indent=1))
    if os.path.exists(FINAL_MP4):
        print("成片:", FINAL_MP4, os.path.getsize(FINAL_MP4), "bytes")


def smoke_test(url_or_vid="https://v.qq.com/x/page/q326831cny0.html", cid=""):
    global OUT_DIR, CHUNK_DIR, SEG_DIR, FINAL_MP4, PROGRESS, REQUIRE_VIP, REQUIRE_HEVC
    tmp = tempfile.mkdtemp(prefix="qq_dl_smoke_")
    old = (OUT_DIR, CHUNK_DIR, SEG_DIR, FINAL_MP4, PROGRESS, REQUIRE_VIP, REQUIRE_HEVC)
    try:
        p_cid, p_vid = q.parse_url(url_or_vid, cid)
        q.set_target(p_vid, p_cid)
        OUT_DIR = tmp
        CHUNK_DIR = os.path.join(tmp, "chunks_v2")
        SEG_DIR = os.path.join(tmp, "segments")
        FINAL_MP4 = os.path.join(tmp, "smoke.mp4")
        PROGRESS = os.path.join(tmp, "progress.json")
        REQUIRE_VIP = False
        REQUIRE_HEVC = False
        ok = download(max_segments=3)
        if not ok or not os.path.exists(FINAL_MP4):
            raise RuntimeError("smoke test 未产出 MP4")
        v = subprocess.run([
            FFPROBE, "-v", "error", "-show_entries",
            "format=duration,size:stream=codec_type,codec_name,width,height",
            "-of", "json", FINAL_MP4,
        ], capture_output=True, text=True, check=True)
        info = json.loads(v.stdout)
        codecs = {s["codec_type"]: s["codec_name"] for s in info.get("streams", [])}
        dur = float(info["format"]["duration"])
        print(f"[冒烟通过] codecs={codecs} dur={dur:.2f}s size={info['format']['size']}B")
        if not codecs.get("video") or not codecs.get("audio") or dur <= 5:
            raise RuntimeError(f"冒烟流异常: {info}")
    finally:
        OUT_DIR, CHUNK_DIR, SEG_DIR, FINAL_MP4, PROGRESS, REQUIRE_VIP, REQUIRE_HEVC = old
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    global OUT_DIR, CHUNK_DIR, SEG_DIR, FINAL_MP4, PROGRESS, DEFN, USE_HEVC, REQUIRE_HEVC
    parser = argparse.ArgumentParser(description="腾讯视频 v3 Async HTTP/2 下载引擎（默认最高画质 H.264）")
    parser.add_argument("action", nargs="?", default="download", choices=["download", "merge", "status"])
    parser.add_argument("--url", default="", help="播放页 URL")
    parser.add_argument("--vid", default="", help="视频 VID")
    parser.add_argument("--cid", default="", help="专辑 CID")
    parser.add_argument("--defn", default="best", help="清晰度，默认 best (自动最高画质)，可选 uhd/fhd/shd/hd/sd")
    parser.add_argument("--hevc", action="store_true", help="优先请求 H.265/HEVC（默认 H.264/AVC）")
    parser.add_argument("--h264", action="store_true", help="强制 H.264/AVC（兼容参数，现已默认）")
    parser.add_argument("--require-hevc", action="store_true", help="严格要求 H.265/HEVC（非 HEVC 则跳过）")
    parser.add_argument("--out", default="", help="输出 MP4 文件路径")
    parser.add_argument("--cache", default="", help="本地缓存目录")
    parser.add_argument("--smoke-test", action="store_true", help="3 分片冒烟测试")
    args = parser.parse_args()

    if args.smoke_test:
        smoke_test(args.url or args.vid or "https://v.qq.com/x/page/q326831cny0.html", args.cid)
        return

    if args.url or args.vid:
        p_cid, p_vid = q.parse_url(args.url or args.vid, args.cid)
        q.set_target(p_vid, p_cid)
    if args.cache:
        OUT_DIR = args.cache
        CHUNK_DIR = os.path.join(OUT_DIR, "chunks_v2")
        SEG_DIR = os.path.join(OUT_DIR, "segments")
        PROGRESS = os.path.join(OUT_DIR, "progress.json")
    if args.out:
        FINAL_MP4 = args.out
    DEFN = args.defn
    USE_HEVC = bool((args.hevc or args.require_hevc) and not args.h264)
    REQUIRE_HEVC = bool(args.require_hevc)

    {"download": download, "merge": merge, "status": status}[args.action]()


if __name__ == "__main__":
    main()
