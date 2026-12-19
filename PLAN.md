# SHU ICS 課程表爬蟲與 Obsidian 同步架構

## 專案概述

世新大學資訊傳播學系（ICS）開課系統自動化爬蟲與個人 Obsidian 教學管理匯出工具：

- **開課查詢系統**：`https://ap4.shu.edu.tw/stu1/stu1/sc01021.aspx`
- **課程大綱頁面**：`https://ap4.shu.edu.tw/stu1/stu1/SC01021EDT.aspx?course_key=<id>`
- **資傳系師資來源**：
  - 專任師資：`https://ics.wp.shu.edu.tw/%e5%b0%88%e4%bb%bb%e5%b8%ab%e8%b3%87/`
  - 兼任教師：`https://ics.wp.shu.edu.tw/%e5%b8%ab%e8%b3%87%e9%99%a3%e5%ae%b9/%e5%85%bc%e4%bb%bb%e6%95%99%e5%b8%ab/`
  - 退休教師：`https://ics.wp.shu.edu.tw/ic-retiredteachers/15589/`（供回溯爬取過去學期課程）
- **世新行事曆來源**：`https://www.shu.edu.tw/Student-Calender.aspx` 內嵌之公開 Google Calendar `.ics` feed
- **更新方式**：GitHub Actions 每日輕量檢查行事曆，於「開學前」與「開學第一週後」自動爬取並更新公開課表 JSON 與 `config.json`；本機再透過 `sync_obsidian.sh` 匯出至 Obsidian Vault。

---

## 核心模組說明

| 檔案 | 用途 |
| --- | --- |
| `calendar_check.py` | 抓取世新大學公開 Google 行事曆 `.ics`，解析各學期開學日、期中／期末考與放假日，並判斷雙階段排程是否應觸發爬蟲 |
| `scrape.py` | 資傳系 (`A07`) + 新聞傳播學院 (`AC1`) 課程爬蟲，含自動分頁細分、動態師資名單、備註過濾他系、合開／循環課去重合併、自動維護 `config.json` |
| `export_obsidian.py` | 本機 Obsidian 匯出腳本：產出全系總表 `<學期>-ICS.md`、個人課程主控台 Folder Note（含快取抓大綱與防覆蓋更新）、印出 `000-shu-courses.md` YAML 片段 |
| `course_codes.json` | 個人課程英文簡碼對照表（如 `INFO-434` → `DCIVaM`） |
| `sync_obsidian.sh` | 本機一鍵 `git pull` + 執行 `export_obsidian.py` 的包裝腳本 |
| `.github/workflows/scrape.yml` | GitHub Actions 排程工作流程 |

---

## 解決的系統限制與設計細節

1. **繞過 ASP.NET 10 筆分頁限制**：
   - `sc01021.aspx` 的 `GRD_ASPager` 在 postback 時容易發生狀態重置。
   - `scrape.py` 改以 `SRH_day_of_wk_SRH`（星期一～日）分批查詢，並偵測 `GRD_ASPager_lblPageTotal`；若單日超過 10 筆（例如 `114-2` 週四），自動遞迴細分 `SRH_grade`（1～4 年級）→ `SRH_class_no`（班別），確保 100% 不漏課。
2. **`AC1` 新聞傳播學院課程智慧篩選**：
   - 動態抓取系網專／兼任師資名單後，對 `AC1` 逐師查詢。
   - 若備註含「資傳」則保留；若含他系關鍵字（如 `口傳甲`、`電影組`、`新聞` 等）且不含「資傳」則排除（公開網頁課表排除，Obsidian 個人匯出則會一併收錄）。
3. **合開課與循環課合併**：
   - 依 `(code, day, periods)` 分組，教師名單採有序去重後以 `" / "` 連接，同時正確合併合開課（如 `吳林展 / 黃昭謀`）並消除循環課重複列。
4. **世新 Google 行事曆雙階段自動排程**：
   - **開學前（開學日 −42 ～ 0 天）**：每週一、四自動預抓新學期課表。
   - **開學第一週後（開學日 +7 ～ +21 天）**：加退選底定期間（第 7、8、14、21 天與週一、四）自動重新抓取定版。
   - 非關鍵期間自動跳過，亦支援 `workflow_dispatch` 手動觸發。

---

## Obsidian 匯出產出規格（`export_obsidian.py`）

預設輸出目錄為本機 `~/dev/Vault/SHU`（可透過 `--out` 覆寫），執行時會產出以下三類內容（不寫入公開 repo）：

### (A) 全系開課總表：`~/dev/Vault/SHU/<學年>-<學期>-ICS.md`
- 例：`115-1-ICS.md`
- 包含 YAML frontmatter（`filename`, `title`, `date`, `type: resource`, `status: active`, `semester`, `area: SHU`, `tags: [SHU, course-table]`）。
- 內文為 13 欄 Markdown 表格（開課系級、課程簡碼、授課語言、學科中英文名含大綱連結、年別、學分、選別、授課老師、星期、節次、教室、週別、備註）。
- 授課老師姓名維持純文字，**不加 `[[ ]]`**，避免反向連結洗版人物卡。

### (B) 個人課程主控台（Folder Note）：`~/dev/Vault/SHU/<學期>-<簡碼>/<學期>-<簡碼>.md`
- 連同傳播學院／他系兼開課一併收錄（如 `115-1-DMIP` 口傳甲、`115-1-PDIP`、`115-1-Internship1`；`114-2-QRM`、`114-2-DCIVaM`、`114-2-TDSE`）。
- 簡碼對照優先依 `course_codes.json`（`DMIP`, `PDIP`, `Internship1`, `Intern`, `DCIVaM`, `ICGA`, `QRM`, `TDSE`）。
- 符合 `based_on_spec: v3.8.1` 範本：
  - 合開課自動設 `role: 合開`，並將合開教師以 `[[教師姓名]]`（不含本人）填入 `co_instructor`、`participants` 與 `related`。
  - 舊學期設 `status: archive`，當學期／下學期設 `status: active`。
  - 自動抓取並快取 `SC01021EDT.aspx?course_key=<id>`（存於 `.cache/syllabus/`，間隔 0.7 秒），於 `<!-- AUTO-SYLLABUS:START -->` ～ `<!-- AUTO-SYLLABUS:END -->` 區塊寫入中英文課程概要、教學目標、授課方式、成績評定、每週進度表（含原始日期區間）與 `> [!apa]` 原文參考書目。
  - **防覆蓋保護**：既有檔案絕不整檔覆蓋，只替換 `AUTO-SYLLABUS` 標記區間（舊檔無標記時插入於內文第一個 `---` 水平線之前，不動既有 YAML、手寫區與 Dataview），支援 `--dry-run`。

### (C) `SHU/000-shu-courses.md` 對應 YAML 片段（僅印出／選配另存，不覆寫原檔）
- 自動填入 `id`、`name`、`course_code`、`role`、`co_instructor`、`folder`、`code`、`active`、`first_class`、`weekday`、`start_time`、`end_time`、`room`、`total_weeks`、`remind_days` 及對應星期的世新行事曆 `holidays`。

---

## 常用指令

### 1. 檢查行事曆與排程狀態
```bash
python3 calendar_check.py --list
python3 calendar_check.py --date 2026-09-21
```

### 2. 手動執行爬蟲（會自動更新 `course_<學期>.json` 與 `config.json`）
```bash
pip install -r requirements.txt
python3 scrape.py --year 115 --semester 1
```

### 3. 本機匯出至 Obsidian（預設 `~/dev/Vault/SHU`）
```bash
# 先預覽不寫入
./sync_obsidian.sh --year 115 --semester 1 --dry-run

# 正式匯出（含抓大綱並快取於 .cache/syllabus/）
./sync_obsidian.sh --year 115 --semester 1

# 指定其他輸出路徑或教師
python3 export_obsidian.py --year 114 --semester 2 --out ~/dev/Vault/SHU --teacher 吳林展
```
