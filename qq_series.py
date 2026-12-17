#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通用腾讯视频专辑枚举与筛选工具。
给定任意专辑播放页 URL（或 CID + 种子 VID），通过 vinfo_proxy 获取全部 video_ids，
并发查询每条标题、时长与栏目分类，并按可选条件筛选输出标准 episodes.json。

用法:
    python qq_series.py --url <播放页URL> [--out episodes.json] [--include 词1,词2] [--exclude 词1,词2] [--category 栏目名] [--limit N]
    python qq_series.py --cid <CID> --vid <VID> [--out episodes.json] ...
"""
import argparse
import concurrent.futures
import json
import os
import time
import urllib.request

import qq_getvinfo as q
import qq_vinfo as qv

BASE = os.path.dirname(os.path.abspath(__file__))
API = "https://vd6.l.qq.com/vinfo_proxy"
WORKERS = 12


def _split_words(s):
    if not s:
        return []
    if isinstance(s, (list, tuple)):
        return [str(x).strip() for x in s if str(x).strip()]
    return [x.strip() for x in str(s).split(",") if x.strip()]


def _query_one(cid, vid, cookie_str, opener):
    href = f"https://v.qq.com/x/cover/{cid}/{vid}.html"
    body, _ = qv.build_body(cid, vid=vid, cookie_str=cookie_str)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    last = ""
    for attempt in range(3):
        try:
            req = urllib.request.Request(API, data=data, method="POST")
            for k, v in [("Content-Type", "text/plain"), ("Origin", "https://v.qq.com"),
                         ("Referer", href), ("User-Agent", q.UA),
                         ("Cookie", cookie_str), ("Accept", "*/*")]:
                req.add_header(k, v)
            with opener.open(req, timeout=30) as r:
                d = json.loads(r.read().decode("utf-8", errors="replace"))
            info = (d.get("data") or {}).get("videoInfo") or {}
            return {
                "vid": vid,
                "title": info.get("title") or info.get("c_title_output") or vid,
                "duration": int(info.get("duration") or 0),
                "categories": info.get("category_map") or [],
                "ret": d.get("ret"),
            }
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:70]}"
            time.sleep(0.5 + attempt)
    return {"vid": vid, "title": vid, "duration": 0, "categories": [], "error": last}


def filter_episodes(episodes, include=None, exclude=None, category=None):
    inc = _split_words(include)
    exc = _split_words(exclude)
    cat = (category or "").strip()
    out = []
    for ep in episodes:
        title = ep.get("title") or ""
        cats = [str(c) for c in (ep.get("categories") or [])]
        haystack = title + " " + " ".join(cats)
        if cat and cat not in cats:
            continue
        if inc and not any(w in haystack for w in inc):
            continue
        if exc and any(w in haystack for w in exc):
            continue
        out.append(ep)
    return out


def enumerate_album(cid="", seed_vid="", url=None, include=None, exclude=None, category=None, limit=0):
    """枚举并筛选专辑分集，返回 {"cid": cid, "title": title, "episodes": [...]}。"""
    if url:
        p_cid, p_vid = q.parse_url(url, cid)
        cid = cid or p_cid
        seed_vid = seed_vid or p_vid
    if not cid:
        raise ValueError("必须提供有效的专辑 URL 或 CID")

    seed = qv.fetch_vinfo_proxy(cid, vid=seed_vid)
    ci = (seed.get("data") or {}).get("coverInfo") or {}
    vids = ci.get("video_ids") or []
    album_title = ci.get("title") or cid
    cid = ci.get("cid") or cid
    if not vids:
        raise RuntimeError(f"vinfo_proxy 未返回 video_ids (ret={seed.get('ret')}, msg={seed.get('msg')})")

    todo = vids[:limit] if limit and limit > 0 else vids
    print(f"[专辑] {album_title} ({cid}) | 共 {len(vids)} 条，本次查询 {len(todo)} 条", flush=True)

    cookie_str, _ = q.load_cookies()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t0 = time.time()
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(_query_one, cid, v, cookie_str, opener) for v in todo]
        for i, f in enumerate(concurrent.futures.as_completed(futs), 1):
            results.append(f.result())
            if i % 30 == 0 or i == len(todo):
                print(f"  已查询 {i}/{len(todo)} ({time.time()-t0:.0f}s)", flush=True)

    order = {v: idx for idx, v in enumerate(todo)}
    results.sort(key=lambda x: order.get(x["vid"], 999999))
    filtered = filter_episodes(results, include=include, exclude=exclude, category=category)
    print(f"[筛选] 命中 {len(filtered)}/{len(results)} 条", flush=True)
    return {"cid": cid, "title": album_title, "episodes": filtered, "all_count": len(results)}


def main():
    parser = argparse.ArgumentParser(description="通用腾讯视频专辑枚举与筛选工具")
    parser.add_argument("--url", default="", help="专辑或任一分集播放页 URL")
    parser.add_argument("--cid", default="", help="专辑 CID")
    parser.add_argument("--vid", default="", help="种子 VID（部分专辑不传 vid 会取不到 video_ids）")
    parser.add_argument("--out", default=os.path.join(BASE, "episodes.json"), help="输出 JSON 路径")
    parser.add_argument("--include", default="", help="逗号分隔的包含关键词（匹配标题或分类）")
    parser.add_argument("--exclude", default="", help="逗号分隔的排除关键词（匹配标题或分类）")
    parser.add_argument("--category", default="", help="按分类名精确筛选（如 正片 / 纯享版）")
    parser.add_argument("--limit", type=int, default=0, help="仅查询前 N 条用于测试")
    args = parser.parse_args()

    res = enumerate_album(
        cid=args.cid, seed_vid=args.vid, url=args.url or None,
        include=args.include, exclude=args.exclude, category=args.category, limit=args.limit,
    )
    out_dir = os.path.dirname(os.path.abspath(args.out))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"cid": res["cid"], "title": res["title"], "episodes": res["episodes"]},
                  f, ensure_ascii=False, indent=1)
    print(f"[已保存] {args.out}")
    for i, ep in enumerate(res["episodes"], 1):
        print(f"  {i:02d}. {ep['vid']}  {ep.get('duration', 0):>5}s  {ep.get('title')}")


if __name__ == "__main__":
    main()
