"""共用工具：設定讀取、RSS 抓取、正規化、去重、封存檔讀寫。"""
from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import html
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse
from zoneinfo import ZoneInfo

import feedparser
import requests
import yaml

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("Asia/Taipei")
ARCHIVE = ROOT / "data" / "archive.jsonl"
HEALTH = ROOT / "data" / "health.json"
ALERT = ROOT / "alert.md"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

LOCALES = {"zh": ("zh-TW", "TW", "TW:zh-Hant"), "en": ("en-US", "US", "US:en")}


# ── 設定 ────────────────────────────────────────────────
def load_yaml(name: str) -> dict:
    return yaml.safe_load((ROOT / "config" / name).read_text(encoding="utf-8")) or {}


def load_text(name: str) -> str:
    return (ROOT / "config" / name).read_text(encoding="utf-8")


def now() -> dt.datetime:
    return dt.datetime.now(TZ)


# ── 文字處理 ─────────────────────────────────────────────
def strip_html(s: str | None) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


_SUFFIX = re.compile(r"\s+[-–—|｜]\s+[^-–—|｜]{1,40}$")


def clean_title(t: str) -> str:
    """去掉 Google News 標題結尾的「 - 來源名稱」。"""
    return _SUFFIX.sub("", strip_html(t)).strip()


def norm_title(t: str) -> str:
    return re.sub(r"[\W_]+", "", clean_title(t).lower())


def item_id(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def unwrap_google(url: str) -> str:
    """Google Alerts 的 google.com/url?url=... 轉址還原成原始網址。"""
    p = urlparse(url)
    if p.netloc.endswith("google.com") and p.path == "/url":
        q = parse_qs(p.query)
        return (q.get("url") or q.get("q") or [url])[0]
    return url


def contains_all(text: str, phrase: str) -> bool:
    """phrase 以空白分隔時，每個片段都要出現（不分大小寫）。"""
    t = text.lower()
    return all(part.lower() in t for part in phrase.split())


# ── RSS ─────────────────────────────────────────────────
def gnews_url(query: str, lang: str) -> str:
    hl, gl, ceid = LOCALES[lang]
    return f"https://news.google.com/rss/search?q={quote(query)}&hl={hl}&gl={gl}&ceid={ceid}"


def fetch_feed(url: str, retries: int = 2):
    """回傳 entries；網路或伺服器錯誤回傳 None（給健康檢查用）。"""
    for i in range(retries + 1):
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=25)
            if r.status_code == 200:
                return feedparser.parse(r.content).entries
            if r.status_code in (429, 500, 502, 503):
                time.sleep(15 * (i + 1))
                continue
            return None
        except requests.RequestException:
            time.sleep(5 * (i + 1))
    return None


def entry_time(e) -> dt.datetime | None:
    for k in ("published_parsed", "updated_parsed"):
        if e.get(k):
            return dt.datetime(*e[k][:6], tzinfo=dt.timezone.utc).astimezone(TZ)
    return None


def source_tier_bonus(source: str, tiers: dict) -> int:
    s = (source or "").lower()
    if any(x.lower() in s for x in tiers.get("tier1", [])):
        return 2
    if any(x.lower() in s for x in tiers.get("tier2", [])):
        return 1
    return 0


def make_item(entry, *, origin: str, lang: str, section: str | None, keyword: str | None,
              weight: int, source_name: str | None = None) -> dict | None:
    link = unwrap_google(entry.get("link", ""))
    title = clean_title(entry.get("title", ""))
    if not link or not title:
        return None
    src = source_name or (entry.get("source") or {}).get("title") or urlparse(link).netloc
    pub = entry_time(entry)
    snippet = strip_html(entry.get("summary", ""))
    # Google News 的 summary 只是標題 + 來源，沒有資訊量就清掉
    if norm_title(snippet).startswith(norm_title(title)[:20]):
        snippet = ""
    return {
        "id": item_id(link),
        "url": link,
        "title": title,
        "source": src,
        "published": pub.isoformat() if pub else None,
        "fetched": now().isoformat(timespec="seconds"),
        "snippet": snippet[:500],
        "lang": lang,
        "origin": origin,
        "sections": [section] if section else [],
        "keywords": [keyword] if keyword else [],
        "kw_weight": weight,
        "also": [],
    }


def is_negative(item: dict, negatives: list[str]) -> bool:
    text = f"{item['title']} {item.get('snippet', '')}"
    return any(contains_all(text, n) for n in negatives)


def rule_score(item: dict, tiers: dict) -> int:
    return int(item.get("kw_weight", 1)) + source_tier_bonus(item["source"], tiers) + min(len(item.get("also", [])), 3)


def collect_keyword_items(kw_cfg: dict, tiers: dict, *, sections: list[str] | None = None,
                          query_suffix: str = "", pause: float = 1.0):
    """跑 keywords.yml 的所有（或指定主題的）Google News 搜尋。
    回傳 (items, stats)；stats = {feed_label: 抓到筆數或 None}"""
    items, stats = [], {}
    negatives = kw_cfg.get("negative", [])
    for sec, langs in (kw_cfg.get("sections") or {}).items():
        if sections and sec not in sections:
            continue
        for lang, kws in (langs or {}).items():
            for kw in kws or []:
                q = f"{kw['q']} {query_suffix}".strip()
                entries = fetch_feed(gnews_url(q, lang))
                label = f"gnews:{lang}:{kw['q']}"
                stats[label] = None if entries is None else len(entries)
                for e in entries or []:
                    it = make_item(e, origin="gnews", lang=lang, section=sec,
                                   keyword=kw["q"], weight=kw.get("w", 1))
                    if it and not is_negative(it, negatives):
                        it["rule_score"] = rule_score(it, tiers)
                        items.append(it)
                time.sleep(pause)
    return items, stats


# ── 封存檔 ──────────────────────────────────────────────
def load_archive() -> list[dict]:
    if not ARCHIVE.exists():
        return []
    out = []
    for line in ARCHIVE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def save_archive(items: list[dict]) -> None:
    ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
    items.sort(key=lambda x: x.get("published") or x.get("fetched") or "")
    ARCHIVE.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8")


def item_date(item: dict) -> dt.date:
    ts = item.get("published") or item.get("fetched")
    return dt.datetime.fromisoformat(ts).astimezone(TZ).date()


def merge_into(archive: list[dict], new_items: list[dict], tiers: dict, window_days: int = 5) -> int:
    """把新資料併入封存檔。網址相同 → 合併關鍵字；標題幾乎相同（不同媒體轉載）→ 記到 also。
    回傳實際新增的筆數。"""
    by_id = {a["id"]: a for a in archive}
    recent_titles: dict[str, dict] = {}
    cutoff = now().date() - dt.timedelta(days=window_days + 1)
    for a in archive:
        try:
            if item_date(a) >= cutoff:
                recent_titles[norm_title(a["title"])] = a
        except (ValueError, TypeError):
            pass

    added = 0
    for it in new_items:
        hit = by_id.get(it["id"])
        if hit is None:
            nt = norm_title(it["title"])
            hit = recent_titles.get(nt)
            if hit is None and len(nt) >= 12:
                for t, a in recent_titles.items():
                    if abs(len(t) - len(nt)) <= 12 and difflib.SequenceMatcher(None, t, nt).ratio() >= 0.82:
                        hit = a
                        break
            if hit is not None and hit["source"] != it["source"] and it["source"] not in hit["also"]:
                hit["also"].append(it["source"])
        if hit is not None:
            for k in ("sections", "keywords"):
                hit[k] = sorted(set(hit.get(k, [])) | set(it.get(k, [])))
            hit["kw_weight"] = max(hit.get("kw_weight", 1), it.get("kw_weight", 1))
            hit["rule_score"] = rule_score(hit, tiers)
            continue
        archive.append(it)
        by_id[it["id"]] = it
        recent_titles[norm_title(it["title"])] = it
        added += 1
    return added


def write_alert(lines: list[str]) -> None:
    if not lines:
        return
    with ALERT.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
