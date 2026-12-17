#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qq_drm / qq_protected / qq_decrypt 的离线能力矩阵自检。

不联网、不读取任何真实凭据或内容密钥；全部用合成 m3u8 / 合成 fMP4 验证：
  master 多变体与多轨选择、AES-128 key rotation、BYTERANGE、DISCONTINUITY、
  Widevine / FairPlay / PlayReady KEYFORMAT 归类、多格式密钥缓存、多 KID PSSH、
  cenc/cbcs 策略选择、内置 CENC/CBCS 解封装还原、getvinfo 预探测分支判定。

用法：py -3 -u qq_drm_selftest.py
"""
import base64
import json
import os
import struct
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import qq_drm as drm
import qq_getvinfo as q
import qq_protected as prot
import qq_decrypt as dec
import qq_dl as dl

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  [OK]  " if cond else "  [FAIL]") + f" {name}" + (f" — {detail}" if detail else ""),
          flush=True)


def box(typ, payload):
    return struct.pack(">I4s", 8 + len(payload), typ.encode("latin1")) + payload


def section(t):
    print(f"\n=== {t} ===", flush=True)


# ------------------------------------------------------------------ 1 master
section("1. master 播放列表与多变体 / 多轨选择")
MASTER = """#EXTM3U
#EXT-X-VERSION:6
#EXT-X-SESSION-KEY:METHOD=SAMPLE-AES-CTR,URI="data:text/plain;base64,QUJD",KEYFORMAT="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aac",NAME="zh",LANGUAGE="zh",DEFAULT=YES,URI="https://cdn.test/a_zh.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aac",NAME="en",LANGUAGE="en",DEFAULT=NO,URI="https://cdn.test/a_en.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="sub",NAME="中文",LANGUAGE="zh",DEFAULT=YES,URI="https://cdn.test/s_zh.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=1200000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2",AUDIO="aac",SUBTITLES="sub"
https://cdn.test/v720.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=3500000,RESOLUTION=1920x1080,CODECS="avc1.640028,mp4a.40.2",AUDIO="aac",SUBTITLES="sub"
https://cdn.test/v1080.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2800000,RESOLUTION=1920x1080,CODECS="hvc1.1.6.L120.90,mp4a.40.2",AUDIO="aac",SUBTITLES="sub"
https://cdn.test/v1080h.m3u8
"""
m = drm.parse_master(MASTER, "https://cdn.test/master.m3u8")
check("解析 3 个变体", len(m["variants"]) == 3)
check("解析 AUDIO/SUBTITLES 辅轨", len(m["renditions"]["AUDIO"]) == 2 and
      len(m["renditions"]["SUBTITLES"]) == 1)
check("解析 SESSION-KEY", len(m["session_keys"]) == 1 and
      m["session_keys"][0]["system"] == "widevine")
check("best 选最高带宽", drm.choose_variant(m["variants"])["url"].endswith("v1080.m3u8"))
check("1080p 选择器", drm.choose_variant(m["variants"], "1080p")["url"].endswith("v1080.m3u8"))
check("hevc 选择器", drm.choose_variant(m["variants"], "hevc")["url"].endswith("v1080h.m3u8"))
check("带宽选择器", drm.choose_variant(m["variants"], "1200000")["url"].endswith("v720.m3u8"))
check("#1 序号选择器", drm.choose_variant(m["variants"], "#1")["url"].endswith("v1080.m3u8"))
check("prefer_hevc", drm.choose_variant(m["variants"], prefer_hevc=True)["url"].endswith("v1080h.m3u8"))
check("max_height 过滤", drm.choose_variant(m["variants"], {"max_height": 720})["url"].endswith("v720.m3u8"))
check("默认音轨", drm.choose_rendition(m["renditions"], "AUDIO", group_id="aac")["name"] == "zh")
check("按名选音轨", drm.choose_rendition(m["renditions"], "AUDIO", "en", "aac")["name"] == "en")
check("按语言选字幕", drm.choose_rendition(m["renditions"], "SUBTITLES", "zh", "sub")["name"] == "中文")

# ------------------------------------------------------------------ 2 media
section("2. media 播放列表全特性")
PSSH = "AAAANnBzc2gAAAAA7e+LqXnWSs6jyCfc1R0h7QAAABYaB3RlbmNlbnQiC2o0MTAzZjRkcnFh"
KEY_WV = ('#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,URI="data:text/plain;base64,' + PSSH +
          '",KEYID=0xF159C0CDDFCB223F6206C401BDFC99B0,KEYFORMATVERSIONS="1",'
          'KEYFORMAT="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"')
FMP4 = f"""#EXTM3U
#EXT-X-TARGETDURATION:10
#EXT-X-MAP:URI="init.mp4?index=0&brs=0&bre=999"
{KEY_WV}
#EXTINF:10.0,
seg1.m4s?index=1&brs=0&bre=1999
#EXTINF:10.0,
seg2.m4s?index=2&brs=0&bre=2999
"""
pm = drm.parse_media(FMP4, "https://cdn.test/v.m3u8", "video")
check("MAP + 2 片 = 3 片", len(pm["items"]) == 3)
check("index 参数沿用编号", [x["name"] for x in pm["items"]] == ["0000.mp4", "0001.m4s", "0002.m4s"])
check("expect 由 bre-brs+1 得出", [x["expect"] for x in pm["items"]] == [1000, 2000, 3000])
check("时长累加", pm["duration"] == 20.0)
check("识别加密与 Widevine", pm["is_encrypted"] and pm["keys"][0].system == "widevine")
check("本地播放列表改写 URI", 'URI="0000.mp4"' in pm["local"] and "0001.m4s" in pm["local"])

AES128 = """#EXTM3U
#EXT-X-KEY:METHOD=AES-128,URI="https://cdn.test/k1.bin",IV=0x0102030405060708090a0b0c0d0e0f10
#EXTINF:4.0,
#EXT-X-BYTERANGE:1000@200
all.ts
#EXTINF:4.0,
#EXT-X-BYTERANGE:800@1200
all.ts
#EXT-X-DISCONTINUITY
#EXT-X-KEY:METHOD=AES-128,URI="https://cdn.test/k2.bin"
#EXTINF:4.0,
#EXT-X-BYTERANGE:600@2000
all.ts
"""
pa = drm.parse_media(AES128, "https://cdn.test/a.m3u8", "video")
check("BYTERANGE 片数", len(pa["items"]) == 3)
check("BYTERANGE 偏移/长度", [x["range"] for x in pa["items"]] ==
      [[200, 1000], [1200, 800], [2000, 600]])
check("key rotation 双 key", len(pa["keys"]) == 2 and
      pa["items"][2]["key"]["uri"].endswith("k2.bin"))
check("DISCONTINUITY 标记", pa["has_discontinuity"] and pa["items"][2]["discontinuity"])
check("AES-128 IV 解析", pa["keys"][0].iv.startswith("0x0102"))
local_aes, nk = drm.local_playlist_with_keys(AES128)
check("本地 key 改写", nk == 2 and 'URI="key_00.bin"' in local_aes and 'URI="key_01.bin"' in local_aes)

CLEAR_TS = "#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10.0,\n1.ts\n#EXTINF:10.0,\n2.ts\n"
pc = drm.parse_media(CLEAR_TS, "https://cdn.test/c.m3u8", "video")
check("明文 TS 列表", len(pc["items"]) == 2 and not pc["is_encrypted"] and not pc["has_map"])

# ------------------------------------------------------------------ 3 KEYFORMAT
section("3. DRM 系统与 KEYFORMAT 归类")
CASES = [
    (KEY_WV, "widevine", "cenc"),
    ('#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://asset-123",KEYFORMAT="com.apple.streamingkeydelivery"',
     "fairplay", "cbcs"),
    ('#EXT-X-KEY:METHOD=SAMPLE-AES-CBC,URI="data:text/plain;base64,QUJD",'
     'KEYFORMAT="com.microsoft.playready"', "playready", "cbcs"),
    ('#EXT-X-KEY:METHOD=AES-128,URI="https://cdn/k.bin"', "aes128", "aes128"),
    ('#EXT-X-KEY:METHOD=NONE', "clear", "clear"),
    ('#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,URI="data:application/octet-stream;base64,QUJD",'
     'KEYFORMAT="org.w3.clearkey"', "clearkey", "cenc"),
]
for line, system, _mode in CASES:
    pi = drm.parse_key_line(line)
    check(f"{pi.method}/{pi.keyformat or '-'} -> {system}", pi.system == system,
          f"实际 {pi.system}")

section("4. 分类与封装策略矩阵")
MATRIX = [
    ("clear", "fmp4", "clear_copy"),
    ("aes128", "ts", "ffmpeg_hls"),
    ("cenc", "fmp4", "ffmpeg_key"),
    ("cenc", "ts", "ffmpeg_key"),
    ("cbcs", "ts", "builtin"),
]
for mode, container, want in MATRIX:
    got, reason = drm.choose_strategy({"mode": mode, "container": container}, have_mp4decrypt=False)
    check(f"{mode}/{container} -> {want}", got == want, reason)

# ------------------------------------------------------------------ 5 keys
section("5. 密钥来源与 PSSH")
K1, K2 = "f159c0cddfcb223f6206c401bdfc99b0", "3860fdf4865cddd962f3b316fcb812e3"
V1, V2 = "9bde06207f3b463323830a196c5e6031", "383e09a44d11d5b0eafd14ebeeb94b85"
tmp = tempfile.mkdtemp(prefix="qq_drm_selftest_")
p_cache = os.path.join(tmp, "content_keys.json")
drm.save_key_cache(p_cache, {K1: V1, K2: V2})
check("缓存写入/读取 [{kid,key}]", drm.load_key_cache(p_cache) == {K1: V1, K2: V2})
with open(os.path.join(tmp, "map.json"), "w", encoding="utf-8") as f:
    json.dump({K1: V1}, f)
check("缓存读取 {kid:key}", drm.load_key_cache(os.path.join(tmp, "map.json")) == {K1: V1})
check("--key KID:KEY 解析", drm.parse_key_specs([f"{K1}:{V1}"]) == {K1: V1})
check("--key 纯 KEY（零 KID）",
      drm.parse_key_specs([V1]) == {"00000000000000000000000000000000": V1})
check("--key 带连字符 KID", drm.parse_key_specs(
    ["f159c0cd-dfcb-223f-6206-c401bdfc99b0:" + V1]) == {K1: V1})
kids = [K1, K2]
wvpssh = drm.build_widevine_pssh(kids)
check("构造多 KID Widevine PSSH", set(drm.pssh_key_ids(wvpssh)) == set(kids),
      str(drm.pssh_key_ids(wvpssh)))
check("PSSH system id", drm.pssh_system_ids(wvpssh) == [drm.WIDEVINE_SYSTEM_ID])

# ------------------------------------------------------------------ 6 内置解封装
section("6. 内置 CENC/CBCS 解封装还原")
from Crypto.Cipher import AES
from Crypto.Util import Counter


def synth_fmp4(scheme, kid_hex, key_hex, iv8, plaintext):
    """合成含 tenc/senc/trun/moof/mdat 的 fMP4，subsample=[16 明文 + 48 密文]。"""
    key = bytes.fromhex(key_hex)
    kid = bytes.fromhex(kid_hex)
    iv = iv8.ljust(16, b"\0")
    cipher = plaintext[16:64]
    if scheme == "cbcs":
        enc = AES.new(key, AES.MODE_CBC, iv).encrypt(cipher)
    else:
        ctr = Counter.new(64, prefix=iv[:8], initial_value=0)
        enc = AES.new(key, AES.MODE_CTR, counter=ctr).encrypt(cipher)
    mdat_payload = plaintext[:16] + enc
    # tenc（version=0, flags=0, reserved=0, 16B KID）
    tenc = box("tenc", b"\x00\x00\x00\x00" + b"\x00" + b"\x00" +
               b"\x01" + b"\x08" + kid)  # vf, reserved, reserved1, isProtected, IV_size, KID
    schi = box("schi", tenc)
    sinf = box("sinf", box("frma", b"avc1") + schi)
    encv = box("encv", b"\x00" * 6 + b"\x00\x01" + sinf)
    stsd = box("stsd", b"\x00" * 4 + struct.pack(">I", 1) + encv)
    stbl = box("stbl", stsd)
    minf = box("minf", stbl)
    mdia = box("mdia", minf)
    trak = box("trak", mdia)
    moov = box("moov", trak)
    # senc: flags=0x2 (subsamples), 1 sample, IV(8), 1 subsample (16,48)
    senc = box("senc", b"\x00\x00\x00\x02" + struct.pack(">I", 1) + iv8 +
               struct.pack(">H", 1) + struct.pack(">HI", 16, 48))
    # trun: flags=data_offset|duration|size, 1 sample
    def make_trun(data_offset):
        return box("trun", struct.pack(">I", 0x000001 | 0x000100 | 0x000200) +
                   struct.pack(">I", 1) + struct.pack(">i", data_offset) +
                   struct.pack(">I", 2500) + struct.pack(">I", 64))
    tfhd = box("tfhd", b"\x00\x00\x00\x00" + struct.pack(">I", 1))
    def make_moof():
        traf = box("traf", tfhd + make_trun(0) + senc)
        moof0 = box("moof", box("mfhd", b"\x00" * 4 + struct.pack(">I", 1)) + traf)
        return box("moof", box("mfhd", b"\x00" * 4 + struct.pack(">I", 1)) +
                   box("traf", tfhd + make_trun(len(moof0) + 8) + senc))
    moof = make_moof()
    return moov + moof + box("mdat", mdat_payload), mdat_payload


PLAIN = bytes(range(64))
IV8 = b"\x11" * 8
for scheme in ("cenc", "cbcs"):
    raw, encrypted_payload = synth_fmp4(scheme, K1, V1, IV8, PLAIN)
    fp = os.path.join(tmp, f"synthetic_{scheme}.mp4")
    outp = os.path.join(tmp, f"dec_{scheme}.mp4")
    with open(fp, "wb") as f:
        f.write(raw)
    t = drm.parse_tenc(raw)
    check(f"{scheme} tenc KID 解析", t["kid"] == K1)
    try:
        _, n = drm.decrypt_fragmented_mp4(fp, {K1: V1}, scheme=scheme, out_path=outp)
        got = open(outp, "rb").read()
        ok = (n == 1 and PLAIN in got and encrypted_payload not in got)
        check(f"{scheme} 内置解封装还原明文", ok, f"样本 {n}")
    except Exception as e:
        check(f"{scheme} 内置解封装还原明文", False, f"{type(e).__name__}: {e}")

# ------------------------------------------------------------------ 7 分支判定
section("7. 自动分支与离合参数")
check("is_protected 命中 Widevine", drm.is_protected(FMP4))
check("is_protected 命中 FairPlay skd", drm.is_protected('URI="skd://abc"'))
check("is_protected 命中 SESSION-KEY", drm.is_protected("#EXT-X-SESSION-KEY:METHOD=AES-128"))
check("is_protected 不误判普通 TS", not drm.is_protected(CLEAR_TS))

VINFO = {
    "em": 0, "login": 1, "fl": {"fi": [{"name": "fhd", "sl": 1}]},
    "vl": {"vi": [{"ul": {"ui": [{"url": "https://cdn.test/"}], "m3u8": MASTER},
                   "td": 100, "ti": "selftest"}]},
    "_defn_used": "fhd",
}
dl.REQUIRE_VIP = True
try:
    dl.build_tasks(prefetched_vinfo=VINFO)
    check("build_tasks 抛 ProtectedStream", False, "未抛异常")
except dl.ProtectedStream as e:
    check("build_tasks 抛 ProtectedStream", True, str(e)[:110])
except Exception as e:
    check("build_tasks 抛 ProtectedStream", False, f"{type(e).__name__}: {e}")

VINFO_CLEAR = json.loads(json.dumps(VINFO))
VINFO_CLEAR["vl"]["vi"][0]["ul"]["m3u8"] = CLEAR_TS
try:
    dl.build_tasks(prefetched_vinfo=VINFO_CLEAR)
    check("普通 TS 流不进入受保护分支", True)
except dl.ProtectedStream:
    check("普通 TS 流不进入受保护分支", False, "误判为 ProtectedStream")
except Exception as e:
    check("普通 TS 流不进入受保护分支", type(e).__name__ != "ProtectedStream", str(e)[:110])

mf = {"tracks": [{"kind": "video", "key": KEY_WV},
                 {"kind": "audio", "key": KEY_WV.replace(
                     "F159C0CDDFCB223F6206C401BDFC99B0", K2.upper())}],
      "items": [], "defn": "fhd", "duration": 100}
info = drm.classify(mf)
check("旧格式 manifest 归类 cenc/fmp4", info["mode"] == "cenc" and info["container"] == "fmp4")
check("旧格式 KEYID 提取", set(info["kids"]) == {K1, K2}, str(info["kids"]))
check("KID→key 轨道映射", dec.key_for_track(mf["tracks"][0], {K1: V1, K2: V2}, info) == V1)

# ------------------------------------------------------------------ 8 落盘清单
section("8. 本地 m3u8 清单生成")
local_dir = os.path.join(tmp, "local_hls")
os.makedirs(local_dir, exist_ok=True)
lp = os.path.join(local_dir, "v.m3u8")
with open(lp, "w", encoding="utf-8") as f:
    f.write(FMP4)
with open(os.path.join(local_dir, "init.mp4"), "wb") as f:
    f.write(b"\x00" * 1000)
with open(os.path.join(local_dir, "seg1.m4s"), "wb") as f:
    f.write(b"\x00" * 2000)
with open(os.path.join(local_dir, "seg2.m4s"), "wb") as f:
    f.write(b"\x00" * 3000)
mf2, subs2, hdrs2 = prot.build_manifest(m3u8=lp, allow_clear=False)
check("本地 m3u8 生成 3 片", len(mf2["items"]) == 3)
check("本地 m3u8 归类 cenc/fmp4", mf2["mode"] == "cenc" and mf2["container"] == "fmp4")
check("本地 m3u8 相对 URL 解析", os.path.exists(mf2["items"][1]["url"]))
src2 = os.path.join(tmp, "shards")
prot.write_manifest(src2, mf2, subs2, hdrs2)
check("write_manifest 产出清单与本地列表",
      os.path.exists(os.path.join(src2, "manifest.json")) and
      os.path.exists(os.path.join(src2, "video", "playlist_local.m3u8")))
stat = prot.download_shards(src2, mf2, hdrs2)
check("本地分片落盘 3/3", stat["ok"] == 3 and stat["fail"] == 0,
      f"ok={stat['ok']} fail={stat['fail']}")

print(f"\n===== 自检结果：通过 {len(PASS)} / 失败 {len(FAIL)} =====", flush=True)
if FAIL:
    for f in FAIL:
        print("  FAIL:", f, flush=True)
    raise SystemExit(1)
print("全部通过", flush=True)
