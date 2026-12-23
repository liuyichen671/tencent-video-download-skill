#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
腾讯视频 getvinfo 明文接口工具（带完整会员登录态）。
cKey 签名算法对齐 yt-dlp TencentBaseIE._get_ckey，并固定复用 Cookie 中的 video_guid。

用法:
    python qq_getvinfo.py probe <URL或VID> [--cid CID] [--defn fhd] [--save]
    python qq_getvinfo.py all   <URL或VID> [--cid CID] [--save]
"""
import argparse
import json
import os
import random
import re
import string
import time
import urllib.parse
import urllib.request

from Crypto.Cipher import AES

BASE = os.path.dirname(os.path.abspath(__file__))
_LOCAL_COOKIE = os.path.join(BASE, "cookie.txt")
_AUTO_COOKIE = os.path.join(os.environ.get("LOCALAPPDATA", r"C:\Temp"), "qq_dl_cache", "cookie.txt")
_FALLBACK_COOKIE = os.path.join(os.path.expanduser("~"), "Downloads", "cookies.txt")


def resolve_cookie_file():
    """按 QQ_COOKIE_FILE > 本地/自动同步中最新的一份 > Downloads/cookies.txt 解析 Cookie 路径。"""
    env_ck = os.environ.get("QQ_COOKIE_FILE")
    if env_ck:
        return env_ck
    existing = [p for p in (_LOCAL_COOKIE, _AUTO_COOKIE) if os.path.exists(p)]
    if existing:
        return max(existing, key=lambda p: os.path.getmtime(p))
    return _FALLBACK_COOKIE


COOKIE_FILE = resolve_cookie_file()

VID = ""
CID = ""
PAGE_URL = ""
API = "https://h5vv6.video.qq.com/getvinfo"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
KEY = b"Ok\xda\xa3\x9e/\x8c\xb0\x7f^r-\x9e\xde\xf3\x14"
IV = b"\x01PJ\xf3V\xe6\x19\xcf.B\xbb\xa6\x8c?p\xf9"
APPVER = "3.5.57"
PLATFORM = os.environ.get("QQ_PLATFORM", "4100201")
HEVC_LV = os.environ.get("QQ_HEVCLV", "0")  # 默认 0 (H.264/AVC)；设 "28" 优先请求 H.265/HEVC


def parse_url(url_or_vid, cid=""):
    """从腾讯视频播放页 URL 或裸 VID 解析出 (cid, vid)。"""
    s = (url_or_vid or "").strip()
    m = re.search(r"/x/cover/(\w+)/(\w+)", s)
    if m:
        return m.group(1), m.group(2)
    m = re.search(r"/x/cover/(\w+)", s)
    if m:
        return m.group(1), ""
    m = re.search(r"/x/page/(\w+)", s)
    if m:
        return cid or "", m.group(1)
    return cid or "", s


def set_target(vid, cid=""):
    global VID, CID, PAGE_URL
    VID = vid
    CID = cid
    if cid and vid:
        PAGE_URL = f"https://v.qq.com/x/cover/{cid}/{vid}.html"
    elif vid:
        PAGE_URL = f"https://v.qq.com/x/page/{vid}.html"
    elif cid:
        PAGE_URL = f"https://v.qq.com/x/cover/{cid}.html"
    else:
        PAGE_URL = "https://v.qq.com/"


def load_cookies():
    """返回 (全量 Cookie 头字符串, {name: value})，忽略域匹配。"""
    cookie_path = resolve_cookie_file()
    if not os.path.exists(cookie_path):
        raise FileNotFoundError(
            f"未找到 Cookie 文件: {cookie_path}。请导出 Netscape 格式放到本目录 cookie.txt、安装自动同步扩展或设置 QQ_COOKIE_FILE"
        )
    pairs = []
    with open(cookie_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if not line or line.startswith("#"):
                continue
            p = line.split("\t")
            if len(p) < 7:
                continue
            name, value = p[5], p[6]
            if name and value:
                pairs.append((name, value))
    d = dict(pairs)
    return "; ".join(f"{k}={v}" for k, v in d.items()), d


def get_device_guid(cookie_dict=None):
    """固定复用 cookie 中的 video_guid，避免每次随机生成 guid 占用 SVIP 设备名额。"""
    if cookie_dict is None:
        _, cookie_dict = load_cookies()
    return (cookie_dict.get("video_guid")
            or cookie_dict.get("qq_domain_video_guid_verify")
            or "0000000000000000")


def make_ckey(guid, ts=None, platform=None):
    ts = ts or int(time.time())
    plat = str(platform or PLATFORM)
    page = PAGE_URL or f"https://v.qq.com/x/page/{VID}.html"
    payload = (f"{VID}|{ts}|mg3c3b04ba|{APPVER}|{guid}|{plat}|{page[:48]}|"
               f"{UA.lower()[:48]}||Mozilla|Netscape|Windows x86_64|00|")
    data = f"|{sum(map(ord, payload))}|{payload}".encode("utf-8")
    data += b" " * ((-len(data)) % 16)
    return AES.new(KEY, AES.MODE_CBC, IV).encrypt(data).hex().upper()


def build_query(defn, guid, platform=None, hevc=None):
    plat = str(platform or PLATFORM)
    page = PAGE_URL or f"https://v.qq.com/x/page/{VID}.html"
    hevclv = ("28" if hevc else "0") if hevc is not None else str(HEVC_LV)
    return {
        "vid": VID,
        "cid": CID,
        "cKey": make_ckey(guid, platform=plat),
        "encryptVer": "8.1",
        "spcaptiontype": "0",
        "sphls": "2",
        "dtype": "3",
        "defn": defn,
        "spsrt": "2",
        "sphttps": "1",
        "otype": "json",
        "spwm": "1",
        "hevclv": hevclv,
        "drm": "40",
        "spvideo": "4",
        "spsfrhdr": "100",
        "host": "v.qq.com",
        "referer": "v.qq.com",
        "ehost": page,
        "appVer": APPVER,
        "platform": plat,
        "guid": guid,
        "flowid": "".join(random.choices(string.digits + string.ascii_lowercase, k=32)),
    }


def http_get(url, extra_headers=None):
    cookie_str, _ = load_cookies()
    req = urllib.request.Request(url)
    req.add_header("User-Agent", UA)
    req.add_header("Referer", PAGE_URL or "https://v.qq.com/")
    req.add_header("Origin", "https://v.qq.com")
    req.add_header("Cookie", cookie_str)
    req.add_header("Accept", "*/*")
    for k, v in (extra_headers or {}).items():
        req.add_header(k, v)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=25) as r:
        return r.status, r.read().decode("utf-8", errors="replace")


def check_vip(d, defn="best"):
    """校验返回是否为有效 VIP 完整流，返回 (ok, reason)。"""
    em = d.get("em")
    if em == 94:
        return False, "同时播放设备已超限 (em=94)，请在设备管理移除多余设备或等待几分钟后重试"
    if em == 93:
        return False, "账号触发播放限制 (em=93)"
    login = d.get("login")
    vi = ((d.get("vl") or {}).get("vi") or [{}])[0]
    fi_names = [f.get("name") for f in (d.get("fl") or {}).get("fi", [])]
    if not isinstance(login, int) or login <= 0:
        return False, f"login={login} (需 > 0)"
    if defn and defn.lower() != "best" and defn not in fi_names:
        return False, f"缺少 {defn} 清晰度 (可用={fi_names})"
    m3u8 = (vi.get("ul") or {}).get("m3u8") or ""
    td = float(vi.get("td") or 0)
    if m3u8 and td > 400:
        extinfs = re.findall(r"#EXTINF:([\d.]+)", m3u8)
        if extinfs:
            dur = sum(float(x) for x in extinfs)
            if dur < td * 0.85:
                return False, f"仅试看片段 ({dur:.1f}s/{td:.1f}s)"
    elif not m3u8 and td > 400:
        uis = (vi.get("ul") or {}).get("ui") or [{}]
        et = float(((uis[0].get("hls") or {}).get("et")) or 0)
        if 0 < et < td * 0.85:
            return False, f"仅试看预览 (et={et:.0f}s/{td:.0f}s)"
    return True, "ok"


def _fetch_getvinfo(defn, platform, guid=None, hevc=None):
    guid = guid or get_device_guid()
    url = API + "?" + urllib.parse.urlencode(build_query(defn, guid, platform=platform, hevc=hevc))
    status, text = http_get(url)
    m = re.search(r"QZOutputJson=(\{.*\})", text, re.S)
    if not m:
        raise RuntimeError(f"HTTP {status} 无法解析响应: {text[:300]}")
    d = json.loads(m.group(1))
    d["_platform_used"] = str(platform)
    return d


def getvinfo(defn="fhd", platform=None, save=False, hevc=None):
    if not VID:
        raise RuntimeError("未指定 VID，请先调用 set_target(vid, cid)")
    if (defn or "").lower() == "best":
        d, out, _ = getvinfo_best(platform=platform, save=save, hevc=hevc)
        return d, out
    plat = str(platform or PLATFORM)
    _, cookie_dict = load_cookies()
    guid = get_device_guid(cookie_dict)
    d = _fetch_getvinfo(defn, plat, guid=guid, hevc=hevc)
    # 电影等片源在 4100201 下仅返回 180s pt 预览（m3u8 为空），此时用同一 video_guid 回退 10901 取全片
    if platform is None and plat == "4100201":
        login = d.get("login")
        vi = ((d.get("vl") or {}).get("vi") or [{}])[0]
        m3u8 = (vi.get("ul") or {}).get("m3u8") or ""
        td = float(vi.get("td") or 0)
        if d.get("em") == 0 and isinstance(login, int) and login > 0 and not m3u8 and td > 400:
            fb = _fetch_getvinfo(defn, "10901", guid=guid, hevc=hevc)
            fb_vi = ((fb.get("vl") or {}).get("vi") or [{}])[0]
            if (fb_vi.get("ul") or {}).get("m3u8"):
                d = fb
    d["_defn_used"] = defn
    out = os.path.join(BASE, f"getvinfo_{VID}_{defn}.json")
    if save:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    return d, out


def _rank_formats(fi_list):
    """按分辨率面积、码率、体积从高到低排序可用清晰度。"""
    cands = [f for f in (fi_list or []) if f.get("name")]
    return sorted(
        cands,
        key=lambda f: (
            int(f.get("width") or 0) * int(f.get("height") or 0),
            int(f.get("br") or 0),
            int(f.get("fs") or 0),
        ),
        reverse=True,
    )


def _has_stream(d):
    vi = ((d.get("vl") or {}).get("vi") or [{}])[0]
    ul = vi.get("ul") or {}
    if ul.get("m3u8"):
        return True
    uis = ul.get("ui") or []
    return bool(uis and uis[0].get("url") and ((uis[0].get("hls") or {}).get("pt")))


def getvinfo_best(platform=None, save=False, hevc=None):
    """自动选择当前账号与片源可下载的最高画质，返回 (d, out_path, actual_defn)。"""
    d0, out0 = getvinfo("fhd", platform=platform, save=False, hevc=hevc)
    em = d0.get("em")
    login = d0.get("login")
    if em in (93, 94) or not isinstance(login, int) or login <= 0:
        return d0, out0, "fhd"

    fi = (d0.get("fl") or {}).get("fi") or []
    ranked = _rank_formats(fi)
    if not ranked:
        return d0, out0, "fhd"

    selected = next((f.get("name") for f in fi if f.get("sl") == 1), None)
    best_fallback = (d0, out0, selected or ranked[0]["name"])
    for cand in ranked:
        name = cand["name"]
        if name == selected:
            cand_d, cand_out = d0, out0
        else:
            cand_d, cand_out = getvinfo(name, platform=platform, save=False, hevc=hevc)
            if cand_d.get("em") in (93, 94):
                return cand_d, cand_out, name
        ok, _ = check_vip(cand_d, name)
        if ok and _has_stream(cand_d):
            cand_d["_defn_used"] = name
            if save:
                out_path = os.path.join(BASE, f"getvinfo_{VID}_{name}.json")
                with open(out_path, "w", encoding="utf-8") as f:
                    json.dump(cand_d, f, ensure_ascii=False, indent=1)
                cand_out = out_path
            return cand_d, cand_out, name
    return best_fallback


def summarize(d, defn):
    vi = ((d.get("vl") or {}).get("vi") or [{}])[0]
    fi = (d.get("fl") or {}).get("fi", [])
    print(f"\n--- defn={defn} (platform={d.get('_platform_used', PLATFORM)}) ---")
    print(f"code={d.get('code')}  login={d.get('login')}  preview={d.get('preview')}  "
          f"em={d.get('em')}  msg={d.get('msg')}")
    print(f"标题={vi.get('ti')}  总时长={vi.get('td')}s  宽高={vi.get('vw')}x{vi.get('vh')}  "
          f"hevc={vi.get('hevc')}  文件名={vi.get('fn')}")
    print("可用清晰度:")
    for f in fi:
        print(f"  {f.get('name'):<10} {f.get('cname'):<22} {f.get('width')}x{f.get('height'):<5} "
              f"vcodec={f.get('vcodec')} drm={f.get('drm')} br={f.get('br'):<4} fs={f.get('fs')} sl={f.get('sl')}")
    uis = (vi.get("ul") or {}).get("ui") or []
    print("CDN:")
    for i, ui in enumerate(uis):
        print(f"  [{i}] vt={ui.get('vt')} base={ui.get('url', '')[:110]}")
    return vi, fi


def probe_playlist(url):
    status, text = http_get(url)
    if "#EXTM3U" not in text:
        return {"status": status, "error": text[:120]}
    dur = sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+)", text))
    segs = [l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")]
    return {"status": status, "duration": round(dur, 2), "segments": len(segs), "text": text}


def main():
    parser = argparse.ArgumentParser(description="腾讯视频 getvinfo 清晰度与 VIP 状态探测")
    parser.add_argument("mode", nargs="?", default="probe", choices=["probe", "all"])
    parser.add_argument("target", help="播放页 URL 或 VID")
    parser.add_argument("--cid", default="", help="可选专辑 CID（当 target 为裸 VID 时使用）")
    parser.add_argument("--defn", default="best", help="清晰度，默认 best (自动最高画质)，可选 uhd/fhd/shd/hd/sd")
    parser.add_argument("--hevc", action="store_true", help="优先请求 H.265/HEVC（默认 H.264/AVC）")
    parser.add_argument("--h264", action="store_true", help="强制 H.264/AVC（兼容参数，现已默认）")
    parser.add_argument("--save", action="store_true", help="保存原始 getvinfo JSON 到当前目录")
    args = parser.parse_args()

    cid, vid = parse_url(args.target, args.cid)
    if not vid:
        raise SystemExit("未能解析出 VID，请传入完整播放页 URL 或 VID")
    set_target(vid, cid)

    use_hevc = bool(args.hevc and not args.h264)
    if args.defn.lower() == "best":
        d, path, actual_defn = getvinfo_best(save=args.save, hevc=use_hevc)
    else:
        d, path = getvinfo(args.defn, save=args.save, hevc=use_hevc)
        actual_defn = args.defn
    if args.save:
        print("saved:", path)
    vi, fi = summarize(d, actual_defn)
    m3u8_inline = (vi.get("ul") or {}).get("m3u8") or ""
    if m3u8_inline:
        dur = sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+)", m3u8_inline))
        segs = [l.strip() for l in m3u8_inline.splitlines() if l.strip() and not l.startswith("#")]
        print(f"\n内嵌播放列表: segments={len(segs)} duration={round(dur, 2)}s "
              f"drm_tag={'#EXT-X-KEY' in m3u8_inline}")
    else:
        uis = (vi.get("ul") or {}).get("ui") or []
        if uis:
            pt = (uis[0].get("hls") or {}).get("pt", "")
            if uis[0].get("url") and pt:
                info = probe_playlist(urllib.parse.urljoin(uis[0]["url"], pt))
                print("\n远端播放列表:", {k: v for k, v in info.items() if k != "text"})

    ok, reason = check_vip(d, actual_defn)
    print(f"\nVIP 自检: {'PASS' if ok else 'FAIL'} ({reason})")

    if args.mode == "all":
        for f in fi:
            qname = f.get("name")
            if qname == actual_defn or qname in ("ld", "sd"):
                continue
            dd, _ = getvinfo(qname, save=args.save, hevc=use_hevc)
            summarize(dd, qname)


if __name__ == "__main__":
    main()
