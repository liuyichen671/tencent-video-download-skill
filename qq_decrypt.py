#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机流媒体分片 -> 标准 MP4 的通用标准化封装工具（多 DRM 场景）。

完整链路：
  1. 读 manifest.json，用 qq_drm.classify 判定保护方式 / 容器 / DRM 系统 / 全部 KID；
  2. 多来源解析媒体参数：显式 --key、本地缓存、AES-128 key、Widevine 在线授权
     （多 PSSH / 多设备凭据 / 隐私模式 / 服务证书 / 自定义端点与请求体封装）；
  3. 按 manifest.items 顺序拼接每轨 init + 分片（fMP4 或 TS，任意轨数）；
  4. 按策略封装：ffmpeg -decryption_key / mp4decrypt / 内置 CENC-CBCS 解封装 /
     ffmpeg 原生 HLS AES-128 / 明文 -c copy，失败自动降级；
  5. ffprobe 验收 + 解码抽检 + 原子写入。

适用范围：仅处理本机已有媒体文件与标准播放授权流程，不改动服务端、不改写内容保护机制。

用法：
  py -3 -u qq_decrypt.py --src "<分片目录>" --out "<成片路径>"
  可选：--key KID:KEY（可重复）  --wvd <device.wvd>（可重复/目录）  --keys <file>
        --license-url <url>  --pssh <b64>  --wrapper <raw|json_b64|json_challenge|form>
        --privacy-mode  --service-cert <file>  --strategy <策略>
        --tmp <临时目录>  --keep-tmp

默认设备凭据：可通过 `QQ_WVD_FILE` 环境变量或 `--wvd` 指定，否则默认读取与本脚本同级的 `cdm/device.wvd`。
Cookie 查找顺序：QQ_COOKIE_FILE 环境变量 > 本脚本目录 cookie.txt >
  系统下载文件夹 cookie.txt / cookies.txt。
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

TOOL = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOL)
# 独立于工具目录定位会员 Cookie（导入 qq_getvinfo 前设置，因其 COOKIE_FILE 在导入时求值）
if not os.environ.get("QQ_COOKIE_FILE"):
    _auto_ck = os.path.join(os.environ.get("LOCALAPPDATA", r"C:\Temp"), "qq_dl_cache", "cookie.txt")
    _local_ck = os.path.join(TOOL, "cookie.txt")
    _existing = [p for p in (_local_ck, _auto_ck) if os.path.exists(p)]
    if _existing:
        os.environ["QQ_COOKIE_FILE"] = max(_existing, key=lambda p: os.path.getmtime(p))
    else:
        for _p in (os.path.join(os.path.expanduser("~"), "Downloads", "cookie.txt"),
                   os.path.join(os.path.expanduser("~"), "Downloads", "cookies.txt")):
            if os.path.exists(_p):
                os.environ["QQ_COOKIE_FILE"] = _p
                break
import qq_drm as drm
import qq_getvinfo as q

FFMPEG_BIN = drm.ffmpeg_bin()
FFPROBE_BIN = drm.ffprobe_bin()
DEFAULT_WVD = os.environ.get("QQ_WVD_FILE") or os.path.join(TOOL, "cdm", "device.wvd")
FASTSTART = False
DEFN_MIN_WIDTH = drm.DEFN_MIN_WIDTH
DEFN_LABEL = drm.DEFN_LABEL


def _faststart_flags():
    return ["-movflags", "+faststart"] if FASTSTART else []


def log(msg):
    drm.log(msg)


def load_manifest(src):
    with open(os.path.join(src, "manifest.json"), encoding="utf-8") as f:
        return json.load(f)


def load_cached_keys(path):
    return drm.load_key_cache(path)


def kid_of(track):
    m = re.search(r"KEYID=0x([0-9A-Fa-f]+)", track.get("key", "") or "")
    if m:
        return m.group(1).lower()
    for k in track.get("keys") or []:
        if isinstance(k, dict) and drm.norm_kid(k.get("keyid", "")):
            return drm.norm_kid(k["keyid"])
    return None


def _fetch_fresh_ckc(vid, cid, defn, hevc=False):
    q.set_target(vid, cid)
    log(f"在线刷新播放授权地址：vid={vid} defn={defn}")
    d, _ = q.getvinfo(defn, hevc=hevc)
    ok, reason = q.check_vip(d, defn)
    if not ok:
        raise RuntimeError(f"Cookie 已失效或非 VIP 态 ({reason})，请重新导出 cookie.txt")
    vi = d["vl"]["vi"][0]
    ckc_url = vi.get("ckc")
    if not ckc_url:
        raise RuntimeError("getvinfo 未返回 ckc(播放授权地址)，检查登录态 Cookie")
    return ckc_url


def _license_headers():
    cookie, _ = q.load_cookies()
    return {"User-Agent": q.UA, "Referer": q.PAGE_URL or "https://v.qq.com/",
            "Origin": "https://v.qq.com", "Cookie": cookie,
            "Content-Type": "application/octet-stream"}


def fetch_keys(manifest, wvd_paths, license_url="", psshs=None, privacy_mode=False,
               service_cert=None, wrapper="raw", extra_kids=None):
    """Widevine 在线授权：优先 ckc / 自定义端点，失败再刷新 getvinfo。"""
    vid = manifest.get("vid") or ""
    cid = manifest.get("cid") or ""
    defn = manifest.get("defn") or "fhd"
    hevc = bool(manifest.get("hevc", False))
    url = license_url or manifest.get("license_url") or manifest.get("ckc") or ""
    hdrs = _license_headers()
    ps = list(dict.fromkeys((psshs or []) + (manifest.get("psshs") or [])))
    kids = extra_kids or manifest.get("kids") or []
    if url:
        try:
            return drm.widevine_keys(ps, wvd_paths, url, hdrs,
                                     privacy_mode=privacy_mode, service_cert=service_cert,
                                     wrapper=wrapper, extra_kids=kids)
        except Exception as e:
            log(f"ckc/自定义端点请求失败({type(e).__name__}: {str(e)[:160]})，回退在线刷新 getvinfo")
    if not vid:
        raise RuntimeError("没有可用的播放授权端点，请用 --license-url 指定或提供 --key")
    fresh = _fetch_fresh_ckc(vid, cid, defn, hevc=hevc)
    return drm.widevine_keys(ps, wvd_paths, fresh, hdrs,
                             privacy_mode=privacy_mode, service_cert=service_cert,
                             wrapper=wrapper, extra_kids=kids)


def resolve_keys(manifest, args, info):
    """按优先级汇总 KID→key：显式参数 > manifest.explicit_keys > 缓存 > 在线授权。"""
    keys = {}
    explicit = dict(manifest.get("explicit_keys") or {})
    explicit.update(drm.parse_key_specs(args.key or []))
    if explicit:
        log(f"使用显式媒体参数 {len(explicit)} 组")
        keys.update(explicit)
    cache_path = args.keys or os.path.join(args.src, "content_keys.json")
    cached = load_cached_keys(cache_path)
    if cached:
        log(f"使用本地媒体参数缓存: {cache_path} ({len(cached)} 组)")
        for k, v in cached.items():
            keys.setdefault(k, v)
    need = set(info["kids"])
    if not need:
        need = {k for k in (kid_of(t) for t in manifest["tracks"]) if k}
    if need.issubset(keys):
        return keys, "offline"
    if info["mode"] in ("clear", "aes128"):
        return keys, "offline"  # 明文 / AES-128 走 playlist，不需要内容密钥映射
    wvds = args.wvd or [DEFAULT_WVD]
    if not any(os.path.exists(w) for w in wvds):
        wvds = sorted(glob.glob(os.path.join(TOOL, "cdm_*", "*.wvd"))) or wvds
    online = fetch_keys(manifest, wvds, license_url=args.license_url,
                        psshs=args.pssh, privacy_mode=args.privacy_mode,
                        service_cert=args.service_cert, wrapper=args.wrapper,
                        extra_kids=sorted(need))
    for k, v in online.items():
        keys.setdefault(k, v)
    if keys and not os.path.exists(args.keys or os.path.join(args.src, "content_keys.json")):
        drm.save_key_cache(args.keys or os.path.join(args.src, "content_keys.json"), online)
        log("媒体参数已缓存到 content_keys.json")
    return keys, "online"


def concat_tracks(manifest, src, tmp):
    """按 manifest.items 顺序拼接每轨，返回 {kind: path}。"""
    paths = {}
    by_kind = {}
    for it in manifest["items"]:
        by_kind.setdefault(it.get("track") or it["kind"], []).append(it)
    for kind, items in by_kind.items():
        ext = ".ts" if all(i["name"].lower().endswith(".ts") for i in items) else ".mp4"
        out = os.path.join(tmp, f"{kind}_enc{ext}")
        total = 0
        with open(out, "wb") as fo:
            for it in items:
                p = os.path.join(src, it.get("track") or it["kind"], it["name"])
                size = os.path.getsize(p)
                expect = it.get("expect") or 0
                if expect and size != expect:
                    raise RuntimeError(f"分片长度不符 {kind}/{it['name']}: {size} != {expect}")
                with open(p, "rb") as fi:
                    shutil.copyfileobj(fi, fo, 1024 * 1024)
                total += size
        paths[kind] = out
        log(f"拼接 {kind}: {len(items)} 片 {total / 1024 / 1024:.1f} MiB -> {out}")
    return paths


def key_for_track(track, keys, info):
    kid = kid_of(track)
    if kid and kid in keys:
        return keys[kid]
    if kid is None and len(keys) == 1:
        return next(iter(keys.values()))
    zero = "00000000000000000000000000000000"
    if zero in keys:
        return keys[zero]
    if not keys:
        return None
    raise RuntimeError(f"轨 {track['kind']} 缺少 KID={kid} 的媒体参数（已有 {list(keys)}）")


def is_text_track(kind):
    return kind.startswith(("subtitle", "caption"))


def ffmpeg_merge(triples, out):
    """triples: [(path, decryption_key|None, kind)]；按轨类型精确 map。"""
    cmd = [FFMPEG_BIN, "-hide_banner", "-v", "warning", "-y"]
    for path, key, _kind in triples:
        if key:
            cmd += ["-decryption_key", key]
        cmd += ["-i", path]
    has_text = False
    for i, (path, _key, kind) in enumerate(triples):
        if is_text_track(kind) or path.lower().endswith((".vtt", ".srt")):
            cmd += ["-map", f"{i}:0?"]
            has_text = True
        elif kind.startswith("video"):
            cmd += ["-map", f"{i}:v:0?"]
        elif kind.startswith("audio"):
            cmd += ["-map", f"{i}:a:0?"]
        else:
            cmd += ["-map", f"{i}:0?"]
    cmd += ["-c", "copy"]
    if has_text:
        cmd += ["-c:s", "mov_text"]
    cmd += _faststart_flags() + [out]
    drm.run(cmd)


def merge_simple(inputs, out):
    """解密后的多轨无损合并（不含 -decryption_key）。"""
    cmd = [FFMPEG_BIN, "-hide_banner", "-v", "warning", "-y"]
    for p in inputs:
        cmd += ["-i", p]
    # 按输入顺序映射：第一个输入的全流 + 其余输入的音频/字幕流
    cmd += ["-map", "0"]
    for i in range(1, len(inputs)):
        cmd += ["-map", f"{i}:a?", "-map", f"{i}:s?"]
    cmd += ["-c", "copy"] + _faststart_flags() + [out]
    drm.run(cmd)


def strategy_ffmpeg_key(paths, keys, manifest, out, info):
    ordered = [t for t in manifest["tracks"] if t["kind"] in paths]
    inputs = []
    for t in ordered:
        p = paths[t["kind"]]
        if is_text_track(t["kind"]):
            inputs.append((p, None, t["kind"]))
            continue
        k = key_for_track(t, keys, info)
        if info["mode"] != "clear" and not k:
            raise RuntimeError(f"缺少 {t['kind']} 轨的媒体参数")
        inputs.append((p, k, t["kind"]))
    # 兼容旧双轨主路径的精确命令
    if len(inputs) == 2 and not any(is_text_track(t["kind"]) for t in ordered):
        cmd = [FFMPEG_BIN, "-hide_banner", "-v", "warning", "-y"]
        for p, k, _kind in inputs:
            if k:
                cmd += ["-decryption_key", k]
            cmd += ["-i", p]
        cmd += ["-map", "0:v:0", "-map", "1:a:0", "-c", "copy"] + _faststart_flags() + [out]
        drm.run(cmd)
        return
    ffmpeg_merge(inputs, out)


def strategy_clear_copy(paths, manifest, out):
    ordered = [t["kind"] for t in manifest["tracks"] if t["kind"] in paths]
    merge_simple([paths[k] for k in ordered], out)


def strategy_mp4decrypt(paths, keys, manifest, out):
    exe = drm.mp4decrypt_bin()
    if not exe:
        raise RuntimeError("未找到 mp4decrypt；可设 MP4DECRYPT_BIN 或改用 --strategy ffmpeg_key/builtin")
    dec = []
    for t in manifest["tracks"]:
        kind = t["kind"]
        if kind not in paths or is_text_track(kind):
            continue
        k = key_for_track(t, keys, {})
        kid = kid_of(t) or "00000000000000000000000000000000"
        dst = os.path.join(os.path.dirname(paths[kind]), f"{kind}_dec.mp4")
        cmd = [exe, "--key", f"{kid}:{k}", paths[kind], dst]
        drm.run(cmd)
        dec.append(dst)
    merge_simple(dec, out)


def strategy_builtin(paths, keys, manifest, out, info):
    dec = []
    for t in manifest["tracks"]:
        kind = t["kind"]
        if kind not in paths or is_text_track(kind):
            continue
        k = key_for_track(t, keys, info)
        dst = os.path.join(os.path.dirname(paths[kind]), f"{kind}_dec.mp4")
        scheme = "cbcs" if info["mode"] == "cbcs" else "cenc"
        _, n = drm.decrypt_fragmented_mp4(paths[kind], keys if k is None else
                                          {kid_of(t) or next(iter(keys)): k},
                                          scheme=scheme, default_kid=kid_of(t) or "",
                                          out_path=dst)
        log(f"内置解封装 {kind}: 处理 {n} 个样本")
        if n == 0:
            raise RuntimeError(f"内置解封装未找到显式 IV（senc）信息；该流为隐式 IV，请用 --strategy ffmpeg_key")
        dec.append(dst)
    merge_simple(dec, out)


def strategy_ffmpeg_hls(src, manifest, paths, out):
    """AES-128：用本地 playlist（key 已落盘）交给 ffmpeg 原生解密。"""
    ordered = [t for t in manifest["tracks"]]
    inputs = []
    for t in ordered:
        lp = os.path.join(src, t["kind"], "playlist_local.m3u8")
        inputs.append(lp if os.path.exists(lp) else paths.get(t["kind"]))
    inputs = [x for x in inputs if x]
    if not inputs:
        raise RuntimeError("没有可用的本地 playlist 或拼接文件")
    cmd = [FFMPEG_BIN, "-hide_banner", "-v", "warning", "-y",
           "-allowed_extensions", "ALL"]
    for p in inputs:
        cmd += ["-i", p]
    cmd += ["-map", "0:v:0?", "-map", "0:a:0?"]
    for i in range(1, len(inputs)):
        cmd += ["-map", f"{i}:a:0?"]
    cmd += ["-c", "copy"] + _faststart_flags() + [out]
    drm.run(cmd)


def run_strategy(name, src, paths, keys, manifest, out, info):
    if name == "clear_copy":
        return strategy_clear_copy(paths, manifest, out)
    if name == "ffmpeg_hls":
        return strategy_ffmpeg_hls(src, manifest, paths, out)
    if name == "ffmpeg_key":
        return strategy_ffmpeg_key(paths, keys, manifest, out, info)
    if name == "mp4decrypt":
        return strategy_mp4decrypt(paths, keys, manifest, out)
    if name == "builtin":
        return strategy_builtin(paths, keys, manifest, out, info)
    raise RuntimeError(f"未知策略 {name}")


def verify(out, manifest, info):
    need_v = any(not is_text_track(t["kind"]) and t.get("type", "VIDEO") == "VIDEO"
                 for t in manifest["tracks"])
    need_a = any(t.get("type") == "AUDIO" or t["kind"].startswith("audio")
                 for t in manifest["tracks"])
    if need_v is False and any(t["kind"] == "video" for t in manifest["tracks"]):
        need_v = True
    return drm.ffprobe_verify(out, float(manifest.get("duration") or 0),
                              defn=(manifest.get("defn") or "fhd").lower(),
                              need_video=need_v, need_audio=need_a)


def main():
    global FASTSTART
    ap = argparse.ArgumentParser(description="本机流媒体分片通用标准化封装（多 DRM 场景）")
    ap.add_argument("--src", required=True, help="含 manifest.json 的分片目录")
    ap.add_argument("--out", default=None, help="成片输出路径")
    ap.add_argument("--wvd", action="append", default=None, help="设备凭据 .wvd（可重复或给目录）")
    ap.add_argument("--keys", default=None, help="缓存 content_keys.json 路径")
    ap.add_argument("--key", action="append", default=None, help="显式 KID:KEY（可重复）")
    ap.add_argument("--pssh", action="append", default=None, help="额外 PSSH base64（可重复）")
    ap.add_argument("--license-url", default="", help="自定义播放授权端点")
    ap.add_argument("--wrapper", default="raw", choices=["raw", "json_b64", "json_challenge", "form"])
    ap.add_argument("--privacy-mode", action="store_true")
    ap.add_argument("--service-cert", default=None)
    ap.add_argument("--strategy", default="auto",
                    choices=["auto", "ffmpeg_key", "mp4decrypt", "builtin", "ffmpeg_hls", "clear_copy"])
    ap.add_argument("--tmp", default=None, help="本地临时拼接目录")
    ap.add_argument("--keep-tmp", action="store_true", help="保留临时拼接文件")
    ap.add_argument("--no-decode-check", action="store_true")
    ap.add_argument("--faststart", action="store_true", help="追加 -movflags +faststart（本地播放通常无需开启）")
    args = ap.parse_args()
    FASTSTART = bool(args.faststart)

    src = args.src
    manifest = load_manifest(src)
    info = drm.classify(manifest)
    defn = (manifest.get("defn") or "fhd").lower()
    label = DEFN_LABEL.get(defn, defn.upper())
    title = re.sub(r'[\\/:*?"<>|]', "_", manifest.get("title") or manifest.get("vid") or "video")
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(src)),
                                   f"{title}_{label}_封装版.mp4")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    _tmp_root = os.environ.get("QQ_TMP_DIR") or os.path.join(
        os.environ.get("LOCALAPPDATA", TOOL), "qq_dl_cache")
    tmp = args.tmp or os.path.join(_tmp_root,
                                   "decrypt_" + (manifest.get("vid") or
                                                 re.sub(r"\W+", "_", title)[:40]))
    os.makedirs(tmp, exist_ok=True)

    log(f"[分类] 模式={info['mode']} 容器={info['container']} "
        f"方法={','.join(info['methods'])} 系统={','.join(info['systems']) or '-'} "
        f"KID数={len(info['kids'])} PSSH数={len(info['psshs'])} 轨数={len(manifest['tracks'])}")
    keys, origin = resolve_keys(manifest, args, info)
    log(f"[参数] 共 {len(keys)} 组媒体参数（来源 {origin}）")

    strategy, reason = drm.choose_strategy(info) if args.strategy == "auto" else (args.strategy, "手动指定")
    log(f"[策略] {strategy} — {reason}")

    paths = concat_tracks(manifest, src, tmp)
    mux_tmp = os.path.join(tmp, "_mux_tmp.mp4")
    fallbacks = [strategy]
    if args.strategy == "auto":
        if strategy == "ffmpeg_key":
            if drm.mp4decrypt_bin():
                fallbacks.append("mp4decrypt")
            fallbacks.append("builtin")
        elif strategy == "mp4decrypt":
            fallbacks += ["ffmpeg_key", "builtin"]
        elif strategy == "ffmpeg_hls":
            fallbacks.append("clear_copy")
    errors = []
    for s in dict.fromkeys(fallbacks):
        if os.path.exists(mux_tmp):
            os.remove(mux_tmp)
        try:
            run_strategy(s, src, paths, keys, manifest, mux_tmp, info)
            log(f"[封装完成] 策略 {s} -> 临时成片")
            break
        except Exception as e:
            errors.append(f"{s}: {type(e).__name__}: {str(e)[:300]}")
            log(f"[策略失败] {errors[-1]}")
    else:
        raise RuntimeError("全部封装策略失败；" + " | ".join(errors))

    ok, _ = verify(mux_tmp, manifest, info)
    if not ok:
        raise RuntimeError("ffprobe 验收未通过，请检查成片")
    if not args.no_decode_check:
        bad = drm.decode_spot_check(mux_tmp, (0,), 10)
        if bad:
            raise RuntimeError(f"解码抽检失败: {bad}")
        log("前 10 秒解码抽检通过")
    drm.atomic_move(mux_tmp, out)
    if not args.keep_tmp:
        shutil.rmtree(tmp, ignore_errors=True)
        log("已清理临时拼接目录")
    log(f"完成: {out}")


if __name__ == "__main__":
    main()
