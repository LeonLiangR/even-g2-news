#!/usr/bin/env python3
"""
Even G2 Custom Chinese News Fetcher (Zero Third-Party Dependencies)

Fetches high-signal Chinese news across three categories:
  - 科技 (tech): 36氪重点快讯(优先加红) + 36氪热榜
  - 金融 (finance): 财联社加红重要电报(A/B级) + 东方财富7x24加红要闻 + 华尔街见闻重要快讯
  - 体育 (sports): 虎扑NBA/体育热门高亮帖 + 懂球帝头条热门(高评论/置顶)

Outputs a single G2-ready JSON payload with:
  - `widget`: pre-formatted text fields sized for G2 Card (352x288) & Expanded (576x288)
  - `items`: 18-24 curated items with full summaries for the G2 Interactive Reader plugin
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

BEIJING_TZ = timezone(timedelta(hours=8))
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

# G2 display metrics for Widget (font size 20px, line height 28px)
# Conservative character-width estimation so text never clips awkwardly on hardware.
CARD_INNER_PX = 324      # 352px card minus 2x14px margins
EXPANDED_INNER_PX = 548  # 576px expanded minus 2x14px margins
MAX_WIDGET_LIVE_BYTES = 500  # Official limit is 512 UTF-8 bytes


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
    # Strip astral-plane emojis that can render as tofu boxes on G2 monochrome firmware
    s = re.sub(r"[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F]", "", s)
    s = s.replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def strip_leading_bracket_title(summary: str, title: str) -> str:
    """Remove duplicated 【title】 prefix common in CLS / Eastmoney / 36kr flashes."""
    s = clean_text(summary)
    t = clean_text(title)
    # Strip 【...】 prefix if it duplicates the title
    m = re.match(r"^【([^】]{4,80})】\s*", s)
    if m:
        bracket_txt = m.group(1).strip()
        if bracket_txt in t or t in bracket_txt or len(bracket_txt) >= 8:
            rest = s[m.end():].strip()
            if len(rest) >= 12:
                s = rest
    # Strip common boilerplate prefixes
    s = re.sub(r"^(36氪获悉，|财联社\d+月\d+日电，|虎扑\d+月\d+日讯\s*)", "", s).strip()
    return s


def strip_sponsor_prefix(title: str) -> str:
    """Remove commercial sponsor prefixes like '剑南春丨' from sports headlines."""
    t = clean_text(title)
    t = re.sub(r"^[\u4e00-\u9fa5A-Za-z0-9]{2,8}[丨｜|]\s*", "", t)
    t = re.sub(r"^\[流言板\]\s*", "", t)
    return t.strip()


def char_px_width(ch: str) -> float:
    """Approximate LVGL 20px font width on Even G2."""
    code = ord(ch)
    if ch == " ":
        return 6.0
    if code < 128:
        if ch in "ilI1.,:;'|![]()":
            return 7.5
        if ch in "MW@#%&":
            return 15.0
        return 11.0
    # CJK & fullwidth punctuation
    if (
        0x4E00 <= code <= 0x9FFF
        or 0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFFEF
        or 0x3400 <= code <= 0x4DBF
    ):
        return 20.5
    return 18.0


def truncate_px(text: str, max_px: float, ellipsis: str = "…") -> str:
    """Truncate a single line to fit within max_px."""
    text = clean_text(text)
    if not text:
        return ""
    total = sum(char_px_width(c) for c in text)
    if total <= max_px:
        return text
    ell_px = sum(char_px_width(c) for c in ellipsis)
    budget = max_px - ell_px
    acc = 0.0
    out: list[str] = []
    for ch in text:
        w = char_px_width(ch)
        if acc + w > budget:
            break
        out.append(ch)
        acc += w
    return "".join(out).rstrip(" ，、；：,. ") + ellipsis


def fit_multiline(text: str, max_px: float, max_lines: int) -> str:
    """Truncate text so G2 firmware's native line wrapping fits cleanly within max_lines
    without inserting hard newlines that could cause double-wrapping."""
    text = clean_text(text)
    if not text:
        return ""
    # Reserve small horizontal safety margin per line for LVGL word/CJK wrap boundaries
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
    """Ensure UTF-8 byte length never exceeds Even G2 widget live text limit."""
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


def make_id(prefix: str, seed: str) -> str:
    return f"{prefix}_{hashlib.md5(seed.encode('utf-8')).hexdigest()[:10]}"


# =============================================================================
# 1. 金融 (Finance) — 财联社加红重要电报 + 东方财富7x24焦点加红 + 华尔街见闻重要
# =============================================================================

def fetch_cls_red(limit: int = 8) -> list[dict[str, Any]]:
    """Fetch 财联社加红重要电报 (category=red, level A/B)."""
    params = {
        "appName": "CailianpressWeb",
        "category": "red",
        "last_time": str(int(time.time())),
        "os": "web",
        "refresh_type": "1",
        "rn": "25",
        "sv": "7.7.5",
    }
    qs = urllib.parse.urlencode(sorted(params.items()))
    sha1 = hashlib.sha1(qs.encode("utf-8")).hexdigest()
    sign = hashlib.md5(sha1.encode("utf-8")).hexdigest()
    url = f"https://www.cls.cn/v1/roll/get_roll_list?{qs}&sign={sign}"
    raw = http_get(url, headers={"Referer": "https://www.cls.cn/telegraph"}, timeout=10)
    data = json.loads(raw)
    roll = data.get("data", {}).get("roll_data", [])
    results: list[dict[str, Any]] = []
    for item in roll:
        if item.get("is_ad"):
            continue
        level = str(item.get("level") or "").upper()
        # Keep only red / important levels (A or B)
        if level not in ("A", "B"):
            continue
        title = clean_text(item.get("title") or "")
        brief = clean_text(item.get("brief") or item.get("content") or "")
        if not title:
            m = re.match(r"^【([^】]+)】", brief)
            if m:
                title = m.group(1).strip()
            else:
                title = brief[:36]
        summary = strip_leading_bracket_title(brief, title) or title
        ctime = item.get("ctime") or int(time.time())
        results.append({
            "id": make_id("cls", str(item.get("id") or title)),
            "category": "finance",
            "categoryLabel": "金融",
            "source": "财联社",
            "badge": "加红" if level == "A" else "重点",
            "isImportant": True,
            "score": 100 if level == "A" else 90,
            "title": title,
            "summary": summary[:260],
            "publishedAt": format_time_str(ctime),
            "timestamp": int(ctime),
            "url": item.get("shareurl") or f"https://www.cls.cn/detail/{item.get('id', '')}",
        })
        if len(results) >= limit:
            break
    return results


def fetch_eastmoney_red(limit: int = 8) -> list[dict[str, Any]]:
    """Fetch 东方财富7x24焦点加红快讯 (fastColumn=101, titleColor==3)."""
    url = (
        "https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
        "?client=web&biz=web_724&fastColumn=101&sortEnd=&pageSize=25&req_trace=1"
    )
    raw = http_get(url, timeout=10)
    data = json.loads(raw)
    fl = data.get("data", {}).get("fastNewsList", [])
    results: list[dict[str, Any]] = []
    for item in fl:
        # titleColor == 3 indicates red / focal headline
        if str(item.get("titleColor")) != "3":
            continue
        title = clean_text(item.get("title") or "")
        summary = strip_leading_bracket_title(item.get("summary") or "", title)
        if not title or len(title) < 6:
            continue
        show_time = str(item.get("showTime") or "")
        hhmm = show_time[11:16] if len(show_time) >= 16 else format_time_str(None)
        try:
            ts = int(datetime.strptime(show_time, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BEIJING_TZ).timestamp())
        except Exception:
            ts = int(time.time())
        results.append({
            "id": make_id("em", str(item.get("code") or title)),
            "category": "finance",
            "categoryLabel": "金融",
            "source": "东财要闻",
            "badge": "加红",
            "isImportant": True,
            "score": 85,
            "title": title,
            "summary": (summary or title)[:260],
            "publishedAt": hhmm,
            "timestamp": ts,
            "url": f"https://finance.eastmoney.com/a/{item.get('code', '')}.html",
        })
        if len(results) >= limit:
            break
    return results


def fetch_wscn_important(limit: int = 6) -> list[dict[str, Any]]:
    """Fetch 华尔街见闻重要快讯 (score >= 2)."""
    url = "https://api-one.wallstcn.com/apiv1/content/lives?channel=global-channel&limit=30"
    raw = http_get(url, timeout=10)
    data = json.loads(raw)
    items = data.get("data", {}).get("items", [])
    results: list[dict[str, Any]] = []
    for item in items:
        score = int(item.get("score") or 0)
        if score < 2:
            continue
        title = clean_text(item.get("title") or "")
        content = clean_text(item.get("content_text") or "")
        if not title:
            m = re.match(r"^【([^】]+)】", content)
            title = m.group(1).strip() if m else content[:36]
        summary = strip_leading_bracket_title(content, title) or title
        ts = int(item.get("display_time") or time.time())
        results.append({
            "id": make_id("wscn", str(item.get("id") or title)),
            "category": "finance",
            "categoryLabel": "金融",
            "source": "华尔街见闻",
            "badge": "重磅" if score >= 3 else "重点",
            "isImportant": True,
            "score": 88 if score >= 3 else 80,
            "title": title,
            "summary": summary[:260],
            "publishedAt": format_time_str(ts),
            "timestamp": ts,
            "url": item.get("uri") or "https://wallstreetcn.com/live/global",
        })
        if len(results) >= limit:
            break
    return results


# =============================================================================
# 2. 科技 (Tech) — 36氪快讯(优先加红) + 36氪热榜
# =============================================================================

def fetch_36kr_flashes(limit: int = 10) -> list[dict[str, Any]]:
    """Fetch 36氪快讯 from SSR window.initialState (has full summary + hasRed flag)."""
    raw = http_get("https://www.36kr.com/newsflashes", timeout=10)
    m = re.search(r"window\.initialState\s*=\s*(\{.*?\})\s*</script>", raw)
    results: list[dict[str, Any]] = []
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
            # Fallback recursive lookup for newsflashList
            nf = re.search(r'"newsflashList":\{"code":0,"data":\{"itemList":(\[.*?\])(?:,"pageCallback"|\})', m.group(1))
            if nf:
                item_list = json.loads(nf.group(1))

        for entry in item_list:
            tm = entry.get("templateMaterial") or {}
            title = clean_text(tm.get("widgetTitle") or "")
            content = strip_leading_bracket_title(tm.get("widgetContent") or "", title)
            if not title or len(title) < 6:
                continue
            has_red = bool(tm.get("hasRed"))
            pub_ms = tm.get("publishTime") or int(time.time() * 1000)
            pub_sec = int(pub_ms / 1000) if pub_ms > 1e12 else int(pub_ms)
            item_id = entry.get("itemId") or tm.get("itemId") or title
            results.append({
                "id": make_id("36kr", str(item_id)),
                "category": "tech",
                "categoryLabel": "科技",
                "source": "36氪",
                "badge": "重点" if has_red else "快讯",
                "isImportant": has_red,
                "score": 95 if has_red else 78,
                "title": title,
                "summary": (content or title)[:260],
                "publishedAt": format_time_str(pub_sec),
                "timestamp": pub_sec,
                "url": f"https://www.36kr.com/newsflashes/{item_id}",
            })

    # Prioritize hasRed (important) flashes first, then newest
    results.sort(key=lambda x: (x["isImportant"], x["timestamp"]), reverse=True)
    return results[:limit]


def fetch_36kr_hot_rank(limit: int = 5) -> list[dict[str, Any]]:
    """Fetch 36氪全站人气热榜 (sorted by statRead)."""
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
    hot_list = data.get("data", {}).get("hotRankList", [])
    results: list[dict[str, Any]] = []
    for entry in hot_list[:limit]:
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
        summary = clean_text(tm.get("summary") or "")
        if not summary:
            summary = f"36氪热门深度文章（来源：{author}，{read_label}）。{title}"
        results.append({
            "id": make_id("36krhot", str(item_id or title)),
            "category": "tech",
            "categoryLabel": "科技",
            "source": "36氪热榜",
            "badge": "热榜",
            "isImportant": reads >= 30000,
            "score": 82 if summary and not summary.startswith("36氪热门") else 72,
            "title": title,
            "summary": summary[:260],
            "publishedAt": format_time_str(pub_sec),
            "timestamp": pub_sec,
            "url": f"https://36kr.com/p/{item_id}",
        })
    return results


# =============================================================================
# 3. 体育 (Sports) — 懂球帝头条热门 + 虎扑NBA/体育热门(高亮评/热榜) + 摘要提取
# =============================================================================

def fetch_dongqiudi_article_summary(share_url: str) -> str:
    try:
        html_doc = http_get(share_url, timeout=8)
        ps = re.findall(r"<p[^>]*>([^<]{18,300})</p>", html_doc)
        cleaned = []
        for p in ps:
            t = clean_text(p)
            if not t or "下载懂球帝" in t or "客户端" in t:
                continue
            cleaned.append(t)
            if len(" ".join(cleaned)) >= 140:
                break
        return " ".join(cleaned)[:260]
    except Exception:
        return ""


def fetch_dongqiudi_top(limit: int = 5) -> list[dict[str, Any]]:
    """Fetch 懂球帝头条 (top==True or high comment count), with concurrent summary fetch."""
    raw = http_get("https://api.dongqiudi.com/app/tabs/web/1.json", timeout=10)
    data = json.loads(raw)
    articles = data.get("articles", [])
    # Filter only headlines (top) or genuinely hot discussions (>= 80 comments)
    candidates = [
        a for a in articles
        if a.get("title") and (a.get("top") or int(a.get("comments_total") or 0) >= 80)
    ]
    if not candidates:
        candidates = [a for a in articles if a.get("title")]

    # Rank by top flag + comment heat
    candidates.sort(
        key=lambda a: (bool(a.get("top")), int(a.get("comments_total") or 0)),
        reverse=True,
    )
    selected = candidates[:limit]

    # Fetch summaries concurrently
    summaries: dict[int, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {}
        for idx, art in enumerate(selected):
            desc = clean_text(art.get("description") or "")
            if len(desc) >= 20:
                summaries[idx] = desc
            elif art.get("share"):
                futs[pool.submit(fetch_dongqiudi_article_summary, art["share"])] = idx
        for fut, idx in futs.items():
            try:
                summaries[idx] = fut.result()
            except Exception:
                summaries[idx] = ""

    results: list[dict[str, Any]] = []
    now_ts = int(time.time())
    for idx, art in enumerate(selected):
        title = strip_sponsor_prefix(art.get("title") or "")
        comments = int(art.get("comments_total") or 0)
        is_top = bool(art.get("top"))
        summary = summaries.get(idx) or title
        results.append({
            "id": make_id("dqd", str(art.get("id") or title)),
            "category": "sports",
            "categoryLabel": "体育",
            "source": "懂球帝",
            "badge": "头条" if is_top else f"{comments}评",
            "isImportant": is_top or comments >= 500,
            "score": (96 if is_top else 84) + min(comments // 200, 10),
            "title": title,
            "summary": summary[:260],
            "publishedAt": format_time_str(now_ts),
            "timestamp": now_ts - idx * 60,
            "url": art.get("share") or f"https://www.dongqiudi.com/article/{art.get('id', '')}",
        })
    return results


def fetch_hupu_post_summary(url: str) -> str:
    try:
        html_doc = http_get(url, timeout=8)
        m_body = re.search(r'<div class="thread-content-detail"[^>]*>(.*?)</div>', html_doc, re.S)
        if m_body:
            txt = strip_leading_bracket_title(clean_text(m_body.group(1)), "")
            if len(txt) >= 18:
                return txt[:260]
        m_meta = re.search(r'<meta name="description" content="([^"]+)"', html_doc)
        if m_meta:
            txt = strip_leading_bracket_title(clean_text(m_meta.group(1)), "")
            if len(txt) >= 18:
                return txt[:260]
        return ""
    except Exception:
        return ""


def fetch_hupu_hot_sports(limit: int = 5) -> list[dict[str, Any]]:
    """Fetch 虎扑 NBA/体育热门高亮帖 (from bbs.hupu.com/all-nba hot ranking), with summaries."""
    html_doc = http_get("https://bbs.hupu.com/all-nba", timeout=10)
    pattern = re.compile(
        r'href="(/\d+\.html)"[^>]*>\s*<div class="right-post-item">\s*'
        r'<div class="([^"]+)">\s*([^<]+?)\s*</div>\s*'
        r'<div class="post-info"><div>([^<]*)</div>',
        re.S,
    )
    matches = pattern.findall(html_doc)

    parsed: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for path, cls_str, raw_title, info in matches:
        if path in seen_paths:
            continue
        seen_paths.add(path)
        title = strip_sponsor_prefix(raw_title)
        if not title:
            continue
        is_hot = "hot" in cls_str.split()
        lights_m = re.search(r"(\d+)\s*亮", info)
        replies_m = re.search(r"(\d+)\s*回复", info)
        lights = int(lights_m.group(1)) if lights_m else 0
        replies = int(replies_m.group(1)) if replies_m else 0
        parsed.append({
            "url": f"https://bbs.hupu.com{path}",
            "path": path,
            "title": title,
            "is_hot": is_hot,
            "lights": lights,
            "replies": replies,
            "info": clean_text(info),
        })

    # Prioritize hot-tagged + highest replies/lights
    parsed.sort(key=lambda x: (x["is_hot"], x["replies"], x["lights"]), reverse=True)
    selected = parsed[:limit]

    # Concurrently fetch summaries from post body
    summaries: dict[int, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(fetch_hupu_post_summary, item["url"]): idx for idx, item in enumerate(selected)}
        for fut, idx in futs.items():
            try:
                summaries[idx] = fut.result()
            except Exception:
                summaries[idx] = ""

    results: list[dict[str, Any]] = []
    now_ts = int(time.time())
    for idx, item in enumerate(selected):
        summary = summaries.get(idx) or f"虎扑热议（{item['info']}）：{item['title']}"
        results.append({
            "id": make_id("hupu", item["path"]),
            "category": "sports",
            "categoryLabel": "体育",
            "source": "虎扑",
            "badge": "热帖" if item["is_hot"] else (f"{item['lights']}亮" if item["lights"] else "热门"),
            "isImportant": item["is_hot"] or item["replies"] >= 200,
            "score": (94 if item["is_hot"] else 82) + min(item["replies"] // 150, 10),
            "title": item["title"],
            "summary": summary[:260],
            "publishedAt": format_time_str(now_ts),
            "timestamp": now_ts - idx * 60,
            "url": item["url"],
        })
    return results


# =============================================================================
# Deduplication & Widget Formatting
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


def build_widget_payload(
    tech_items: list[dict[str, Any]],
    finance_items: list[dict[str, Any]],
    sports_items: list[dict[str, Any]],
    _hhmm: str,
) -> dict[str, str]:
    """
    Plan B G2 Dashboard Widget layout:
      - Card (352x288): 5 single-line containers (height=28 each, uniform 26px gaps).
        Strict single-line truncation guarantees 100% identical spacing across all 5 items.
      - Expanded (576x288): 4 two-line containers (height=56 each, uniform 20px gaps).
        Line 1 = `• title` (1 full line ~25 CJK chars), Line 2 = indented 1-line summary.
    """
    def rank_informative(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        good, rest = [], []
        for it in items:
            t_clean = re.sub(r"[。！？.!?…\s]+$", "", it["title"])
            s_clean = re.sub(r"[。！？.!?…\s]+$", "", it["summary"])
            if s_clean != t_clean and len(s_clean) >= 24:
                good.append(it)
            else:
                rest.append(it)
        return good + rest

    tech_ranked = rank_informative(tech_items)
    fin_ranked = rank_informative(finance_items)
    sport_ranked = rank_informative(sports_items)

    picked: list[dict[str, Any]] = []

    def take_next(pool: list[dict[str, Any]], prefer_diff_source: str | None = None) -> None:
        used_titles = [p["title"] for p in picked]
        candidates = [
            it for it in pool
            if not any(title_similarity(it["title"], t) >= 0.6 for t in used_titles)
        ]
        if prefer_diff_source:
            diff = [it for it in candidates if it["source"] != prefer_diff_source]
            if diff:
                picked.append(diff[0])
                return
        if candidates:
            picked.append(candidates[0])

    # Balanced top 5 across 科技 / 金融 / 体育 (and both sports sources when available)
    take_next(tech_ranked)
    take_next(fin_ranked)
    take_next(sport_ranked)
    take_next(fin_ranked)
    first_sport_src = next((p["source"] for p in picked if p["category"] == "sports"), None)
    take_next(sport_ranked, prefer_diff_source=first_sport_src)
    # Fill remaining slots if any category had fewer items
    for fallback_pool in (tech_ranked, fin_ranked, sport_ranked):
        while len(picked) < 5:
            before = len(picked)
            take_next(fallback_pool)
            if len(picked) == before:
                break

    def fmt_card_single(idx: int, fallback: str) -> str:
        raw = picked[idx]["title"] if idx < len(picked) else fallback
        # Strictly fit 1 line inside 328px container (leaving 10px LVGL safety margin)
        return clamp_utf8_bytes(truncate_px(f"• {raw}", CARD_INNER_PX - 10))

    def fmt_exp_two_lines(idx: int, fallback: str) -> str:
        if idx >= len(picked):
            return f"• {fallback}\n  暂无摘要"
        it = picked[idx]
        line1 = truncate_px(f"• {it['title']}", EXPANDED_INNER_PX - 8)
        line2 = "  " + truncate_px(it["summary"], EXPANDED_INNER_PX - 22)
        return clamp_utf8_bytes(f"{line1}\n{line2}")

    return {
        "card1": fmt_card_single(0, "暂无科技热点"),
        "card2": fmt_card_single(1, "暂无重要财经快讯"),
        "card3": fmt_card_single(2, "暂无体育头条"),
        "card4": fmt_card_single(3, "暂无更多财经快讯"),
        "card5": fmt_card_single(4, "暂无更多体育热门"),
        "exp1": fmt_exp_two_lines(0, "暂无科技热点"),
        "exp2": fmt_exp_two_lines(1, "暂无重要财经快讯"),
        "exp3": fmt_exp_two_lines(2, "暂无体育头条"),
        "exp4": fmt_exp_two_lines(3, "暂无更多要闻"),
    }


def main() -> int:
    now = datetime.now(BEIJING_TZ)
    hhmm = now.strftime("%H:%M")
    updated_at = now.strftime("%Y-%m-%d %H:%M")

    source_status: dict[str, dict[str, Any]] = {}

    def safe_run(name: str, fn) -> list[dict[str, Any]]:
        try:
            res = fn()
            source_status[name] = {"ok": True, "count": len(res)}
            return res
        except Exception as exc:
            source_status[name] = {"ok": False, "count": 0, "error": str(exc)[:120]}
            return []

    # Run all source fetchers concurrently
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        f_cls = pool.submit(safe_run, "cls_red", fetch_cls_red)
        f_em = pool.submit(safe_run, "eastmoney_red", fetch_eastmoney_red)
        f_wscn = pool.submit(safe_run, "wscn_important", fetch_wscn_important)
        f_36kr = pool.submit(safe_run, "36kr_flashes", fetch_36kr_flashes)
        f_36kr_hot = pool.submit(safe_run, "36kr_hot", fetch_36kr_hot_rank)
        f_dqd = pool.submit(safe_run, "dongqiudi_top", fetch_dongqiudi_top)
        f_hupu = pool.submit(safe_run, "hupu_hot", fetch_hupu_hot_sports)

        cls_items = f_cls.result()
        em_items = f_em.result()
        wscn_items = f_wscn.result()
        kr_flashes = f_36kr.result()
        kr_hot = f_36kr_hot.result()
        dqd_items = f_dqd.result()
        hupu_items = f_hupu.result()

    # Combine & rank per category
    # Finance: CLS red first, then Eastmoney red & Wallstreetcn important as fallback/supplement
    finance_items = dedupe_items(cls_items + em_items + wscn_items)[:8]

    # Tech: 36kr flashes (which have genuine rich summaries + hasRed priority) first, plus hot rank
    tech_items = dedupe_items(kr_flashes + kr_hot)[:8]

    # Sports: interleave Dongqiudi headlines + Hupu hot posts so both appear in top slots
    sports_merged: list[dict[str, Any]] = []
    for i in range(max(len(dqd_items), len(hupu_items))):
        if i < len(hupu_items):
            sports_merged.append(hupu_items[i])
        if i < len(dqd_items):
            sports_merged.append(dqd_items[i])
    sports_items = dedupe_items(sports_merged)[:8]

    # Build interleaved "all" list for interactive reader (max 24 items)
    all_items: list[dict[str, Any]] = []
    for i in range(max(len(tech_items), len(finance_items), len(sports_items))):
        if i < len(finance_items):
            all_items.append(finance_items[i])
        if i < len(tech_items):
            all_items.append(tech_items[i])
        if i < len(sports_items):
            all_items.append(sports_items[i])
    all_items = dedupe_items(all_items)[:24]

    if not all_items:
        print("ERROR: All news sources failed; preserving existing output.", file=sys.stderr)
        print(json.dumps(source_status, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    widget = build_widget_payload(tech_items, finance_items, sports_items, hhmm)

    payload = {
        "version": 1,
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
        # Safety cap well below Even Hub's 256 KB widget response limit
        payload["items"] = payload["items"][:15]
        serialized = json.dumps(payload, ensure_ascii=False, indent=2)
        size_bytes = len(serialized.encode("utf-8"))

    for p in out_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(serialized + "\n", encoding="utf-8")

    print(f"Generated news.json ({size_bytes} bytes) at {updated_at}")
    print("Sources:", json.dumps(source_status, ensure_ascii=False))
    print("\n--- G2 Card Preview (352x288, 5 single-line titles, 26px uniform gaps) ---")
    for k in ("card1", "card2", "card3", "card4", "card5"):
        v = widget[k]
        print(f"  [{k}] ({len(v.encode('utf-8'))}B): {v}")
    print("\n--- G2 Expanded Preview (576x288, 4 items: title + 1-line summary, 20px gaps) ---")
    for k in ("exp1", "exp2", "exp3", "exp4"):
        v = widget[k]
        print(f"  [{k}] ({len(v.encode('utf-8'))}B):\n    " + v.replace("\n", "\n    "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
