#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Native Messaging host for Tencent Video Cookie Auto-Sync browser extension.
Receives 4-byte LE length-prefixed JSON messages on stdin, validates that
the Netscape cookie payload contains v_vusession and video_guid, and writes
atomically to configured target cookie.txt paths without logging secrets.
"""
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL_DIR = os.path.abspath(os.path.join(HERE, "..", ".."))
CONFIG_PATH = os.path.join(HERE, "config.json")


def _read_msg():
    raw_len = sys.stdin.buffer.read(4)
    if not raw_len or len(raw_len) < 4:
        return None
    msg_len = struct.unpack("<I", raw_len)[0]
    if msg_len == 0 or msg_len > 4 * 1024 * 1024:
        raise ValueError(f"invalid message length: {msg_len}")
    body = sys.stdin.buffer.read(msg_len)
    if len(body) < msg_len:
        raise ValueError("truncated message body")
    return json.loads(body.decode("utf-8"))


def _send_msg(obj):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(data)))
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _default_targets():
    env_override = os.environ.get("QQ_SYNC_TARGETS", "").strip()
    if env_override:
        return [p.strip() for p in env_override.split(os.pathsep) if p.strip()]
    targets = [
        os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "qq_dl_cache", "cookie.txt"),
        os.path.join(TOOL_DIR, "cookie.txt"),
    ]
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8-sig") as f:
                cfg = json.load(f)
            cfg_targets = cfg.get("targets")
            if isinstance(cfg_targets, list) and cfg_targets:
                targets = [str(x).strip() for x in cfg_targets if str(x).strip()]
        except Exception:
            pass
    # Deduplicate preserving order
    seen = set()
    out = []
    for t in targets:
        nt = os.path.normcase(os.path.abspath(t))
        if nt not in seen:
            seen.add(nt)
            out.append(t)
    return out


def _validate_netscape(text):
    names = set()
    count = 0
    for line in (text or "").splitlines():
        line = line.rstrip("\r\n")
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        name = parts[5].strip()
        if name:
            names.add(name)
            count += 1
    has_session = "v_vusession" in names
    has_guid = "video_guid" in names or "qq_domain_video_guid_verify" in names
    return (has_session and has_guid), count, names


def _atomic_write(path, content):
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    os.replace(tmp, path)


def handle_request(msg):
    if not isinstance(msg, dict):
        return {"ok": False, "error": "invalid payload"}
    action = msg.get("action")
    if action == "ping":
        return {"ok": True, "targets": _default_targets()}
    if action != "sync":
        return {"ok": False, "error": f"unsupported action: {action}"}

    netscape = msg.get("netscape") or ""
    valid, count, _ = _validate_netscape(netscape)
    if not valid:
        return {
            "ok": False,
            "error": "missing required auth cookies (v_vusession / video_guid); refused to overwrite",
            "cookie_count": count,
        }

    written, skipped = [], []
    local_cache_dir = os.path.normcase(
        os.path.abspath(os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "qq_dl_cache"))
    )
    for target in _default_targets():
        parent = os.path.dirname(os.path.abspath(target))
        if os.path.normcase(parent) == local_cache_dir:
            os.makedirs(parent, exist_ok=True)
        if not os.path.isdir(parent):
            skipped.append(target)
            continue
        try:
            _atomic_write(target, netscape)
            written.append(target)
        except OSError as e:
            skipped.append(f"{target} ({type(e).__name__})")

    if not written:
        return {"ok": False, "error": "no writable target cookie path available", "skipped": skipped}
    return {"ok": True, "cookie_count": count, "written": written, "skipped": skipped}


def main():
    while True:
        try:
            msg = _read_msg()
            if msg is None:
                break
            _send_msg(handle_request(msg))
        except Exception as e:
            _send_msg({"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
            break


if __name__ == "__main__":
    main()
