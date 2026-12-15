"""雙週分析：篩選 → 不足時補抓 → 讀全文 → 撰寫 → 寫入 issues/<id>.json 並更新 issue-list.json

用法：
  python scripts/analyze_news.py                 # 自動判斷這週要不要出刊
  python scripts/analyze_news.py --force         # 不管間隔，立即出刊（同期會覆蓋）
  python scripts/analyze_news.py --end 2026-12-13 --force
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import hashlib
import json
import os
import sys
import time
from collections import defaultdict

import requests
import trafilatura

from common import (ROOT, UA, collect_keyword_items, item_date, load_archive,
                    load_text, load_yaml, merge_into, norm_title, now, save_archive,
                    write_alert)

S = load_yaml("settings.yml")
SECTIONS = S["sections"]
SEC_KEYS = [s["key"] for s in SECTIONS]
LIST_FILE = ROOT / "issue-list.json"
ISSUE_DIR = ROOT / "issues"
RUN_DIR = ROOT / "data" / "runs"
# 初篩標準的版本：prompt_screen.md 一改，舊的初篩結果就自動作廢、重新判斷
PV = hashlib.sha1(load_text("prompt_screen.md").encode("utf-8")).hexdigest()[:8]


# ── 期別 ────────────────────────────────────────────────
def read_issue_ids() -> list[str]:
    if not LIST_FILE.exists():
        return []
    data = json.loads(LIST_FILE.read_text(encoding="utf-8"))
    ids = data.get("issues", []) if isinstance(data, dict) else data
    return sorted(ids)


def issue_path(issue_id: str):
    for p in (ISSUE_DIR / f"{issue_id}.json", ROOT / f"{issue_id}.json"):
        if p.exists():
            return p
    return None


def plan_period(force: bool, end_arg: str | None):
    today = now().date()
    end = dt.date.fromisoformat(end_arg) if end_arg else today - dt.timedelta(days=today.weekday() + 1)
    start = end - dt.timedelta(days=S.get("period_days", 14) - 1)
    ids = [i for i in read_issue_ids() if i != end.isoformat()]
    last = dt.date.fromisoformat(ids[-1]) if ids else None
    if not force:
        if end.isoformat() in read_issue_ids():
            return None, None, f"{end} 這期已經存在"
        if last and (end - last).days < S.get("period_days", 14):
            return None, None, f"距離上一期（{last}）未滿 {S.get('period_days', 14)} 天，本週不出刊"
    return start, end, None


def next_issue_no(end: dt.date) -> int:
    nums = []
    for i in read_issue_ids():
        if i >= end.isoformat():
            continue
        p = issue_path(i)
        if p:
            try:
                nums.append(int(json.loads(p.read_text(encoding="utf-8")).get("issue_no", 0)))
            except (ValueError, json.JSONDecodeError):
                pass
    return (max(nums) if nums else 0) + 1


# ── Gemini ──────────────────────────────────────────────
_last_call = [0.0]
_THINK_VARIANTS = [{"thinkingBudget": 0}, {"thinkingLevel": "minimal"}, {"thinkingLevel": "low"}, None]
_think_ok: list = []   # 這次執行中試成功的寫法


def gemini(model: str, system: str, user: str, schema: dict, temperature: float = 0.2,
           fast: bool = False) -> dict:
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("沒有設定 GEMINI_API_KEY")
    wait = S.get("seconds_between_calls", 6) - (time.time() - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": temperature, "responseMimeType": "application/json",
                             "responseSchema": schema},
    }
    # 初篩不需要長考：依序試「關閉 thinking」的不同寫法，模型不接受（HTTP 400）就換下一種，
    # 全都不行就不加；試成功的寫法會記住，同一次執行不再重試
    variants = list(_THINK_VARIANTS) if fast else [None]
    if fast and _think_ok:
        variants = [_think_ok[0]]

    def apply(v):
        if v is None:
            body["generationConfig"].pop("thinkingConfig", None)
        else:
            body["generationConfig"]["thinkingConfig"] = v
    apply(variants[0])
    err = ""
    for attempt in range(9):
        _last_call[0] = time.time()
        try:
            r = requests.post(url, headers={"x-goog-api-key": key}, json=body, timeout=240)
        except requests.RequestException as e:
            err = str(e)
            time.sleep(20 * (attempt + 1))
            continue
        if r.status_code == 200:
            if fast and not _think_ok:
                _think_ok.append(body["generationConfig"].get("thinkingConfig"))
            try:
                parts = r.json()["candidates"][0]["content"]["parts"]
                text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                return json.loads(text)
            except (KeyError, IndexError, json.JSONDecodeError) as e:
                err = f"回應格式錯誤：{e}"
                time.sleep(10)
                continue
        err = f"HTTP {r.status_code}: {r.text[:300]}"
        if r.status_code == 400 and len(variants) > 1:
            variants.pop(0)
            apply(variants[0])
            continue
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(min(30 * 2 ** attempt, 300))
            continue
        break
    raise RuntimeError(f"Gemini 呼叫失敗（{model}）：{err}")


SCREEN_SCHEMA = {
    "type": "OBJECT",
    "properties": {"items": {"type": "ARRAY", "items": {
        "type": "OBJECT",
        "properties": {
            "id": {"type": "STRING"},
            "relevant": {"type": "BOOLEAN"},
            "section": {"type": "STRING", "enum": SEC_KEYS},
            "score": {"type": "INTEGER"},
            "event": {"type": "STRING"},
            "reason": {"type": "STRING"},
        },
        "required": ["id", "relevant", "section", "score", "event", "reason"],
    }}},
    "required": ["items"],
}

WRITE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "keep": {"type": "BOOLEAN"},
        "drop_reason": {"type": "STRING"},
        "title": {"type": "STRING"},
        "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "summary": {"type": "STRING"},
        "event": {"type": "STRING"},
        "innovation": {"type": "STRING"},
        "impact": {"type": "STRING"},
    },
    "required": ["keep", "title", "tags", "summary", "event", "innovation", "impact"],
}


def cached_verdicts(items: list[dict]) -> dict:
    """封存檔裡已用同一版標準初篩過的結果。"""
    return {i["id"]: i["verdict"] for i in items if (i.get("verdict") or {}).get("pv") == PV}


def screen(items: list[dict], verdicts: dict) -> None:
    """初篩打分，結果寫進 verdicts[id]，也存回每筆新聞的 verdict 欄位。"""
    verdicts.update({k: v for k, v in cached_verdicts(items).items() if k not in verdicts})
    todo = [i for i in items if i["id"] not in verdicts]
    system = load_text("prompt_screen.md")
    size = S.get("screen_batch_size", 40)
    for n in range(0, len(todo), size):
        batch = todo[n:n + size]
        lines = []
        for it in batch:
            hint = ",".join(it.get("sections", [])) or "未知"
            lines.append(json.dumps({"id": it["id"], "title": it["title"], "source": it["source"],
                                     "date": item_date(it).isoformat(), "snippet": it.get("snippet", ""),
                                     "keyword_section_hint": hint}, ensure_ascii=False))
        res = gemini(S["models"]["screen"], system, "\n".join(lines), SCREEN_SCHEMA,
                     temperature=0.1, fast=True)
        by_id = {b["id"]: b for b in batch}
        for v in res.get("items", []):
            if v.get("id") in by_id:
                verdicts[v["id"]] = v
                by_id[v["id"]]["verdict"] = {**v, "pv": PV}   # 存回封存檔，之後不用重篩
        print(f"  初篩 {min(n + size, len(todo))}/{len(todo)}（另有 {len(items) - len(todo)} 筆已篩過）")


# ── 全文 ────────────────────────────────────────────────
def resolve_url(url: str) -> str:
    if "news.google.com" not in url:
        return url
    try:
        from googlenewsdecoder import gnewsdecoder
        r = gnewsdecoder(url, interval=1)
        if r.get("success") or r.get("status"):
            return r["decoded_url"]
    except Exception as e:  # noqa: BLE001
        print(f"  網址還原失敗：{e}")
    return url


def fetch_fulltext(url: str) -> str:
    if "news.google.com" in url:
        return ""
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=25)
        if r.status_code != 200:
            return ""
        text = trafilatura.extract(r.text, include_comments=False, include_tables=False) or ""
        return text[: S.get("fulltext_max_chars", 9000)]
    except Exception:  # noqa: BLE001
        return ""


def write_item(it: dict, section_title: str, published: list[str]) -> dict:
    examples = load_text("style_examples.json")
    system = load_text("prompt_write.md").replace("{{STYLE_EXAMPLES}}", examples)
    body = it.get("fulltext") or ""
    if len(body) < S.get("fulltext_min_chars", 300):
        body = f"（無法取得全文，以下僅為片段）{it.get('snippet', '')}"
    user = (f"主題：{section_title}\n標題：{it['title']}\n來源：{it['source']}\n"
            f"日期：{item_date(it).isoformat()}\n"
            f"本期已收錄（判斷是否重複用）：{'；'.join(published) if published else '（尚無）'}\n"
            f"內文：\n{body}")
    return gemini(S["models"]["write"], system, user, WRITE_SCHEMA, temperature=0.3)


# ── 主流程 ──────────────────────────────────────────────
def same_event(a: str, b: str, ratio: float = 0.6) -> bool:
    """兩段（已正規化的）事件描述或標題是否指同一件事。"""
    if not a or not b:
        return False
    if a in b or b in a:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= ratio


def pick_candidates(pool: list[dict], verdicts: dict, threshold: int) -> dict[str, list[dict]]:
    """依主題分組，同一事件只留分數最高的一則。"""
    by_sec: dict[str, list[dict]] = defaultdict(list)
    for it in pool:
        v = verdicts.get(it["id"])
        if not v or not v["relevant"] or v["score"] < threshold or v["section"] not in SEC_KEYS:
            continue
        by_sec[v["section"]].append(it)
    out = {}
    for sec, items in by_sec.items():
        items.sort(key=lambda i: (verdicts[i["id"]]["score"], i.get("rule_score", 0),
                                  len(i.get("also", []))), reverse=True)
        seen: list[str] = []
        uniq = []
        for i in items:
            ev = norm_title(verdicts[i["id"]]["event"])
            if any(same_event(ev, e) for e in seen):
                continue
            seen.append(ev)
            uniq.append(i)
        out[sec] = uniq
    return out


def backfill(sec: str, start: dt.date, end: dt.date, archive: list[dict], tiers: dict) -> list[dict]:
    """某主題候選不足時，用 Google News 的日期條件把整段期間再搜一次。回傳更新後的期間候選池。"""
    kw_cfg = load_yaml("keywords.yml")
    suffix = f"after:{(start - dt.timedelta(days=1)).isoformat()} before:{(end + dt.timedelta(days=1)).isoformat()}"
    items, _ = collect_keyword_items(kw_cfg, tiers, sections=[sec], query_suffix=suffix, pause=1.5)
    # 再加上外圍關鍵字（長照、退休規劃等），只有補抓時才用
    backup = {"sections": kw_cfg.get("backup") or {}, "negative": kw_cfg.get("negative", [])}
    extra, _ = collect_keyword_items(backup, tiers, sections=[sec], query_suffix=suffix, pause=1.5)
    items += extra
    items = [i for i in items if start <= item_date(i) <= end]
    added = merge_into(archive, items, tiers)
    print(f"  補抓 {sec}：搜到 {len(items)} 筆，新增 {added} 筆")
    return [a for a in archive if start <= item_date(a) <= end]


def fallback_item(it: dict) -> dict:
    return {"title": it["title"], "tags": ["國內" if it.get("lang") == "zh" else "國際"],
            "summary": it.get("snippet") or it["title"],
            "event": "本期 AI 分析未完成，這則依規則分數自動列入，內容請點選原文閱讀。",
            "innovation": "（未分析）", "impact": "（未分析）"}


def build(start: dt.date, end: dt.date) -> None:
    tiers = load_yaml("sources.yml").get("source_tiers", {})
    archive = load_archive()
    pool = [a for a in archive if start <= item_date(a) <= end]
    print(f"期間 {start} ~ {end}，封存檔內有 {len(pool)} 筆候選")

    verdicts: dict[str, dict] = {}
    alerts: list[str] = []
    ai_ok = True
    try:
        screen(pool, verdicts)
    except RuntimeError as e:
        ai_ok = False
        alerts.append(f"- 初篩失敗，改用規則分數產出清單版：{e}")

    threshold = S.get("score_threshold", 7)
    floor = S.get("score_floor", 5)
    need = S.get("min_candidates_per_section", 4)
    log = {"period": [start.isoformat(), end.isoformat()], "pool": len(pool), "sections": {}}

    if ai_ok:
        cands = pick_candidates(pool, verdicts, threshold)
        for sec in SEC_KEYS:
            got = len(cands.get(sec, []))
            info = {"initial_qualified": got, "backfilled": False, "threshold_used": threshold}
            if got < need:
                info["backfilled"] = True
                try:
                    pool = backfill(sec, start, end, archive, tiers)
                    screen(pool, verdicts)
                except RuntimeError as e:
                    alerts.append(f"- {sec} 補抓後初篩失敗：{e}")
                cands = pick_candidates(pool, verdicts, threshold)
                t = threshold
                while len(cands.get(sec, [])) < S["max_per_section"] and t > floor:
                    t -= 1
                    cands[sec] = pick_candidates(pool, verdicts, t).get(sec, [])
                info["threshold_used"] = t
            info["final_qualified"] = len(cands.get(sec, []))
            log["sections"][sec] = info
    else:
        cands = defaultdict(list)
        for it in sorted(pool, key=lambda i: i.get("rule_score", 0), reverse=True):
            sec = (it.get("sections") or [None])[0]
            if sec in SEC_KEYS and len(cands[sec]) < S["max_per_section"]:
                cands[sec].append(it)

    # 讀全文、撰寫
    sections_out, highlight_pool, total = [], [], 0
    published_titles: list[str] = []      # 跨主題共用，避免同一事件出現兩次
    published_norm: list[str] = []
    for sec_cfg in SECTIONS:
        key, title, prefix = sec_cfg["key"], sec_cfg["title"], sec_cfg["prefix"]
        written = []
        for it in cands.get(key, [])[: S.get("shortlist_per_section", 6)]:
            if len(written) >= S["max_per_section"]:
                break
            if any(same_event(norm_title(it["title"]), p, 0.7) for p in published_norm):
                print(f"  與已收錄標題相近，略過：{it['title'][:40]}")
                continue
            real = resolve_url(it["url"])
            it["resolved_url"] = real
            it["fulltext"] = fetch_fulltext(real)
            if ai_ok:
                try:
                    w = write_item(it, title, published_titles)
                except RuntimeError as e:
                    alerts.append(f"- 撰寫失敗（{it['title'][:30]}）：{e}")
                    continue
                if not w.get("keep", True):
                    print(f"  讀全文後剔除：{it['title'][:40]}｜{w.get('drop_reason', '')}")
                    continue
            else:
                w = fallback_item(it)
            src = it["source"] + (f"（另有 {len(it['also'])} 家報導）" if it.get("also") else "")
            entry = {
                "id": f"{prefix}{len(written) + 1}",
                "title": w["title"], "tags": (w.get("tags") or [])[:3],
                "date": item_date(it).isoformat(), "source": src, "url": real,
                "summary": w["summary"], "event": w["event"],
                "innovation": w["innovation"], "impact": w["impact"],
            }
            written.append(entry)
            published_titles.append(entry["title"])
            published_norm += [norm_title(it["title"]), norm_title(entry["title"])]
            score = verdicts.get(it["id"], {}).get("score", 0)
            if ai_ok and score >= S.get("highlight_min_score", 8):
                highlight_pool.append((score, entry["id"]))
        total += len(written)
        sections_out.append({"key": key, "title": title, "items": written})
        log["sections"].setdefault(key, {})["published"] = [e["title"] for e in written]

    highlight_pool.sort(reverse=True)
    issue = {
        "id": end.isoformat(),
        "issue_no": next_issue_no(end),
        "period": f"{start:%Y/%m/%d} – {end:%Y/%m/%d}",
        "note": f"本期共 {total} 則（自 {len(pool)} 則候選新聞中篩選）"
                + ("" if ai_ok else "；本期 AI 分析未完成，為規則排序清單版"),
        "highlights": [i for _, i in highlight_pool[: S.get("max_highlights", 3)]],
        "sections": sections_out,
    }
    publish(issue)
    save_archive(archive)

    RUN_DIR.mkdir(parents=True, exist_ok=True)
    log["verdicts"] = verdicts
    (RUN_DIR / f"{end.isoformat()}.json").write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")

    if total == 0:
        alerts.append("- 本期四個主題都沒有收錄任何新聞，請檢查來源與門檻。")
    if alerts:
        write_alert([f"### 雙週分析 {end}"] + alerts)
    print(f"完成：第 {issue['issue_no']} 期，共 {total} 則")


def publish(issue: dict) -> None:
    ISSUE_DIR.mkdir(exist_ok=True)
    (ISSUE_DIR / f"{issue['id']}.json").write_text(json.dumps(issue, ensure_ascii=False, indent=2), encoding="utf-8")
    ids = sorted(set(read_issue_ids()) | {issue["id"]})
    keep = ids[-S.get("keep_issues", 4):]
    for old in set(ids) - set(keep):
        p = issue_path(old)
        while p:
            p.unlink()
            p = issue_path(old)
    LIST_FILE.write_text(json.dumps({"issues": keep}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # 同步產生寄信用的一頁概覽與 RSS
    import make_email
    make_email.build([issue["id"]])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--end", help="期末日（週日），格式 YYYY-MM-DD")
    a = ap.parse_args()
    start, end, why = plan_period(a.force, a.end)
    if why:
        print(why)
        return
    build(start, end)


if __name__ == "__main__":
    sys.exit(main())
