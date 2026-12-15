"""產生 Outlook 可用的一頁概覽（emails/<期別>.html、emails/latest.html）與 RSS（feed.xml）。

Outlook 桌面版（Word 引擎）不支援現代 CSS，所以全部用表格排版、行內樣式；
刊頭漸層另外用 Outlook 專用的 VML 畫，按鈕在 Outlook 用 VML 圓角矩形畫（其他信箱用一般表格按鈕）。
VML 區塊內 Outlook 不繼承外層字型、也忽略 div 的內距，所以每行文字都要各自寫字型，內距改由 v:textbox 的 inset 提供。
寬 640px、高度控制在 A4 以內：本期重點附一句簡介，四個主題只列標題。

用法：
  python scripts/make_email.py              # 依 issue-list.json 重產全部
  python scripts/make_email.py 2026-12-13   # 只產指定期別
"""
from __future__ import annotations

import html
import json
import sys
from email.utils import format_datetime
import datetime as dt

from common import ROOT, TZ, load_yaml

S = load_yaml("settings.yml")
SITE = S.get("site_url", "").rstrip("/") + "/"
EMAIL_DIR = ROOT / "emails"

# 與網頁相同的主題色：fill 給色條，text 給文字（淺色直接當字色會看不清）
# 色條用儲存格的 border-left：Outlook 桌面版用 Word 引擎排版，獨立一欄當色條會在段落間斷開
COLORS = {
    "products": ("#ACCFA3", "#4A7340"),
    "tax": ("#B18EB2", "#85608A"),
    "policy": ("#B8D3CE", "#3E6C64"),
    "global": ("#FFC995", "#9C5B26"),
}
FONT = "'Microsoft JhengHei','微軟正黑體','PingFang TC','Noto Sans TC',Arial,sans-serif"
e = lambda s: html.escape(str(s or ""), quote=True)


def load_issue(issue_id: str) -> dict | None:
    for p in (ROOT / "issues" / f"{issue_id}.json", ROOT / f"{issue_id}.json"):
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    return None


def link(issue_id: str, item_id: str | None = None) -> str:
    return f"{SITE}?issue={issue_id}" + (f"#{issue_id}-{item_id}" if item_id else "")


def render(issue: dict) -> str:
    iid = issue["id"]
    sections = [s for s in issue.get("sections", []) if s.get("key") in COLORS]
    order = {s["key"]: n for n, s in enumerate(sections)}
    items = {it["id"]: (s, it) for s in sections for it in s.get("items", [])}
    hl = [items[h] for h in issue.get("highlights", []) if h in items]
    hl.sort(key=lambda x: (order[x[0]["key"]], x[0]["items"].index(x[1])))
    hl = hl[: S.get("max_highlights", 3)]

    rows = []
    # 本期重點
    if hl:
        rows.append(f'''<tr><td style="padding:22px 32px 6px;font-family:{FONT};font-size:16px;font-weight:bold;color:#1E2A36;">本期重點</td></tr>''')
        for s, it in hl:
            fill, text = COLORS[s["key"]]
            rows.append(f'''<tr><td style="padding:6px 32px;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
    <td style="border-left:4px solid {fill};padding:2px 0 2px 14px;font-family:{FONT};">
      <div style="font-size:12px;font-weight:bold;color:{text};">{e(s["title"])}</div>
      <a href="{e(link(iid, it["id"]))}" style="font-size:15px;font-weight:bold;line-height:1.5;color:#1E2A36;text-decoration:none;">{e(it["title"])}</a>
      <div style="font-size:13px;line-height:1.6;color:#4A5866;padding-top:2px;">{e(it.get("summary"))}</div>
    </td></tr></table>
</td></tr>''')

    # 四大主題（只列標題）
    rows.append(f'''<tr><td style="padding:20px 32px 4px;font-family:{FONT};font-size:16px;font-weight:bold;color:#1E2A36;border-top:1px solid #E3E7EB;">各主題新聞</td></tr>''')
    for s in sections:
        fill, text = COLORS[s["key"]]
        its = s.get("items", [])
        lines = "".join(
            f'''<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:2px 0;"><tr>
<td valign="top" width="12" style="width:12px;font-family:{FONT};font-size:14px;line-height:1.55;color:{text};">•</td>
<td valign="top" style="font-family:{FONT};"><a href="{e(link(iid, it["id"]))}" style="font-size:14px;line-height:1.55;color:#1E2A36;text-decoration:none;">{e(it["title"])}</a></td>
</tr></table>'''
            for it in its
        ) or '<div style="padding:3px 0;font-size:14px;color:#7A8794;">本期無重要動態</div>'
        rows.append(f'''<tr><td style="padding:8px 32px 2px;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
    <td style="border-left:4px solid {fill};padding:0 0 0 14px;font-family:{FONT};">
      <div style="font-size:14px;font-weight:bold;color:{text};padding-bottom:2px;">{e(s["title"])}</div>
      {lines}
    </td></tr></table>
</td></tr>''')

    body = "\n".join(rows)
    note = e(issue.get("note", ""))
    return f'''<!DOCTYPE html>
<html lang="zh-Hant" xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>信託暨資產傳承雙週報 第 {e(issue.get("issue_no"))} 期</title></head>
<body style="margin:0;padding:0;background:#EDF0F3;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#EDF0F3" style="background:#EDF0F3;">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="640" cellpadding="0" cellspacing="0" border="0" bgcolor="#FFFFFF" style="width:640px;max-width:640px;background:#FFFFFF;">
<tr><td bgcolor="#33235F" height="96" valign="middle" style="background:#33235F;background-image:linear-gradient(115deg,#221641 0%,#33235F 45%,#4B3384 100%);height:96px;padding:0;">
<!--[if gte mso 9]>
<v:rect xmlns:v="urn:schemas-microsoft-com:vml" fill="true" stroke="false" style="width:640px;height:96px;">
<v:fill type="gradient" color="#4B3384" color2="#221641" angle="90" />
<v:textbox inset="32px,22px,32px,18px">
<![endif]-->
<div style="padding:22px 32px;font-family:{FONT};">
  <p style="margin:0;font-family:{FONT};font-size:21px;line-height:30px;font-weight:bold;color:#FFFFFF;mso-line-height-rule:exactly;">信託暨資產傳承雙週報</p>
  <p style="margin:4px 0 0;font-family:{FONT};font-size:13px;line-height:20px;color:#CDC4E8;mso-line-height-rule:exactly;">第 {e(issue.get("issue_no"))} 期｜{e(issue.get("period"))}{"｜" + note if note else ""}</p>
</div>
<!--[if gte mso 9]>
</v:textbox>
</v:rect>
<![endif]-->
</td></tr>
{body}
<tr><td align="center" style="padding:22px 32px 8px;">
  <!--[if mso]>
  <v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" xmlns:w="urn:schemas-microsoft-com:office:word" href="{e(link(iid))}" style="height:44px;v-text-anchor:middle;width:360px;" arcsize="14%" stroke="f" fillcolor="#33235F">
    <w:anchorlock/>
    <center style="color:#FFFFFF;font-family:{FONT};font-size:15px;font-weight:bold;">閱讀完整雙週報（事件・創新・影響）</center>
  </v:roundrect>
  <![endif]-->
  <!--[if !mso]><!-- -->
  <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
    <td bgcolor="#33235F" align="center" style="background:#33235F;border-radius:6px;padding:12px 30px;mso-padding-alt:12px 30px;">
      <a href="{e(link(iid))}" style="display:inline-block;font-family:{FONT};font-size:15px;font-weight:bold;line-height:20px;color:#FFFFFF;text-decoration:none;">閱讀完整雙週報（事件・創新・影響）</a>
    </td></tr></table>
  <!--<![endif]-->
</td></tr>
<tr><td style="padding:14px 32px 0;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
    <td style="border-top:1px solid #E3E7EB;padding:14px 0 0;font-family:{FONT};">
      <p style="margin:0 0 4px;font-family:{FONT};font-size:12px;line-height:1.6;color:#7A8794;">如對雙週報內容有任何建議，歡迎聯繫</p>
      <p style="margin:0;font-family:{FONT};font-size:13px;line-height:1.7;color:#33235F;">信託處&nbsp;&nbsp;信託業務部&nbsp;&nbsp;夏柏雅 (南京大樓#5350)</p>
    </td></tr></table>
</td></tr>
<tr><td style="padding:10px 32px 22px;font-family:{FONT};font-size:11px;line-height:1.6;color:#7A8794;">
  本週報由AI每雙週自動彙整公開新聞，僅供內部研究參考，不構成任何投資、法律或信託規劃建議；引用前請點選原文連結覆核確認
</td></tr>
</table>
</td></tr></table>
</body></html>
'''


def write_feed(ids: list[str]) -> None:
    """RSS：給 Outlook 的 RSS 訂閱或 Power Automate 用，每一期一則，內文就是概覽 HTML。"""
    items = []
    for iid in sorted(ids, reverse=True):
        issue = load_issue(iid)
        if not issue:
            continue
        pub = dt.datetime.fromisoformat(iid).replace(hour=8, tzinfo=TZ) + dt.timedelta(days=1)
        items.append(f'''  <item>
    <title>{e(f"信託暨資產傳承雙週報 第 {issue.get('issue_no')} 期（{issue.get('period')}）")}</title>
    <link>{e(link(iid))}</link>
    <guid isPermaLink="false">trust-biweekly-{iid}</guid>
    <pubDate>{format_datetime(pub)}</pubDate>
    <description><![CDATA[{render(issue)}]]></description>
  </item>''')
    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <title>信託暨資產傳承雙週報</title>
  <link>{e(SITE)}</link>
  <description>每兩週自動彙整的信託暨資產傳承新聞</description>
  <language>zh-tw</language>
{chr(10).join(items)}
</channel></rss>
'''
    (ROOT / "feed.xml").write_text(xml, encoding="utf-8")


def build(ids: list[str]) -> None:
    EMAIL_DIR.mkdir(exist_ok=True)
    listed = []
    if (ROOT / "issue-list.json").exists():
        d = json.loads((ROOT / "issue-list.json").read_text(encoding="utf-8"))
        listed = sorted(d.get("issues", []) if isinstance(d, dict) else d)
    for iid in ids:
        issue = load_issue(iid)
        if issue:
            (EMAIL_DIR / f"{iid}.html").write_text(render(issue), encoding="utf-8")
    # 清掉已不在網站上的舊期概覽
    for p in EMAIL_DIR.glob("????-??-??.html"):
        if p.stem not in listed:
            p.unlink()
    if listed:
        latest = load_issue(listed[-1])
        if latest:
            (EMAIL_DIR / "latest.html").write_text(render(latest), encoding="utf-8")
    write_feed(listed)


if __name__ == "__main__":
    want = sys.argv[1:]
    if not want and (ROOT / "issue-list.json").exists():
        d = json.loads((ROOT / "issue-list.json").read_text(encoding="utf-8"))
        want = d.get("issues", []) if isinstance(d, dict) else d
    build(want)
    print(f"已產生概覽：{', '.join(want) or '（無）'}")
