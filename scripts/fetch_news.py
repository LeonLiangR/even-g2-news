#!/usr/bin/env python3
"""
Even G2 Curated Chinese Deep-News Fetcher + Free AI Editorial Rewriter

7 high-signal Chinese editorial outlets:
  - 36氪 (36kr)
  - 少数派 (sspai)
  - 虎嗅 (huxiu)
  - FT中文网 (ft)
  - 澎湃新闻 (thepaper)
  - 极客公园 (geekpark)
  - 机核 (gcores)

Supports zero-cost AI rewriting (both titles & full-article summaries) via any of:
  - GEMINI_API_KEY     (Google AI Studio free tier — gemini-flash-latest, no credit card)
  - ZHIPU_API_KEY      (智谱 BigModel 永久免费 glm-4.7-flash / glm-4-flash, no credit card)
  - OPENROUTER_API_KEY (OpenRouter :free models)
  - GROQ_API_KEY       (Groq free tier)
  - AI_API_KEY         (auto-detects Gemini/Zhipu/OpenRouter/Groq, or custom AI_BASE_URL + AI_MODEL)

Features:
  - Reuses cached AI results from live `news.json` so already-processed articles cost 0 API calls
  - Batches new articles into minimal requests with rate-limit backoff
  - Rewrites each article into:
      1. `title`: crisp, clickbait-free Chinese headline (15-25 chars) ideal for G2 Card & List
      2. `oneLiner`: punchy single-line core takeaway (20-26 chars) for G2 Expanded view
      3. `summary`: concise full-article executive summary (105-145 chars) fitting 1 G2 detail screen
  - Gracefully falls back to full-body sentence-clipped editorial prose if no AI key is configured.
"""

from __future__ import annotations

import concurrent.futures
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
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
CARD_INNER_PX = 326      # 352px card (x=8, w=336) minus 10px per-line wrap cushion
EXPANDED_INNER_PX = 544  # 576px expanded (x=10, w=556) minus 12px per-line wrap cushion
MAX_WIDGET_LIVE_BYTES = 500
MAX_RAW_BODY_FOR_AI = 1500  # Rich article body excerpt for full-article AI synthesis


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
    url: str, payload: dict[str, Any], headers: dict[str, str] | None = None, timeout: int = 30
) -> str:
    req_headers = {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
    }
    if headers:
        req_headers.update(headers)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def clean_text(text: str) -> str:
    if not text:
        return ""
    s = html.unescape(text)
    s = re.sub(r"<[^>]+>", " ", s)
    # Strip emojis that can render as tofu boxes on monochrome G2 firmware
    s = re.sub(r"[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F]", "", s)
    s = s.replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def clean_editorial_summary(summary: str, title: str) -> str:
    """Strip common Chinese media / podcast boilerplate so summaries start with substance."""
    s = clean_text(summary)
    t = clean_text(title)

    m = re.match(r"^【([^】]{4,80})】\s*", s)
    if m:
        bracket_txt = m.group(1).strip()
        if bracket_txt in t or t in bracket_txt or len(bracket_txt) >= 8:
            rest = s[m.end():].strip()
            if len(rest) >= 12:
                s = rest

    boilerplate_patterns = [
        r"^本文来自微信公众号[：:]\s*[^，。,\s]{1,30}(?:\s*（[^）]{1,30}）)?[，,\s]*",
        r"^作者[：:]\s*[^，。,\s]{1,24}[，,\s]*",
        r"^文\s*/\s*[^，。,\s]{1,20}[，,\s]*",
        r"^编辑[：:]\s*[^，。,\s]{1,24}[，,\s]*",
        r"^出品[：:]\s*[^，。,\s]{1,24}[，,\s]*",
        r"^来源[：:]\s*[^，。,\s]{1,24}[，,\s]*",
        r"^(?:题图|头图|图片|封面)(?:来自|来源)[：:]\s*(?:[^\s，。]{1,20}\s+)?[^\s，。]{1,20}\s+",
        r"^原文标题[：:]\s*《[^》]{1,60}》[，。,\s]*",
        r"^嘉宾[：:]\s*[^，。,\s]{1,30}(?:[、,，/]\s*[^，。,\s]{1,20})*\s*",
        r"^主播[：:]\s*[^，。,\s]{1,30}(?:[、,，/]\s*[^，。,\s]{1,20})*\s*",
        r"^(?:封面|剪辑|后期|封面/剪辑/后期|剪辑/后期)[：:]\s*[^\s]{1,24}\s*",
        r"^36氪获悉[，,：:]\s*",
    ]
    for _ in range(6):
        changed = False
        for pat in boilerplate_patterns:
            ns = re.sub(pat, "", s).strip()
            if ns != s:
                s = ns
                changed = True
        if not changed:
            break

    s = re.sub(r"\s*(查看全文|阅读全文|点击查看原文|点击阅读原文)\s*>?$", "", s).strip()
    return s


def smart_sentence_clip(text: str, target_min: int = 95, target_max: int = 158) -> str:
    """Fallback clipper ending cleanly on a complete sentence boundary."""
    s = clean_text(text)
    if len(s) <= target_max:
        return s

    window = s[:target_max]
    best_end = -1
    for m in re.finditer(r"[。！？!?](?:[”」』）\)])?", window):
        if m.end() >= target_min:
            best_end = m.end()
    if best_end != -1:
        return window[:best_end].strip()

    ext_window = s[: target_max + 24]
    m_next = re.search(r"[。！？!?](?:[”」』）\)])?", ext_window[target_min:])
    if m_next:
        return ext_window[: target_min + m_next.end()].strip()

    best_clause = -1
    for m in re.finditer(r"[，；：,;]", window):
        if m.end() >= target_min:
            best_clause = m.start()
    if best_clause != -1:
        return window[:best_clause].strip() + "…"

    return window.rstrip(" ，、；：,.") + "…"


def char_px_width(ch: str) -> float:
    code = ord(ch)
    if ch == " ":
        return 6.0
    if ch in "•·":
        return 12.0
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


def count_wrapped_lines(text: str, line_px: float) -> int:
    """Simulate G2 firmware line wrapping (CJK breaks anywhere; ASCII runs stay atomic)."""
    if not text:
        return 1
    tokens = re.findall(r"[A-Za-z0-9._/%+-]+|.", text)
    lines = 1
    cur = 0.0
    for tok in tokens:
        w = sum(char_px_width(c) for c in tok)
        if cur > 0 and cur + w > line_px:
            lines += 1
            cur = w
        else:
            cur += w
    return lines


def fit_multiline(text: str, max_px: float, max_lines: int) -> str:
    text = clean_text(text)
    if not text:
        return ""
    if count_wrapped_lines(text, max_px) <= max_lines:
        return text

    # Binary search longest prefix that fits max_lines WITHOUT ellipsis
    lo, hi = 1, len(text)
    max_fit = 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if count_wrapped_lines(text[:mid], max_px) <= max_lines:
            max_fit = mid
            lo = mid + 1
        else:
            hi = mid - 1

    # Prefer ending cleanly at a sentence/clause boundary in the last 38% (no ugly mid-word …)
    window = text[:max_fit]
    min_keep = int(max_fit * 0.62)
    for pat in (r"[。！？!?]", r"[，；：,;]"):
        matches = list(re.finditer(pat, window))
        for m in reversed(matches):
            if m.start() >= min_keep:
                trimmed = window[: m.start()].rstrip(" ，、；：,.。！!？? ")
                if trimmed and count_wrapped_lines(trimmed, max_px) <= max_lines:
                    return trimmed

    # Fallback: clean ellipsis cut if no natural clause boundary exists
    ell = "…"
    lo, hi = 1, max_fit
    best = text[:1] + ell
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = text[:mid].rstrip(" ，、；：,.。！!？? ") + ell
        if count_wrapped_lines(cand, max_px) <= max_lines:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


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
    limit: int = 6,
) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text.strip().lstrip("\ufeff"))
    nodes = root.findall(".//item")
    results: list[dict[str, Any]] = []
    for node in nodes:
        title = clean_text(node.findtext("title") or "")
        if not title or len(title) < 6:
            continue
        desc_raw = node.findtext("description") or ""
        raw_clean = clean_editorial_summary(desc_raw, title)
        if len(raw_clean) < 12:
            raw_clean = title
        link = clean_text(node.findtext("link") or "")
        ts = parse_rss_pubdate(node.findtext("pubDate"))
        results.append({
            "id": make_id(category, link or title),
            "category": category,
            "source": source,
            "sourceCode": source_code,
            "title": title,
            "originalTitle": title,
            "summary": smart_sentence_clip(raw_clean),
            "oneLiner": truncate_px(raw_clean, EXPANDED_INNER_PX - 22),
            "aiSummarized": False,
            "publishedAt": format_time_str(ts),
            "timestamp": ts,
            "url": link,
            "_raw_body": raw_clean[:MAX_RAW_BODY_FOR_AI],
        })
        if len(results) >= limit:
            break
    return results


# =============================================================================
# 1. 36氪深度文章 (36kr — editorial articles, NOT stock-filing newsflashes)
# =============================================================================

def fetch_36kr(limit: int = 6) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    try:
        raw = http_get("https://www.36kr.com/information/web_news/latest", timeout=10)
        m = re.search(r"window\.initialState\s*=\s*(\{.*?\})\s*</script>", raw)
        if m:
            state = json.loads(m.group(1))
            item_list = (
                state.get("information", {})
                .get("informationList", {})
                .get("itemList", [])
            )
            for entry in item_list:
                route = str(entry.get("route") or "")
                if entry.get("itemType") != 10 or (route and not route.startswith("detail_article")):
                    continue
                tm = entry.get("templateMaterial") or {}
                title = clean_text(tm.get("widgetTitle") or "")
                teaser = clean_editorial_summary(tm.get("summary") or "", title)
                if not title or len(title) < 8:
                    continue
                pub_ms = tm.get("publishTime") or int(time.time() * 1000)
                pub_sec = int(pub_ms / 1000) if pub_ms > 1e12 else int(pub_ms)
                item_id = entry.get("itemId") or tm.get("itemId") or title
                nav = clean_text(tm.get("navName") or "")
                theme = clean_text(tm.get("themeName") or "")
                author = clean_text(tm.get("authorName") or "")
                meta_bits = [b for b in (nav, theme, author) if b]
                raw_body = teaser if len(teaser) >= 12 else title
                if teaser and teaser != title and title not in teaser:
                    raw_body = f"{title}。{teaser}"
                if meta_bits:
                    raw_body = f"{raw_body}（{' / '.join(meta_bits)}）"
                results.append({
                    "id": make_id("36kr", str(item_id)),
                    "category": "36kr",
                    "source": "36氪",
                    "sourceCode": "36KR",
                    "title": title,
                    "originalTitle": title,
                    "summary": smart_sentence_clip(raw_body),
                    "oneLiner": truncate_px(teaser or title, EXPANDED_INNER_PX - 22),
                    "aiSummarized": False,
                    "publishedAt": format_time_str(pub_sec),
                    "timestamp": pub_sec,
                    "url": f"https://www.36kr.com/p/{item_id}",
                    "_raw_body": raw_body[:MAX_RAW_BODY_FOR_AI],
                    "_has_teaser": 1 if len(teaser) >= 12 else 0,
                })
    except Exception:
        pass

    results.sort(key=lambda x: (x.get("_has_teaser", 0), x["timestamp"]), reverse=True)
    for r in results:
        r.pop("_has_teaser", None)
    return results[:limit]


# =============================================================================
# 2. 少数派 (sspai)
# =============================================================================

def fetch_sspai_body(art_id: str) -> str:
    try:
        raw = http_get(
            f"https://sspai.com/api/v1/article/info/get?id={art_id}&view=second",
            timeout=8,
        )
        body = json.loads(raw).get("data", {}).get("body") or ""
        return clean_editorial_summary(body, "")
    except Exception:
        return ""


def fetch_sspai(limit: int = 6) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    try:
        xml_txt = http_get("https://sspai.com/feed", timeout=10)
        items = parse_rss_items(
            xml_txt,
            category="sspai",
            source="少数派",
            source_code="SSPAI",
            limit=limit,
        )
    except Exception:
        pass

    if not items:
        raw = http_get(
            "https://sspai.com/api/v1/article/index/page/get?limit=10&offset=0&created_at=0",
            timeout=10,
        )
        data = json.loads(raw).get("data", [])
        for entry in data:
            title = clean_text(entry.get("title") or "")
            raw_clean = clean_editorial_summary(entry.get("summary") or "", title) or title
            if not title:
                continue
            ts = int(entry.get("released_time") or time.time())
            art_id = str(entry.get("id") or "")
            items.append({
                "id": make_id("sspai", art_id or title),
                "category": "sspai",
                "source": "少数派",
                "sourceCode": "SSPAI",
                "title": title,
                "originalTitle": title,
                "summary": smart_sentence_clip(raw_clean),
                "oneLiner": truncate_px(raw_clean, EXPANDED_INNER_PX - 22),
                "aiSummarized": False,
                "publishedAt": format_time_str(ts),
                "timestamp": ts,
                "url": f"https://sspai.com/post/{art_id}",
                "_raw_body": raw_clean[:MAX_RAW_BODY_FOR_AI],
            })
            if len(items) >= limit:
                break

    # Fetch full article body for AI summarization & rich fallback
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {}
        for idx, it in enumerate(items):
            m = re.search(r"/post/(\d+)", it["url"])
            if m:
                futs[pool.submit(fetch_sspai_body, m.group(1))] = idx
        for fut, idx in futs.items():
            try:
                body = fut.result()
                if len(body) > len(items[idx]["_raw_body"]):
                    items[idx]["_raw_body"] = body[:MAX_RAW_BODY_FOR_AI]
                    items[idx]["summary"] = smart_sentence_clip(body)
                    items[idx]["oneLiner"] = truncate_px(body, EXPANDED_INNER_PX - 22)
            except Exception:
                pass

    return items


# =============================================================================
# 3. 虎嗅 (huxiu)
# =============================================================================

def fetch_huxiu(limit: int = 6) -> list[dict[str, Any]]:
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

def fetch_ftchinese(limit: int = 6) -> list[dict[str, Any]]:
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
# 5. 澎湃新闻 (thepaper)
# =============================================================================

def fetch_thepaper_detail_body(cont_id: str) -> str:
    try:
        html_doc = http_get(f"https://www.thepaper.cn/newsDetail_forward_{cont_id}", timeout=8)
        m_next = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html_doc, re.S)
        if m_next:
            nd = json.loads(m_next.group(1))
            cd = (
                nd.get("props", {})
                .get("pageProps", {})
                .get("detailData", {})
                .get("contentDetail", {})
            )
            body = clean_editorial_summary(cd.get("content") or cd.get("summary") or "", "")
            if len(body) >= 24:
                return body
        m = re.search(r'<meta name="description" content="([^"]+)"', html_doc)
        if m:
            txt = clean_editorial_summary(m.group(1), "")
            if len(txt) >= 16:
                return txt
        return ""
    except Exception:
        return ""


def fetch_thepaper(limit: int = 6) -> list[dict[str, Any]]:
    raw = http_get("https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar", timeout=10)
    data = json.loads(raw)
    hot_news = data.get("data", {}).get("hotNews", [])
    selected = [x for x in hot_news if x.get("name") and x.get("contId")][:limit]

    bodies: dict[int, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {
            pool.submit(fetch_thepaper_detail_body, str(entry["contId"])): idx
            for idx, entry in enumerate(selected)
        }
        for fut, idx in futs.items():
            try:
                bodies[idx] = fut.result()
            except Exception:
                bodies[idx] = ""

    results: list[dict[str, Any]] = []
    now_ts = int(time.time())
    for idx, entry in enumerate(selected):
        title = clean_text(entry.get("name") or "")
        cont_id = str(entry.get("contId"))
        pub_long = entry.get("pubTimeLong")
        ts = int(pub_long / 1000) if isinstance(pub_long, (int, float)) and pub_long > 1e12 else (now_ts - idx * 60)
        raw_body = bodies.get(idx) or title
        results.append({
            "id": make_id("thepaper", cont_id),
            "category": "thepaper",
            "source": "澎湃新闻",
            "sourceCode": "PAPER",
            "title": title,
            "originalTitle": title,
            "summary": smart_sentence_clip(raw_body),
            "oneLiner": truncate_px(raw_body, EXPANDED_INNER_PX - 22),
            "aiSummarized": False,
            "publishedAt": format_time_str(ts),
            "timestamp": ts,
            "url": f"https://www.thepaper.cn/newsDetail_forward_{cont_id}",
            "_raw_body": raw_body[:MAX_RAW_BODY_FOR_AI],
        })
    return results


# =============================================================================
# 6. 极客公园 (geekpark)
# =============================================================================

def fetch_geekpark_body(post_id: str) -> str:
    try:
        raw = http_get(f"https://mainssl.geekpark.net/api/v1/posts/{post_id}", timeout=8)
        content = json.loads(raw).get("post", {}).get("content") or ""
        return clean_editorial_summary(content, "")
    except Exception:
        return ""


def fetch_geekpark(limit: int = 6) -> list[dict[str, Any]]:
    raw = http_get("https://mainssl.geekpark.net/api/v2", timeout=10)
    data = json.loads(raw)
    posts = data.get("homepage_posts", [])
    results: list[dict[str, Any]] = []
    for entry in posts:
        post = entry.get("post") or {}
        title = clean_text(post.get("title") or "")
        if not title or len(title) < 6:
            continue
        abstract = clean_editorial_summary(post.get("abstract") or "", title)
        post_id = str(post.get("id") or "")
        ts = int(post.get("published_timestamp") or time.time())
        raw_body = abstract or title
        results.append({
            "id": make_id("geekpark", post_id or title),
            "category": "geekpark",
            "source": "极客公园",
            "sourceCode": "GEEK",
            "title": title,
            "originalTitle": title,
            "summary": smart_sentence_clip(raw_body),
            "oneLiner": truncate_px(raw_body, EXPANDED_INNER_PX - 22),
            "aiSummarized": False,
            "publishedAt": format_time_str(ts),
            "timestamp": ts,
            "url": f"https://www.geekpark.net/news/{post_id}",
            "_raw_body": raw_body[:MAX_RAW_BODY_FOR_AI],
            "_post_id": post_id,
        })
        if len(results) >= limit:
            break

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {
            pool.submit(fetch_geekpark_body, it["_post_id"]): idx
            for idx, it in enumerate(results)
            if it.get("_post_id")
        }
        for fut, idx in futs.items():
            try:
                body = fut.result()
                if len(body) > len(results[idx]["_raw_body"]):
                    results[idx]["_raw_body"] = body[:MAX_RAW_BODY_FOR_AI]
                    results[idx]["summary"] = smart_sentence_clip(body)
                    results[idx]["oneLiner"] = truncate_px(body, EXPANDED_INNER_PX - 22)
            except Exception:
                pass

    for r in results:
        r.pop("_post_id", None)
    return results


# =============================================================================
# 7. 机核 (gcores)
# =============================================================================

def fetch_gcores(limit: int = 6) -> list[dict[str, Any]]:
    xml_txt = http_get("https://www.gcores.com/rss", timeout=10)
    return parse_rss_items(
        xml_txt,
        category="gcores",
        source="机核",
        source_code="GCORES",
        limit=limit,
    )


# =============================================================================
# AI Editorial Rewriting (Free Multi-Provider + Live Incremental Cache)
# =============================================================================

def detect_ai_providers() -> list[dict[str, Any]]:
    """Build an ordered AI provider fallback chain from GitHub Actions Secrets / env vars.
    Always tries free providers (Gemini, Zhipu) first, then falls back to DeepSeek / others."""
    custom_model = os.environ.get("AI_MODEL", "").strip()
    custom_base = os.environ.get("AI_BASE_URL", "").strip()
    generic_key = os.environ.get("AI_API_KEY", "").strip()

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    zhipu_key = os.environ.get("ZHIPU_API_KEY", "").strip()
    deepseek_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    openrouter_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()

    if not gemini_key and generic_key.startswith("AIza"):
        gemini_key = generic_key
    elif not openrouter_key and generic_key.startswith("sk-or-"):
        openrouter_key = generic_key
    elif not groq_key and generic_key.startswith("gsk_"):
        groq_key = generic_key
    elif (
        not zhipu_key
        and not custom_base
        and re.match(r"^[A-Za-z0-9]{16,}\.[A-Za-z0-9_-]{8,}$", generic_key)
    ):
        zhipu_key = generic_key

    chain: list[dict[str, Any]] = []

    if gemini_key:
        chain.append({
            "kind": "gemini",
            "name": "gemini",
            "key": gemini_key,
            "models": [
                "gemini-flash-latest",
                "gemini-flash-lite-latest",
                "gemini-3.5-flash-lite",
            ],
            "batch_size": 9,
            "delay_sec": 3.0,
        })

    if zhipu_key:
        chain.append({
            "kind": "openai",
            "name": "zhipu",
            "key": zhipu_key,
            "endpoint": "https://open.bigmodel.cn/api/paas/v4/chat/completions",
            "models": [
                "glm-4.7-flash",
                "glm-4.5-flash",
                "glm-4-flash",
            ],
            "batch_size": 6,
            "delay_sec": 1.6,
        })

    if deepseek_key:
        chain.append({
            "kind": "openai",
            "name": "deepseek",
            "key": deepseek_key,
            "endpoint": "https://api.deepseek.com/chat/completions",
            "models": ["deepseek-chat", "deepseek-flash"],
            "batch_size": 9,
            "delay_sec": 1.0,
        })

    if openrouter_key:
        chain.append({
            "kind": "openai",
            "name": "openrouter",
            "key": openrouter_key,
            "endpoint": "https://openrouter.ai/api/v1/chat/completions",
            "models": ["openrouter/free"],
            "batch_size": 6,
            "delay_sec": 2.5,
        })

    if groq_key:
        chain.append({
            "kind": "openai",
            "name": "groq",
            "key": groq_key,
            "endpoint": "https://api.groq.com/openai/v1/chat/completions",
            "models": [
                "llama-3.3-70b-versatile",
                "qwen/qwen3-32b",
            ],
            "batch_size": 6,
            "delay_sec": 2.5,
        })

    if generic_key and custom_base:
        ep = custom_base.rstrip("/")
        if not ep.endswith("/chat/completions"):
            ep = f"{ep}/chat/completions"
        chain.append({
            "kind": "openai",
            "name": "custom",
            "key": generic_key,
            "endpoint": ep,
            "models": [custom_model or "gpt-4o-mini"],
            "batch_size": 6,
            "delay_sec": 1.5,
        })

    if custom_model and len(chain) == 1 and chain[0]["name"] != "custom":
        chain[0]["models"] = [custom_model]

    forced = os.environ.get("FORCE_AI_PROVIDER", "").strip().lower()
    if forced and forced != "auto":
        matched = [p for p in chain if p["name"] == forced]
        if matched:
            chain = matched + [p for p in chain if p["name"] != forced]

    return chain


def load_ai_cache(root: Path) -> dict[str, dict[str, str]]:
    """Load previously AI-summarized articles from live Pages URL or local news.json."""
    if os.environ.get("FORCE_AI_REFRESH", "").strip().lower() in ("1", "true", "yes"):
        return {}
    cache: dict[str, dict[str, str]] = {}
    sources: list[tuple[str, str]] = []
    live_url = os.environ.get("EXISTING_FEED_URL", "").strip()
    if live_url:
        sources.append(("url", live_url))
    local_p = root / "public" / "news.json"
    if local_p.exists():
        sources.append(("file", str(local_p)))

    for kind, loc in sources:
        try:
            raw = http_get(f"{loc}?t={int(time.time())}", timeout=6) if kind == "url" else Path(loc).read_text(encoding="utf-8")
            data = json.loads(raw)
            if int(data.get("version") or 0) < 8:
                continue
            for it in data.get("items", []):
                if (
                    it.get("aiSummarized")
                    and it.get("id")
                    and it.get("cardBrief")
                    and it.get("expandedBrief")
                    and it.get("title")
                    and it.get("summary")
                ):
                    cache[it["id"]] = {
                        "cardBrief": it["cardBrief"],
                        "expandedBrief": it["expandedBrief"],
                        "title": it["title"],
                        "summary": it["summary"],
                    }
            if cache:
                break
        except Exception:
            continue
    return cache


AI_SYSTEM_PROMPT = """你是一位服务于智能眼镜（Even G2 单色微显屏）的资深中文深度新闻主编。
请阅读每篇输入文章的原标题和正文节选，严格用简体中文输出高质量改写结果，只返回合法 JSON 对象：
{"items": [{"id": "原样返回id", "cardBrief": "...", "expandedBrief": "...", "title": "...", "summary": "..."}]}

写作要求（必须严格遵守）：
1. cardBrief（看板首页 2 行核心快讯摘要，严格 22–26 个汉字，严禁超过 27 字）：
   - 用于眼镜首页 336px × 2 行窄框，**不要写成空洞短标题**，而是写成一条直接能看懂核心事实的 2 行微快讯；
   - 必须包含「具体主体 + 核心动作 + 关键数字/时间/结果」，数字尽量用阿拉伯数字（如「5000万」而不是「五千万」）节省宽度、拉满信息量；
   - 优秀示范（24–26字，两行完整不截断）：「国资委推进央企稳市，累计增持回购超700亿并纳入考核」「OpenAI推企业模型GPT-Ada，可自研芯片省72%开销」「AI芯片热潮下巨头砸535亿抢购ASML的DUV光刻机」；
   - **严禁在开头加圆点•、短横线或序号**（系统会自动加），不加来源前缀，不要换行，结尾不加句号和省略号。
2. expandedBrief（看板点开后 2 行深度正文摘要，严格 40–46 个汉字，严禁超过 48 字）：
   - 用于点开后的 556px × 2 行宽屏框，比 cardBrief **信息更充实、更有来龙去脉**；
   - 在首页核心事实基础上，补充更多「具体数据细节 + 原因背景 + 行业影响或后续动向」，阿拉伯数字优先，写成一段自然流畅、刚好顶满两行且绝不超行的精华摘要；
   - 优秀示范：「国资委推进央企常态化稳市，2024年以来累计增持超400亿、回购近300亿，下一步用足专项贷并落实容错免责」；
   - **严禁在开头加圆点•、短横线或序号**，不要换行、不要加来源前缀、不要用省略号，结尾收在完整句意（不加末尾句号）。
3. title（插件列表标题，15–24 个汉字）：
   - 用于插件阅读器列表与详情页标题；彻底去除标题党、播客期号（如 Vol.151）、栏目名（如 App+1 |）；
   - 平实凝练直击核心事件，不加任何来源前缀，结尾不加句号。
4. summary（插件详情一屏深度摘要，105–145 个汉字）：
   - 跳过文章开头寒暄与铺垫，提炼整篇报道的「核心事件/观点 + 关键事实与数据 + 背后的趋势或意义」；
   - 若输入正文较短，仅围绕原文已有信息精炼改写与梳理，绝不凭空编造原文没有的数据（此时字数可自然略短于 105 字）；
   - 必须以完整中文句号收尾，不要用列表符号或换行，不使用任何 Emoji。"""


def parse_ai_json_items(content: str) -> dict[str, dict[str, str]]:
    """Robustly parse JSON items returned by any LLM provider."""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
    if not cleaned:
        return {}
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        s_idx = cleaned.find("{")
        e_idx = cleaned.rfind("}")
        if s_idx != -1 and e_idx > s_idx:
            parsed = json.loads(cleaned[s_idx : e_idx + 1])
        else:
            raise

    entries = parsed if isinstance(parsed, list) else parsed.get("items", [])
    out: dict[str, dict[str, str]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        eid = str(entry.get("id") or "").strip()
        t = clean_text(str(entry.get("title") or "")).rstrip("。.!?！？ ")
        t = re.sub(r"^(?:[•·\-–—\*●▪]+\s*)+", "", t)
        t = re.sub(r"^(?:【[^】]{1,10}】|\[[^\]]{1,10}\])\s*", "", t).strip()
        cb = clean_text(str(entry.get("cardBrief") or "")).rstrip("。.!?！？… ")
        cb = re.sub(r"^(?:[•·\-–—\*●▪]+\s*)+", "", cb)
        cb = re.sub(r"^(?:【[^】]{1,10}】|\[[^\]]{1,10}\])\s*", "", cb).strip()
        eb = clean_text(str(entry.get("expandedBrief") or "")).rstrip("。.!?！？… ")
        eb = re.sub(r"^(?:[•·\-–—\*●▪]+\s*)+", "", eb)
        eb = re.sub(r"^(?:【[^】]{1,10}】|\[[^\]]{1,10}\])\s*", "", eb).strip()
        sm = clean_text(str(entry.get("summary") or ""))
        if len(sm) > 185:
            sm = smart_sentence_clip(sm, 100, 170)
        if len(cb) < 12:
            cb = fit_multiline(sm or t, CARD_INNER_PX - 20, 2).rstrip("…")
        if len(eb) < 20:
            eb = fit_multiline(sm or cb, EXPANDED_INNER_PX - 20, 2).rstrip("…")
        if eid and len(t) >= 6 and len(sm) >= 35:
            out[eid] = {
                "cardBrief": cb,
                "expandedBrief": eb,
                "title": t,
                "summary": sm,
            }
    return out


def build_batch_user_msg(batch: list[dict[str, Any]]) -> str:
    user_payload = [
        {
            "id": it["id"],
            "source": it["source"],
            "originalTitle": it["originalTitle"],
            "content": it.get("_raw_body", it["summary"])[:MAX_RAW_BODY_FOR_AI],
        }
        for it in batch
    ]
    return "请改写并提炼以下文章，只返回 JSON 对象：\n" + json.dumps(user_payload, ensure_ascii=False)


def call_gemini_batch(
    provider: dict[str, Any], batch: list[dict[str, Any]], preferred_model: str | None
) -> tuple[dict[str, dict[str, str]], str | None, bool]:
    user_msg = build_batch_user_msg(batch)
    models = [preferred_model] + [m for m in provider["models"] if m != preferred_model] if preferred_model else provider["models"]
    headers = {
        "User-Agent": "even-g2-news/1.0",
        "Content-Type": "application/json",
        "x-goog-api-key": provider["key"],
    }
    base_gen_cfg: dict[str, Any] = {
        "temperature": 0.2,
        "maxOutputTokens": 6144,
        "responseMimeType": "application/json",
    }

    errs: list[str] = []
    for model_name in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        use_minimal_thinking = True
        for attempt in range(3):
            gen_cfg = dict(base_gen_cfg)
            if use_minimal_thinking:
                gen_cfg["thinkingConfig"] = {"thinkingLevel": "minimal"}
            body = {
                "systemInstruction": {"parts": [{"text": AI_SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": user_msg}]}],
                "generationConfig": gen_cfg,
            }
            data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
            try:
                req = urllib.request.Request(url, data=data_bytes, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=35) as resp:
                    raw = resp.read().decode("utf-8", errors="ignore")
                parsed_resp = json.loads(raw)
                parts = (
                    (parsed_resp.get("candidates") or [{}])[0]
                    .get("content", {})
                    .get("parts", [])
                )
                text_parts = [p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")]
                content = "\n".join(text_parts).strip()
                out = parse_ai_json_items(content)
                if out:
                    return out, model_name, False
                errs.append(f"{model_name}: parsed 0 items ({content[:120]})")
                break
            except urllib.error.HTTPError as e:
                err_body = ""
                try:
                    err_body = e.read().decode("utf-8", errors="ignore")[:220]
                except Exception:
                    pass
                if e.code == 400 and use_minimal_thinking and attempt == 0 and "thinking" in err_body.lower():
                    use_minimal_thinking = False
                    continue
                if e.code in (500, 502, 503, 504) and attempt < 2:
                    time.sleep(3 * (attempt + 1))
                    continue
                if e.code == 429 and attempt == 0 and "lite" in model_name:
                    time.sleep(5)
                    continue
                errs.append(f"{model_name} HTTP {e.code}: {err_body}")
                if e.code in (401, 403):
                    print(f"[AI/gemini] auth error: {' | '.join(errs)}", file=sys.stderr)
                    return {}, None, True
                break
            except Exception as e:
                if attempt == 0:
                    time.sleep(2)
                    continue
                errs.append(f"{model_name}: {type(e).__name__}: {e}")
                break

    print(f"[AI/gemini] batch skipped ({' | '.join(errs)})", file=sys.stderr)
    return {}, preferred_model, False


def call_openai_compat_batch(
    provider: dict[str, Any], batch: list[dict[str, Any]], preferred_model: str | None
) -> tuple[dict[str, dict[str, str]], str | None, bool]:
    user_msg = build_batch_user_msg(batch)
    models = [preferred_model] + [m for m in provider["models"] if m != preferred_model] if preferred_model else provider["models"]
    headers = {
        "User-Agent": "even-g2-news/1.0",
        "Authorization": f"Bearer {provider['key']}",
        "Content-Type": "application/json",
    }
    if provider["name"] == "openrouter":
        headers["HTTP-Referer"] = "https://leonliangr.github.io/even-g2-news/"
        headers["X-Title"] = "Even G2 News"

    errs: list[str] = []
    for model_name in models:
        use_json_mode = True
        for attempt in range(2):
            body: dict[str, Any] = {
                "model": model_name,
                "temperature": 0.2,
                "max_tokens": 4096,
                "messages": [
                    {"role": "system", "content": AI_SYSTEM_PROMPT},
                    {"role": "user", "content": user_msg},
                ],
            }
            if use_json_mode:
                body["response_format"] = {"type": "json_object"}
            if provider["name"] == "zhipu" and model_name.startswith(("glm-4.7", "glm-4.5")):
                body["thinking"] = {"type": "disabled"}

            try:
                data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
                req = urllib.request.Request(provider["endpoint"], data=data_bytes, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=45) as resp:
                    raw = resp.read().decode("utf-8", errors="ignore")
                parsed_resp = json.loads(raw)
                content = (parsed_resp.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
                out = parse_ai_json_items(content)
                if out:
                    return out, model_name, False
                if attempt == 0:
                    time.sleep(2)
                    continue
                errs.append(f"{model_name}: parsed 0 items ({content[:120]})")
                break
            except urllib.error.HTTPError as e:
                err_body = ""
                try:
                    err_body = e.read().decode("utf-8", errors="ignore")[:220]
                except Exception:
                    pass
                if e.code == 400 and use_json_mode and attempt == 0 and "response_format" in err_body.lower():
                    use_json_mode = False
                    continue
                if e.code in (429, 500, 502, 503, 504) and attempt == 0:
                    time.sleep(4)
                    continue
                errs.append(f"{model_name} HTTP {e.code}: {err_body}")
                if e.code in (401, 402, 403):
                    print(f"[AI/{provider['name']}] auth/balance error: {' | '.join(errs)}", file=sys.stderr)
                    return {}, None, True
                break
            except Exception as e:
                if attempt == 0:
                    time.sleep(2)
                    continue
                errs.append(f"{model_name}: {type(e).__name__}: {e}")
                break

    print(f"[AI/{provider['name']}] batch skipped ({' | '.join(errs)})", file=sys.stderr)
    return {}, preferred_model, False


def enrich_items_with_ai(items: list[dict[str, Any]], root: Path) -> dict[str, Any]:
    providers = detect_ai_providers()
    cache = load_ai_cache(root)
    reused = 0
    pending: list[dict[str, Any]] = []

    for it in items:
        cached = cache.get(it["id"])
        if cached:
            it["cardBrief"] = cached["cardBrief"]
            it["expandedBrief"] = cached["expandedBrief"]
            it["title"] = cached["title"]
            it["summary"] = cached["summary"]
            it["aiSummarized"] = True
            reused += 1
        else:
            pending.append(it)

    generated = 0
    used_models: list[str] = []
    preferred_models: dict[str, str | None] = {}
    ai_deadline = time.monotonic() + 150.0

    if providers and pending:
        active_idx = 0
        batch_size = int(providers[0].get("batch_size", 8))
        for start in range(0, len(pending), batch_size):
            if time.monotonic() >= ai_deadline or active_idx >= len(providers):
                if time.monotonic() >= ai_deadline:
                    print("[AI] wall-clock budget reached, keeping remaining items as fallback", file=sys.stderr)
                break
            batch = pending[start : start + batch_size]
            ai_map: dict[str, dict[str, str]] = {}
            used_delay = 1.5

            for idx in range(active_idx, len(providers)):
                prov = providers[idx]
                pname = prov["name"]
                pref = preferred_models.get(pname)
                if prov["kind"] == "gemini":
                    ai_map, chosen_model, fatal = call_gemini_batch(prov, batch, pref)
                else:
                    ai_map, chosen_model, fatal = call_openai_compat_batch(prov, batch, pref)

                if ai_map:
                    preferred_models[pname] = chosen_model
                    label = f"{pname}/{chosen_model}" if chosen_model else pname
                    if label not in used_models:
                        used_models.append(label)
                    used_delay = float(prov.get("delay_sec", 2.0))
                    # If primary failed and backup succeeded, stick with working backup for rest of this run
                    if idx > active_idx:
                        print(f"[AI] failed over to backup provider: {label}", file=sys.stderr)
                        active_idx = idx
                    break

                if fatal:
                    # Drop broken/unfunded provider for remainder of this run
                    if idx == active_idx:
                        active_idx = idx + 1

            for it in batch:
                rewritten = ai_map.get(it["id"])
                if rewritten:
                    it["cardBrief"] = rewritten["cardBrief"]
                    it["expandedBrief"] = rewritten["expandedBrief"]
                    it["title"] = rewritten["title"]
                    it["summary"] = rewritten["summary"]
                    it["aiSummarized"] = True
                    generated += 1

            if start + batch_size < len(pending) and active_idx < len(providers):
                time.sleep(used_delay)

    return {
        "enabled": bool(providers),
        "providers": [p["name"] for p in providers],
        "used": used_models,
        "reused": reused,
        "generated": generated,
        "fallback": len(items) - reused - generated,
    }


# =============================================================================
# Deduplication & 4-Slot Two-Tier Summary Selection Across 7 Deep Sources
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


def pick_best_widget_item(items: list[dict[str, Any]], exclude_titles: set[str]) -> dict[str, Any] | None:
    filtered = [
        it for it in items
        if not any(title_similarity(it["title"], t) >= 0.6 for t in exclude_titles)
    ]
    for it in filtered:
        if it.get("aiSummarized") and len(it.get("cardBrief") or "") >= 18:
            return it
    for it in filtered:
        t_clean = re.sub(r"[。！？.!?…\s]+$", "", it["title"])
        s_clean = re.sub(r"[。！？.!?…\s]+$", "", it["summary"])
        if len(t_clean) >= 12 and s_clean != t_clean and len(s_clean) >= 24:
            return it
    return filtered[0] if filtered else None


def build_widget_payload(
    source_map: dict[str, list[dict[str, Any]]],
    hour_slot: int,
) -> dict[str, str]:
    slot_groups = [
        ["geekpark", "36kr"] if hour_slot % 2 == 0 else ["36kr", "geekpark"],
        ["ft", "thepaper"] if hour_slot % 2 == 0 else ["thepaper", "ft"],
        ["huxiu", "sspai"] if hour_slot % 2 == 0 else ["sspai", "huxiu"],
        ["thepaper", "gcores", "sspai", "ft", "36kr", "geekpark", "huxiu"]
        if hour_slot % 2 == 0
        else ["gcores", "ft", "huxiu", "sspai", "thepaper", "geekpark", "36kr"],
    ]

    picked: list[dict[str, Any] | None] = []
    used_sources: set[str] = set()
    used_titles: set[str] = set()

    for group in slot_groups:
        chosen = None
        for key in group:
            if key in used_sources:
                continue
            cand = pick_best_widget_item(source_map.get(key, []), used_titles)
            if cand:
                chosen = cand
                used_sources.add(key)
                used_titles.add(cand["title"])
                break
        picked.append(chosen)

    all_fallback = [it for items in source_map.values() for it in items]
    for i, item in enumerate(picked):
        if item is None:
            cand = pick_best_widget_item(all_fallback, used_titles)
            if cand:
                picked[i] = cand
                used_titles.add(cand["title"])

    def fmt_card_brief(idx: int, fallback: str) -> str:
        it = picked[idx] if idx < len(picked) else None
        if not it:
            return f"• {fallback}"
        raw = it.get("cardBrief") or it["summary"] or it["title"]
        return clamp_utf8_bytes(fit_multiline(f"• {raw}", CARD_INNER_PX, 2))

    def fmt_exp_brief(idx: int, fallback: str) -> str:
        it = picked[idx] if idx < len(picked) else None
        if not it:
            return f"• {fallback}"
        raw = it.get("expandedBrief") or it["summary"] or it["title"]
        return clamp_utf8_bytes(fit_multiline(f"• {raw}", EXPANDED_INNER_PX, 2))

    return {
        "card1": fmt_card_brief(0, "暂无科技深度摘要"),
        "card2": fmt_card_brief(1, "暂无政经深度摘要"),
        "card3": fmt_card_brief(2, "暂无商业产品摘要"),
        "card4": fmt_card_brief(3, "暂无专题精选摘要"),
        "exp1": fmt_exp_brief(0, "暂无科技深度正文摘要"),
        "exp2": fmt_exp_brief(1, "暂无政经深度正文摘要"),
        "exp3": fmt_exp_brief(2, "暂无商业产品正文摘要"),
        "exp4": fmt_exp_brief(3, "暂无专题精选正文摘要"),
    }


def main() -> int:
    now = datetime.now(BEIJING_TZ)
    hhmm = now.strftime("%H:%M")
    updated_at = now.strftime("%Y-%m-%d %H:%M")
    root = Path(__file__).resolve().parent.parent

    source_status: dict[str, dict[str, Any]] = {}

    def safe_run(name: str, fn) -> list[dict[str, Any]]:
        try:
            res = dedupe_items(fn())
            source_status[name] = {"ok": True, "count": len(res)}
            return res
        except Exception as exc:
            source_status[name] = {"ok": False, "count": 0, "error": str(exc)[:120]}
            return []

    fetchers = [
        ("geekpark", fetch_geekpark),
        ("36kr", fetch_36kr),
        ("ft", fetch_ftchinese),
        ("thepaper", fetch_thepaper),
        ("huxiu", fetch_huxiu),
        ("sspai", fetch_sspai),
        ("gcores", fetch_gcores),
    ]

    source_map: dict[str, list[dict[str, Any]]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=7) as pool:
        futs = {pool.submit(safe_run, name, fn): name for name, fn in fetchers}
        for fut, name in futs.items():
            source_map[name] = fut.result()

    ordered_keys = ["geekpark", "ft", "thepaper", "huxiu", "sspai", "36kr", "gcores"]
    all_items: list[dict[str, Any]] = []
    max_len = max((len(source_map.get(k, [])) for k in ordered_keys), default=0)
    for i in range(max_len):
        for k in ordered_keys:
            items = source_map.get(k, [])
            if i < len(items):
                all_items.append(items[i])
    all_items = dedupe_items(all_items)[:35]

    if not all_items:
        print("ERROR: All news sources failed.", file=sys.stderr)
        print(json.dumps(source_status, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    # AI rewrite titles + one-liners + full-article executive summaries (mutates dicts in-place,
    # so source_map entries also immediately get the rewritten versions!)
    ai_stats = enrich_items_with_ai(all_items, root)

    # Strip internal _raw_body before serializing JSON
    for it in all_items:
        it.pop("_raw_body", None)

    widget = build_widget_payload(source_map, hour_slot=now.hour)

    payload = {
        "version": 8,
        "updatedAt": updated_at,
        "updatedTime": hhmm,
        "ai": ai_stats,
        "sources": source_status,
        "widget": widget,
        "items": all_items,
    }

    out_paths = [
        root / "public" / "news.json",
        root / "site" / "news.json",
        root / "src" / "fallback-news.json",
    ]
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    size_bytes = len(serialized.encode("utf-8"))
    if size_bytes > 240 * 1024:
        payload["items"] = payload["items"][:24]
        serialized = json.dumps(payload, ensure_ascii=False, indent=2)
        size_bytes = len(serialized.encode("utf-8"))

    for p in out_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(serialized + "\n", encoding="utf-8")

    print(f"Generated news.json ({size_bytes} bytes, {len(payload['items'])} items) at {updated_at}")
    print("AI stats:", json.dumps(ai_stats, ensure_ascii=False))
    print("Sources:", json.dumps(source_status, ensure_ascii=False))
    print("\n--- G2 Card Preview (4x2-line briefs) ---")
    for k in ("card1", "card2", "card3", "card4"):
        print(f"  [{k}]: {widget[k]}")
    print("\n--- G2 Expanded Preview ---")
    for k in ("exp1", "exp2", "exp3", "exp4"):
        print(f"  [{k}]:\n    " + widget[k].replace("\n", "\n    "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
