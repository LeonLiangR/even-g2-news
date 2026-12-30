#!/usr/bin/env python3
"""
Even G2 Curated Chinese Deep-News Fetcher (Zero Third-Party Dependencies)

7 high-signal Chinese editorial outlets:
  - 36氪 (36kr): 科技创投与重点快讯
  - 少数派 (sspai): 数码效率与产品深度
  - 虎嗅 (huxiu): 商业科技与社会深度长文
  - FT中文网 (ft): 全球宏观经济与国际商业深度
  - 澎湃新闻 (thepaper): 国内时政、经济与社会深度热榜
  - 极客公园 (geekpark): AI 前沿与产品人物深度
  - 机核 (gcores): 游戏、科幻与流行文化专题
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
    """
    Clip long article bodies cleanly at a complete sentence boundary (`。！？`)
    so every summary fits comfortably on 1 G2 detail screen (~6-7 lines, 110-158 chars)
    without breaking mid-sentence or spilling across 2+ awkward pages.
    """
    s = clean_text(text)
    if len(s) <= target_max:
        return s

    window = s[:target_max]
    # Find last strong sentence ending inside [target_min .. target_max]
    best_end = -1
    for m in re.finditer(r"[。！？!?](?:[”」』）\)])?", window):
        if m.end() >= target_min:
            best_end = m.end()
    if best_end != -1:
        return window[:best_end].strip()

    # Otherwise allow extending slightly (up to +24 chars) to finish the current sentence cleanly
    ext_window = s[: target_max + 24]
    m_next = re.search(r"[。！？!?](?:[”」』）\)])?", ext_window[target_min:])
    if m_next:
        return ext_window[: target_min + m_next.end()].strip()

    # Fallback: last clause boundary (comma / semicolon / colon)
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
        summary = clean_editorial_summary(desc_raw, title)
        if len(summary) < 12:
            summary = title
        summary = smart_sentence_clip(summary)
        link = clean_text(node.findtext("link") or "")
        ts = parse_rss_pubdate(node.findtext("pubDate"))
        results.append({
            "id": make_id(category, link or title),
            "category": category,
            "source": source,
            "sourceCode": source_code,
            "title": title,
            "summary": summary,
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

def fetch_36kr(limit: int = 6) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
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
                    "summary": smart_sentence_clip(content or title),
                    "publishedAt": format_time_str(pub_sec),
                    "timestamp": pub_sec,
                    "url": f"https://www.36kr.com/newsflashes/{item_id}",
                    "_priority": (1 if has_red else 0, len(content) >= 40),
                })
    except Exception:
        pass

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
# 2. 少数派 (sspai) — RSS/API + full intro enrichment so summaries fill 1 G2 page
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
            summary = clean_editorial_summary(entry.get("summary") or "", title)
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
                "summary": smart_sentence_clip(summary or title),
                "publishedAt": format_time_str(ts),
                "timestamp": ts,
                "url": f"https://sspai.com/post/{art_id}",
            })
            if len(items) >= limit:
                break

    # Enrich short RSS intros (< 90 chars) with opening paragraphs from article info API
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {}
        for idx, it in enumerate(items):
            if len(it["summary"]) < 90:
                m = re.search(r"/post/(\d+)", it["url"])
                if m:
                    futs[pool.submit(fetch_sspai_body, m.group(1))] = idx
        for fut, idx in futs.items():
            try:
                body = fut.result()
                if len(body) > len(items[idx]["summary"]):
                    items[idx]["summary"] = smart_sentence_clip(body)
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
# 5. 澎湃新闻 (thepaper) — full __NEXT_DATA__ article body intro (no 80-char cutoff)
# =============================================================================

def fetch_thepaper_detail_summary(cont_id: str) -> str:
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
                return smart_sentence_clip(body)
        m = re.search(r'<meta name="description" content="([^"]+)"', html_doc)
        if m:
            txt = clean_editorial_summary(m.group(1), "")
            if len(txt) >= 16:
                return smart_sentence_clip(txt)
        return ""
    except Exception:
        return ""


def fetch_thepaper(limit: int = 6) -> list[dict[str, Any]]:
    raw = http_get("https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar", timeout=10)
    data = json.loads(raw)
    hot_news = data.get("data", {}).get("hotNews", [])
    selected = [x for x in hot_news if x.get("name") and x.get("contId")][:limit]

    summaries: dict[int, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {
            pool.submit(fetch_thepaper_detail_summary, str(entry["contId"])): idx
            for idx, entry in enumerate(selected)
        }
        for fut, idx in futs.items():
            try:
                summaries[idx] = fut.result()
            except Exception:
                summaries[idx] = ""

    results: list[dict[str, Any]] = []
    now_ts = int(time.time())
    for idx, entry in enumerate(selected):
        title = clean_text(entry.get("name") or "")
        cont_id = str(entry.get("contId"))
        pub_long = entry.get("pubTimeLong")
        ts = int(pub_long / 1000) if isinstance(pub_long, (int, float)) and pub_long > 1e12 else (now_ts - idx * 60)
        summary = summaries.get(idx) or title
        results.append({
            "id": make_id("thepaper", cont_id),
            "category": "thepaper",
            "source": "澎湃新闻",
            "sourceCode": "PAPER",
            "title": title,
            "summary": smart_sentence_clip(summary),
            "publishedAt": format_time_str(ts),
            "timestamp": ts,
            "url": f"https://www.thepaper.cn/newsDetail_forward_{cont_id}",
        })
    return results


# =============================================================================
# 6. 极客公园 (geekpark) — v2 list + v1 post detail intro (replaces 1-line abstract)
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
        results.append({
            "id": make_id("geekpark", post_id or title),
            "category": "geekpark",
            "source": "极客公园",
            "sourceCode": "GEEK",
            "title": title,
            "summary": smart_sentence_clip(abstract or title),
            "publishedAt": format_time_str(ts),
            "timestamp": ts,
            "url": f"https://www.geekpark.net/news/{post_id}",
            "_post_id": post_id,
        })
        if len(results) >= limit:
            break

    # Enrich short 1-line abstracts with opening prose from /api/v1/posts/{id}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {
            pool.submit(fetch_geekpark_body, it["_post_id"]): idx
            for idx, it in enumerate(results)
            if it.get("_post_id") and len(it["summary"]) < 90
        }
        for fut, idx in futs.items():
            try:
                body = fut.result()
                if len(body) > len(results[idx]["summary"]):
                    results[idx]["summary"] = smart_sentence_clip(body)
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
# Deduplication & 4-Slot Widget Selection Across 7 Deep Sources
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
        t_clean = re.sub(r"[。！？.!?…\s]+$", "", it["title"])
        s_clean = re.sub(r"[。！？.!?…\s]+$", "", it["summary"])
        if len(t_clean) >= 14 and s_clean != t_clean and len(s_clean) >= 24:
            return it
    for it in filtered:
        t_clean = re.sub(r"[。！？.!?…\s]+$", "", it["title"])
        s_clean = re.sub(r"[。！？.!?…\s]+$", "", it["summary"])
        if s_clean != t_clean and len(s_clean) >= 16:
            return it
    return filtered[0] if filtered else None


def build_widget_payload(
    source_map: dict[str, list[dict[str, Any]]],
    hour_slot: int,
) -> dict[str, str]:
    """
    Pick 4 distinct deep stories from 4 different domains for the 4-slot G2 Dashboard:
      - Slot 1 (科技/AI深度): rotates between 极客公园 & 36氪
      - Slot 2 (宏观/时政深度): rotates between FT中文网 & 澎湃新闻
      - Slot 3 (商业/产品深度): rotates between 虎嗅 & 少数派
      - Slot 4 (文化/轮换精选): rotates across 机核 / 澎湃新闻 / 少数派 / 36氪
    """
    slot_groups = [
        ["geekpark", "36kr"] if hour_slot % 2 == 0 else ["36kr", "geekpark"],
        ["ft", "thepaper"] if hour_slot % 2 == 0 else ["thepaper", "ft"],
        ["huxiu", "sspai"] if hour_slot % 2 == 0 else ["sspai", "huxiu"],
        ["gcores", "thepaper", "sspai", "geekpark", "36kr", "huxiu", "ft"],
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

    # Backfill any empty slot from remaining sources
    all_fallback = [it for items in source_map.values() for it in items]
    for i, item in enumerate(picked):
        if item is None:
            cand = pick_best_widget_item(all_fallback, used_titles)
            if cand:
                picked[i] = cand
                used_titles.add(cand["title"])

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
        "card1": fmt_card_two_lines(0, "暂无科技深度内容"),
        "card2": fmt_card_two_lines(1, "暂无政经深度内容"),
        "card3": fmt_card_two_lines(2, "暂无商业产品内容"),
        "card4": fmt_card_two_lines(3, "暂无专题精选内容"),
        "exp1": fmt_exp_two_lines(0, "暂无科技深度内容"),
        "exp2": fmt_exp_two_lines(1, "暂无政经深度内容"),
        "exp3": fmt_exp_two_lines(2, "暂无商业产品内容"),
        "exp4": fmt_exp_two_lines(3, "暂无专题精选内容"),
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

    widget = build_widget_payload(source_map, hour_slot=now.hour)

    payload = {
        "version": 3,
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
        payload["items"] = payload["items"][:24]
        serialized = json.dumps(payload, ensure_ascii=False, indent=2)
        size_bytes = len(serialized.encode("utf-8"))

    for p in out_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(serialized + "\n", encoding="utf-8")

    print(f"Generated news.json ({size_bytes} bytes, {len(payload['items'])} items) at {updated_at}")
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
