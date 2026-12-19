# SHU ICS 課程表與 Obsidian 匯出測試手冊

本文件整理本機端與 GitHub Actions 的完整安全測試流程（所有測試步驟均不會誤改既有的 Obsidian 筆記）。

---

## 1. 環境準備

```bash
cd <你的 ics-course-table 路徑>
git pull
pip install -r requirements.txt
```

---

## 2. 測試世新 Google 行事曆與雙階段排程（`calendar_check.py`）

```bash
# 列出解析到的各學期開學日、期中／期末考與假日數
python3 calendar_check.py --list

# 模擬「開學第一週後」(115-1 開學日 2026-09-14 + 7 天) → 應回傳 should_scrape: true (phase: post_week1)
python3 calendar_check.py --date 2026-09-21

# 模擬「開學前」(115-2 開學前 3 週週一) → 應回傳 should_scrape: true (phase: pre_semester)
python3 calendar_check.py --date 2027-02-01

# 模擬今日（非關鍵期間）→ 應回傳 should_scrape: false (phase: idle)
python3 calendar_check.py
```

**驗收重點**：
- `--list` 能正確列出 `114-2`、`115-1`、`115-2` 等學期與開學日。
- 開學前視窗（−42 ～ 0 天）與開學第一週後視窗（+7 ～ +21 天）於排程日回傳 `should_scrape: true`，其餘日期回傳 `false`。

---

## 3. 測試開課系統爬蟲（`scrape.py`）

```bash
# 輸出到暫存檔，不覆寫 repo 原本檔案與 config.json
python3 scrape.py --year 115 --semester 1 --output /tmp/test_115-1.json --no-update-config

# 確認 114-2 週四超過 10 筆的自動細分與合開課合併
python3 scrape.py --year 114 --semester 2 --output /tmp/test_114-2.json --no-update-config
```

**驗收重點**：
- `115-1` 總課程數約 40 門（`A07` 32 筆＋過濾去重後之 `AC1` 課程），log 顯示自動排除 `JCOM-129-09-A1`（備註 `口傳甲`）。
- `114-2` 週四觸發自動依年級細分，合開課教師正確合併且不重複（如 `吳林展 / 黃昭謀`、`楊志宏 / 吳林展`）。
- 課名開頭多餘的 `0` 已清理，`className` 統一帶「資傳」前綴（如 `資傳一甲`、`資傳二年級`、`傳播學院`）。

---

## 4. 安全測試 Obsidian 匯出（`export_obsidian.py` / `sync_obsidian.sh`）

### 步驟 A：先用 `--dry-run` 預覽對 `~/dev/Vault/SHU` 的動作（不寫任何檔案）
```bash
./sync_obsidian.sh --year 115 --semester 1 --dry-run
```
確認終端機列出的「建立新筆記／更新大綱區塊」清單與 `000-shu-courses.md` YAML 片段符合預期。

### 步驟 B：先匯出到暫存資料夾實際打開檢查格式
```bash
python3 export_obsidian.py --year 115 --semester 1 --out /tmp/test-vault-shu
python3 export_obsidian.py --year 114 --semester 2 --out /tmp/test-vault-shu
```

**檢查 `/tmp/test-vault-shu/` 產出**：
- `115-1-ICS.md`：
  - YAML frontmatter 欄位齊全（`type: resource`, `area: SHU`, `tags: [SHU, course-table]`）。
  - 表格內授課老師維持純文字，**無 `[[ ]]`**。
- `115-1-DMIP/115-1-DMIP.md`（口傳甲兼開課）、`115-1-PDIP/115-1-PDIP.md`、`115-1-Internship1/115-1-Internship1.md`：
  - 個人筆記一併收錄他系兼開課。
  - 符合 `based_on_spec: v3.8.1` 範本，含 `> [!apa]` 原始換行參考書目與每週進度表（含原始日期區間）。
- `114-2-QRM/114-2-QRM.md`、`114-2-DCIVaM/114-2-DCIVaM.md`、`114-2-TDSE/114-2-TDSE.md`：
  - 舊學期自動設 `status: archive`。
  - 合開課自動設 `role: 合開`，且 `co_instructor`、`participants`、`related` 皆正確帶入 `[[黃昭謀]]`／`[[楊志宏]]`（不含本人）。
- 終端機印出的 `SHU/000-shu-courses.md` YAML 片段：
  - `first_class`、`weekday`、`start_time`、`end_time`、`room`、`holidays` 皆已自動推算，且未修改原檔。

### 步驟 C：測試既有筆記防覆蓋保護與大綱快取
1. 手動編輯 `/tmp/test-vault-shu/115-1-PDIP/115-1-PDIP.md`，在 `## 核心文件與書單` 區塊新增一行自訂測試文字（例如 `- **課程大綱**：[[測試保留]]`）。
2. 重新執行一次匯出：
   ```bash
   python3 export_obsidian.py --year 115 --semester 1 --out /tmp/test-vault-shu
   ```
3. **驗收重點**：
   - 剛剛手寫的文字、YAML frontmatter 與下方三個 Dataview 區塊**完全保留**。
   - 僅 `<!-- AUTO-SYLLABUS:START -->` ～ `<!-- AUTO-SYLLABUS:END -->` 區塊被更新。
   - 第二次執行會直接命中 `.cache/syllabus/` 快取，不會重複發送 HTTP GET 給學校伺服器。
4. 測試完畢可刪除暫存目錄：
   ```bash
   rm -rf /tmp/test-vault-shu /tmp/test_115-1.json /tmp/test_114-2.json
   ```

### 步驟 D：正式同步到本機 Obsidian Vault
```bash
# 預設輸出至 ~/dev/Vault/SHU
./sync_obsidian.sh --year 115 --semester 1

# 如需另存 000-shu-courses.md 的 YAML 片段到暫存檔
python3 export_obsidian.py --year 115 --semester 1 --snippet-out /tmp/shu-courses-snippet.yaml
```

---

## 5. 測試 GitHub Actions 排程（`.github/workflows/scrape.yml`）

1. 開啟 GitHub Repo → **Actions** → **Scrape Course Data** → 點選 **Run workflow**。
2. `year` 與 `semester` 欄位留空直接執行，確認：
   - `Check SHU Google Calendar schedule` 步驟能自動偵測學年與學期。
   - `Run scraper` 步驟成功抓取並更新 `course_<學期>.json` 與 `config.json`（若有資料異動會自動 commit）。
