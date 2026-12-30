#!/usr/bin/env python3
"""
Configure your GitHub Pages news.json URL across app.json, widget/manifest.json,
and src/config.ts in one command:

    python3 scripts/configure_repo.py <github_username> [repo_name]
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python3 scripts/configure_repo.py <github_username> [repo_name]")
        return 1
    username = sys.argv[1].strip().lower()
    repo = sys.argv[2].strip() if len(sys.argv) >= 3 else "even-g2-news"
    origin = f"https://{username}.github.io"
    feed_url = f"{origin}/{repo}/news.json"

    # 1. Update app.json network whitelist
    app_p = ROOT / "app.json"
    app_d = json.loads(app_p.read_text(encoding="utf-8"))
    for perm in app_d.get("permissions", []):
        if perm.get("name") == "network":
            perm["whitelist"] = [origin]
    app_p.write_text(json.dumps(app_d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 2. Update public/widget/manifest.json
    man_p = ROOT / "public" / "widget" / "manifest.json"
    man_d = json.loads(man_p.read_text(encoding="utf-8"))
    man_d["data"]["endpoint"] = feed_url
    man_d["data"]["request"]["url"] = feed_url
    man_p.write_text(json.dumps(man_d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 3. Update src/config.ts
    cfg_p = ROOT / "src" / "config.ts"
    cfg_txt = cfg_p.read_text(encoding="utf-8")
    cfg_txt = re.sub(
        r"export const DEFAULT_FEED_URL = '[^']*'",
        f"export const DEFAULT_FEED_URL = '{feed_url}'",
        cfg_txt,
    )
    cfg_p.write_text(cfg_txt, encoding="utf-8")

    print(f"Configured feed URL: {feed_url}")
    print(f"Configured whitelist origin: {origin}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
