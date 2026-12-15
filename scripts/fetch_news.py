"""每日收集：Google News 關鍵字搜尋 + Google Alerts + 其他 RSS → data/archive.jsonl"""
from __future__ import annotations

import datetime as dt
import json
import os

from common import (HEALTH, collect_keyword_items, contains_all, fetch_feed, is_negative,
                    item_date, load_archive, load_yaml, make_item, merge_into, now,
                    rule_score, save_archive, write_alert)


def main() -> None:
    settings = load_yaml("settings.yml")
    kw_cfg = load_yaml("keywords.yml")
    src_cfg = load_yaml("sources.yml")
    tiers = src_cfg.get("source_tiers", {})
    negatives = kw_cfg.get("negative", [])
    gfilter = kw_cfg.get("generic_filter", [])

    # 1) Google News 關鍵字搜尋（主力）
    items, stats = collect_keyword_items(kw_cfg, tiers, query_suffix="when:2d")

    # 2) Google Alerts
    for url in src_cfg.get("google_alerts") or []:
        entries = fetch_feed(url)
        stats[f"alert:{url[-24:]}"] = None if entries is None else len(entries)
        for e in entries or []:
            it = make_item(e, origin="alert", lang="zh", section=None, keyword=None, weight=2)
            if it and not is_negative(it, negatives):
                it["rule_score"] = rule_score(it, tiers)
                items.append(it)

    # 3) 其他 RSS（要先通過 generic_filter）
    for feed in src_cfg.get("rss_feeds") or []:
        entries = fetch_feed(feed["url"])
        stats[f"rss:{feed['name']}"] = None if entries is None else len(entries)
        for e in entries or []:
            it = make_item(e, origin="rss", lang=feed.get("lang", "zh"), section=None, keyword=None,
                           weight=1 + int(feed.get("tier", 0) == 1), source_name=feed["name"])
            if not it or is_negative(it, negatives):
                continue
            text = f"{it['title']} {it['snippet']}"
            if any(contains_all(text, k) for k in gfilter):
                it["rule_score"] = rule_score(it, tiers)
                items.append(it)

    # 4) 併入封存檔（去重）並清掉過舊資料
    archive = load_archive()
    added = merge_into(archive, items, tiers)
    cutoff = now().date() - dt.timedelta(days=settings.get("archive_retention_days", 120))
    archive = [a for a in archive if item_date(a) >= cutoff]
    save_archive(archive)
    print(f"抓到 {len(items)} 筆，去重後新增 {added} 筆，封存檔共 {len(archive)} 筆", flush=True)

    # 4.5) 有 API key 就順便初篩近期新聞，分攤到每天做，雙週分析時就不用一次篩幾百筆
    screen_note = ""
    if os.environ.get("GEMINI_API_KEY"):
        from analyze_news import screen
        recent_cut = now().date() - dt.timedelta(days=settings.get("period_days", 14) + 2)
        recent = [a for a in archive if item_date(a) >= recent_cut]
        try:
            screen(recent, {})
        except RuntimeError as e:
            screen_note = f"- 每日初篩失敗（雙週分析時會補做）：{e}"
        save_archive(archive)

    # 5) 健康檢查
    h_cfg = settings.get("health", {})
    health = json.loads(HEALTH.read_text(encoding="utf-8")) if HEALTH.exists() else {}
    zero = health.get("zero_runs", {})
    for label, n in stats.items():
        zero[label] = 0 if n else zero.get(label, 0) + 1
    zero = {k: v for k, v in zero.items() if k in stats}
    low = h_cfg.get("min_items_per_run", 1)
    health["low_runs"] = health.get("low_runs", 0) + 1 if added < low else 0
    health.update({"last_run": now().isoformat(timespec="seconds"), "last_added": added,
                   "last_fetched": len(items), "zero_runs": zero})
    HEALTH.write_text(json.dumps(health, ensure_ascii=False, indent=2), encoding="utf-8")

    alerts = []
    failed = [k for k, v in stats.items() if v is None]
    if stats and len(failed) > len(stats) / 2:
        alerts.append(f"- 超過一半的來源抓取失敗（{len(failed)}/{len(stats)}），可能被 Google 暫時限流或網路異常。")
    # 假日、深夜新聞本來就少，單次偏少不提醒；連續好幾次都偏少才提醒
    if health["low_runs"] == h_cfg.get("low_runs_alert", 4):
        alerts.append(f"- 連續 {health['low_runs']} 次收集，每次新增都少於 {low} 筆，來源可能失效。")
    limit = h_cfg.get("zero_runs_alert", 6)
    dead = [k for k, v in zero.items() if v >= limit and not k.startswith("gnews:")]
    if dead:
        alerts.append(f"- 以下來源連續 {limit} 次沒有資料，請確認網址是否失效：" + "、".join(dead))
    gn = [k for k in zero if k.startswith("gnews:")]
    if gn and all(zero[k] >= limit for k in gn):
        alerts.append("- 所有 Google News 搜尋連續多次沒有資料，主力來源可能失效。")
    if screen_note:
        alerts.append(screen_note)
    if alerts:
        write_alert([f"### 每日收集 {now():%Y-%m-%d %H:%M}"] + alerts)


if __name__ == "__main__":
    main()
