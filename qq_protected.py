#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任意 HLS / 受保护分发的通用分片落盘 + 标准化封装入口。

覆盖场景（详见 references/DRM支持矩阵.md）：
  - 腾讯 getvinfo 下发的 master / 子播放列表（SAMPLE-AES-CTR / Widevine / fMP4）
  - 任意本地或远端 m3u8（AES-128、SAMPLE-AES、SAMPLE-AES-CBC、明文）
  - 多变体、多音轨、字幕轨、key rotation、#EXT-X-BYTERANGE、多 #EXT-X-MAP
  - fMP4 与 MPEG-TS 两种容器，任意轨数

完整链路：
  1. 取主/子播放列表（getvinfo 或 --m3u8），解析变体与全部辅轨；
  2. 生成 manifest.json（含每轨 key、每个分片的 key 与 byterange）与本地播放列表；
  3. 32 并发 HTTP/2 原样落盘（支持断点续传、Range 请求、备用 CDN 轮换、本地分片复制）；
  4. 调用同级 qq_decrypt.py 完成密钥解析、拼接、标准化封装与验收。

用法：
  py -3 -u qq_protected.py --vid <VID> [--cid <CID>] --out "<成片路径>"
  py -3 -u qq_protected.py --m3u8 "<URL或本地m3u8>" --out "<成片路径>"
  py -3 -u qq_protected.py --src "<已有分片目录>" --out "<成片路径>"
  py -3 -u qq_protected.py --vid <VID> --plan-only / --download-only
由 qq_batch.py 在检测到受保护分发时自动调用 run_pipeline()。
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
import time
import urllib.parse

import httpx

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import qq_drm as drm
import qq_getvinfo as q

WORKERS = max(1, int(os.environ.get("QQ_PROT_WORKERS", "48")))
H2_CONNS = max(1, int(os.environ.get("QQ_PROT_CONNS", "6")))
RETRY = 8
TIMEOUT = float(os.environ.get("QQ_PROT_TIMEOUT", "60.0"))
DECRYPT = os.path.join(BASE, "qq_decrypt.py")
CACHE_ROOT = os.environ.get("QQ_TMP_DIR") or os.path.join(
    os.environ.get("LOCALAPPDATA", r"C:\Temp"), "qq_dl_cache")


def log(msg):
    drm.log(msg)


def headers(require_cookie=False):
    cookie = ""
    try:
        cookie, _ = q.load_cookies()
    except FileNotFoundError:
        if require_cookie:
            raise
    h = {
        "User-Agent": q.UA,
        "Referer": q.PAGE_URL or "https://v.qq.com/",
        "Origin": "https://v.qq.com",
        "Accept": "*/*",
    }
    if cookie:
        h["Cookie"] = cookie
    return h


def fetch_text(url, hdrs=None):
    """读取远端或本地 m3u8 文本。"""
    if url and os.path.exists(url):
        with open(url, encoding="utf-8-sig", errors="replace") as f:
            return f.read()
    with httpx.Client(http2=True, follow_redirects=True, trust_env=False, timeout=TIMEOUT) as c:
        r = c.get(url, headers=hdrs or headers())
        r.raise_for_status()
        return r.text


def track_kind(typ, index):
    """轨 kind：video / audio / audio2 / subtitle / subtitle2 ...（兼容旧格式）。"""
    base = {"VIDEO": "video", "AUDIO": "audio", "SUBTITLES": "subtitle",
            "CLOSED-CAPTIONS": "caption"}.get(typ.upper(), typ.lower())
    return base if index == 0 else f"{base}{index + 1}"


def resolve_playlists(vinfo=None, m3u8="", variant=None, audio=None, subtitle=None,
                      all_audio=False, prefer_hevc=False, hdrs=None):
    """统一解析得到 {kind: (url, text)} 与 master 元信息。"""
    if vinfo is not None:
        vi = vinfo["vl"]["vi"][0]
        bases = [ui["url"] for ui in vi["ul"].get("ui", []) if ui.get("url")]
        master_text = vi["ul"].get("m3u8") or ""
        if not master_text:
            pt = (vi["ul"]["ui"][0].get("hls") or {}).get("pt") or ""
            if not pt:
                raise RuntimeError("getvinfo 未返回主播放列表")
            master_text = fetch_text(urllib.parse.urljoin(bases[0], pt), hdrs)
        base_url = bases[0] if bases else ""
        meta = {"vid": vi.get("vid", ""), "title": vi.get("ti") or "",
                "duration": float(vi.get("td") or 0), "width": vi.get("vw"),
                "height": vi.get("vh"), "ckc": vi.get("ckc") or "",
                "bases": bases, "defn_used": vinfo.get("_defn_used") or ""}
    elif m3u8:
        base_url = m3u8 if not os.path.exists(m3u8) else os.path.dirname(os.path.abspath(m3u8))
        master_text = fetch_text(m3u8, hdrs)
        meta = {"vid": "", "title": os.path.splitext(os.path.basename(m3u8))[0],
                "duration": 0.0, "width": None, "height": None, "ckc": "",
                "bases": [], "defn_used": ""}
    else:
        raise RuntimeError("需要 --vid 或 --m3u8 或含 manifest.json 的 --src")

    m = drm.parse_master(master_text, base_url)
    if not m["is_master"]:
        # 单 media 播放列表（无 master）：直接当主视频轨
        return {"video": (m3u8 or base_url, master_text)}, \
               {"master": m, "meta": meta, "variant": None, "tracks": {},
                "master_text": master_text, "base_url": base_url}

    v = drm.choose_variant(m["variants"], variant, prefer_hevc=prefer_hevc)
    if not v:
        raise RuntimeError("master 播放列表未解析出 #EXT-X-STREAM-INF 变体")
    spec = [("VIDEO", v["url"], {"name": "video", "group_id": "", "default": True})]
    for typ, sel, group in (("AUDIO", audio, v["audio"]),
                            ("SUBTITLES", subtitle, v["subtitles"]),
                            ("VIDEO", None, v["video"])):
        if typ == "AUDIO" and all_audio:
            cands = [r for r in m["renditions"].get(typ, [])
                     if r["uri"] and (not r["group_id"] or r["group_id"] == group)]
            if not cands:
                cands = [r for r in m["renditions"].get(typ, []) if r["uri"]]
            spec += [(typ, r["uri"], r) for r in cands]
            continue
        r = drm.choose_rendition(m["renditions"], typ, sel, group)
        if r:
            spec.append((typ, r["uri"], r))
    tracks, counters, out = {}, {}, {}
    for typ, url, r in spec:
        i = counters.get(typ, 0)
        counters[typ] = i + 1
        kind = track_kind(typ, i)
        out[kind] = (url, fetch_text(url, hdrs))
        tracks[kind] = {"type": typ, "name": r.get("name", ""),
                        "language": r.get("language", ""), "group_id": r.get("group_id", ""),
                        "uri": url}
    return out, {"master": m, "meta": meta, "variant": v, "tracks": tracks,
                 "master_text": master_text, "base_url": base_url}


def _aes128_key_files(text, key_dir, hdrs):
    """把远端 AES-128 key 落盘到 <key_dir>，返回 (改写后的本地 playlist, key 数)。"""
    local, n = drm.local_playlist_with_keys(text)
    if not n:
        return local, 0
    keys = [drm.parse_key_line(l) for l in text.splitlines()
            if l.strip().startswith("#EXT-X-KEY")]
    keys = [k for k in keys if k.method == "AES-128" and k.uri]
    os.makedirs(key_dir, exist_ok=True)
    for i, k in enumerate(keys[:n]):
        try:
            raw = drm.fetch_aes128_key(k.uri, hdrs)
            with open(os.path.join(key_dir, f"key_{i:02d}.bin"), "wb") as f:
                f.write(raw)
        except Exception as e:
            log(f"[警告] AES-128 key {i} 拉取失败: {e}")
    return local, min(n, len(keys))


def build_manifest(vid="", cid="", defn="best", hevc=False, prefetched_vinfo=None,
                   m3u8="", variant=None, audio=None, subtitle=None, all_audio=False,
                   license_url="", psshs=None, keys=None, allow_clear=False):
    """解析全部播放列表，返回 (manifest, subs, hdrs)。"""
    hdrs = headers(require_cookie=bool(vid and prefetched_vinfo is None))
    vinfo = prefetched_vinfo
    if vinfo is None and vid:
        q.set_target(vid, cid)
        if (defn or "").lower() == "best":
            vinfo, _, _ = q.getvinfo_best(hevc=hevc)
        else:
            vinfo, _ = q.getvinfo(defn, hevc=hevc)
        ok, reason = q.check_vip(vinfo, defn)
        if not ok:
            log(f"[提示] 非完整播放态 ({reason})；若已有本机分片或离线参数仍可继续")
    pls, ctx = resolve_playlists(vinfo, m3u8, variant, audio, subtitle,
                                 all_audio, hevc, hdrs)
    meta = ctx["meta"]
    if vinfo is not None:
        meta["vid"] = vid or meta["vid"]
        if not meta.get("defn_used"):
            meta["defn_used"] = defn

    subs, tracks, all_items = {}, [], []
    key_timeline, all_infos = [], []
    total_duration = meta.get("duration") or 0.0
    for kind, (url, text) in pls.items():
        pm = drm.parse_media(text, url if not os.path.exists(url) else m3u8 or url, kind)
        if not pm["items"]:
            log(f"[跳过] {kind} 播放列表无分片")
            continue
        key_lines = [l.strip() for l in text.splitlines() if l.strip().startswith("#EXT-X-KEY")]
        infos = [drm.parse_key_line(l) for l in key_lines]
        all_infos += infos
        for it in pm["items"]:
            it["track"] = kind
            all_items.append(it)
            kd = it.get("key") or {}
            if kd.get("method", "NONE") != "NONE":
                key_timeline.append({"kind": kind, "name": it["name"],
                                     "kid": kd.get("keyid", ""),
                                     "method": kd.get("method"),
                                     "uri": kd.get("uri", "")})
        key_line = next((i.raw for i in infos if i.method != "NONE"),
                        key_lines[0] if key_lines else "")
        tracks.append({
            "kind": kind, "type": ctx["tracks"].get(kind, {}).get("type", "VIDEO"),
            "name": ctx["tracks"].get(kind, {}).get("name", ""),
            "language": ctx["tracks"].get(kind, {}).get("language", ""),
            "sub_url": url, "segments": len(pm["items"]),
            "bytes": sum(x["expect"] for x in pm["items"]),
            "key": key_line, "keys": [i.to_dict() for i in infos],
            "duration": pm["duration"],
            "has_map": pm["has_map"], "has_byterange": pm["has_byterange"],
            "has_discontinuity": pm["has_discontinuity"],
        })
        subs[kind] = {"text": text, "parsed": pm}
        if not total_duration and pm["duration"]:
            total_duration = pm["duration"]

    if not all_items:
        raise RuntimeError("所有播放列表均无分片，无法生成 manifest")
    encrypted = any(i.method != "NONE" for i in all_infos)
    if not encrypted and not allow_clear:
        log("[提示] 未检测到加密标记，按明文流落盘并直接封装（--allow-clear 可静默）")
    names = " ".join(it["name"] for it in all_items[:5000])
    container = "ts" if (not any(t["has_map"] for t in tracks)
                         and re.search(r"\.ts$", names, re.I)) else "fmp4"
    systems = sorted({i.system for i in all_infos if i.system and i.system != "clear"})
    kids = list(dict.fromkeys([k for i in all_infos for k in (i.kids or [])]))
    psshs = list(dict.fromkeys((psshs or []) + [i.pssh_b64 for i in all_infos if i.pssh_b64]))
    methods = sorted({i.method for i in all_infos if i.method})
    manifest = {
        "vid": meta.get("vid") or "", "cid": cid or "",
        "defn": meta.get("defn_used") or defn, "hevc": bool(hevc),
        "title": meta.get("title") or meta.get("vid") or "video",
        "duration": total_duration,
        "width": meta.get("width"), "height": meta.get("height"),
        "ckc": meta.get("ckc") or "",
        "encrypted": encrypted,
        "method": " / ".join(methods) if methods else "NONE",
        "source": "getvinfo" if vinfo is not None else "m3u8",
        "m3u8": m3u8 or (ctx["variant"] or {}).get("url", ""),
        "variant": (ctx["variant"] or {}).get("raw", ""),
        "container": container,
        "systems": systems, "kids": kids, "psshs": psshs,
        "license_url": license_url or "",
        "session_keys": ctx["master"]["session_keys"],
        "bases": meta.get("bases") or [],
        "tracks": tracks, "items": all_items,
        "keys_timeline": key_timeline[:5000],
        "has_map": any(t["has_map"] for t in tracks),
        "has_byterange": any(t["has_byterange"] for t in tracks),
        "has_discontinuity": any(t["has_discontinuity"] for t in tracks),
        "key_rotation": len({x["uri"] for x in key_timeline}) > 1,
        "explicit_keys": keys or {},
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    info = drm.classify(manifest)
    manifest["mode"] = info["mode"]
    if info["scheme"]:
        manifest["scheme"] = info["scheme"]
    return manifest, subs, hdrs


def write_manifest(src, manifest, subs, hdrs=None):
    os.makedirs(src, exist_ok=True)
    for kind, s in subs.items():
        d = os.path.join(src, kind)
        os.makedirs(d, exist_ok=True)
        local, nkeys = _aes128_key_files(s["text"], d, hdrs)
        with open(os.path.join(d, "playlist_local.m3u8"), "w", encoding="utf-8") as f:
            f.write(local)
    with open(os.path.join(src, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    if manifest.get("keys_timeline"):
        with open(os.path.join(src, "keys_timeline.json"), "w", encoding="utf-8") as f:
            json.dump(manifest["keys_timeline"], f, ensure_ascii=False, indent=1)
    return src


def path_of(src, it):
    return os.path.join(src, it.get("track") or it["kind"], it["name"])


def done(src, it):
    p = path_of(src, it)
    if not os.path.exists(p):
        return False
    return not it.get("expect") or os.path.getsize(p) == it["expect"]


def _url_for_base(url, bases, bi):
    if not bases:
        return url
    bi = bi % len(bases)
    if bi == 0:
        return url
    if "/svp_" in url and "/svp_" in bases[bi]:
        return bases[bi].split("/svp_", 1)[0] + "/svp_" + url.split("/svp_", 1)[1]
    d0 = bases[0].rsplit("/", 1)[0] + "/"
    if url.startswith(d0):
        di = bases[bi].rsplit("/", 1)[0] + "/"
        return di + url[len(d0):]
    if url.startswith(bases[0]):
        return bases[bi] + url[len(bases[0]):]
    return url


def _alt_url(url, bases, attempt):
    if attempt <= 0 or not bases:
        return url
    return _url_for_base(url, bases, attempt)


async def _probe_fast_bases(items, bases, hdrs):
    """并发探测各 CDN 节点首包耗时与带宽，返回 (活跃节点索引列表, 最快测速 MiB/s | None)。"""
    if not bases:
        return [0], None
    d0 = bases[0].rsplit("/", 1)[0] + "/"

    def _matches_cdn(u):
        return u.startswith(("http://", "https://")) and ("/svp_" in u or u.startswith(d0) or u.startswith(bases[0]))

    sample = next(
        (it for it in items
         if _matches_cdn(str(it.get("url", "")))
         and not it.get("range")
         and (it.get("expect") or 0) >= 65536),
        None,
    )
    if sample is None:
        sample = next((it for it in items if _matches_cdn(str(it.get("url", "")))), None)
    if sample is None:
        return [0], None

    end = 262143 if (sample.get("expect") or 0) >= 262144 else 65535
    if sample.get("range"):
        r0, rlen = sample["range"]
        rng_hdr = f"bytes={r0}-{r0 + min(rlen - 1, end)}"
    else:
        rng_hdr = f"bytes=0-{end}"
    probe_hdrs = {**hdrs, "Range": rng_hdr}

    async def probe_one(c, bi):
        u = _url_for_base(sample["url"], bases, bi)
        t0 = time.perf_counter()
        try:
            r = await c.get(u, headers=probe_hdrs)
            dt = time.perf_counter() - t0
            if r.status_code in (200, 206) and r.content:
                return (dt, bi, len(r.content))
        except Exception:
            pass
        return None

    to = httpx.Timeout(connect=4.0, read=4.0, write=4.0, pool=8.0)
    async with httpx.AsyncClient(http2=True, follow_redirects=True, trust_env=False, timeout=to) as c:
        results = await asyncio.gather(*(probe_one(c, bi) for bi in range(len(bases))))
    scored = sorted(x for x in results if x is not None)
    if not scored:
        return [0], None
    best_dt, best_bi, best_bytes = scored[0]
    probe_mib_s = (best_bytes / 1024 / 1024) / max(best_dt, 1e-4)
    if os.environ.get("QQ_PROT_ALL_CDNS") == "1":
        return [bi for _, bi, _ in scored], probe_mib_s
    cutoff = max(0.05, best_dt * 1.35)
    active = [bi for dt, bi, _ in scored if dt <= cutoff] or [best_bi]
    return active, probe_mib_s


def _local_body(url, rng):
    """本地 m3u8 场景：按 byterange 直接读取本地分片文件。"""
    p = url if os.path.exists(url) else urllib.parse.urlsplit(url).path.lstrip("/")
    if not os.path.exists(p):
        return None
    with open(p, "rb") as f:
        data = f.read()
    if rng:
        data = data[rng[0]:rng[0] + rng[1]]
    return data


async def fetch_one(clients, sem, src, it, stat, t0, total_bytes, bases, active_bases, item_idx):
    async with sem:
        if done(src, it):
            stat["skip"] += 1
            stat["bytes"] += it.get("expect") or os.path.getsize(path_of(src, it))
        else:
            last, succeeded = "", False
            rng = it.get("range")
            hdrs = dict(stat["hdrs"])
            if rng:
                hdrs["Range"] = f"bytes={rng[0]}-{rng[0] + rng[1] - 1}"
            local = not str(it["url"]).startswith(("http://", "https://"))
            n_clients = len(clients)
            base0 = active_bases[item_idx % len(active_bases)] if active_bases else 0
            for attempt in range(RETRY):
                try:
                    if bases:
                        bi = base0 if attempt == 0 else (base0 + attempt) % len(bases)
                        url = _url_for_base(it["url"], bases, bi)
                    else:
                        url = it["url"]
                    client = clients[(item_idx + attempt) % n_clients]
                    if local:
                        body = _local_body(url, rng)
                        if body is None:
                            raise RuntimeError(f"本地分片不存在: {url}")
                        rstatus = 200
                    else:
                        r = await client.get(url, headers=hdrs)
                        body, rstatus = r.content, r.status_code
                        if rng and rstatus == 200 and len(body) >= rng[0] + rng[1]:
                            body = body[rng[0]:rng[0] + rng[1]]
                    expect = it.get("expect") or 0
                    if rstatus in (200, 206) and (not expect or len(body) == expect):
                        p = path_of(src, it)
                        os.makedirs(os.path.dirname(p), exist_ok=True)
                        tmp = p + ".part"
                        with open(tmp, "wb") as f:
                            f.write(body)
                        os.replace(tmp, p)
                        stat["ok"] += 1
                        stat["bytes"] += len(body)
                        stat["dl_bytes"] += len(body)
                        succeeded = True
                        break
                    last = f"HTTP {rstatus} len={len(body)}/{expect}"
                except Exception as e:
                    last = f"{type(e).__name__}: {str(e)[:90]}"
                if local:
                    break
                await asyncio.sleep(0.2 + attempt * 0.3)
            if not succeeded:
                stat["fail"] += 1
                stat["failed"].append({"name": it["name"],
                                       "kind": it.get("track") or it["kind"], "error": last})
    n = stat["ok"] + stat["skip"] + stat["fail"]
    if n % 10 == 0 or n == stat["total"]:
        el = max(time.time() - t0, 1e-6)
        rate = stat["dl_bytes"] / el / 1024 / 1024
        remain = max(total_bytes - stat["bytes"], 0)
        eta = (remain / (stat["dl_bytes"] / el) / 60) if stat["dl_bytes"] > 0 else 0.0
        log(f"[进度] {n}/{stat['total']} 完成={stat['ok']} 跳过={stat['skip']} 失败={stat['fail']} "
            f"{stat['bytes']/1024/1024:.1f}/{total_bytes/1024/1024:.1f} MiB "
            f"{rate:.2f} MiB/s ETA {eta:.1f}min")
        with open(os.path.join(src, "progress.json"), "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in stat.items() if k != "hdrs"}, f, ensure_ascii=False, indent=1)


async def _run(src, items, total_bytes, hdrs, bases):
    stat = {"ok": 0, "skip": 0, "fail": 0, "bytes": 0, "dl_bytes": 0, "failed": [],
            "total": len(items), "hdrs": hdrs}
    t0 = time.time()
    active_bases, probe_mib_s = await _probe_fast_bases(items, bases, hdrs)
    eff_workers = WORKERS
    eff_conns = min(H2_CONNS, eff_workers)
    eff_timeout = TIMEOUT
    has_remote = any(str(it.get("url", "")).startswith(("http://", "https://")) for it in items)
    if "QQ_PROT_WORKERS" not in os.environ and probe_mib_s is not None and probe_mib_s < 1.0:
        eff_workers = 4 if probe_mib_s < 0.25 else 6
        eff_conns = min(2, H2_CONNS, eff_workers)
        if "QQ_PROT_TIMEOUT" not in os.environ:
            eff_timeout = max(TIMEOUT, 90.0)
        log(f"[引擎] 弱网自适应 (探测 {probe_mib_s:.2f} MiB/s < 1.0): 降为 {eff_conns} 连接 × {eff_workers} 并发, "
            f"read超时={eff_timeout:.0f}s | 活跃 CDN={active_bases}")
    elif has_remote:
        spd_s = f" | 探速 {probe_mib_s:.1f} MiB/s" if probe_mib_s is not None else ""
        log(f"[引擎] 多连接 HTTP/2: {eff_conns} 连接 × {eff_workers} 并发 | 活跃 CDN {len(active_bases)}/{len(bases)} (优先={active_bases}){spd_s}")
    per_conn = max(8, eff_workers // eff_conns + 4)
    limits = httpx.Limits(max_connections=per_conn, max_keepalive_connections=per_conn)
    sem = asyncio.Semaphore(eff_workers)
    to = httpx.Timeout(connect=15.0, read=eff_timeout, write=15.0, pool=max(120.0, eff_timeout * 2))
    ssl_ctx = ssl.create_default_context()
    clients = [
        httpx.AsyncClient(http2=True, follow_redirects=True, trust_env=False,
                          verify=ssl_ctx, limits=limits, timeout=to)
        for _ in range(eff_conns)
    ]
    try:
        await asyncio.gather(*(fetch_one(clients, sem, src, it, stat, t0, total_bytes, bases, active_bases, i)
                               for i, it in enumerate(items)))
    finally:
        await asyncio.gather(*(c.aclose() for c in clients), return_exceptions=True)
    return stat


def download_shards(src, manifest, hdrs):
    items = manifest["items"]
    bases = manifest.get("bases") or []
    total_bytes = sum(t["bytes"] for t in manifest["tracks"])
    log(f"[任务] {manifest['title']} | {manifest['method']} | {manifest['mode']}/"
        f"{manifest['container']} | {len(manifest['tracks'])} 轨 | {len(items)} 分片 | "
        f"{total_bytes/1024/1024:.1f} MiB | 输出 {src}")
    for t in manifest["tracks"]:
        km = re.search(r"KEYID=0x([0-9A-Fa-f]+)", t["key"] or "")
        log(f"  {t['kind']:10s} {t['segments']:5d} 片 {t['bytes']/1024/1024:.1f} MiB | "
            f"KEYID={km.group(1) if km else '?'} | {len(t.get('keys') or [])} 组 key")
    stat = asyncio.run(_run(src, items, total_bytes, hdrs, bases))
    log(f"[完成] {({k: v for k, v in stat.items() if k not in ('hdrs', 'failed')})}")
    if stat["fail"]:
        raise RuntimeError(f"分片下载失败 {stat['fail']} 个，样本: {stat['failed'][:5]}；重跑可断点续传")
    return stat


def run_pipeline(vid="", cid="", out="", src=None, defn="best", hevc=False,
                 prefetched_vinfo=None, plan_only=False, download_only=False,
                 wvd=None, keep_tmp=False, m3u8="", variant=None, audio=None,
                 subtitle=None, all_audio=False, key=None, license_url="",
                 pssh=None, privacy_mode=False, service_cert=None, wrapper="raw",
                 allow_clear=False, strategy=None):
    """供 qq_batch.py 调用：任意 HLS/受保护分发的完整落盘 + 标准化封装。"""
    if src and os.path.exists(os.path.join(src, "manifest.json")) and not vid and not m3u8:
        with open(os.path.join(src, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        # 兼容旧格式清单：补齐派生分类字段（不写回文件）
        _info = drm.classify(manifest)
        manifest.setdefault("mode", _info["mode"])
        manifest.setdefault("container", _info["container"])
        manifest.setdefault("method", " / ".join(_info["methods"]))
        log(f"[复用] 已有分片目录 {src} | {manifest['mode']}/{manifest['container']}")
    else:
        if not vid and not m3u8:
            raise RuntimeError("需要 --vid / --m3u8 或含 manifest.json 的 --src")
        explicit = drm.parse_key_specs(key or [])
        manifest, subs, hdrs = build_manifest(
            vid=vid, cid=cid, defn=defn, hevc=hevc, prefetched_vinfo=prefetched_vinfo,
            m3u8=m3u8, variant=variant, audio=audio, subtitle=subtitle,
            all_audio=all_audio, license_url=license_url,
            psshs=(pssh or []), keys=explicit, allow_clear=allow_clear)
        src = src or os.path.join(CACHE_ROOT, "protected_" +
                                  (vid or re.sub(r"\W+", "_", os.path.basename(m3u8 or "m3u8"))[:40]) +
                                  "_" + re.sub(r"\W+", "_", manifest["defn"]))
        write_manifest(src, manifest, subs, hdrs)
        log(f"[清单] {src}/manifest.json | {manifest['defn']} | {manifest['mode']}/"
            f"{manifest['container']} | {len(manifest['tracks'])} 轨 | "
            f"{len(manifest['items'])} 分片 | {manifest['duration']:.2f}s")
        if plan_only:
            return src, manifest
        download_shards(src, manifest, hdrs)
    if download_only:
        return src, manifest
    if not out:
        raise RuntimeError("需要 --out 指定成片路径")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    cmd = [sys.executable, "-u", DECRYPT, "--src", src, "--out", out]
    for w in ([wvd] if isinstance(wvd, str) else (wvd or [])):
        cmd += ["--wvd", w]
    for k in (key or []):
        cmd += ["--key", k]
    for p in (pssh or []):
        cmd += ["--pssh", p]
    if license_url:
        cmd += ["--license-url", license_url]
    if privacy_mode:
        cmd += ["--privacy-mode"]
    if service_cert:
        cmd += ["--service-cert", service_cert]
    if wrapper and wrapper != "raw":
        cmd += ["--wrapper", wrapper]
    if strategy and strategy != "auto":
        cmd += ["--strategy", strategy]
    if keep_tmp:
        cmd += ["--keep-tmp"]
    log("[封装] " + " ".join(c if not c.startswith("http") else "<url>" for c in cmd))
    subprocess.run(cmd, check=True)
    return src, manifest


def main():
    ap = argparse.ArgumentParser(description="任意 HLS / 受保护分发的分片落盘 + 标准化封装")
    ap.add_argument("--vid", default="")
    ap.add_argument("--cid", default="")
    ap.add_argument("--m3u8", default="", help="本地或远端 m3u8，绕开 getvinfo")
    ap.add_argument("--out", default="")
    ap.add_argument("--src", default=None)
    ap.add_argument("--defn", default="best", help="清晰度，默认 best (自动最高画质)")
    ap.add_argument("--hevc", action="store_true", help="优先请求 H.265/HEVC")
    ap.add_argument("--h264", action="store_true", help="强制 H.264/AVC（兼容参数，现已默认）")
    ap.add_argument("--variant", default=None, help="变体选择：best/1080p/fhd/带宽数字/hevc/#N")
    ap.add_argument("--audio", default=None, help="音轨选择：default/NAME/LANGUAGE/#N")
    ap.add_argument("--subtitle", default=None, help="字幕轨选择")
    ap.add_argument("--all-audio", action="store_true", help="保留全部音轨")
    ap.add_argument("--allow-clear", action="store_true", help="明文列表也允许落盘")
    ap.add_argument("--wvd", action="append", default=None, help="设备凭据 .wvd（可重复或给目录）")
    ap.add_argument("--key", action="append", default=None, help="显式 KID:KEY（可重复）")
    ap.add_argument("--pssh", action="append", default=None, help="额外 PSSH base64（可重复）")
    ap.add_argument("--license-url", default="", help="自定义播放授权端点")
    ap.add_argument("--wrapper", default="raw", choices=["raw", "json_b64", "json_challenge", "form"])
    ap.add_argument("--privacy-mode", action="store_true")
    ap.add_argument("--service-cert", default=None)
    ap.add_argument("--strategy", default="auto",
                    choices=["auto", "ffmpeg_key", "mp4decrypt", "builtin", "ffmpeg_hls", "clear_copy"])
    ap.add_argument("--plan-only", action="store_true")
    ap.add_argument("--download-only", action="store_true")
    ap.add_argument("--keep-tmp", action="store_true")
    args = ap.parse_args()
    if not args.out and not (args.plan_only or args.download_only):
        ap.error("需要 --out 指定成片路径")
    src, manifest = run_pipeline(
        vid=args.vid, cid=args.cid, out=args.out, src=args.src,
        defn=args.defn, hevc=bool(args.hevc and not args.h264), m3u8=args.m3u8,
        variant=args.variant, audio=args.audio, subtitle=args.subtitle,
        all_audio=args.all_audio, allow_clear=args.allow_clear,
        plan_only=args.plan_only, download_only=args.download_only,
        wvd=args.wvd, keep_tmp=args.keep_tmp, key=args.key,
        license_url=args.license_url, pssh=args.pssh,
        privacy_mode=args.privacy_mode, service_cert=args.service_cert,
        wrapper=args.wrapper, strategy=args.strategy)
    log(f"[完成] src={src} | 成片={args.out or '(未封装)'} | "
        f"模式={manifest.get('mode', '?')}/{manifest.get('container', '?')} | 轨数={len(manifest['tracks'])}")


if __name__ == "__main__":
    main()
