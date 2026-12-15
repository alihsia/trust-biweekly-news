# 信託暨資產傳承雙週報（trust-biweekly-news）

每天自動收新聞，每兩週自動篩選、撰寫並發布到 GitHub Pages，全程不需人工。
網址：`https://alihsia.github.io/trust-biweekly-news/`

## 開通步驟（一次就好）

**1. 建立 repo**
GitHub 右上角「+」→ New repository → Repository name 填 `trust-biweekly-news` → 選 **Public**（免費帳號的 Pages 需要公開 repo）→ 勾選「Add a README file」→ Create repository。

**2. 上傳檔案**
repo 首頁 → Add file → Upload files → 把解壓後資料夾裡的**所有東西**拖進去 → Commit changes。
`.github` 是隱藏資料夾：Mac 在 Finder 按 `Cmd + Shift + .` 顯示後一起拖進去。上傳後首頁要看得到 `.github` 資料夾。

**3. 存 Gemini API key**
Settings → Secrets and variables → Actions → New repository secret
Name：`GEMINI_API_KEY`　Secret：貼上 Google AI Studio 複製的 key → Add secret。

**4. 開寫入權限**
Settings → Actions → General → 最下方 Workflow permissions 選 **Read and write permissions** → Save。

**5. 開 GitHub Pages**
Settings → Pages → Source 選 **Deploy from a branch** → Branch 選 `main`、資料夾 `/ (root)` → Save。約 1 分鐘後網址生效（第一期出刊前會顯示「第一期尚未產出」）。

**6. 試跑**
Actions 分頁（如果看到啟用提示，按 enable）
→「每日新聞收集」→ Run workflow，跑完看紀錄裡「抓到 N 筆，新增 N 筆」
→「雙週報產出」→ Run workflow（第一期不用勾 force），會用補抓機制撈過去兩週的新聞，直接產出第 1 期。

之後就全自動：每天 08:07、20:07 收集，每兩週的週一凌晨出刊。

## 運作方式

| 時間（台北） | Workflow | 做什麼 |
|---|---|---|
| 每天 08:07、20:07 | 每日新聞收集 | Google News 關鍵字搜尋（中英文約 50 條）＋選填的 Google Alerts／RSS → 去重（同網址、不同媒體轉載的相似標題）→ 規則初評分數 → **AI 初篩新增的新聞並存下結果** → 存進 `data/archive.jsonl`（保留 45 天） |
| 每週一 02:23 | 雙週報產出 | 距離上一期滿 14 天才出刊（例如 12/13 之後是 12/28 出刊）。沿用每日初篩結果 → 候選不足就補抓 → 讀全文 → 依 ①事件 ②創新 ③影響 撰寫 → 寫入 `issues/<期末日>.json`、更新 `issue-list.json`、只留最近 4 期 |

雙週出刊約 5–10 分鐘；每日收集多 1–3 分鐘。改了 `config/prompt_screen.md` 之後，下一次每日收集會用新標準把近期新聞全部重篩一次（多跑 15–20 分鐘）。

**候選不足的保底機制**：某主題達標候選少於 4 則 → 用日期條件把整整兩週重搜一次，並加入外圍關鍵字（長照、退休規劃，見 `keywords.yml` 的 `backup`）→ 還不到 2 則就把門檻從 7 分逐步降到 4 分 → 仍然沒有就顯示「本期無重要動態」，不硬湊。
每期的候選數、是否補抓、使用的門檻、每則評分理由記在 `data/runs/<期末日>.json`。

**去重**：同一事件只收一則，跨主題也一樣。

**出問題時**：自動開一個標籤為 `pipeline-alert` 的 Issue（GitHub 會寄信）：多數來源抓取失敗、連續約 2 天幾乎沒有新新聞、AI 呼叫失敗、某期完全沒收錄。Gemini 失敗時照樣出刊，改為規則排序清單版。

**網站**：最多顯示 4 期，刊頭右側可切換；主題只有 1 則時卡片撐滿整列；不被搜尋引擎收錄。

## 想調整時改哪裡

| 想做的事 | 改這個檔 |
|---|---|
| 增減關鍵字、調權重、排除某類新聞 | `config/keywords.yml` |
| 加 Google Alerts 或其他 RSS、調整媒體等級 | `config/sources.yml` |
| 每主題則數、門檻、保留期數、Gemini 模型 | `config/settings.yml` |
| 收錄範圍與評分標準 | `config/prompt_screen.md` |
| 撰寫格式與語氣 | `config/prompt_write.md`、`config/style_examples.json` |

手動補出某一期：Actions →「雙週報產出」→ Run workflow，勾 force，end_date 填該期的週日。

## 注意

- Gemini 免費層的輸入資料可能被 Google 用於改進產品；這條管線只送公開新聞，請勿加入行內資料。
- GitHub 排程尖峰時段可能延遲數十分鐘，不影響結果。
