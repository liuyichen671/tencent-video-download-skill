#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通用腾讯视频批量/单集下载入口（默认自动最高画质 + H.264/AVC）。
基于 qq_dl.py v3 Async HTTP/2 引擎 + 本地 SSD 缓存 + ffprobe 强校验。
检测到受保护分发（SAMPLE-AES-CTR / fMP4）时自动转 qq_protected.py 的分片落盘 + 标准化封装流程。

用法:
    py -3 -u qq_batch.py url <URL> --out <输出目录> [--title 标题] [--defn best]
    py -3 -u qq_batch.py vid <VID> [--cid CID] --out <输出目录> [--title 标题] [--defn best]
    py -3 -u qq_batch.py list <episodes.json> [--cid CID] --out <输出目录> [--defn best]
    py -3 -u qq_batch.py album <URL> --out <输出目录> [--defn best] [--include 词1,词2] [--exclude 词1,词2] [--category 栏目名] [--limit N]
"""
import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import qq_getvinfo as q
import qq_series as qs
import qq_dl as dl

FFPROBE = dl.FFPROBE

DEFN_LABEL = {
    "sd": "270P",
    "hd": "480P",
    "shd": "720P",
    "fhd": "1080P",
    "uhd": "4K",
}
DEFN_MIN_WIDTH = {
    "sd": 320,
    "hd": 640,
    "shd": 960,
    "fhd": 1280,
    "uhd": 1920,
}
FATAL_ERR_KEYS = ("Cookie 已失效", "非 VIP", "em=94", "em=93", "设备已超限")

# 受保护分发（DRM/HLS 通用）扩展参数，由 main() 写入，_run_protected() 透传给 qq_protected
OPTS = {}


def get_cache_root(out_dir):
    return os.environ.get("QQ_TMP_DIR") or os.path.join(
        os.environ.get("LOCALAPPDATA", r"C:\Temp"),
        "qq_dl_cache",
        os.path.basename(os.path.normpath(out_dir)) or "default",
    )


def safe_name(t):
    s = re.sub(r'[\\/:*?"<>|]', "_", t or "")
    s = s.replace("“", "").replace("”", "").replace("：", "_").replace("～", "")
    s = re.sub(r"\s+", "", s)
    return s[:70]


def final_path(out_dir, idx, item, indexed=True, defn="fhd"):
    title = item.get("title") or item["vid"]
    prefix = f"{idx:02d}_" if indexed else ""
    label = DEFN_LABEL.get((defn or "fhd").lower(), (defn or "fhd").upper())
    fname = f"{prefix}{safe_name(title)}_{label}.mp4"
    subdir = (item.get("subdir") or "").strip()
    return os.path.join(out_dir, subdir, fname) if subdir else os.path.join(out_dir, fname)


def verify(path, expected_sec, require_hevc=True, defn="fhd"):
    if not os.path.exists(path) or os.path.getsize(path) < 1024 * 1024:
        return False
    try:
        r = subprocess.run(
            [FFPROBE, "-v", "error", "-show_entries",
             "format=duration:stream=width,height,codec_type,codec_name", "-of", "json", path],
            capture_output=True, text=True, timeout=120,
        )
        d = json.loads(r.stdout)
        dur = float(d["format"]["duration"])
        vids = [s for s in d.get("streams", []) if s.get("codec_type") == "video"]
        auds = [s for s in d.get("streams", []) if s.get("codec_type") == "audio"]
        w = int(vids[0]["width"]) if vids else 0
        h = int(vids[0].get("height") or 0) if vids else 0
        vcodec = vids[0].get("codec_name", "?") if vids else "?"
        acodec = auds[0].get("codec_name", "?") if auds else "?"
        dur_ok = (abs(dur - expected_sec) / max(expected_sec, 1) < 0.05
                  if expected_sec > 0 else dur > 20)
        min_w = DEFN_MIN_WIDTH.get((defn or "fhd").lower(), 320)
        hevc_ok = (vcodec == "hevc") if require_hevc else bool(vids)
        ok = dur_ok and w >= min_w and hevc_ok and bool(auds)
        print(
            f"  [校验] {os.path.basename(path)} {w}x{h} {vcodec}+{acodec} "
            f"时长={dur:.1f}s/{expected_sec}s -> {'OK' if ok else 'FAIL'}",
            flush=True,
        )
        return ok
    except Exception as e:
        print(f"  [校验失败] {type(e).__name__}: {str(e)[:100]}", flush=True)
        return False


def cleanup(wd):
    """清理本集本地缓存目录内的临时文件。"""
    n = 0
    for sub in ("chunks", "chunks_v2", "segments"):
        d = os.path.join(wd, sub)
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                try:
                    os.remove(p)
                    n += 1
                except OSError:
                    pass
        try:
            os.rmdir(d)
        except OSError:
            pass
    for fname in ("concat.txt", "_mux_tmp.mp4"):
        p = os.path.join(wd, fname)
        if os.path.isfile(p):
            try:
                os.remove(p)
                n += 1
            except OSError:
                pass
    print(f"  [清理] 临时文件 {n} 个", flush=True)


def configure(cache_root, cid, vid, final, defn="best", use_hevc=False, require_hevc=False):
    q.set_target(vid, cid)
    wd = os.path.join(cache_root, f"{vid}_{defn}")
    dl.OUT_DIR = wd
    dl.CHUNK_DIR = os.path.join(wd, "chunks_v2")
    dl.SEG_DIR = os.path.join(wd, "segments")
    dl.FINAL_MP4 = final
    dl.PROGRESS = os.path.join(wd, "progress.json")
    dl.DEFN = defn
    dl.REQUIRE_VIP = True
    dl.USE_HEVC = use_hevc
    dl.REQUIRE_HEVC = require_hevc
    dl._OPENER = None
    dl._COOKIE = None
    dl._stat = {"ok": 0, "skip": 0, "fail": 0, "bytes": 0, "dl_bytes": 0, "start": time.time()}
    dl._failed = []
    os.makedirs(wd, exist_ok=True)
    return wd


def _finalize_ts_job(wd, final, expect, require_hevc, defn, resolved_title):
    try:
        dl.merge_dir(wd, final)
        if verify(final, expect, require_hevc=require_hevc, defn=defn):
            cleanup(wd)
            return "ok", final, defn, False, resolved_title
    except Exception as e:
        print(f"  [后台合并失败] {type(e).__name__}: {str(e)[:200]}", flush=True)
    return "fail", final, defn, False, resolved_title


def _finalize_protected_job(prot_src, final, expect, defn, wd, opts, resolved_title):
    import qq_protected as prot
    try:
        prot.run_pipeline(src=prot_src, out=final, **opts)
        if verify(final, expect, require_hevc=False, defn=defn):
            cleanup(wd)
            if prot_src and os.path.isdir(prot_src):
                shutil.rmtree(prot_src, ignore_errors=True)
                print(f"  [清理] 受保护分片缓存目录 {prot_src}", flush=True)
            return "ok", final, defn, True, resolved_title
    except Exception as pe:
        pmsg = str(pe)
        print(f"  [后台标准化封装失败] {type(pe).__name__}: {pmsg[:300]}", flush=True)
        if any(k in pmsg for k in FATAL_ERR_KEYS):
            raise
    return "fail", final, defn, True, resolved_title


def _run_protected(r, cid, final, expect, defn, wd, use_hevc=False, prefetched_vinfo=None, executor=None):
    if verify(final, expect, require_hevc=False, defn=defn):
        print(f"  [跳过] 已完成受保护成片 {os.path.basename(final)}", flush=True)
        return "skip"
    import qq_protected as prot
    opts = {k: v for k, v in OPTS.items() if k not in ("m3u8",)}
    for p_attempt in range(1, 4):
        print(f"  [分支] 受保护分发 第 {p_attempt} 轮 -> 分片落盘" + (" (流水线)" if executor else " + 标准化封装"), flush=True)
        try:
            prot_src, _ = prot.run_pipeline(
                vid=r["vid"], cid=cid, out=final, defn=defn, hevc=use_hevc,
                prefetched_vinfo=prefetched_vinfo if p_attempt == 1 else None,
                download_only=bool(executor),
                **opts,
            )
            if executor:
                return ("pending", executor.submit(
                    _finalize_protected_job, prot_src, final, expect, defn, wd, opts, r.get("title") or r["vid"]
                ))
            if verify(final, expect, require_hevc=False, defn=defn):
                cleanup(wd)
                if prot_src and os.path.isdir(prot_src):
                    shutil.rmtree(prot_src, ignore_errors=True)
                    print(f"  [清理] 受保护分片缓存目录 {prot_src}", flush=True)
                return "ok"
        except Exception as pe:
            pmsg = str(pe)
            print(f"  [标准化封装失败] {type(pe).__name__}: {pmsg[:300]}", flush=True)
            if any(k in pmsg for k in FATAL_ERR_KEYS):
                raise
        print("  [重试] 受保护分片断点续传，已完成分片自动跳过", flush=True)
    return "fail"


def download_one(cache_root, default_cid, idx, r, out_dir, defn="best",
                 use_hevc=False, require_hevc=False, indexed=True, prev_state=None, executor=None):
    cid = r.get("cid") or default_cid
    prev_state = prev_state or {}
    prev_prot = bool(prev_state.get("protected"))
    prev_file = prev_state.get("file") or ""
    prev_defn = prev_state.get("defn") or (defn if defn != "best" else "fhd")
    expect = int(r.get("duration") or 0)
    skip_hevc = require_hevc and not prev_prot

    # 1. 优先复用 batch_state.json 记录的已有成片跳过（免网络请求，仅匹配当前输出目录）
    norm_out = os.path.normcase(os.path.abspath(out_dir)).rstrip("\\/") + os.sep
    prev_in_out = bool(prev_file) and os.path.normcase(os.path.abspath(prev_file)).startswith(norm_out)
    if prev_in_out and (defn == "best" or prev_defn == defn):
        if verify(prev_file, expect, require_hevc=skip_hevc, defn=prev_defn):
            print(f"  [跳过] 已完成 {os.path.basename(prev_file)}", flush=True)
            return "skip", prev_file, prev_defn, prev_prot, prev_state.get("title") or r.get("title") or r["vid"]

    # 2. 若已明确清晰度与标题，也直接检查目标文件是否存在
    has_explicit_title = bool(r.get("title") and r.get("title") != r["vid"])
    if defn != "best" and has_explicit_title:
        early_final = final_path(out_dir, idx, r, indexed=indexed, defn=defn)
        if verify(early_final, expect, require_hevc=skip_hevc, defn=defn):
            print(f"  [跳过] 已完成 {os.path.basename(early_final)}", flush=True)
            return "skip", early_final, defn, prev_prot, r["title"]

    # 3. 预先 getvinfo：解析最高可用画质 (best)、真实标题与准确时长，并复用给后续流程
    q.set_target(r["vid"], cid)
    prefetched = None
    actual_defn = defn
    resolved_title = r.get("title") or r["vid"]
    try:
        if (defn or "best").lower() == "best":
            prefetched, _, actual_defn = q.getvinfo_best(hevc=use_hevc)
        else:
            prefetched, _ = q.getvinfo(defn, hevc=use_hevc)
            actual_defn = defn
        ok, reason = q.check_vip(prefetched, actual_defn)
        if not ok:
            raise RuntimeError(f"Cookie 已失效或非 VIP 态 ({reason})，请重新导出 cookie.txt")
        vi = ((prefetched.get("vl") or {}).get("vi") or [{}])[0]
        if not has_explicit_title and vi.get("ti"):
            resolved_title = vi["ti"]
        if expect <= 0 and vi.get("td"):
            expect = int(float(vi["td"]))
        print(f"  [定档] {resolved_title} | defn={actual_defn} | {vi.get('vw')}x{vi.get('vh')} | "
              f"hevc={vi.get('hevc')} | {expect}s", flush=True)
    except RuntimeError as e:
        if any(k in str(e) for k in FATAL_ERR_KEYS):
            raise
        print(f"  [预探测异常] {str(e)[:200]}", flush=True)
        prefetched = None
        if actual_defn == "best":
            actual_defn = "fhd"

    item_for_name = {**r, "title": resolved_title}
    final = final_path(out_dir, idx, item_for_name, indexed=indexed, defn=actual_defn)
    if verify(final, expect, require_hevc=skip_hevc, defn=actual_defn):
        print(f"  [跳过] 已完成 {os.path.basename(final)}", flush=True)
        return "skip", final, actual_defn, prev_prot, resolved_title

    wd = configure(cache_root, cid, r["vid"], final, defn=actual_defn,
                   use_hevc=use_hevc, require_hevc=require_hevc)
    for attempt in range(1, 4):
        print(f"  [下载] 第 {attempt} 轮 | vid={r['vid']} | defn={actual_defn}", flush=True)
        try:
            if dl.download(prefetched_vinfo=prefetched if attempt == 1 else None, do_merge=(executor is None)):
                if executor is not None:
                    fut = executor.submit(
                        _finalize_ts_job, wd, final, expect, require_hevc, actual_defn, resolved_title
                    )
                    return ("pending", fut), final, actual_defn, False, resolved_title
                if verify(final, expect, require_hevc=require_hevc, defn=actual_defn):
                    cleanup(wd)
                    return "ok", final, actual_defn, False, resolved_title
        except RuntimeError as e:
            msg = str(e)
            print(f"  [异常] {msg[:200]}", flush=True)
            if any(k in msg for k in FATAL_ERR_KEYS):
                raise
            if isinstance(e, dl.ProtectedStream):
                st = _run_protected(
                    {**r, "title": resolved_title}, cid, final, expect, e.defn or actual_defn, wd,
                    use_hevc=use_hevc, prefetched_vinfo=e.vinfo, executor=executor,
                )
                return st, final, e.defn or actual_defn, True, resolved_title
            if "非 H.265" in msg:
                return "fail", final, actual_defn, False, resolved_title
        except Exception as e:
            print(f"  [异常] {type(e).__name__}: {str(e)[:200]}", flush=True)
        print("  [重试] 断点续传，已完成分片自动跳过", flush=True)
    return "fail", final, actual_defn, False, resolved_title


def run_batch(items, default_cid, out_dir, defn="best", use_hevc=False, require_hevc=False, indexed=True, pipeline=True):
    os.makedirs(out_dir, exist_ok=True)
    cache_root = get_cache_root(out_dir)
    os.makedirs(cache_root, exist_ok=True)
    state_path = os.path.join(cache_root, "batch_state.json")
    total_h = sum(int(r.get("duration") or 0) for r in items) / 3600
    codec_str = "HEVC(严格)" if require_hevc else ("HEVC(优先)" if use_hevc else "H.264(默认)")
    use_pipe = bool(pipeline and len(items) > 1)
    print(f"[批量] {len(items)} 集 | 内容 {total_h:.1f} 小时 | {defn} "
          f"{codec_str} | {'流水线并行' if use_pipe else '串行'} | 缓存 {cache_root} | 输出 {out_dir}", flush=True)

    if os.path.exists(state_path):
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    else:
        state = {}
    t0 = time.time()

    def _save_state(vid, entry):
        state[vid] = entry
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)

    def _flush_pending(pending):
        if pending is None:
            return
        p_idx, p_vid, fut = pending
        f_st, f_file, f_defn, f_prot, f_title = fut.result()
        _save_state(p_vid, {
            "index": p_idx, "title": f_title, "status": f_st,
            "file": f_file, "defn": f_defn, "protected": f_prot,
        })
        print(f"[流水线完成] {p_idx}/{len(items)} {f_title} 状态={f_st} 累计 {((time.time()-t0)/60):.1f}min", flush=True)

    pending = None
    ctx = concurrent.futures.ThreadPoolExecutor(max_workers=1) if use_pipe else None
    try:
        for i, r in enumerate(items, 1):
            title = r.get("title") or r["vid"]
            print(f"\n===== [{i}/{len(items)}] {title} | {r.get('duration', 0)}s | vid={r['vid']} =====",
                  flush=True)
            st, out_file, actual_defn, is_prot, resolved_title = download_one(
                cache_root, default_cid, i, r, out_dir,
                defn=defn, use_hevc=use_hevc, require_hevc=require_hevc,
                indexed=indexed, prev_state=state.get(r["vid"]), executor=ctx,
            )
            if isinstance(st, tuple) and st[0] == "pending":
                if pending is not None:
                    _flush_pending(pending)
                pending = (i, r["vid"], st[1])
                print(f"[汇总] {i}/{len(items)} 分片就绪 -> 后台封装/拷贝中，立即开始下一集", flush=True)
            else:
                _save_state(r["vid"], {
                    "index": i, "title": resolved_title, "status": st,
                    "file": out_file, "defn": actual_defn, "protected": is_prot,
                })
                print(f"[汇总] {i}/{len(items)} 状态={st} 累计 {((time.time()-t0)/60):.1f}min", flush=True)
        _flush_pending(pending)
    finally:
        if ctx is not None:
            ctx.shutdown(wait=True)

    cur_vids = {r["vid"] for r in items}
    fails = [v for k, v in state.items() if k in cur_vids and v["status"] == "fail"]
    print(f"\n[批量完成] 成功/跳过 {len(items)-len(fails)} / 失败 {len(fails)} "
          f"总耗时 {(time.time()-t0)/3600:.2f} 小时", flush=True)
    for v in fails:
        print("  失败:", v["title"], flush=True)
    return 0 if not fails else 1


def _load_list_file(path, cli_cid=""):
    raw = json.load(open(path, encoding="utf-8"))
    if isinstance(raw, list):
        return cli_cid, raw
    if isinstance(raw, dict):
        cid = cli_cid or raw.get("cid", "")
        if "episodes" in raw:
            return cid, list(raw["episodes"])
        # 兼容扁平分组对象：{group: [items]}
        items = []
        for v in raw.values():
            if isinstance(v, list):
                items.extend(v)
        return cid, items
    raise RuntimeError(f"无法识别的清单 JSON 格式: {path}")


def main():
    parser = argparse.ArgumentParser(
        description="通用腾讯视频批量/单集下载器（默认最高可用画质 + H.264/AVC）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_common(p):
        p.add_argument("--out", default=os.path.join(".", "downloads"), help="成片输出目录（默认 ./downloads）")
        p.add_argument("--defn", default="best", help="清晰度（默认 best = 自动最高可用画质，可选 uhd/fhd/shd/hd/sd）")
        p.add_argument("--hevc", action="store_true", help="优先请求 H.265/HEVC（默认 H.264/AVC）")
        p.add_argument("--h264", action="store_true", help="强制 H.264/AVC（兼容参数，现已默认）")
        p.add_argument("--require-hevc", action="store_true", help="严格要求 H.265/HEVC（非 HEVC 则跳过）")
        p.add_argument("--allow-h264", action="store_true", help="兼容参数（现已默认 H.264）")
        # 受保护分发 / 通用 HLS 扩展参数
        p.add_argument("--m3u8", default="", help="直接给本地或远端 m3u8，绕开 getvinfo 走通用落盘+封装")
        p.add_argument("--variant", default=None, help="master 变体选择：best/1080p/fhd/带宽/hevc/#N")
        p.add_argument("--audio", default=None, help="音轨选择：default/NAME/LANGUAGE/#N")
        p.add_argument("--subtitle", default=None, help="字幕轨选择")
        p.add_argument("--all-audio", action="store_true", help="保留全部音轨")
        p.add_argument("--wvd", action="append", default=None, help="设备凭据 .wvd（可重复或给目录）")
        p.add_argument("--key", action="append", default=None, help="显式 KID:KEY（可重复）")
        p.add_argument("--pssh", action="append", default=None, help="额外 PSSH base64（可重复）")
        p.add_argument("--license-url", default="", help="自定义播放授权端点")
        p.add_argument("--wrapper", default="raw", choices=["raw", "json_b64", "json_challenge", "form"])
        p.add_argument("--privacy-mode", action="store_true", help="Widevine 隐私模式（需服务证书）")
        p.add_argument("--service-cert", default=None, help="Widevine 服务证书文件或 base64")
        p.add_argument("--strategy", default="auto",
                       choices=["auto", "ffmpeg_key", "mp4decrypt", "builtin", "ffmpeg_hls", "clear_copy"])
        p.add_argument("--allow-clear", action="store_true", help="明文列表也允许落盘并封装")
        p.add_argument("--no-pipeline", action="store_true", help="关闭多集下载与封装/拷贝流水线并行")

    p_url = sub.add_parser("url", help="通过播放页 URL 下载单集")
    p_url.add_argument("target", help="腾讯视频播放页 URL")
    p_url.add_argument("--title", default="", help="可选输出文件标题")
    add_common(p_url)

    p_vid = sub.add_parser("vid", help="通过 VID 下载单集")
    p_vid.add_argument("vid", help="11 位视频 VID")
    p_vid.add_argument("--cid", default="", help="可选专辑 CID")
    p_vid.add_argument("--title", default="", help="可选输出文件标题")
    add_common(p_vid)

    p_list = sub.add_parser("list", help="批量下载清单 JSON（episodes.json 或列表）")
    p_list.add_argument("plan", help="清单 JSON 文件路径")
    p_list.add_argument("--cid", default="", help="覆盖专辑 CID")
    p_list.add_argument("--flat", action="store_true", help="忽略条目中的 subdir 平铺输出")
    add_common(p_list)

    p_album = sub.add_parser("album", help="自动枚举专辑并按条件批量下载")
    p_album.add_argument("target", help="专辑页或任一分集播放页 URL")
    p_album.add_argument("--cid", default="", help="可选专辑 CID")
    p_album.add_argument("--include", default="", help="逗号分隔的包含关键词")
    p_album.add_argument("--exclude", default="", help="逗号分隔的排除关键词")
    p_album.add_argument("--category", default="", help="按分类名筛选")
    p_album.add_argument("--limit", type=int, default=0, help="限制枚举前 N 条")
    add_common(p_album)

    args = parser.parse_args()
    require_hevc = bool(args.require_hevc)
    use_hevc = bool((args.hevc or require_hevc) and not args.h264)
    OPTS.update({
        "variant": args.variant, "audio": args.audio, "subtitle": args.subtitle,
        "all_audio": args.all_audio, "wvd": args.wvd, "key": args.key,
        "pssh": args.pssh, "license_url": args.license_url, "wrapper": args.wrapper,
        "privacy_mode": args.privacy_mode, "service_cert": args.service_cert,
        "strategy": args.strategy, "allow_clear": args.allow_clear,
    })
    if args.m3u8:
        # 直接给定任意 m3u8：单文件全链路，不进入批量调度
        import qq_protected as prot
        out = args.out if args.out.lower().endswith(".mp4") else os.path.join(
            args.out, os.path.splitext(os.path.basename(args.m3u8))[0] + ".mp4")
        src, mf = prot.run_pipeline(m3u8=args.m3u8, out=out, **OPTS)
        print(f"[完成] 成片={out} | 模式={mf['mode']}/{mf['container']} | 分片目录={src}", flush=True)
        raise SystemExit(0)

    if args.cmd == "url":
        cid, vid = q.parse_url(args.target)
        if not vid:
            raise SystemExit("URL 中未找到具体 VID；若要整部枚举请改用 album 子命令")
        items = [{"vid": vid, "cid": cid, "title": args.title or vid, "duration": 0}]
        raise SystemExit(run_batch(items, cid, args.out, defn=args.defn,
                                   use_hevc=use_hevc, require_hevc=require_hevc, indexed=False,
                                   pipeline=not args.no_pipeline))

    if args.cmd == "vid":
        items = [{"vid": args.vid, "cid": args.cid, "title": args.title or args.vid, "duration": 0}]
        raise SystemExit(run_batch(items, args.cid, args.out, defn=args.defn,
                                   use_hevc=use_hevc, require_hevc=require_hevc, indexed=False,
                                   pipeline=not args.no_pipeline))

    if args.cmd == "list":
        cid, items = _load_list_file(args.plan, args.cid)
        if args.flat:
            items = [{**x, "subdir": ""} for x in items]
        raise SystemExit(run_batch(items, cid, args.out, defn=args.defn,
                                   use_hevc=use_hevc, require_hevc=require_hevc, indexed=True,
                                   pipeline=not args.no_pipeline))

    if args.cmd == "album":
        res = qs.enumerate_album(
            cid=args.cid, url=args.target,
            include=args.include, exclude=args.exclude, category=args.category, limit=args.limit,
        )
        os.makedirs(args.out, exist_ok=True)
        ep_file = os.path.join(args.out, "episodes.json")
        with open(ep_file, "w", encoding="utf-8") as f:
            json.dump({"cid": res["cid"], "title": res["title"], "episodes": res["episodes"]},
                      f, ensure_ascii=False, indent=1)
        print(f"[清单] 已保存 {ep_file}", flush=True)
        raise SystemExit(run_batch(res["episodes"], res["cid"], args.out,
                                   defn=args.defn, use_hevc=use_hevc, require_hevc=require_hevc, indexed=True,
                                   pipeline=not args.no_pipeline))


if __name__ == "__main__":
    main()
