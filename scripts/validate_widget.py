#!/usr/bin/env python3
"""
Static validator for Even Hub app.json, widget/manifest.json, widget/layout.json,
widget/fixture.json, 24x24 icon PNG rules, and live news.json payload.
Checks every documented Even Realities SDK 0.0.16 / App 2.5.0+ constraint.
"""

from __future__ import annotations

import json
import re
import struct
import sys
import zlib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
ERRORS: list[str] = []


def err(msg: str) -> None:
    ERRORS.append(msg)


def resolve_jsonpath(data: Any, path: str) -> Any:
    if not path.startswith("$"):
        return None
    cur = data
    rest = path[1:]
    if rest.startswith("."):
        rest = rest[1:]
    if not rest:
        return cur
    for part in rest.split("."):
        m = re.match(r"^([^\[\]]+)(?:\[(\d+)\])?$", part)
        if not m:
            return None
        key, idx = m.group(1), m.group(2)
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return None
        if idx is not None:
            if isinstance(cur, list) and int(idx) < len(cur):
                cur = cur[int(idx)]
            else:
                return None
    return cur


def validate_app_json() -> None:
    p = ROOT / "app.json"
    if not p.exists():
        err("Missing app.json")
        return
    d = json.loads(p.read_text(encoding="utf-8"))
    pkg = d.get("package_id", "")
    if not re.match(r"^[a-z][a-z0-9]*(\.[a-z][a-z0-9]*)+$", pkg):
        err(f"app.json invalid package_id: {pkg}")
    if d.get("edition") != "202601":
        err(f"app.json edition must be '202601', got {d.get('edition')}")
    if not (1 <= len(d.get("name", "")) <= 20):
        err("app.json name must be 1..20 chars")
    if not re.match(r"^\d+\.\d+\.\d+$", d.get("version", "")):
        err(f"app.json version must be x.y.z, got {d.get('version')}")
    if d.get("min_sdk_version") != "0.0.16":
        err(f"app.json min_sdk_version should be '0.0.16', got {d.get('min_sdk_version')}")
    perms = d.get("permissions")
    if not isinstance(perms, list):
        err("app.json permissions must be an array")
    else:
        for perm in perms:
            if not isinstance(perm, dict) or "name" not in perm or "desc" not in perm:
                err(f"app.json invalid permission entry: {perm}")
            if perm.get("name") == "network" and not isinstance(perm.get("whitelist"), list):
                err("app.json network permission requires whitelist array")
    valid_langs = {"en", "de", "fr", "es", "it", "zh", "ja", "ko"}
    langs = d.get("supported_languages", [])
    if not langs or any(l not in valid_langs for l in langs):
        err(f"app.json invalid supported_languages: {langs}")


def validate_layout() -> dict[str, set[str]]:
    p = ROOT / "public" / "widget" / "layout.json"
    if not p.exists():
        err("Missing public/widget/layout.json")
        return {}
    d = json.loads(p.read_text(encoding="utf-8"))
    view_names: dict[str, set[str]] = {}
    limits = {"card": (352, 288), "expanded": (576, 288)}
    for view_key, (max_w, max_h) in limits.items():
        view = d.get(view_key)
        if not isinstance(view, dict):
            err(f"layout.json missing view: {view_key}")
            continue
        texts = view.get("textObject", [])
        imgs = view.get("imageObject", [])
        total = view.get("containerTotalNum")
        if total != len(texts) + len(imgs) or total < 1:
            err(f"layout.json {view_key}: containerTotalNum={total} != {len(texts)+len(imgs)}")
        if len(texts) > 8:
            err(f"layout.json {view_key}: max 8 text containers, got {len(texts)}")
        if len(imgs) > 4:
            err(f"layout.json {view_key}: max 4 image containers, got {len(imgs)}")
        ids: set[int] = set()
        names: set[str] = set()
        for t in texts:
            cid, cname = t.get("containerID"), t.get("containerName", "")
            if cid in ids:
                err(f"layout.json {view_key}: duplicate containerID {cid}")
            ids.add(cid)
            if cname in names or not cname or len(cname) > 16:
                err(f"layout.json {view_key}: invalid/duplicate containerName '{cname}'")
            names.add(cname)
            x, y, w, h = t["xPosition"], t["yPosition"], t["width"], t["height"]
            if x < 0 or y < 0 or x + w > max_w or y + h > max_h:
                err(f"layout.json {view_key}.{cname}: out of bounds ({x},{y},{w},{h}) > ({max_w},{max_h})")
            if h % 28 != 0:
                err(f"layout.json {view_key}.{cname}: height {h} not multiple of 28")
            init_bytes = len(str(t.get("content", "")).encode("utf-8"))
            if init_bytes > 32:
                err(f"layout.json {view_key}.{cname}: initial content {init_bytes}B > 32B")
        view_names[view_key] = names
    return view_names


def validate_manifest_and_data(view_names: dict[str, set[str]]) -> None:
    p = ROOT / "public" / "widget" / "manifest.json"
    if not p.exists():
        err("Missing public/widget/manifest.json")
        return
    m = json.loads(p.read_text(encoding="utf-8"))
    data_cfg = m.get("data", {})
    interval = data_cfg.get("interval")
    legacy_interval = m.get("interval", {}).get("seconds")
    if not isinstance(interval, int) or interval < 60:
        err(f"manifest.json data.interval must be integer >= 60, got {interval}")
    if interval != legacy_interval:
        err(f"manifest.json interval mismatch: data.interval={interval} vs interval.seconds={legacy_interval}")
    endpoint = data_cfg.get("endpoint", "")
    req_url = data_cfg.get("request", {}).get("url", "")
    if endpoint != req_url:
        err(f"manifest.json endpoint mismatch: {endpoint} vs {req_url}")
    if data_cfg.get("request", {}).get("method") != "GET":
        err("manifest.json data.request.method must be GET for upload compatibility")

    rmap = data_cfg.get("responseMap", {})
    for k, jp in rmap.items():
        if not str(jp).startswith("$"):
            err(f"manifest.json responseMap.{k} must start with '$': {jp}")

    bindings = m.get("bindings", {})
    all_containers = set().union(*view_names.values()) if view_names else set()
    for cname in all_containers:
        if cname not in bindings:
            err(f"manifest.json missing binding for container '{cname}'")

    # Verify bindings resolve cleanly on defaultData, fixture.json, and live news.json
    samples: list[tuple[str, Any, int]] = [("defaultData", m.get("defaultData", {}).get("response"), 512)]
    fix_p = ROOT / "public" / "widget" / "fixture.json"
    if fix_p.exists():
        samples.append(("fixture.json", json.loads(fix_p.read_text(encoding="utf-8")).get("response"), 512))
    live_p = ROOT / "public" / "news.json"
    if live_p.exists():
        raw_bytes = live_p.read_bytes()
        if len(raw_bytes) > 256 * 1024:
            err(f"public/news.json size {len(raw_bytes)}B exceeds 256KB limit")
        samples.append(("public/news.json", json.loads(raw_bytes.decode("utf-8")), 512))

    for label, resp_obj, max_b in samples:
        if not isinstance(resp_obj, dict):
            err(f"{label}: response object missing or invalid")
            continue
        mapped = {k: resolve_jsonpath(resp_obj, jp) for k, jp in rmap.items()}
        for cname, bspec in bindings.items():
            frm = bspec.get("from", "")
            if frm.startswith("data."):
                field = frm[5:]
                val = mapped.get(field)
                if not isinstance(val, str) or not val.strip():
                    err(f"{label}: binding '{cname}' -> '{frm}' resolved empty/non-string")
                else:
                    blen = len(val.encode("utf-8"))
                    if blen > max_b:
                        err(f"{label}: binding '{cname}' is {blen}B > {max_b}B")


def validate_icon(icon_path: Path) -> None:
    if not icon_path.exists():
        err(f"Missing icon: {icon_path}")
        return
    data = icon_path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        err(f"{icon_path}: not a PNG")
        return
    pos = 8
    w = h = color_type = 0
    idat = bytearray()
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        tag = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            w, h, bit_depth, color_type = struct.unpack(">IIBB", body[:10])
        elif tag == b"IDAT":
            idat.extend(body)
    if (w, h) != (24, 24) or color_type != 6:
        err(f"{icon_path}: expected 24x24 RGBA PNG, got {w}x{h} color_type={color_type}")
        return
    raw = zlib.decompress(bytes(idat))
    grid = [[False] * 24 for _ in range(24)]
    stride = 1 + 24 * 4
    for y in range(24):
        row = raw[y * stride + 1 : (y + 1) * stride]
        for x in range(24):
            r, g, b, a = row[x * 4 : x * 4 + 4]
            if a == 0:
                grid[y][x] = False
            elif (r, g, b, a) == (0xF4, 0xF4, 0xF4, 0xFF):
                grid[y][x] = True
            else:
                err(f"{icon_path}: pixel ({x},{y}) invalid RGBA {(r,g,b,a)}")
                return
    consumed = [[False] * 24 for _ in range(24)]
    for y in range(24):
        for x in range(24):
            if grid[y][x] and not consumed[y][x]:
                if x + 1 >= 24 or y + 1 >= 24:
                    err(f"{icon_path}: lit pixel at edge ({x},{y}) cannot form 2x2 block")
                    return
                for dy in (0, 1):
                    for dx in (0, 1):
                        if not grid[y + dy][x + dx] or consumed[y + dy][x + dx]:
                            err(f"{icon_path}: broken 2x2 block at ({x},{y})")
                            return
                        consumed[y + dy][x + dx] = True


def main() -> int:
    validate_app_json()
    view_names = validate_layout()
    validate_manifest_and_data(view_names)
    validate_icon(ROOT / "icon.png")
    validate_icon(ROOT / "public" / "widget" / "icon.png")

    if ERRORS:
        print("VALIDATION FAILED:")
        for e in ERRORS:
            print(f"  - {e}")
        return 1
    print("ALL EVEN HUB WIDGET & ICON CHECKS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
