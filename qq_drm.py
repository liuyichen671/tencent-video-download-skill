#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""腾讯视频下载工具的通用 HLS / DRM 能力层。

被 qq_protected.py（落盘）、qq_decrypt.py（封装）、qq_dl.py（分支判定）共同调用。
覆盖范围（详见 references/DRM支持矩阵.md）：

  播放列表  master / media 双形态、#EXT-X-STREAM-INF 多变体、#EXT-X-MEDIA 多轨
            （AUDIO / VIDEO / SUBTITLES / CLOSED-CAPTIONS）、#EXT-X-SESSION-KEY、
            #EXT-X-MAP 多 init、#EXT-X-KEY key rotation、#EXT-X-BYTERANGE、
            #EXT-X-DISCONTINUITY、相对/绝对 URL、data: URI、skd:// URI
  保护方式  NONE（明文）、AES-128、SAMPLE-AES（FairPlay / cbcs）、
            SAMPLE-AES-CTR（Widevine / cenc）、SAMPLE-AES-CBC、PlayReady、
            任意 KEYFORMAT / KEYFORMATVERSIONS 组合、多 PSSH / 多 KID
  容器      fMP4（init + moof/mdat 分片）、MPEG-TS、单文件 MP4 / CENC PIFF
  密钥来源  本地缓存 content_keys.json、--key KID:KEY 显式注入、AES-128 key URI、
            Widevine 在线授权（多 PSSH / 多设备凭据 / 隐私模式 / 服务证书）、
            自定义授权端点与请求体封装
  封装策略  ffmpeg -decryption_key（隐式/显式 cenc）、mp4decrypt（cbcs / 单文件）、
            内置 CENC/CBCS 解封装回退、ffmpeg 原生 HLS AES-128、明文 -c copy

适用范围：仅处理本机已有媒体文件与标准播放授权流程，不改动服务端、不改写内容保护机制。
"""
import base64
import binascii
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field, asdict

# ---------------------------------------------------------------- 常量与工具

WIDEVINE_SYSTEM_ID = "edef8ba979d64acea3c827dcd51d21ed"
PLAYREADY_SYSTEM_ID = "9a04f07998404286ab92e65be0885f95"
FAIRPLAY_SYSTEM_ID = "94ce86fb8ff846b59b2f4f4e2a4d2c4e"
COMMON_SYSTEM_ID = "1077efecc0b24d02ace33c1e52e2fb4b"
CLEAR_KEY_SYSTEM_ID = "e2719d58a985b3c9781ab030af78d30e8"
MARLIN_SYSTEM_ID = "5e629af538da40689b63b4f5f4db0c7c3"
W3C_CLEAR_KEY = "org.w3.clearkey"

KEYFORMAT_SYSTEM = {
    "urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed": "widevine",
    "urn:uuid:9a04f079-9840-4286-ab92-e65be0885f95": "playready",
    "urn:uuid:94ce86fb-8ff8-46b5-9b2f-4f4e2a4d2c4e": "fairplay",
    "com.apple.streamingkeydelivery": "fairplay",
    "com.microsoft.playready": "playready",
    "urn:uuid:1077efec-c0b2-4d02-ace3-3c1e52e2fb4b": "common",
    "urn:uuid:5e629af5-38da-4068-9b63-b4f5f4db0c7c3": "marlin",
    "identity": "clear",
    "org.w3.clearkey": "clearkey",
}

METHOD_SYSTEM_HINT = {
    "SAMPLE-AES-CTR": "widevine",
    "SAMPLE-AES-CBC": "fairplay",
    "SAMPLE-AES": "fairplay",
    "AES-128": "aes128",
    "NONE": "clear",
}

PROTECTED_MARKERS = (
    "#EXT-X-KEY", "#EXT-X-SESSION-KEY", "SAMPLE-AES", "SAMPLE-AES-CTR",
    "SAMPLE-AES-CBC", "#EXT-X-MAP", "#EXT-X-STREAM-INF", "#EXT-X-SESSION-DATA",
    "KEYFORMAT=", "KEYID=0x", "skd://", "data:text/plain;base64",
    "data:application/octet-stream;base64", "URI=\"data:", "com.apple.streamingkeydelivery",
    "urn:uuid:edef8ba9", "urn:uuid:9a04f079", "urn:uuid:94ce86fb",
)

def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def ffmpeg_bin():
    return os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg"


def ffprobe_bin():
    return os.environ.get("FFPROBE_BIN") or shutil.which("ffprobe") or "ffprobe"


def run(cmd, hide_keys=True, timeout=None):
    """执行命令；打印时遮蔽 -decryption_key / --key 的值。"""
    shown = list(cmd)
    if hide_keys:
        for i, c in enumerate(shown):
            if c in ("-decryption_key", "--key", "--keys") and i + 1 < len(shown):
                shown[i + 1] = "<key>"
    log("执行: " + " ".join(str(x) for x in shown[:20]))
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"命令失败({p.returncode}): {p.stderr.decode('utf-8', 'replace')[-2500:]}")
    return p.stdout.decode("utf-8", "replace")


ATTR_RE = re.compile(r'([A-Za-z0-9_-]+)\s*=\s*(?:"([^"]*)"|([^,]*))')


def parse_attributes(line):
    """解析 HLS attribute-list，正确保留引号内的逗号。"""
    src = line.split(":", 1)[1] if ":" in line else line
    out = {}
    for m in ATTR_RE.finditer(src):
        out[m.group(1).upper()] = (m.group(2) if m.group(2) is not None
                                   else m.group(3).strip())
    return out


def abs_url(base, ref):
    """绝对地址解析：支持 http(s) base 与本地 m3u8 / 目录 base。"""
    if not ref:
        return ""
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", ref) or ref.startswith("data:"):
        return ref
    if base and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", base) and \
            not base.startswith("data:"):
        root = base if os.path.isdir(base) else os.path.dirname(base)
        ref_path = urllib.parse.urlsplit(ref).path or ref
        return os.path.normpath(os.path.join(root, ref_path)).replace("\\", "/")
    return urllib.parse.urljoin(base or "", ref)


def size_of(url):
    """腾讯 CDN 的 brs/bre 区间长度；无该参数时返回 0（由实际响应判定）。"""
    m = re.search(r"[?&]brs=(\d+)&bre=(\d+)", url or "")
    return int(m.group(2)) - int(m.group(1)) + 1 if m else 0


def ext_of(url, default=".mp4"):
    path = urllib.parse.urlsplit(url or "").path
    m = re.search(r"\.(mp4|m4s|m4a|m4v|ts|aac|ac3|ec3|vtt|webvtt|srt|cmfv|cmfa)(?:$|\?)",
                  path, re.I)
    return ("." + m.group(1).lower()) if m else default


def norm_kid(kid):
    if not kid:
        return None
    s = str(kid).lower().replace("-", "").replace("0x", "").replace("{", "").replace("}", "")
    s = re.sub(r"[^0-9a-f]", "", s)
    return s if len(s) == 32 else None


def is_protected(text):
    """供 qq_dl.py 判定是否应转受保护分发流程。"""
    t = text or ""
    return any(k in t for k in PROTECTED_MARKERS)


# ---------------------------------------------------------------- DRM 信号

@dataclass
class ProtectionInfo:
    method: str = "NONE"
    uri: str = ""
    keyformat: str = ""
    keyformatversions: str = ""
    keyid: str = ""
    iv: str = ""
    system: str = "clear"
    pssh_b64: str = ""
    kids: list = field(default_factory=list)
    raw: str = ""

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        if isinstance(d, ProtectionInfo):
            return d
        if not d:
            return cls()
        known = {k: d[k] for k in ("method", "uri", "keyformat", "keyformatversions",
                                   "keyid", "iv", "system", "pssh_b64", "kids", "raw") if k in d}
        return cls(**known)


def _pssh_from_uri(uri):
    """data: URI / skd:// / 普通 URL 中提取 pssh 或内容标识。"""
    if not uri:
        return "", []
    m = re.search(r"base64,([A-Za-z0-9+/=_\-]+)", uri)
    if m and uri.startswith("data:"):
        s = m.group(1)
        try:
            raw = base64.b64decode(s + "=" * ((4 - len(s) % 4) % 4))
            kids = pssh_key_ids(raw)
            return base64.b64encode(raw).decode(), kids
        except Exception:
            return "", []
    return "", []


def parse_key_line(line):
    """解析 #EXT-X-KEY / #EXT-X-SESSION-KEY，返回 ProtectionInfo。"""
    a = parse_attributes(line)
    method = (a.get("METHOD") or "NONE").upper()
    uri = a.get("URI", "")
    keyformat = a.get("KEYFORMAT", "")
    kid = norm_kid(a.get("KEYID", ""))
    pssh_b64, kids = _pssh_from_uri(uri)
    if kid and kid not in kids:
        kids.insert(0, kid)
    system = KEYFORMAT_SYSTEM.get(keyformat.lower(), "")
    if not system:
        kf = keyformat.lower()
        if "widevine" in kf or "edef8ba9" in kf:
            system = "widevine"
        elif "playready" in kf or "9a04f079" in kf:
            system = "playready"
        elif "fairplay" in kf or "apple" in kf or "skd" in uri.lower():
            system = "fairplay"
        elif "clearkey" in kf:
            system = "clearkey"
        else:
            system = METHOD_SYSTEM_HINT.get(method, "clear")
    if method == "AES-128":
        system = "aes128"
    if pssh_b64 and system in ("", "clear"):
        system = "widevine"
    return ProtectionInfo(
        method=method, uri=uri, keyformat=keyformat,
        keyformatversions=a.get("KEYFORMATVERSIONS", ""),
        keyid=kid or "", iv=a.get("IV", ""), system=system,
        pssh_b64=pssh_b64, kids=kids, raw=line.strip(),
    )


def collect_key_lines(text):
    return [parse_key_line(l.strip()) for l in (text or "").splitlines()
            if l.strip().startswith(("#EXT-X-KEY", "#EXT-X-SESSION-KEY"))]


def pssh_key_ids(raw):
    """从 pssh box 或 Widevine PSSH data 中提取 KID 列表。"""
    kids = []
    try:
        if isinstance(raw, str):
            raw = base64.b64decode(raw + "=" * ((4 - len(raw) % 4) % 4))
        if len(raw) >= 32 and raw[4:8] == b"pssh":
            ver = raw[8]
            sid = raw[12:28].hex()
            if ver > 0 and len(raw) >= 36:
                n = struct.unpack(">I", raw[32:36])[0]
                for i in range(min(n, 64)):
                    p = 36 + i * 16
                    if p + 16 <= len(raw):
                        kids.append(raw[p:p + 16].hex())
            if sid == WIDEVINE_SYSTEM_ID and not kids:
                data = raw[36 + (4 + n * 16 if ver > 0 else 0):] if ver > 0 else raw[32:]
                try:
                    from pywidevine.pssh import PSSH
                    kids = [k.hex for k in PSSH(base64.b64encode(raw).decode(), strict=False).key_ids]
                except Exception:
                    kids = re.findall(rb"[0-9a-fA-F]{32}", data.decode("latin1", "ignore").encode())[:8]
                    kids = [k.decode() for k in kids]
        else:
            from pywidevine.pssh import PSSH
            kids = [k.hex for k in PSSH(base64.b64encode(raw).decode(), strict=False).key_ids]
    except Exception:
        pass
    return list(dict.fromkeys(kids))


def pssh_system_ids(raw):
    try:
        if isinstance(raw, str):
            raw = base64.b64decode(raw + "=" * ((4 - len(raw) % 4) % 4))
        if len(raw) >= 28 and raw[4:8] == b"pssh":
            return [raw[12:28].hex()]
    except Exception:
        pass
    return []


def build_widevine_pssh(kids):
    """只有 KID 时构造标准 Widevine cenc PSSH（供 challenge 使用）。"""
    from pywidevine.pssh import PSSH
    return PSSH.new(system_id=PSSH.SystemId.Widevine, key_ids=kids).dumps()


def classify(manifest):
    """根据 manifest 判定保护方式、容器、DRM 系统与全部 KID。

    返回 dict：mode / container / systems / methods / kids / keys / has_license_hint
    """
    tracks = manifest.get("tracks") or []
    infos = []
    for t in tracks:
        k = t.get("key")
        if isinstance(k, dict):
            infos.append(ProtectionInfo.from_dict(k))
        elif isinstance(k, str) and k:
            infos.append(parse_key_line(k))
        for kk in t.get("keys") or []:
            infos.append(ProtectionInfo.from_dict(kk))
    if not infos:
        for it in manifest.get("items", [])[:2000]:
            k = it.get("key")
            if isinstance(k, dict) and k.get("method", "NONE").upper() != "NONE":
                infos.append(ProtectionInfo.from_dict(k))
    for k in manifest.get("session_keys") or []:
        infos.append(ProtectionInfo.from_dict(k))

    methods = sorted({i.method for i in infos if i.method})
    systems = sorted({i.system for i in infos if i.system and i.system != "clear"})
    kids = list(dict.fromkeys([k for i in infos for k in (i.kids or [])] +
                             [norm_kid(i.keyid) for i in infos if norm_kid(i.keyid)]))
    psshs = list(dict.fromkeys([i.pssh_b64 for i in infos if i.pssh_b64]))

    names = " ".join(str(it.get("name", "")) for it in manifest.get("items", [])[:5000])
    has_map = bool(manifest.get("has_map")) or any(
        "URI=" in (t.get("key") or "") and "#EXT-X-MAP" in (t.get("playlist_head") or "")
        for t in tracks)
    fmp4_ext = re.search(r"\.(mp4|m4s|m4a|m4v|cmfv|cmfa)\b", names, re.I)
    ts_ext = re.search(r"\.(ts)\b", names, re.I)
    container = ("fmp4" if (has_map or fmp4_ext) and not (ts_ext and not fmp4_ext)
                 else "ts" if ts_ext else "fmp4")
    if manifest.get("container"):
        container = manifest["container"]

    if not methods or methods == ["NONE"]:
        mode = "clear"
    elif "AES-128" in methods and not any("SAMPLE-AES" in m for m in methods):
        mode = "aes128"
    elif any(m in ("SAMPLE-AES-CTR",) for m in methods):
        mode = "cenc"
    elif any("SAMPLE-AES" in m for m in methods):
        mode = "cbcs"
    else:
        mode = manifest.get("mode") or "cenc"
    if manifest.get("mode"):
        mode = manifest["mode"]
    # cenc/cbcs 细分：schm 或 PSSH 系统可覆盖默认判定
    scheme = (manifest.get("scheme") or "").lower()
    if scheme in ("cenc", "cbcs", "cbc1", "cens"):
        mode = "cenc" if scheme in ("cenc", "cens") else "cbcs"
    if "playready" in systems and "widevine" not in systems and mode == "cenc":
        mode = "cenc"

    return {
        "mode": mode, "container": container, "systems": systems,
        "methods": methods or ["NONE"], "kids": kids, "psshs": psshs,
        "infos": infos, "scheme": scheme,
        "has_license_hint": bool(manifest.get("ckc") or any(i.uri.startswith("http") for i in infos)),
    }


# ---------------------------------------------------------------- HLS master

def parse_master(text, base_url=""):
    """解析 master 播放列表，返回 variants / renditions / session_keys / is_master。"""
    lines = [l.strip() for l in (text or "").splitlines()]
    variants, renditions, session_keys = [], {}, []
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF"):
            a = parse_attributes(line)
            uri = next((x for x in lines[i + 1:] if x and not x.startswith("#")), "")
            if not uri:
                continue
            res = (a.get("RESOLUTION") or "").lower()
            wm = re.search(r"(\d+)\s*[xX]\s*(\d+)", res)
            variants.append({
                "bandwidth": int(a.get("BANDWIDTH") or a.get("AVERAGE-BANDWIDTH") or 0),
                "average_bandwidth": int(a.get("AVERAGE-BANDWIDTH") or 0),
                "resolution": res,
                "width": int(wm.group(1)) if wm else 0,
                "height": int(wm.group(2)) if wm else 0,
                "codecs": a.get("CODECS", ""),
                "frame_rate": float(a.get("FRAME-RATE") or 0),
                "audio": a.get("AUDIO", ""),
                "video": a.get("VIDEO", ""),
                "subtitles": a.get("SUBTITLES", ""),
                "closed_captions": a.get("CLOSED-CAPTIONS", ""),
                "hdcp": a.get("HDCP-LEVEL", ""),
                "url": abs_url(base_url, uri),
                "raw": line,
            })
        elif line.startswith("#EXT-X-MEDIA"):
            a = parse_attributes(line)
            typ = (a.get("TYPE") or "").upper()
            if not typ:
                continue
            renditions.setdefault(typ, []).append({
                "type": typ,
                "group_id": a.get("GROUP-ID", ""),
                "name": a.get("NAME", ""),
                "language": a.get("LANGUAGE", ""),
                "assoc_language": a.get("ASSOC-LANGUAGE", ""),
                "default": (a.get("DEFAULT", "NO").upper() == "YES"),
                "autoselect": (a.get("AUTOSELECT", "NO").upper() == "YES"),
                "forced": (a.get("FORCED", "NO").upper() == "YES"),
                "uri": abs_url(base_url, a.get("URI", "")),
                "channels": a.get("CHANNELS", ""),
                "characteristics": a.get("CHARACTERISTICS", ""),
                "raw": line,
            })
        elif line.startswith("#EXT-X-SESSION-KEY"):
            session_keys.append(parse_key_line(line).to_dict())
    return {"variants": variants, "renditions": renditions,
            "session_keys": session_keys,
            "is_master": bool(variants or session_keys or
                              any(l.startswith("#EXT-X-MEDIA:") for l in lines))}


def choose_variant(variants, selector=None, prefer_hevc=False):
    """选择变体。selector 可为 None / 'best' / 数字带宽 / '1080p' / 'fhd' /
    'hevc' / 'avc' / dict(bandwidth,min_bandwidth,max_bandwidth,height,max_height,codec,index)。
    """
    if not variants:
        return None
    sel = selector or "best"
    if isinstance(sel, dict):
        s = dict(sel)
    elif isinstance(sel, str):
        sl = sel.lower().strip()
        s = {}
        if sl.startswith("idx") or sl.startswith("#"):
            s["index"] = int(re.sub(r"\D", "", sl) or 0)
        elif re.fullmatch(r"\d+", sl):
            s["bandwidth"] = int(sl)
        elif re.fullmatch(r"\d+[pPiI]", sl):
            s["height"] = int(sl[:-1])
        elif sl in ("fhd", "uhd", "shd", "hd", "sd", "4k", "1080p", "720p"):
            s["height"] = {"sd": 480, "hd": 480, "shd": 720, "fhd": 1080,
                           "uhd": 2160, "4k": 2160, "1080p": 1080, "720p": 720}[sl]
        elif sl in ("hevc", "h265", "h.265"):
            s["codec"] = "hevc"
        elif sl in ("avc", "h264", "h.264"):
            s["codec"] = "avc"
    else:
        s = {"index": int(sel)}
    pool = list(variants)
    if s.get("codec"):
        c = s["codec"].lower()
        hit = [v for v in pool if c in (v.get("codecs") or "").lower() or
               (c == "hevc" and re.search(r"hvc1|hev1", v.get("codecs") or "", re.I)) or
               (c == "avc" and re.search(r"avc1|avc3", v.get("codecs") or "", re.I))]
        if hit:
            pool = hit
    if s.get("min_bandwidth"):
        pool = [v for v in pool if v["bandwidth"] >= s["min_bandwidth"]] or pool
    if s.get("max_bandwidth"):
        pool = [v for v in pool if v["bandwidth"] <= s["max_bandwidth"]] or pool
    if s.get("max_height"):
        pool = [v for v in pool if not v["height"] or v["height"] <= s["max_height"]] or pool
    if s.get("index") is not None:
        i = max(0, min(int(s["index"]), len(pool) - 1))
        return pool[i]
    if s.get("bandwidth"):
        return min(pool, key=lambda v: abs(v["bandwidth"] - s["bandwidth"]))
    if s.get("height"):
        pool2 = [v for v in pool if v["height"]] or pool
        return min(pool2, key=lambda v: (abs(v["height"] - s["height"]),
                                        -v["bandwidth"], -v["width"]))
    if prefer_hevc:
        hv = [v for v in pool if re.search(r"hvc1|hev1|hevc", v.get("codecs") or "", re.I)]
        if hv:
            return max(hv, key=lambda v: (v["bandwidth"], v["height"], v["width"]))
    return max(pool, key=lambda v: (v["bandwidth"], v["height"], v["width"]))


def choose_rendition(renditions, typ, selector=None, group_id=""):
    """按 DEFAULT / NAME / LANGUAGE / GROUP-ID 选择一条辅轨。"""
    pool = [r for r in (renditions.get(typ.upper()) or []) if r.get("uri")]
    if group_id:
        hit = [r for r in pool if r["group_id"] == group_id]
        if hit:
            pool = hit
    if not pool:
        return None
    if not selector or str(selector).lower() in ("default", "auto", "best"):
        return next((r for r in pool if r["default"]), pool[0])
    s = str(selector).lower()
    for key in ("name", "language", "group_id"):
        hit = [r for r in pool if s in str(r.get(key, "")).lower()]
        if hit:
            return next((r for r in hit if r["default"]), hit[0])
    m = re.fullmatch(r"#?(\d+)", s)
    if m:
        return pool[max(0, min(int(m.group(1)), len(pool) - 1))]
    return next((r for r in pool if r["default"]), pool[0])


# ---------------------------------------------------------------- HLS media

def parse_media(text, base_url="", kind="video"):
    """解析 media 播放列表。

    返回 {items, keys, maps, infos, duration, target_duration, local, is_encrypted,
          has_map, has_byterange, has_discontinuity}
    items 每项：index / name / url / expect / range / key / kind / duration /
                discontinuity / init_name
    """
    lines = [l.strip() for l in (text or "").splitlines()]
    cur_key = ProtectionInfo()
    cur_map = ""
    cur_range = None
    cur_dur = 0.0
    cur_disc = False
    items, maps, keys_seen, out_lines = [], [], [], []
    used_names = set()
    idx = 0

    def next_name(ext):
        nonlocal idx
        while f"{idx:04d}{ext}" in used_names:
            idx += 1
        n = f"{idx:04d}{ext}"
        used_names.add(n)
        idx += 1
        return n

    for line in lines:
        if line.startswith("#EXT-X-KEY"):
            cur_key = parse_key_line(line)
            keys_seen.append(cur_key)
            out_lines.append(line)
        elif line.startswith("#EXT-X-MAP"):
            a = parse_attributes(line)
            cur_map = a.get("URI", "")
            ext = ext_of(cur_map, ".mp4")
            name = next_name(ext)
            br = a.get("BYTERANGE", "")
            rng = None
            if br:
                p = [int(x) for x in re.findall(r"\d+", br)]
                rng = [p[-1] if len(p) > 1 else 0, p[0]]
            it = {
                "index": int(re.search(r"\d+", name).group()),
                "name": name, "url": abs_url(base_url, cur_map),
                "expect": (rng[1] if rng else size_of(cur_map)),
                "range": rng, "key": cur_key.to_dict(), "kind": kind,
                "duration": 0.0, "discontinuity": False, "init_name": "",
                "is_init": True,
            }
            items.append(it)
            maps.append(it)
            out_lines.append(re.sub(r'URI="[^"]+"', f'URI="{name}"', line))
        elif line.startswith("#EXT-X-BYTERANGE"):
            p = [int(x) for x in re.findall(r"\d+", line)]
            if p:
                cur_range = [p[1] if len(p) > 1 else 0, p[0]]
        elif line.startswith("#EXTINF"):
            m = re.search(r"#EXTINF:\s*([\d.]+)", line)
            cur_dur = float(m.group(1)) if m else 0.0
            out_lines.append(line)
        elif line.startswith("#EXT-X-DISCONTINUITY"):
            cur_disc = True
            cur_key = ProtectionInfo()
            out_lines.append(line)
        elif line.startswith("#"):
            out_lines.append(line)
        elif line:
            url = abs_url(base_url, line)
            ext = ext_of(url, ".mp4" if any(m["is_init"] for m in maps) else ".ts")
            name = next_name(ext)
            im = re.search(r"[?&]index=(\d+)", line)
            if im and f"{int(im.group(1)):04d}{ext}" not in used_names:
                # 腾讯 CDN 的 index 参数即原始分片序号，沿用可保证与既有 manifest 完全一致
                cand = f"{int(im.group(1)):04d}{ext}"
                used_names.discard(name)
                idx -= 1
                if cand not in used_names:
                    name = cand
                    used_names.add(name)
                else:
                    used_names.add(name)
                    idx += 1
            rng = cur_range
            it = {
                "index": int(re.search(r"\d+", name).group()),
                "name": name, "url": url,
                "expect": (rng[1] if rng else size_of(line)),
                "range": rng, "key": cur_key.to_dict(), "kind": kind,
                "duration": cur_dur,
                "discontinuity": cur_disc,
                "init_name": maps[-1]["name"] if maps else "",
                "is_init": False,
            }
            items.append(it)
            out_lines.append(name)
            cur_range = None
            cur_dur = 0.0
            cur_disc = False
    dur = sum(x["duration"] for x in items)
    return {
        "items": items, "maps": maps, "keys": keys_seen,
        "duration": dur,
        "target_duration": next((float(m.group(1)) for l in lines
                                 for m in [re.search(r"#EXT-X-TARGETDURATION:\s*(\d+)", l)] if m), 0),
        "local": "\n".join(out_lines) + "\n",
        "is_encrypted": any(k.method != "NONE" for k in keys_seen),
        "has_map": bool(maps), "has_byterange": any(i["range"] for i in items),
        "has_discontinuity": any(i["discontinuity"] for i in items),
    }


def local_playlist_with_keys(text, base_url="", key_dir="", headers=None):
    """AES-128 场景：把 #EXT-X-KEY 的远端 URI 改写成已落盘的本地 key 文件名。"""
    out = []
    n = 0
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("#EXT-X-KEY"):
            pi = parse_key_line(s)
            if pi.method == "AES-128" and pi.uri:
                fn = f"key_{n:02d}.bin"
                n += 1
                out.append(re.sub(r'URI="[^"]+"', f'URI="{fn}"', s))
                continue
        out.append(line)
    return "\n".join(out) + "\n", n


# ---------------------------------------------------------------- 密钥来源

def parse_key_specs(specs):
    """解析 --key 参数：'KID:KEY' / 'KID=KEY' / 'KEY'（单 KID 时）/ JSON 文件。"""
    out = {}
    for spec in specs or []:
        if os.path.exists(spec) and os.path.isfile(spec):
            out.update(load_key_cache(spec))
            continue
        if ":" in spec and not spec.lower().endswith(".json"):
            kid, key = spec.split(":", 1)
        elif "=" in spec:
            kid, key = spec.split("=", 1)
        else:
            kid, key = "", spec
        key = re.sub(r"[^0-9a-fA-F]", "", key).lower()
        if len(key) != 32:
            raise RuntimeError(f"--key 参数不是 32 位 hex 内容密钥: {spec[:16]}...")
        k = norm_kid(kid)
        out[k or "00000000000000000000000000000000"] = key
    return out


def load_key_cache(path):
    """读取 content_keys.json：支持 [{kid,key,type}] / {kid:key} / {keys:[...]}。"""
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            if isinstance(data.get("keys"), list):
                data = data["keys"]
            else:
                return {norm_kid(k): re.sub(r"[^0-9a-fA-F]", "", str(v)).lower()
                        for k, v in data.items()
                        if norm_kid(k) and len(re.sub(r"[^0-9a-fA-F]", "", str(v))) == 32}
        out = {}
        for x in data:
            if not isinstance(x, dict):
                continue
            if x.get("type") not in (None, "CONTENT", "content", ""):
                continue
            k, v = norm_kid(x.get("kid")), re.sub(r"[^0-9a-fA-F]", "", str(x.get("key", ""))).lower()
            if k and len(v) == 32:
                out[k] = v
        return out
    except Exception as e:
        log(f"密钥缓存读取失败({e})，忽略")
        return {}


def save_key_cache(path, keys):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump([{"kid": k, "key": v, "type": "CONTENT"} for k, v in sorted(keys.items())],
                  f, ensure_ascii=False, indent=1)


def fetch_aes128_key(uri, headers=None, timeout=20):
    """AES-128 的 key URI（http/https/data/skd）→ 16 字节密钥。"""
    if not uri:
        raise RuntimeError("AES-128 缺少 key URI")
    if uri.startswith("data:"):
        s = re.search(r"base64,([A-Za-z0-9+/=_\-]+)", uri)
        if s:
            return base64.b64decode(s.group(1) + "=" * ((4 - len(s.group(1)) % 4) % 4))[:16]
    req = urllib.request.Request(uri, headers=headers or {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = opener.open(req, timeout=timeout).read()
    if len(data) < 16:
        raise RuntimeError(f"AES-128 key 长度不足: {len(data)}")
    return data[:16]


def _post_license(url, body, headers, wrapper="raw", timeout=25):
    """按服务端封装格式提交 challenge，返回 (raw_license_bytes, json_or_none)。"""
    hdrs = dict(headers or {})
    if wrapper == "json_b64":
        payload = json.dumps({"challenge": base64.b64encode(body).decode(),
                              "pssh": base64.b64encode(body).decode()}).encode()
        hdrs["Content-Type"] = "application/json"
    elif wrapper == "json_challenge":
        payload = json.dumps({"challenge": base64.b64encode(body).decode()}).encode()
        hdrs["Content-Type"] = "application/json"
    elif wrapper == "form":
        payload = urllib.parse.urlencode({"challenge": base64.b64encode(body).decode()}).encode()
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    else:
        payload = body
        hdrs.setdefault("Content-Type", "application/octet-stream")
    req = urllib.request.Request(url, data=payload, method="POST", headers=hdrs)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    resp = opener.open(req, timeout=timeout).read()
    jobj = None
    try:
        jobj = json.loads(resp)
    except Exception:
        pass
    return resp, jobj


def _license_bytes(resp, jobj):
    """从多种授权响应格式中提取 license 原始字节。"""
    if jobj is not None:
        for key in ("ckc", "license", "licenseResponse", "data", "response", "License"):
            v = jobj.get(key)
            if isinstance(v, str) and len(v) > 32:
                try:
                    s = v.replace("-", "+").replace("_", "/")
                    return base64.b64decode(s + "=" * ((4 - len(s) % 4) % 4))
                except Exception:
                    continue
        if isinstance(jobj.get("code"), int) and jobj.get("code") not in (0, 200):
            raise RuntimeError(f"授权端点校验未通过: code={jobj.get('code')} msg={jobj.get('msg') or jobj.get('message')}")
        nested = jobj.get("data")
        if isinstance(nested, dict):
            return _license_bytes(b"", nested)
        return None
    if resp[:1] in (b"\x08", b"\x0a", b"\x12", b"\x1a", b"\x22"):
        return resp
    try:
        s = resp.decode("ascii", "ignore").strip().replace("-", "+").replace("_", "/")
        return base64.b64decode(s + "=" * ((4 - len(s) % 4) % 4))
    except Exception:
        return resp


def widevine_keys(psshs, wvd_paths, license_url, headers, license_type="STREAMING",
                  privacy_mode=False, service_cert=None, wrapper="raw", timeout=25,
                  extra_kids=None):
    """Widevine 在线授权：多 PSSH × 多设备凭据 × 多种响应格式。

    psshs: base64 PSSH 列表（可为空，此时用 extra_kids 构造 Widevine PSSH）
    返回 {kid_hex: key_hex}
    """
    from pywidevine.cdm import Cdm
    from pywidevine.device import Device
    from pywidevine.pssh import PSSH

    ps = list(dict.fromkeys([p for p in (psshs or []) if p]))
    if not ps and (extra_kids or []):
        ps = [build_widevine_pssh(extra_kids)]
    if not ps:
        raise RuntimeError("没有可用的 PSSH 或 KID，无法构造播放授权请求")
    devs = []
    for p in (wvd_paths or []):
        if os.path.isdir(p):
            devs += sorted(os.path.join(p, f) for f in os.listdir(p) if f.lower().endswith(".wvd"))
        elif os.path.exists(p):
            devs.append(p)
    if not devs:
        raise RuntimeError("没有可用的客户端设备凭据 (.wvd)，用 --wvd 指定")

    errors = []
    for dev_path in devs:
        try:
            dev = Device.load(dev_path)
        except Exception as e:
            errors.append(f"{os.path.basename(dev_path)} 加载失败: {e}")
            continue
        cdm = Cdm.from_device(dev)
        for pssh_b64 in ps:
            session = cdm.open()
            try:
                if service_cert:
                    cert = (open(service_cert, "rb").read() if os.path.exists(service_cert)
                            else service_cert)
                    cdm.set_service_certificate(session, cert)
                pssh = PSSH(pssh_b64, strict=False)
                challenge = cdm.get_license_challenge(session, pssh, license_type,
                                                      privacy_mode=privacy_mode)
                resp, jobj = _post_license(license_url, challenge, headers, wrapper, timeout)
                lic = _license_bytes(resp, jobj)
                if not lic:
                    errors.append(f"{os.path.basename(dev_path)}: 授权响应无 license 字段")
                    continue
                cdm.parse_license(session, lic)
                keys = {k.kid.hex: k.key.hex() for k in cdm.get_keys(session)
                        if k.type == "CONTENT"}
                if keys:
                    log(f"取得 {len(keys)} 组媒体参数（设备 {os.path.basename(dev_path)}）")
                    return keys
                errors.append(f"{os.path.basename(dev_path)}: license 中无 CONTENT 参数")
            except Exception as e:
                errors.append(f"{os.path.basename(dev_path)}: {type(e).__name__}: {str(e)[:160]}")
            finally:
                cdm.close(session)
    raise RuntimeError("播放授权参数获取失败；" + " | ".join(errors[-6:]))


# ---------------------------------------------------------------- 封装策略

def mp4decrypt_bin():
    for p in (os.environ.get("MP4DECRYPT_BIN"), shutil.which("mp4decrypt"),
              os.path.join(os.path.dirname(sys.executable), "mp4decrypt.exe")):
        if p and os.path.exists(p):
            return p
    return None


def choose_strategy(info, have_mp4decrypt=None):
    """返回 (strategy, reason)。strategy ∈ ffmpeg_key / mp4decrypt / builtin /
    ffmpeg_hls / clear_copy。"""
    mode, container = info["mode"], info["container"]
    if mode == "clear":
        return "clear_copy", "未检测到加密标记，直接无损封装"
    if mode == "aes128":
        return "ffmpeg_hls", "AES-128 标准 HLS 加密，由 ffmpeg 原生读取 key 完成"
    if container == "ts" and mode == "cbcs":
        return "builtin", "TS 容器 SAMPLE-AES 需内置解封装或 FairPlay 授权"
    if have_mp4decrypt is None:
        have_mp4decrypt = bool(mp4decrypt_bin())
    if mode == "cbcs" and have_mp4decrypt:
        return "mp4decrypt", "cbcs/CBC 模式优先交由 mp4decrypt 处理"
    if mode in ("cenc", "cbcs"):
        return "ffmpeg_key", "ffmpeg -decryption_key 支持 cenc/cbcs 的隐式与显式 IV"
    return "ffmpeg_key", "默认走 ffmpeg -decryption_key"


# ---------------------------------------------------------------- 内置 CENC 解封装

def _boxes(data, start=0, end=None):
    """迭代 MP4 box，返回 (offset, size, type, header_len)。"""
    end = len(data) if end is None else end
    p = start
    while p + 8 <= end:
        size, typ = struct.unpack(">I4s", data[p:p + 8])
        typ = typ.decode("latin1")
        hdr = 8
        if size == 1 and p + 16 <= end:
            size = struct.unpack(">Q", data[p + 8:p + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - p
        if size < hdr or p + size > end:
            break
        yield p, size, typ, hdr
        p += size


CONTAINER_BOXES = {
    "moov", "trak", "mdia", "minf", "stbl", "dinf", "edts", "mvex", "moof", "traf",
    "mfra", "sinf", "schi", "stsd", "encv", "enca", "avc1", "avc3", "hvc1", "hev1",
    "mp4a", "encs", "enct", "meco", "hnti", "meta", "ipro", "tref", "udta",
}
# FullBox 前缀（version+flags）；stsd 另有 entry_count；sample entry 有 16 字节固定头
FULLBOX_PREFIX = {"stsd": 8, "meta": 4, "ipro": 4}
SAMPLE_ENTRY_PREFIX = 8  # 6B reserved + 2B data_reference_index


def _payload_start(typ, hdr):
    return hdr + FULLBOX_PREFIX.get(typ,
                                   SAMPLE_ENTRY_PREFIX if typ in {
                                       "encv", "enca", "avc1", "avc3", "hvc1", "hev1",
                                       "mp4a", "encs", "enct"} else 0)


SAMPLE_ENTRIES = {"encv", "enca", "avc1", "avc3", "hvc1", "hev1",
                  "mp4a", "encs", "enct", "dvh1", "dvhe", "av01"}
KNOWN_TYPES = CONTAINER_BOXES | {
    "sinf", "schi", "schm", "tenc", "frma", "avcC", "hvcC", "esds", "btrt",
    "pasp", "colr", "clap", "pssh", "senc", "saiz", "saio", "trun", "tfhd",
    "mfhd", "mdat", "moof", "traf", "stsd", "free", "skip", "sidx", "emsg",
}


def _child_regions(data, p, sz, typ, hdr):
    """返回容器 box 的子 box 区域起点；sample entry 需重同步（前 78B 为固定字段）。"""
    end = p + sz
    starts = [p + _payload_start(typ, hdr)]
    if typ in SAMPLE_ENTRIES:
        for q in range(p + hdr, max(p + hdr, end - 8)):
            size = int.from_bytes(data[q:q + 4], "big")
            t = data[q + 4:q + 8].decode("latin1", "ignore")
            if 8 <= size <= end - q and t in KNOWN_TYPES:
                starts.append(q)
                break
    return starts


def iter_deep(data, start=0, end=None, want="tenc", depth=0):
    """递归遍历容器 box，产出所有目标 box 的 (payload_start, box_end)。"""
    end = len(data) if end is None else end
    if depth > 10:
        return
    for p, sz, typ, hdr in _boxes(data, start, end):
        if typ == want:
            yield (p + hdr, p + sz)
        if typ in CONTAINER_BOXES:
            for child in _child_regions(data, p, sz, typ, hdr):
                yield from iter_deep(data, child, p + sz, want, depth + 1)


def _find_box(data, path, start=0, end=None):
    """兼容旧调用：按路径查找，末段用递归深度查找。"""
    end = len(data) if end is None else end
    if path and path[-1] in ("tenc", "schm", "schi", "sinf"):
        return next(iter(iter_deep(data, start, end, path[-1])), None)
    cur = [(start, end)]
    for want in path:
        nxt = [(p + hdr, p + sz) for s, e in cur
               for p, sz, typ, hdr in _boxes(data, s, e) if typ == want]
        cur = nxt
        if not cur:
            return None
    return cur[0]


def parse_tenc(data, moov_start=0, moov_end=None):
    """按 ISO/IEC 23001-7 读取 tenc 的默认 KID / IV 长度 / pattern / schm 方案。"""
    out = {"kid": "", "iv_size": 8, "crypt": 0, "skip": 0,
           "constant_iv": None, "scheme": "", "is_protected": 1}
    r = next(iter(iter_deep(data, moov_start, moov_end or len(data), "tenc")), None)
    if r:
        s, e = r
        version = data[s]
        flags = int.from_bytes(data[s + 1:s + 4], "big")
        p = s + 5                          # version/flags(4) + reserved(1)
        if version == 1:
            out["crypt"] = data[p] >> 4    # default_crypt_byte_block
            out["skip"] = data[p] & 0x0F   # default_skip_byte_block
        p += 1                             # version=0 的 reserved1 / version=1 的 pattern
        if p + 2 <= e:
            out["is_protected"] = data[p]
            out["iv_size"] = data[p + 1]
            p += 2
        if p + 16 <= e:
            out["kid"] = data[p:p + 16].hex()
            p += 16
        if out["is_protected"] == 1 and out["iv_size"] == 0 and p < e:
            n = data[p]
            p += 1
            if n and p + n <= e:
                out["constant_iv"] = bytes(data[p:p + n].ljust(16, b"\0"))
        if flags & 1 and p < e:           # 扩展：显式 IV 尺寸覆盖
            out["iv_size"] = data[p]
    r2 = next(iter(iter_deep(data, moov_start, moov_end or len(data), "schm")), None)
    if r2 and r2[0] + 8 <= len(data):
        out["scheme"] = data[r2[0] + 4:r2[0] + 8].decode("latin1", "ignore")
    return out


def parse_senc(data, s, e, iv_size, has_subsamples=False):
    """返回 [(iv(16B), subsamples)]，subsamples 为 [(clear, cipher)]。"""
    if e - s < 8:
        return []
    flags = int.from_bytes(data[s + 1:s + 4], "big")
    cnt = struct.unpack(">I", data[s + 4:s + 8])[0]
    p, out = s + 8, []
    subs = bool(flags & 0x02) or has_subsamples
    for _ in range(cnt):
        iv = data[p:p + iv_size]
        p += iv_size
        iv = iv.ljust(16, b"\0")
        ss = []
        if subs and p + 2 <= e:
            n = struct.unpack(">H", data[p:p + 2])[0]
            p += 2
            for _j in range(n):
                if p + 6 > e:
                    break
                clear, cipher = struct.unpack(">HI", data[p:p + 6])
                p += 6
                ss.append((clear, cipher))
        out.append((iv, ss))
    return out


def decrypt_fragmented_mp4(path, keys, scheme=None, default_kid="", iv_size=None,
                           crypt=None, skip=None, out_path=None):
    """内置 CENC/CBCS 解封装回退：处理含 senc / uuid-senc / saiz / saio 的 fMP4。

    就地写出解密后的 fMP4；返回 (输出路径, 处理样本数)。
    隐式 IV（无 senc）不在本函数能力内，交由 ffmpeg -decryption_key。
    """
    from Crypto.Cipher import AES
    from Crypto.Util import Counter

    data = bytearray(open(path, "rb").read())
    snap = bytes(data)
    tenc = parse_tenc(snap)
    scheme = scheme or tenc.get("scheme") or "cenc"
    if scheme in ("cens", "cenc"):
        scheme = "cenc"
    elif scheme in ("cbc1", "cbcs"):
        scheme = "cbcs"
    if default_kid:
        tenc["kid"] = default_kid
    iv_size = tenc["iv_size"] if iv_size is None else iv_size
    crypt = tenc["crypt"] if crypt is None else crypt
    skip = tenc["skip"] if skip is None else skip
    const_iv = tenc.get("constant_iv")
    kid = norm_kid(tenc["kid"]) or (next(iter(keys)) if len(keys) == 1 else "")
    if kid not in keys:
        raise RuntimeError(f"内置解封装缺少 KID={kid} 的媒体参数（已有 {list(keys)}）")
    aes_key = bytes.fromhex(keys[kid])
    n_samples = 0
    top = list(_boxes(snap))
    mdats = [(p + h, p + sz) for p, sz, t, h in top if t == "mdat"]
    for moof_off, moof_sz, typ, hdr in top:
        if typ != "moof":
            continue
        mdat = next(((st, en) for st, en in mdats if st > moof_off), None)
        if not mdat:
            continue
        mdat_start, mdat_end = mdat
        trafs = [(p + h, p + sz) for p, sz, t, h in _boxes(snap, moof_off + hdr, moof_off + moof_sz)
                 if t == "traf"]
        for traf_s, traf_e in trafs:
            B = {}
            for bp, bsz, bt, bh in _boxes(snap, traf_s, traf_e):
                B.setdefault(bt, (bp + bh, bp + bsz))
            if "trun" not in B:
                continue
            trun, trun_e = B["trun"]
            flags = int.from_bytes(snap[trun + 1:trun + 4], "big")
            cnt = struct.unpack(">I", snap[trun + 4:trun + 8])[0]
            p = trun + 8
            data_offset = 0
            if flags & 0x000001:
                data_offset = struct.unpack(">i", snap[p:p + 4])[0]
                p += 4
            if flags & 0x000004:
                p += 4
            per = (4 if flags & 0x000100 else 0) + (4 if flags & 0x000200 else 0) + \
                  (4 if flags & 0x000400 else 0) + (4 if flags & 0x000800 else 0)
            sizes = []
            for _i in range(cnt):
                q = p + (4 if flags & 0x000100 else 0)
                if flags & 0x000200:
                    sizes.append(struct.unpack(">I", snap[q:q + 4])[0])
                p += per
            if not sizes and "tfhd" in B:
                tf, _ = B["tfhd"]
                tf_flags = int.from_bytes(snap[tf + 1:tf + 4], "big")
                q = tf + 4 + 4  # track_ID
                for bit, width in ((0x000001, 8), (0x000002, 4), (0x000008, 4),
                                   (0x000010, 4), (0x000020, 4)):
                    if tf_flags & bit:
                        if bit == 0x000010:
                            sizes = [struct.unpack(">I", snap[q:q + 4])[0]] * cnt
                        q += width
            if not sizes:
                sizes = [0] * cnt
            base = moof_off + data_offset if data_offset else mdat_start
            # 读取辅助加密信息：优先 traf 内 senc / uuid，其次 saio 指向的位置
            senc_raw = None
            if "senc" in B:
                s0, s1 = B["senc"]
                senc_raw = snap[s0:s1]
            elif "uuid" in B:
                s0, s1 = B["uuid"]
                senc_raw = snap[s0 + 16:s1]
            elif "saio" in B and "saiz" in B:
                ao0, _ = B["saio"]
                az0, _ = B["saiz"]
                af = int.from_bytes(snap[ao0 + 1:ao0 + 4], "big")
                q = ao0 + 4
                ec = 1
                if not (af & 1):
                    ec = struct.unpack(">I", snap[q:q + 4])[0]
                    q += 4
                w = 4 if snap[ao0] == 0 else 8  # version 字段即 payload 首字节
                off = struct.unpack(">I" if w == 4 else ">Q", snap[q:q + w])[0] if ec else None
                azf = int.from_bytes(snap[az0 + 1:az0 + 4], "big")
                default = snap[az0 + 4] if not (azf & 1) else 0
                acnt = struct.unpack(">I", snap[az0 + 5:az0 + 9])[0]
                total = default * acnt if default else sum(snap[az0 + 9:az0 + 9 + acnt])
                if off is not None:
                    senc_raw = snap[off:off + total]
            if not senc_raw:
                continue
            entries = parse_senc(senc_raw, 0, len(senc_raw), iv_size or 0)
            if const_iv:
                entries = [(const_iv, subs) for _iv, subs in entries]
            off = base
            for (iv, subs), ssize in zip(entries, sizes):
                if not ssize or off + ssize > mdat_end:
                    off += ssize or 0
                    continue
                if subs:
                    ranges = []
                    q = off
                    for clear, cipher in subs:
                        if cipher:
                            ranges.append((q + clear, cipher))
                        q += clear + cipher
                else:
                    ranges = [(off, ssize)]
                for rs, rl in ranges:
                    buf = bytes(data[rs:rs + rl])
                    if scheme == "cbcs":
                        if crypt and skip:
                            unit = (crypt + skip) * 16
                            for b in range(0, len(buf), unit):
                                seg = buf[b:b + crypt * 16][:crypt * 16 // 16 * 16]
                                if seg:
                                    data[rs + b:rs + b + len(seg)] = \
                                        AES.new(aes_key, AES.MODE_CBC, iv).decrypt(seg)
                        else:
                            n = len(buf) // 16 * 16
                            if n:
                                data[rs:rs + n] = AES.new(aes_key, AES.MODE_CBC, iv).decrypt(buf[:n])
                    else:
                        ctr = Counter.new(64, prefix=iv[:8], initial_value=0)
                        data[rs:rs + rl] = AES.new(aes_key, AES.MODE_CTR, counter=ctr).decrypt(buf)
                off += ssize
                n_samples += 1
    dest = out_path or path
    with open(dest, "wb") as f:
        f.write(data)
    return dest, n_samples


# ---------------------------------------------------------------- 验收

DEFN_MIN_WIDTH = {"sd": 320, "hd": 640, "shd": 960, "fhd": 1280, "uhd": 1920}
DEFN_LABEL = {"sd": "270P", "hd": "480P", "shd": "720P", "fhd": "1080P", "uhd": "4K"}


def ffprobe_verify(path, expected=0.0, defn="fhd", need_video=True, need_audio=True,
                   min_width=None, tolerance=0.05):
    txt = run([ffprobe_bin(), "-v", "error", "-show_entries",
               "stream=index,codec_name,codec_type,width,height,nb_frames:format=duration,size",
               "-of", "json", path])
    d = json.loads(txt)
    streams = d.get("streams", [])
    fmt = d.get("format", {})
    vids = [s for s in streams if s.get("codec_type") == "video"]
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    v = vids[0] if vids else None
    a = auds[0] if auds else None
    dur = float(fmt.get("duration") or 0)
    size = int(fmt.get("size") or 0)
    mw = min_width if min_width is not None else DEFN_MIN_WIDTH.get((defn or "fhd").lower(), 320)
    dur_ok = (abs(dur - expected) / expected < tolerance) if expected > 0 else (dur > 20)
    ok = (bool(v) or not need_video) and (bool(a) or not need_audio) and \
         ((v and (v.get("width") or 0) >= mw) if need_video else True) and \
         dur_ok and size > 1024 * 1024
    log(f"验收: codec={v and v.get('codec_name')} {v and v.get('width')}x{v and v.get('height')} "
        f"音轨={len(auds)} 字幕={sum(1 for s in streams if s.get('codec_type')=='subtitle')} "
        f"时长={dur:.2f}s (预期 {expected:.2f}s) 体积={size/1024/1024:.1f} MiB -> {'通过' if ok else '不通过'}")
    return ok, {"video": v, "audio": a, "streams": streams,
                "duration": dur, "size": size}


def decode_spot_check(path, points=(0,), seconds=5):
    """多点解码抽检，返回失败点列表。"""
    bad = []
    for t in points:
        cmd = [ffmpeg_bin(), "-v", "error"]
        if t:
            cmd += ["-ss", str(t)]
        cmd += ["-i", path, "-t", str(seconds), "-f", "null", "-"]
        try:
            run(cmd, hide_keys=False)
        except RuntimeError as e:
            bad.append((t, str(e)[:300]))
    return bad


def atomic_move(src, dst):
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    if os.path.abspath(src) == os.path.abspath(dst):
        return
    part = dst + ".part"
    try:
        os.replace(src, dst)
    except OSError:
        shutil.copy2(src, part)
        os.replace(part, dst)
        os.remove(src)
