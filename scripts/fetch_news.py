#!/usr/bin/env python3
"""
Even G2 Curated Chinese Deep-News Fetcher (Zero Third-Party Dependencies)

Sources (4 high-signal editorial outlets, 1-to-1 mapped to G2 4-slot widget):
  - 36氪 (36kr): 重点深度快讯与全站热榜
  - 少数派 (sspai): 官方 RSS + API，数码效率与产品深度
  - 虎嗅 (huxiu): 官方 RSS，商业科技与社会深度长文
  - FT中文网 (ft): 英国金融时报中文版官方 RSS，全球宏观与商业深度
"""

from __future__ import annotations

import concurrent.futures
import email.utils
import hashlib
import html
import json
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BEIJING_TZ = timezone(timedelta(hours=8))
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

# G2 display metrics for Widget (fixed 20px font, 28px line height)
CARD_INNER_PX = 324      # 352px card minus margins
EXPANDED_INNER_PX = 548  # 576px expanded minus margins
MAX_WIDGET_LIVE_BYTES = 500


def http_get(url: str, headers: dict[str, str] | None = None, timeout: int = 10) -> str:
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def http_post_json(
    url: str, payload: dict[str, Any], headers: dict[str, str] | None = None, timeout: int = 10
) -> str:
    req_headers = {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
    }
    if headers:
        req_headers.update(headers)
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def clean_text(text: str) -> str:
    if not text:
        return ""
    s = html.unescape(text)
    s = re.sub(r"<[^>]+>", " ", s)
    # Strip emojis that can render as missing glyphs on monochrome G2 firmware
    s = re.sub(r"[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F]", "", s)
    s = s.replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def clean_editorial_summary(summary: str, title: str) -> str:
    """Strip common Chinese media boilerplate (WeChat attribution, headers, trailing CTA)."""
    s = clean_text(summary)
    t = clean_text(title)

    # Remove duplicated 【title】 prefix
    m = re.match(r"^【([^】]{4,80})】\s*", s)
    if m:
        bracket_txt = m.group(1).strip()
        if bracket_txt in t or t in bracket_txt or len(bracket_txt) >= 8:
            rest = s[m.end():].strip()
            if len(rest) >= 12:
                s = rest

    # Strip Huxiu / WeChat attribution boilerplate at the start of RSS descriptions
    boilerplate_patterns = [
        r"^本文来自微信公众号[：:]\s*[^，。,\s]{1,30}(?:\s*（[^）]{1,30}）)?[，,\s]*",
        r"^作者[：:]\s*[^，。,\s]{1,24}[，,\s]*",
        r"^编辑[：:]\s*[^，。,\s]{1,24}[，,\s]*",
        r"^出品[：:]\s*[^，。,\s]{1,24}[，,\s]*",
        r"^来源[：:]\s*[^，。,\s]{1,24}[，,\s]*",
        r"^题图来自[：:]\s*[^，。,\s]{1,30}[，。,\s]*",
        r"^头图来自[：:]\s*[^，。,\s]{1,30}[，。,\s]*",
        r"^原文标题[：:]\s*《[^》]{1,60}》[，。,\s]*",
        r"^36氪获悉[，,：:]\s*",
    ]
    for _ in range(4):
        changed = False
        for pat in boilerplate_patterns:
            ns = re.sub(pat, "", s).strip()
            if ns != s:
                s = ns
                changed = True
        if not changed:
            break

    # Strip trailing read-more CTAs
    s = re.sub(r"\s*(查看全文|阅读全文|点击查看原文|点击阅读原文)\s*>?$", "", s).strip()
    return s


def char_px_width(ch: str) -> float:
    code = ord(ch)
    if ch == " ":
        return 6.0
    if code < 128:
        if ch in "ilI1.,:;'|![]()":
            return 7.5
        if ch in "MW@#%&":
            return 15.0
        return 11.0
    if (
        0x4E00 <= code <= 0x9FFF
        or 0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFFEF
        or 0x3400 <= code <= 0x4DBF
    ):
        return 20.5
    return 18.0


def truncate_px(text: str, max_px: float, ellipsis: str = "…") -> str:
    text = clean_text(text)
    if not text:
        return ""
    if sum(char_px_width(c) for c in text) <= max_px:
        return text
    budget = max_px - char_px_width(ellipsis)
    acc = 0.0
    out: list[str] = []
    for ch in text:
        w = char_px_width(ch)
        if acc + w > budget:
            break
        out.append(ch)
        acc += w
    return "".join(out).rstrip(" ，、；：,.。！!？? ") + ellipsis


def fit_multiline(text: str, max_px: float, max_lines: int) -> str:
    """Truncate text so G2 native wrapping fits cleanly within max_lines without double-wrapping."""
    text = clean_text(text)
    if not text:
        return ""
    safe_line_px = max_px - 14.0
    total_budget = safe_line_px * max_lines
    if sum(char_px_width(c) for c in text) <= total_budget:
        return text
    ell = "…"
    budget = total_budget - char_px_width(ell)
    acc = 0.0
    out: list[str] = []
    for ch in text:
        w = char_px_width(ch)
        if acc + w > budget:
            break
        out.append(ch)
        acc += w
    return "".join(out).rstrip(" ，、；：,.。！!？? ") + ell


def clamp_utf8_bytes(text: str, max_bytes: int = MAX_WIDGET_LIVE_BYTES) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    out = text
    while len((out + "…").encode("utf-8")) > max_bytes and out:
        out = out[:-1]
    return out + "…"


def format_time_str(ts_sec: int | float | None) -> str:
    if not ts_sec:
        return datetime.now(BEIJING_TZ).strftime("%H:%M")
    if ts_sec > 1e12:
        ts_sec = ts_sec / 1000.0
    dt = datetime.fromtimestamp(ts_sec, tz=BEIJING_TZ)
    return dt.strftime("%H:%M")


def parse_rss_pubdate(raw: str | None) -> int:
    if not raw:
        return int(time.time())
    try:
        dt = email.utils.parsedate_to_datetime(raw.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BEIJING_TZ)
        return int(dt.timestamp())
    except Exception:
        return int(time.time())


def make_id(prefix: str, seed: str) -> str:
    return f"{prefix}_{hashlib.md5(seed.encode('utf-8')).hexdigest()[:10]}"


def parse_rss_items(
    xml_text: str,
    *,
    category: str,
    source: str,
    source_code: str,
    limit: int = 8,
) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text.strip().lstrip("\ufeff"))
    nodes = root.findall(".//item")
    results: list[dict[str, Any]] = []
    for node in nodes:
        title = clean_text(node.findtext("title") or "")
        if not title or len(title) < 6:
            continue
        desc_raw = node.findtext("description") or ""
        summary = clean_editorial_summary(desc_raw, title)
        if len(summary) < 12:
            summary = title
        link = clean_text(node.findtext("link") or "")
        ts = parse_rss_pubdate(node.findtext("pubDate"))
        results.append({
            "id": make_id(category, link or title),
            "category": category,
            "source": source,
            "sourceCode": source_code,
            "title": title,
            "summary": summary[:320],
            "publishedAt": format_time_str(ts),
            "timestamp": ts,
            "url": link,
        })
        if len(results) >= limit:
            break
    return results


# =============================================================================
# 1. 36氪 (36kr)
# =============================================================================

def fetch_36kr(limit: int = 8) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []

    # 1a. 36氪快讯 (rich summaries + hasRed priority)
    try:
        raw = http_get("https://www.36kr.com/newsflashes", timeout=10)
        m = re.search(r"window\.initialState\s*=\s*(\{.*?\})\s*</script>", raw)
        if m:
            state = json.loads(m.group(1))
            item_list = (
                state.get("newsflashCatalogData", {})
                .get("data", {})
                .get("newsflashList", {})
                .get("data", {})
                .get("itemList", [])
            )
            if not item_list:
                nf = re.search(
                    r'"newsflashList":\{"code":0,"data":\{"itemList":(\[.*?\])(?:,"pageCallback"|\})',
                    m.group(1),
                )
                if nf:
                    item_list = json.loads(nf.group(1))

            for entry in item_list:
                tm = entry.get("templateMaterial") or {}
                title = clean_text(tm.get("widgetTitle") or "")
                content = clean_editorial_summary(tm.get("widgetContent") or "", title)
                if not title or len(title) < 8:
                    continue
                pub_ms = tm.get("publishTime") or int(time.time() * 1000)
                pub_sec = int(pub_ms / 1000) if pub_ms > 1e12 else int(pub_ms)
                item_id = entry.get("itemId") or tm.get("itemId") or title
                has_red = bool(tm.get("hasRed"))
                results.append({
                    "id": make_id("36kr", str(item_id)),
                    "category": "36kr",
                    "source": "36氪",
                    "sourceCode": "36KR",
                    "title": title,
                    "summary": (content or title)[:320],
                    "publishedAt": format_time_str(pub_sec),
                    "timestamp": pub_sec,
                    "url": f"https://www.36kr.com/newsflashes/{item_id}",
                    "_priority": (1 if has_red else 0, len(content) >= 40),
                })
    except Exception:
        pass

    # 1b. Supplement with 36氪热榜 if flashes returned few items
    if len(results) < 4:
        try:
            payload = {
                "partner_id": "wap",
                "timestamp": int(time.time() * 1000),
                "param": {"siteId": 1, "platformId": 2},
            }
            raw = http_post_json(
                "https://gateway.36kr.com/api/mis/nav/home/nav/rank/hot",
                payload=payload,
                timeout=10,
            )
            data = json.loads(raw)
            for entry in data.get("data", {}).get("hotRankList", [])[:6]:
                tm = entry.get("templateMaterial") or {}
                title = clean_text(tm.get("widgetTitle") or "")
                if not title:
                    continue
                author = clean_text(tm.get("authorName") or "36氪")
                reads = int(tm.get("statRead") or 0)
                read_label = f"{reads / 10000:.1f}万阅读" if reads >= 10000 else f"{reads}阅读"
                pub_ms = tm.get("publishTime") or entry.get("publishTime") or int(time.time() * 1000)
                pub_sec = int(pub_ms / 1000) if pub_ms > 1e12 else int(pub_ms)
                item_id = entry.get("itemId") or tm.get("itemId") or ""
                summary = clean_editorial_summary(tm.get("summary") or "", title)
                if not summary:
                    summary = f"36氪热门深度文章（{author} · {read_label}）：{title}"
                results.append({
                    "id": make_id("36krhot", str(item_id or title)),
                    "category": "36kr",
                    "source": "36氪",
                    "sourceCode": "36KR",
                    "title": title,
                    "summary": summary[:320],
                    "publishedAt": format_time_str(pub_sec),
                    "timestamp": pub_sec,
                    "url": f"https://36kr.com/p/{item_id}",
                    "_priority": (0, False),
                })
        except Exception:
            pass

    results.sort(key=lambda x: (x.get("_priority", (0, False)), x["timestamp"]), reverse=True)
    for r in results:
        r.pop("_priority", None)
    return results[:limit]


# =============================================================================
# 2. 少数派 (sspai)
# =============================================================================

def fetch_sspai(limit: int = 8) -> list[dict[str, Any]]:
    # Primary: official RSS
    try:
        xml_txt = http_get("https://sspai.com/feed", timeout=10)
        items = parse_rss_items(
            xml_txt,
            category="sspai",
            source="少数派",
            source_code="SSPAI",
            limit=limit,
        )
        if items:
            return items
    except Exception:
        pass

    # Fallback: sspai JSON API
    raw = http_get(
        "https://sspai.com/api/v1/article/index/page/get?limit=12&offset=0&created_at=0",
        timeout=10,
    )
    data = json.loads(raw).get("data", [])
    results: list[dict[str, Any]] = []
    for entry in data:
        title = clean_text(entry.get("title") or "")
        summary = clean_editorial_summary(entry.get("summary") or "", title)
        if not title:
            continue
        ts = int(entry.get("released_time") or time.time())
        art_id = entry.get("id") or title
        results.append({
            "id": make_id("sspai", str(art_id)),
            "category": "sspai",
            "source": "少数派",
            "sourceCode": "SSPAI",
            "title": title,
            "summary": (summary or title)[:320],
            "publishedAt": format_time_str(ts),
            "timestamp": ts,
            "url": f"https://sspai.com/post/{art_id}",
        })
        if len(results) >= limit:
            break
    return results


# =============================================================================
# 3. 虎嗅 (huxiu)
# =============================================================================

def fetch_huxiu(limit: int = 8) -> list[dict[str, Any]]:
    xml_txt = http_get("https://www.huxiu.com/rss/0.xml", timeout=10)
    return parse_rss_items(
        xml_txt,
        category="huxiu",
        source="虎嗅",
        source_code="HUXIU",
        limit=limit,
    )


# =============================================================================
# 4. FT中文网 (ft)
# =============================================================================

def fetch_ftchinese(limit: int = 8) -> list[dict[str, Any]]:
    for url in ("https://www.ftchinese.com/rss/feed", "https://www.ftchinese.com/rss/news"):
        try:
            xml_txt = http_get(url, timeout=10)
            items = parse_rss_items(
                xml_txt,
                category="ft",
                source="FT中文网",
                source_code="FT",
                limit=limit,
            )
            if items:
                return items
        except Exception:
            continue
    return []


# =============================================================================
# Deduplication & 4-Slot Widget Formatting
# =============================================================================

def title_similarity(a: str, b: str) -> float:
    sa = set(re.findall(r"[\u4e00-\u9fa5A-Za-z0-9]", a))
    sb = set(re.findall(r"[\u4e00-\u9fa5A-Za-z0-9]", b))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / max(len(sa), len(sb))


def dedupe_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: list[dict[str, Any]] = []
    for item in items:
        if any(title_similarity(item["title"], u["title"]) >= 0.65 for u in unique):
            continue
        unique.append(item)
    return unique


def pick_best_widget_item(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    Pick the highest-signal article from a source for the 4-slot widget:
      - Prefer titles with real substance (14+ chars -> cleanly fills ~2 readable lines in Card)
      - Prefer summaries distinct from the title (>= 28 chars)
    """
    for it in items:
        t_clean = re.sub(r"[。！？.!?…\s]+$", "", it["title"])
        s_clean = re.sub(r"[。！？.!?…\s]+$", "", it["summary"])
        if len(t_clean) >= 14 and s_clean != t_clean and len(s_clean) >= 28:
            return it
    for it in items:
        t_clean = re.sub(r"[。！？.!?…\s]+$", "", it["title"])
        s_clean = re.sub(r"[。！？.!?…\s]+$", "", it["summary"])
        if s_clean != t_clean and len(s_clean) >= 20:
            return it
    return items[0] if items else None


def build_widget_payload(
    buckets: list[tuple[str, list[dict[str, Any]]]],
) -> dict[str, str]:
    """
    4-Slot Deep News Layout (1-to-1 mapped across 36氪 / 少数派 / 虎嗅 / FT中文网):
      - Card (352x288): 4 containers (height=56 / 2 lines each, uniform 18px gaps)
        -> full readable titles (~28-30 CJK chars), instantly understandable!
      - Expanded (576x288): 4 containers (height=56 / 2 lines each, uniform 20px gaps)
        -> Line 1: `• 完整标题`, Line 2: `  缩进精华摘要`
    """
    picked: list[dict[str, Any] | None] = [pick_best_widget_item(items) for _, items in buckets]

    # If any source failed, backfill from remaining sources
    all_fallback = [it for _, items in buckets for it in items]
    used_titles = {p["title"] for p in picked if p}
    for i, item in enumerate(picked):
        if item is None:
            for cand in all_fallback:
                if cand["title"] not in used_titles:
                    picked[i] = cand
                    used_titles.add(cand["title"])
                    break

    def fmt_card_two_lines(idx: int, fallback: str) -> str:
        it = picked[idx] if idx < len(picked) else None
        raw = it["title"] if it else fallback
        return clamp_utf8_bytes(fit_multiline(f"• {raw}", CARD_INNER_PX, 2))

    def fmt_exp_two_lines(idx: int, fallback: str) -> str:
        it = picked[idx] if idx < len(picked) else None
        if not it:
            return f"• {fallback}\n  暂无摘要"
        line1 = truncate_px(f"• {it['title']}", EXPANDED_INNER_PX - 8)
        line2 = "  " + truncate_px(it["summary"], EXPANDED_INNER_PX - 22)
        return clamp_utf8_bytes(f"{line1}\n{line2}")

    return {
        "card1": fmt_card_two_lines(0, "暂无36氪深度内容"),
        "card2": fmt_card_two_lines(1, "暂无少数派内容"),
        "card3": fmt_card_two_lines(2, "暂无虎嗅深度内容"),
        "card4": fmt_card_two_lines(3, "暂无FT中文网内容"),
        "exp1": fmt_exp_two_lines(0, "暂无36氪深度内容"),
        "exp2": fmt_exp_two_lines(1, "暂无少数派内容"),
        "exp3": fmt_exp_two_lines(2, "暂无虎嗅深度内容"),
        "exp4": fmt_exp_two_lines(3, "暂无FT中文网内容"),
    }


def main() -> int:
    now = datetime.now(BEIJING_TZ)
    hhmm = now.strftime("%H:%M")
    updated_at = now.strftime("%Y-%m-%d %H:%M")

    source_status: dict[str, dict[str, Any]] = {}

    def safe_run(name: str, fn) -> list[dict[str, Any]]:
        try:
            res = dedupe_items(fn())
            source_status[name] = {"ok": True, "count": len(res)}
            return res
        except Exception as exc:
            source_status[name] = {"ok": False, "count": 0, "error": str(exc)[:120]}
            return []

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        f_36kr = pool.submit(safe_run, "36kr", fetch_36kr)
        f_sspai = pool.submit(safe_run, "sspai", fetch_sspai)
        f_huxiu = pool.submit(safe_run, "huxiu", fetch_huxiu)
        f_ft = pool.submit(safe_run, "ft", fetch_ftchinese)

        kr_items = f_36kr.result()
        sspai_items = f_sspai.result()
        huxiu_items = f_huxiu.result()
        ft_items = f_ft.result()

    buckets = [
        ("36kr", kr_items),
        ("sspai", sspai_items),
        ("huxiu", huxiu_items),
        ("ft", ft_items),
    ]

    # Interleave across all 4 sources so "全部深度" stays rich and varied (max 24 items)
    all_items: list[dict[str, Any]] = []
    max_len = max((len(b[1]) for b in buckets), default=0)
    for i in range(max_len):
        for _, items in buckets:
            if i < len(items):
                all_items.append(items[i])
    all_items = dedupe_items(all_items)[:24]

    if not all_items:
        print("ERROR: All news sources failed.", file=sys.stderr)
        print(json.dumps(source_status, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    widget = build_widget_payload(buckets)

    payload = {
        "version": 2,
        "updatedAt": updated_at,
        "updatedTime": hhmm,
        "sources": source_status,
        "widget": widget,
        "items": all_items,
    }

    root = Path(__file__).resolve().parent.parent
    out_paths = [
        root / "public" / "news.json",
        root / "site" / "news.json",
        root / "src" / "fallback-news.json",
    ]
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    size_bytes = len(serialized.encode("utf-8"))
    if size_bytes > 240 * 1024:
        payload["items"] = payload["items"][:16]
        serialized = json.dumps(payload, ensure_ascii=False, indent=2)
        size_bytes = len(serialized.encode("utf-8"))

    for p in out_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(serialized + "\n", encoding="utf-8")

    print(f"Generated news.json ({size_bytes} bytes) at {updated_at}")
    print("Sources:", json.dumps(source_status, ensure_ascii=False))
    print("\n--- G2 Card Preview (352x288, 4 readable 2-line titles, 18px gaps) ---")
    for k in ("card1", "card2", "card3", "card4"):
        v = widget[k]
        print(f"  [{k}] ({len(v.encode('utf-8'))}B): {v}")
    print("\n--- G2 Expanded Preview (576x288, 4 titles + indented summaries, 20px gaps) ---")
    for k in ("exp1", "exp2", "exp3", "exp4"):
        v = widget[k]
        print(f"  [{k}] ({len(v.encode('utf-8'))}B):\n    " + v.replace("\n", "\n    "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
