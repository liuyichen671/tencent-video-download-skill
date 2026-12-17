#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
请求腾讯视频 vinfo_proxy，获取专辑 coverInfo（cid / video_ids）及视频元数据。

用法:
    python qq_vinfo.py --url <播放页URL> [--defn fhd] [--out vinfo.json]
    python qq_vinfo.py --cid <CID> [--vid <VID>] [--defn fhd] [--out vinfo.json]
"""
import argparse
import json
import os
import urllib.request

import qq_getvinfo as q

BASE = os.path.dirname(os.path.abspath(__file__))
API = "https://vd6.l.qq.com/vinfo_proxy"
_STARTUP_CFG = None


def _load_startup_cfg():
    global _STARTUP_CFG
    if _STARTUP_CFG is None:
        with open(os.path.join(BASE, "startup_config.json"), encoding="utf-8") as f:
            _STARTUP_CFG = json.load(f)
    return _STARTUP_CFG


def build_body(cid, vid="", defn=None, cookie_str=""):
    cfg = _load_startup_cfg()
    vc = cfg["vinfoConfig"]
    pa = cfg["tabConfig"]["playerAppConfig"]
    href = f"https://v.qq.com/x/cover/{cid}/{vid}.html" if vid else f"https://v.qq.com/x/cover/{cid}.html"
    vp = {
        "playerVersion": vc["playerVersion"],
        "adVersion": vc["adVersion"],
        "href": href,
        "vinfoProtoVer": vc["vinfoProtoVer"],
        "adProtoVer": vc["adProtoVer"],
        "dynamicConfig": pa,
    }
    if defn:
        vp["defn"] = defn
    return {
        "cid": cid,
        "vid": vid,
        "vqqcookie": cookie_str,
        "playParams": {},
        "vinfoParams": vp,
    }, href


def fetch_vinfo_proxy(cid, vid="", defn=None):
    """调用 vinfo_proxy 返回解析后的 JSON dict。"""
    cookie_str, _ = q.load_cookies()
    body, href = build_body(cid, vid=vid, defn=defn, cookie_str=cookie_str)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(API, data=data, method="POST")
    req.add_header("Content-Type", "text/plain")
    req.add_header("Origin", "https://v.qq.com")
    req.add_header("Referer", href)
    req.add_header("User-Agent", q.UA)
    req.add_header("Cookie", cookie_str)
    req.add_header("Accept", "*/*")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def main():
    parser = argparse.ArgumentParser(description="请求腾讯视频 vinfo_proxy 接口")
    parser.add_argument("--url", default="", help="腾讯视频播放页或专辑页 URL")
    parser.add_argument("--cid", default="", help="专辑 CID")
    parser.add_argument("--vid", default="", help="视频 VID")
    parser.add_argument("--defn", default=None, help="可选清晰度，如 fhd")
    parser.add_argument("--out", default=None, help="可选输出 JSON 路径")
    args = parser.parse_args()

    cid, vid = q.parse_url(args.url, args.cid) if args.url else (args.cid, args.vid)
    if args.vid and not vid:
        vid = args.vid
    if not cid:
        raise SystemExit("必须通过 --url 或 --cid 指定专辑 CID")

    d = fetch_vinfo_proxy(cid, vid=vid, defn=args.defn)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        print(f"saved: {args.out}")

    data = d.get("data") or {}
    ci = data.get("coverInfo") or {}
    vi = data.get("videoInfo") or {}
    print(f"ret={d.get('ret')} msg={d.get('msg')} is_vip={(d.get('auth') or {}).get('is_vip')}")
    print(f"cover: cid={ci.get('cid')} title={ci.get('title')} video_ids={len(ci.get('video_ids') or [])}")
    if vi:
        print(f"video: vid={vi.get('vid')} title={vi.get('title')} duration={vi.get('duration')} "
              f"categories={vi.get('category_map')}")


if __name__ == "__main__":
    main()
