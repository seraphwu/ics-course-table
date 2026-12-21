#!/usr/bin/env python3
"""
SHU ICS → Obsidian 自動匯出工具

輸出三種內容：
  (A) 全系開課總表：<out>/<year>-<semester>-ICS.md（老師姓名維持純文字，不加 [[ ]]）
  (B) 個人課程主控台（Folder Note）：<out>/<id>/<id>.md
      - 連同傳播學院／他系兼開課一併收錄
      - 自動抓取並快取 SC01021EDT.aspx 課程大綱（中英文概要、教學目標、授課方式、成績評定、
        每週進度表、原始換行參考書目）
      - 防覆蓋保護：若檔案已存在，絕不整檔覆蓋，僅更新 <!-- AUTO-SYLLABUS:START --> ～
        <!-- AUTO-SYLLABUS:END --> 區塊（若舊檔無標記則插入於第一個 --- 水平線之前）
  (C) 印出（或另存）對應 SHU/000-shu-courses.md 的 YAML 片段，不直接修改該檔
"""

import argparse
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

import calendar_check
import scrape

TZ_TAIPEI = dt.timezone(dt.timedelta(hours=8))

AUTO_START = "<!-- AUTO-SYLLABUS:START -->"
AUTO_END = "<!-- AUTO-SYLLABUS:END -->"

DAY_NUM_TO_ZH = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 0: "日"}
DAY_NUM_TO_PY_WEEKDAY = {1: 0, 2: 1, 3: 2, 4: 3, 5: 4, 6: 5, 0: 6}

PERIOD_TIME_MAP = {
    "1": ("08:10", "09:00"),
    "2": ("09:10", "10:00"),
    "3": ("10:10", "11:00"),
    "4": ("11:10", "12:00"),
    "5": ("12:10", "13:00"),
    "6": ("13:10", "14:00"),
    "7": ("14:10", "15:00"),
    "8": ("15:10", "16:00"),
    "9": ("16:10", "17:00"),
    "10": ("17:10", "18:00"),
    "11": ("18:10", "19:00"),
    "12": ("19:10", "20:00"),
    "13": ("20:10", "21:00"),
    "14": ("21:10", "22:00"),
}


def load_course_map(map_path: Path) -> Dict[str, Dict[str, str]]:
    if map_path.exists():
        with open(map_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {
            "by_code_prefix": data.get("by_code_prefix", {}),
            "by_name": data.get("by_name", {}),
        }
    return {"by_code_prefix": {}, "by_name": {}}


def resolve_course_slug(course: Dict, course_map: Dict[str, Dict[str, str]]) -> str:
    """決定課程英文簡碼：先查對照表，再由英文課名取首字母縮寫，最後退回課號前綴"""
    code = course.get("code", "")
    name = course.get("name", "")
    name_en = course.get("nameEn", "")

    # 1. 優先依中文課名對照（避免跨學期課號改碼時失效）
    if name in course_map["by_name"]:
        return course_map["by_name"][name]

    # 2. 依課號前綴（例如 INFO-434）
    m_prefix = re.match(r"^([A-Z]+-\d+)", code)
    prefix = m_prefix.group(1) if m_prefix else code
    if prefix and prefix in course_map["by_code_prefix"]:
        return course_map["by_code_prefix"][prefix]
    if code and code in course_map["by_code_prefix"]:
        return course_map["by_code_prefix"][code]

    # 3. 依英文課名產生縮寫（忽略常見介系詞）
    if name_en:
        stop_words = {"of", "in", "on", "to", "for", "and", "the", "a", "an", "with", "at", "by"}
        words = re.findall(r"[A-Za-z0-9]+", name_en)
        initials = "".join(w[0].upper() for w in words if w.lower() not in stop_words)
        if 2 <= len(initials) <= 8:
            return initials

    # 4. 退回課號前綴
    return re.sub(r"[^A-Za-z0-9_-]", "", prefix or code or "COURSE")


def extract_element_text(soup: BeautifulSoup, elem_id: str) -> str:
    """擷取指定 ID 元素文字，完整保留 <br> 換行"""
    el = soup.find(id=elem_id)
    if not el:
        return ""
    for br in el.find_all("br"):
        br.replace_with("\n")
    raw = el.get_text()
    lines = [line.rstrip() for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    # 去除前後完全空白的行，保留中間換行結構
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def fetch_syllabus(
    course_key: str,
    cache_dir: Path,
    delay: float = 0.7,
    refresh: bool = False,
) -> Optional[Dict]:
    """抓取並快取 SC01021EDT.aspx 課程大綱"""
    if not course_key:
        return None

    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"{course_key}.json"

    if cache_file.exists() and not refresh:
        with open(cache_file, "r", encoding="utf-8") as f:
            return json.load(f)

    url = f"{scrape.SYLLABUS_BASE_URL}SC01021EDT.aspx?course_key={course_key}"
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20,
        )
        resp.raise_for_status()
        resp.encoding = "utf-8"
        soup = BeautifulSoup(resp.text, "html.parser")

        weekly = []
        for i in range(1, 21):
            w_date = extract_element_text(soup, f"week{i}").strip()
            w_desc = extract_element_text(soup, f"REC_syllabus{i}").strip()
            if w_date or w_desc:
                weekly.append({
                    "week": i,
                    "date_range": w_date,
                    "content": w_desc,
                })

        # 解析基本核心能力 / 系核心能力（紅字代表該課程對應之核心能力）
        core_competencies = []
        grd = soup.find("table", id="GRD_DataGrid")
        if grd:
            for tr in grd.find_all("tr")[1:]:
                tds = tr.find_all("td")
                if len(tds) < 2:
                    continue
                name_td, desc_td = tds[0], tds[1]
                c_name = name_td.get_text(" ", strip=True)
                c_desc = desc_td.get_text(" ", strip=True)
                red_font = name_td.find("font", color=re.compile(r"red|#ff0000", re.I))
                red_style = bool(re.search(r"color\s*:\s*(red|#ff0000)", str(name_td), re.I))
                selected = bool(red_font or red_style)
                if c_name or c_desc:
                    core_competencies.append({
                        "name": c_name,
                        "description": c_desc,
                        "selected": selected,
                    })

        # 解析聯合國永續發展目標 (SDGs)
        sdgs: List[int] = []
        sdg_wrap = soup.find(id="dl_ShowSDGS")
        if sdg_wrap:
            for inp in sdg_wrap.find_all(["input", "img"]):
                src = inp.get("src", "")
                m_sdg = re.search(r"SDG-[A-Z]-0*(\d+)", src, re.I)
                if m_sdg:
                    num = int(m_sdg.group(1))
                    if num not in sdgs:
                        sdgs.append(num)
        sdgs.sort()

        syllabus = {
            "course_key": course_key,
            "url": url,
            "fetched_at": dt.datetime.now(TZ_TAIPEI).isoformat(timespec="seconds"),
            "name_raw": extract_element_text(soup, "REC_cr_name"),
            "code": extract_element_text(soup, "REC_disp_cr_code"),
            "class_group": extract_element_text(soup, "REC_class_code"),
            "credits": extract_element_text(soup, "REC_crd_num"),
            "hours": extract_element_text(soup, "REC_hour"),
            "yepg_sel": extract_element_text(soup, "REC_yepg_sel"),
            "term": extract_element_text(soup, "REC_term"),
            "teacher": extract_element_text(soup, "REC_teach_code"),
            "profile_zh": extract_element_text(soup, "REC_profile"),
            "profile_en": extract_element_text(soup, "REC_profile_eng"),
            "core_competencies": core_competencies,
            "objectives": extract_element_text(soup, "REC_scenario1"),
            "methods": extract_element_text(soup, "REC_scenario2"),
            "grading": extract_element_text(soup, "REC_scenario3"),
            "references": extract_element_text(soup, "REC_scenario4"),
            "weekly": weekly,
            "sdgs": sdgs,
        }

        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump(syllabus, f, ensure_ascii=False, indent=2)

        if delay > 0:
            time.sleep(delay)
        return syllabus
    except Exception as e:
        print(f"  警告: 無法抓取大綱 course_key={course_key} ({e})", file=sys.stderr)
        return None


def format_periods_display(periods: List[str]) -> Tuple[str, str, str]:
    """回傳 (節次範圍文字, 開始時間, 結束時間)"""
    if not periods:
        return "", "", ""
    p_first = str(periods[0]).strip()
    p_last = str(periods[-1]).strip()
    label = f"{p_first}~{p_last}" if len(periods) > 1 else p_first
    start_t = PERIOD_TIME_MAP.get(p_first, ("", ""))[0]
    end_t = PERIOD_TIME_MAP.get(p_last, ("", ""))[1]
    return label, start_t, end_t


def format_schedule_str(course: Dict) -> str:
    day_zh = DAY_NUM_TO_ZH.get(course.get("day", 0), "")
    p_label, start_t, end_t = format_periods_display(course.get("periods", []))
    if not day_zh and not p_label:
        return "待定"
    time_part = f"（{start_t}~{end_t}）" if start_t and end_t else ""
    return f"星期{day_zh} 第{p_label}節{time_part}"


def format_required_label(course: Dict, syllabus: Optional[Dict] = None) -> str:
    req = "必修" if course.get("required") else "選修"
    yt = course.get("yearType", "")
    if not yt and syllabus:
        term = syllabus.get("term", "")
        if "全" in term:
            yt = "全"
        elif "半" in term:
            yt = "半"
    if yt == "全":
        return f"{req}（全學年）"
    if yt == "半":
        return f"{req}（半學年）"
    return req


def escape_md_table(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", "<br>").strip()


def render_dept_table_md(year: str, semester: str, courses: List[Dict], today_str: str) -> str:
    """(A) 產出全系開課總表：<year>-<semester>-ICS.md（授課老師維持純文字，不加 [[ ]]）"""
    sem_id = f"{year}-{semester}"
    filename = f"{sem_id}-ICS.md"

    lines = [
        "---",
        f"filename: {filename}",
        f"title: {sem_id} 資傳系開課總表",
        f"date: {today_str}",
        "type: resource",
        "status: active",
        f'semester: "{sem_id}"',
        "area: SHU",
        "tags:",
        "  - SHU",
        "  - course-table",
        "---",
        "",
        f"# {sem_id} 資傳系開課總表",
        "",
        "| 開課系級 | 課程簡碼 | 授課語言 | 學科名稱 | 年別 | 學分 | 選別 | 授課老師 | 星期 | 節次 | 教室 | 週別 | 備註 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for c in courses:
        class_col = escape_md_table(c.get("classCodeRaw") or c.get("className", ""))
        code_col = escape_md_table(c.get("code", ""))
        lang_col = escape_md_table(c.get("lang", ""))
        name_zh = c.get("name", "")
        name_en = c.get("nameEn", "")
        url = c.get("courseUrl", "")
        title_zh = f"[{escape_md_table(name_zh)}]({url})" if url else escape_md_table(name_zh)
        title_col = f"{title_zh}<br>{escape_md_table(name_en)}" if name_en else title_zh
        year_type_col = escape_md_table(c.get("yearType", ""))
        credits_col = escape_md_table(str(c.get("credits", "")))
        req_col = "必" if c.get("required") else "選"
        # 重要：老師姓名維持純文字，絕對不加 [[ ]]
        teacher_col = escape_md_table(c.get("teacher", ""))
        day_col = DAY_NUM_TO_ZH.get(c.get("day", 0), "")
        p_label, _, _ = format_periods_display(c.get("periods", []))
        room_col = escape_md_table(c.get("room", ""))
        week_col = escape_md_table(c.get("weekFlag", ""))
        note_col = escape_md_table(c.get("note", ""))

        lines.append(
            f"| {class_col} | {code_col} | {lang_col} | {title_col} | {year_type_col} | "
            f"{credits_col} | {req_col} | {teacher_col} | {day_col} | {p_label} | "
            f"{room_col} | {week_col} | {note_col} |"
        )

    lines.append("")
    return "\n".join(lines)


def render_auto_syllabus_block(syllabus: Optional[Dict]) -> str:
    """產出 <!-- AUTO-SYLLABUS:START --> ～ <!-- AUTO-SYLLABUS:END --> 區塊"""
    lines = [
        AUTO_START,
        "## 課務系統大綱與參考書目（自動同步）",
        "",
    ]
    if not syllabus:
        lines.append("_尚無課務系統大綱資料。_")
        lines.append(AUTO_END)
        return "\n".join(lines)

    if syllabus.get("profile_zh") or syllabus.get("profile_en"):
        lines.append("### 課程概要")
        if syllabus.get("profile_zh"):
            lines.append(syllabus["profile_zh"])
            lines.append("")
        if syllabus.get("profile_en"):
            lines.append(syllabus["profile_en"])
            lines.append("")

    if syllabus.get("objectives"):
        lines.append("### 教學目標")
        lines.append(syllabus["objectives"])
        lines.append("")

    if syllabus.get("methods"):
        lines.append("### 授課方式")
        lines.append(syllabus["methods"])
        lines.append("")

    if syllabus.get("grading"):
        lines.append("### 成績評定")
        lines.append(syllabus["grading"])
        lines.append("")

    if syllabus.get("weekly"):
        lines.append("### 每週進度表")
        lines.append("| 週次與日期 | 教學內容 |")
        lines.append("| --- | --- |")
        for w in syllabus["weekly"]:
            wk_label = f"{w['week']} {w['date_range']}".strip()
            content = escape_md_table(w.get("content", ""))
            lines.append(f"| {escape_md_table(wk_label)} | {content} |")
        lines.append("")

    if syllabus.get("core_competencies"):
        lines.append("### 基本核心能力／系核心能力")
        lines.append("| 對應 | 核心能力 | 核心能力說明 |")
        lines.append("| :---: | --- | --- |")
        for cc in syllabus["core_competencies"]:
            mark = "✅" if cc.get("selected") else ""
            cname = f"**{escape_md_table(cc.get('name', ''))}**" if cc.get("selected") else escape_md_table(cc.get("name", ""))
            lines.append(f"| {mark} | {cname} | {escape_md_table(cc.get('description', ''))} |")
        lines.append("")

    if syllabus.get("references"):
        lines.append("### 參考書目")
        lines.append("> [!apa] 參考書目（原文保留）")
        for ref_line in syllabus["references"].split("\n"):
            lines.append(f"> {ref_line}" if ref_line.strip() else ">")
        lines.append("")

    if syllabus.get("sdgs"):
        lines.append("### 聯合國永續發展目標 (SDGs)")
        lines.append(", ".join(f"SDG {n}" for n in syllabus["sdgs"]))
        lines.append("")

    lines.append(AUTO_END)
    return "\n".join(lines)


def yaml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def render_folder_note_md(
    course_id: str,
    semester_id: str,
    course: Dict,
    syllabus: Optional[Dict],
    owner_teacher: str,
    status: str,
    now: dt.datetime,
) -> str:
    """(B) 建立全新的個人課程主控台 Folder Note"""
    today_str = now.strftime("%Y-%m-%d")
    ts_str = now.strftime("%Y-%m-%dT%H:%M:%S")

    teachers = [t.strip() for t in course.get("teacher", "").split("/") if t.strip()]
    co_teachers = [t for t in teachers if t != owner_teacher]
    is_co = len(co_teachers) > 0 or ("合開" in course.get("note", ""))
    role = "合開" if is_co else "正式"

    co_links = [f'"[[{t}]]"' for t in co_teachers]
    related_items = ['"[[000-shu-courses]]"'] + co_links

    name_zh = course.get("name", "")
    name_en = course.get("nameEn", "")
    if not name_en and syllabus and syllabus.get("name_raw"):
        name_lines = [ln.strip() for ln in syllabus["name_raw"].split("\n") if ln.strip()]
        if len(name_lines) >= 2:
            name_en = name_lines[1]
    credits = course.get("credits", "")
    if credits == "" and syllabus and syllabus.get("credits"):
        credits = int(syllabus["credits"]) if syllabus["credits"].isdigit() else syllabus["credits"]
    required_label = format_required_label(course, syllabus)
    class_group = course.get("classCodeRaw") or course.get("className", "")
    schedule_str = format_schedule_str(course)
    room = course.get("room", "")
    course_url = course.get("courseUrl", "") or (syllabus.get("url", "") if syllabus else "")

    lines = [
        "---",
        f"filename: {course_id}.md",
        f"title: {course_id}",
        "aliases:",
        f"  - {semester_id} {name_zh}",
    ]
    if name_en:
        lines.append(f"  - {name_en}")
    lines.extend([
        f"date: {today_str}",
        f"created: {ts_str}",
        f"updated: {ts_str}",
        "type: index",
        f"status: {status}",
        f'semester: "{semester_id}"',
        f'course_code: "{course.get("code", "")}"',
        f"course_name: {yaml_quote(name_zh)}",
        f"course_name_en: {yaml_quote(name_en)}",
        f"credits: {credits if credits != '' else 0}",
        f"required: {yaml_quote(required_label)}",
        f"class_group: {yaml_quote(class_group)}",
        f"role: {role}",
    ])

    if co_links:
        lines.append("co_instructor:")
        for cl in co_links:
            lines.append(f"  - {cl}")
        lines.append("participants:")
        for cl in co_links:
            lines.append(f"  - {cl}")
    else:
        lines.append("co_instructor: []")
        lines.append("participants: []")

    lines.extend([
        f"schedule: {yaml_quote(schedule_str)}",
        f"room: {yaml_quote(room)}",
        f"course_url: {yaml_quote(course_url)}",
        f"project: {course_id}",
        "area: SHU",
        "tags:",
        "  - SHU",
        "  - teaching",
        "  - course",
        "based_on_spec: v3.8.1",
        "related:",
    ])
    for rel in related_items:
        lines.append(f"  - {rel}")
    lines.append("---")
    lines.append("")
    lines.append(f"# {course_id}")
    lines.append("")
    lines.append("> [!info] 課程資訊")
    lines.append("> - **課程名稱**：`= this.course_name`（`= this.course_name_en`）")
    lines.append("> - **學期／課號**：`= this.semester` ｜ `= this.course_code`")
    lines.append("> - **開課班級**：`= this.class_group`（`= this.credits` 學分，`= this.required`）")
    lines.append("> - **授課性質**：`= this.role`")
    lines.append("> - **合開教師**：`= this.co_instructor`")
    lines.append("> - **時間／教室**：`= this.schedule` ｜ `= this.room`")
    if course_url:
        lines.append(f"> - **課務系統**：[課程大綱連結]({course_url})")
    else:
        lines.append("> - **課務系統**：")
    lines.append("")
    lines.append("## 核心文件與書單")
    lines.append("- **課程大綱**：")
    lines.append("- **課程書單**：")
    lines.append(f"- **備註**：{course.get('note', '')}")
    lines.append("")
    lines.append(render_auto_syllabus_block(syllabus))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 本課程未完成待辦（自動彙整）")
    lines.append("")
    lines.append("```dataview")
    lines.append("TASK")
    lines.append('FROM ""')
    lines.append("WHERE !completed AND (")
    lines.append("  file.folder = this.file.folder")
    lines.append("  OR project = this.project")
    lines.append("  OR contains(outlinks, this.file.link)")
    lines.append(")")
    lines.append("SORT due ASC")
    lines.append("```")
    lines.append("")
    lines.append("## 每週講義與教材（自動彙整）")
    lines.append("")
    lines.append("```dataview")
    lines.append("TABLE WITHOUT ID")
    lines.append('  file.link AS "講義",')
    lines.append('  date AS "日期",')
    lines.append('  status AS "狀態"')
    lines.append('FROM ""')
    lines.append("WHERE file.folder = this.file.folder")
    lines.append("  AND file.path != this.file.path")
    lines.append('  AND regexmatch("^[0-9]{2}-", file.name)')
    lines.append("SORT file.name ASC")
    lines.append("```")
    lines.append("")
    lines.append("## 行政文件與溝通紀錄（自動彙整）")
    lines.append("")
    lines.append("```dataview")
    lines.append("TABLE WITHOUT ID")
    lines.append('  file.link AS "文件",')
    lines.append('  type AS "類型",')
    lines.append('  date AS "日期",')
    lines.append('  status AS "狀態"')
    lines.append('FROM ""')
    lines.append("WHERE file.folder = this.file.folder")
    lines.append("  AND file.path != this.file.path")
    lines.append('  AND !regexmatch("^[0-9]{2}-", file.name)')
    lines.append("SORT file.name ASC")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def merge_into_existing_note(existing_text: str, auto_block: str) -> str:
    """
    非破壞性更新既有 Folder Note：
    1. 若已有 <!-- AUTO-SYLLABUS:START --> ... <!-- AUTO-SYLLABUS:END -->，僅替換該區間。
    2. 若無標記，插入在內文（YAML frontmatter 之後）的第一個 '---' 水平線之前，
       不動既有 YAML、手寫內容與 Dataview。
    """
    if AUTO_START in existing_text and AUTO_END in existing_text:
        pattern = re.compile(
            re.escape(AUTO_START) + r".*?" + re.escape(AUTO_END),
            re.S,
        )
        return pattern.sub(lambda _: auto_block, existing_text, count=1)

    # 跳過 YAML frontmatter
    body_start = 0
    if existing_text.startswith("---"):
        fm_end = existing_text.find("\n---", 3)
        if fm_end != -1:
            body_start = fm_end + 4

    hr_match = re.search(r"\n---\s*\n", existing_text[body_start:])
    if hr_match:
        insert_pos = body_start + hr_match.start()
        return (
            existing_text[:insert_pos].rstrip()
            + "\n\n"
            + auto_block
            + "\n\n"
            + existing_text[insert_pos:].lstrip("\n")
        )

    return existing_text.rstrip() + "\n\n" + auto_block + "\n"


def infer_first_class_date(
    year: str,
    semester: str,
    course_day: int,
    syllabus: Optional[Dict],
    cal_info: Optional[Dict],
) -> str:
    """從大綱第 1 週日期區間或行事曆開學日，推算該門課第一次上課日期 (YYYY-MM-DD)"""
    py_wd = DAY_NUM_TO_PY_WEEKDAY.get(course_day)
    if py_wd is None:
        return ""

    base_monday: Optional[dt.date] = None
    # 1. 優先使用行事曆開學日（通常為週一）
    if cal_info and cal_info.get("start_date"):
        sd = cal_info["start_date"]
        if isinstance(sd, str):
            sd = dt.datetime.strptime(sd, "%Y-%m-%d").date()
        # 找該週的週一
        base_monday = sd - dt.timedelta(days=sd.weekday())
    # 2. 否則嘗試解析大綱 week1 如 (9/13~9/19)
    elif syllabus and syllabus.get("weekly"):
        w1 = syllabus["weekly"][0].get("date_range", "")
        m = re.search(r"(\d{1,2})/(\d{1,2})", w1)
        if m:
            month, day = int(m.group(1)), int(m.group(2))
            greg_year = int(year) + 1911 if semester == "1" else int(year) + 1912
            d0 = dt.date(greg_year, month, day)
            # 若 d0 是週日，往後 1 天就是週一
            base_monday = d0 + dt.timedelta(days=1) if d0.weekday() == 6 else d0 - dt.timedelta(days=d0.weekday())

    if not base_monday:
        return ""

    first_date = base_monday + dt.timedelta(days=py_wd)
    return first_date.isoformat()


def find_course_holidays(course_day: int, cal_info: Optional[Dict], total_weeks: int = 16) -> List[str]:
    """從世新行事曆萃取出落於該課程上課星期且在學期週數內的放假日"""
    if not cal_info or not cal_info.get("holidays") or not cal_info.get("start_date"):
        return []
    py_wd = DAY_NUM_TO_PY_WEEKDAY.get(course_day)
    if py_wd is None:
        return []
    sd = cal_info["start_date"]
    if isinstance(sd, str):
        sd = dt.datetime.strptime(sd, "%Y-%m-%d").date()
    end_d = sd + dt.timedelta(days=total_weeks * 7)

    result = []
    for h in cal_info["holidays"]:
        hd = dt.datetime.strptime(h["date"], "%Y-%m-%d").date()
        if sd <= hd <= end_d and hd.weekday() == py_wd:
            result.append(h["date"])
    return sorted(set(result))


def render_shu_courses_yaml_snippet(entries: List[Dict]) -> str:
    """(C) 產出 SHU/000-shu-courses.md 對應的 YAML 片段"""
    lines = []
    for e in entries:
        lines.append(f"- id: {e['id']}")
        lines.append(f"  name: {e['name']}")
        lines.append(f'  course_code: "{e["course_code"]}"')
        lines.append(f"  role: {e['role']}")
        if e["co_instructor"]:
            lines.append(f"  co_instructor: {e['co_instructor']}")
        else:
            lines.append('  co_instructor: ""')
        lines.append(f"  folder: {e['folder']}")
        lines.append(f"  code: {e['code']}")
        lines.append(f"  active: {'true' if e['active'] else 'false'}")
        lines.append(f'  first_class: "{e["first_class"]}"')
        lines.append(f'  weekday: "{e["weekday"]}"')
        lines.append(f'  start_time: "{e["start_time"]}"')
        lines.append(f'  end_time: "{e["end_time"]}"')
        lines.append(f'  room: "{e["room"]}"')
        lines.append(f"  total_weeks: {e['total_weeks']}")
        lines.append(f"  remind_days: {e['remind_days']}")
        if e["holidays"]:
            h_str = ", ".join(f'"{d}"' for d in e["holidays"])
            lines.append(f"  holidays: [{h_str}]")
        else:
            lines.append("  holidays: []")
        lines.append("  no_slide_weeks: []")
    return "\n".join(lines)


def determine_semester_status(year: str, semester: str, cal_info: Optional[Dict], today: dt.date) -> Tuple[str, bool]:
    """回傳 (status: 'active'|'archive', is_active: bool)"""
    if cal_info and cal_info.get("start_date"):
        sd = cal_info["start_date"]
        if isinstance(sd, str):
            sd = dt.datetime.strptime(sd, "%Y-%m-%d").date()
        # 開學日 + 150 天內或尚未開學 → active；更早以前 → archive
        is_active = today <= (sd + dt.timedelta(days=150))
        return ("active" if is_active else "archive"), is_active
    cur_y, cur_t = calendar_check.infer_semester_from_start_date(today)
    is_active = (int(year), int(semester)) >= (int(cur_y), int(cur_t))
    return ("active" if is_active else "archive"), is_active


def main():
    parser = argparse.ArgumentParser(description="SHU ICS → Obsidian Markdown 匯出工具")
    parser.add_argument("--year", help="學年（未指定時由行事曆自動判斷）")
    parser.add_argument("--semester", help="學期 1 或 2（未指定時由行事曆自動判斷）")
    parser.add_argument("--out", default="~/dev/Vault/SHU", help="Obsidian Vault SHU 目錄 (預設: ~/dev/Vault/SHU)")
    parser.add_argument("--teacher", default="吳林展", help="個人授課筆記的教師姓名 (預設: 吳林展)")
    parser.add_argument("--course-map", default="course_codes.json", help="課程英文簡碼對照表 JSON")
    parser.add_argument("--cache-dir", default=".cache/syllabus", help="大綱快取目錄 (預設: .cache/syllabus)")
    parser.add_argument("--delay", type=float, default=0.7, help="抓大綱請求間隔秒數 (預設: 0.7)")
    parser.add_argument("--refresh-syllabus", action="store_true", help="忽略快取重新抓取大綱")
    parser.add_argument("--no-fetch-personal", action="store_true", help="不連網補抓他系兼開課，僅使用本地 JSON")
    parser.add_argument("--snippet-out", help="另將 000-shu-courses.md YAML 片段存至指定檔案")
    parser.add_argument("--dry-run", action="store_true", help="預覽將建立/更新的檔案，不實際寫入磁碟")
    args = parser.parse_args()

    now = dt.datetime.now(TZ_TAIPEI)
    today = now.date()
    today_str = today.isoformat()

    if args.year and args.semester:
        year, semester = str(args.year), str(args.semester)
    else:
        year, semester = scrape.detect_default_semester()

    sem_id = f"{year}-{semester}"
    out_dir = Path(args.out).expanduser()
    cache_dir = Path(args.cache_dir)
    course_map = load_course_map(Path(args.course_map))
    json_path = Path(f"course_{sem_id}.json")

    print(f"=== SHU → Obsidian 匯出 ({sem_id}) ===")
    print(f"目標目錄: {out_dir}")
    print(f"教師篩選: {args.teacher}")
    if args.dry_run:
        print("模式: DRY-RUN（僅預覽，不寫入檔案）")
    print()

    # 取得世新行事曆資訊
    cal_info = None
    try:
        cal_info = calendar_check.get_semester_calendar_info(year, semester)
        if cal_info:
            print(f"行事曆開學日: {cal_info['start_date']}（假日 {len(cal_info['holidays'])} 天）")
    except Exception as e:
        print(f"警告: 無法讀取世新行事曆 ({e})", file=sys.stderr)

    status, is_active = determine_semester_status(year, semester, cal_info, today)

    # 讀取全系課程 JSON
    dept_courses: List[Dict] = []
    if json_path.exists():
        with open(json_path, "r", encoding="utf-8") as f:
            dept_courses = json.load(f).get("courses", [])
        print(f"已載入 {json_path}（{len(dept_courses)} 門課）")
    else:
        print(f"提示: 找不到 {json_path}，跳過全系總表匯出（可先執行 python3 scrape.py --year {year} --semester {semester}）")

    # (A) 輸出全系開課總表：<out>/<year>-<semester>-ICS.md
    if dept_courses:
        dept_md_path = out_dir / f"{sem_id}-ICS.md"
        dept_md_content = render_dept_table_md(year, semester, dept_courses, today_str)
        if args.dry_run:
            print(f"[DRY-RUN] 將寫入全系總表: {dept_md_path} ({len(dept_courses)} 門課)")
        else:
            out_dir.mkdir(parents=True, exist_ok=True)
            dept_md_path.write_text(dept_md_content, encoding="utf-8")
            print(f"[寫入] 全系總表: {dept_md_path}")

    # 收集個人授課課程（含傳播學院／他系兼開課）
    personal_raw: List[Dict] = [
        c for c in dept_courses
        if args.teacher in [t.strip() for t in c.get("teacher", "").split("/")]
    ]
    if not args.no_fetch_personal:
        print(f"\n從教務系統抓取 {args.teacher} 完整授課清單（含他系／傳播學院兼開課）...")
        try:
            fetched_personal = scrape.scrape_teacher_all_courses(year, semester, args.teacher, delay=args.delay)
            personal_raw.extend(fetched_personal)
        except Exception as e:
            print(f"警告: 無法連網抓取個人完整課程 ({e})，改用本地 JSON", file=sys.stderr)

    personal_courses = scrape.merge_courses(personal_raw)
    print(f"個人授課共 {len(personal_courses)} 門課")

    # (B) 逐門課抓取大綱並產出／更新 Folder Note，同時蒐集 (C) YAML 片段
    yaml_entries = []
    used_slugs: Dict[str, int] = {}

    for c in personal_courses:
        base_slug = resolve_course_slug(c, course_map)
        count = used_slugs.get(base_slug, 0) + 1
        used_slugs[base_slug] = count
        slug = base_slug if count == 1 else f"{base_slug}-{count}"
        course_id = f"{sem_id}-{slug}"

        syllabus = None
        if c.get("courseKey"):
            print(f"  處理 {course_id} ({c['name']}, course_key={c['courseKey']})...")
            syllabus = fetch_syllabus(
                c["courseKey"],
                cache_dir=cache_dir,
                delay=args.delay,
                refresh=args.refresh_syllabus,
            )
        else:
            print(f"  處理 {course_id} ({c['name']}, 無 course_key)...")

        folder_path = out_dir / course_id
        note_path = folder_path / f"{course_id}.md"
        auto_block = render_auto_syllabus_block(syllabus)

        if note_path.exists():
            existing = note_path.read_text(encoding="utf-8")
            updated_text = merge_into_existing_note(existing, auto_block)
            if args.dry_run:
                print(f"    [DRY-RUN] 將非破壞性更新既有筆記大綱區塊: {note_path}")
            else:
                note_path.write_text(updated_text, encoding="utf-8")
                print(f"    [更新大綱區塊] {note_path}")
        else:
            new_content = render_folder_note_md(
                course_id=course_id,
                semester_id=sem_id,
                course=c,
                syllabus=syllabus,
                owner_teacher=args.teacher,
                status=status,
                now=now,
            )
            if args.dry_run:
                print(f"    [DRY-RUN] 將建立新課程主控台: {note_path}")
            else:
                folder_path.mkdir(parents=True, exist_ok=True)
                note_path.write_text(new_content, encoding="utf-8")
                print(f"    [建立新筆記] {note_path}")

        # 組合 (C) 000-shu-courses.md YAML 項目
        teachers = [t.strip() for t in c.get("teacher", "").split("/") if t.strip()]
        co_teachers = [t for t in teachers if t != args.teacher]
        is_co = len(co_teachers) > 0 or ("合開" in c.get("note", ""))
        _, start_t, end_t = format_periods_display(c.get("periods", []))
        total_weeks = 16
        first_class = infer_first_class_date(year, semester, c.get("day", 0), syllabus, cal_info)
        holidays = find_course_holidays(c.get("day", 0), cal_info, total_weeks=total_weeks)

        yaml_entries.append({
            "id": course_id,
            "name": c.get("name", ""),
            "course_code": c.get("code", ""),
            "role": "合開" if is_co else "正式",
            "co_instructor": " / ".join(co_teachers),
            "folder": f"SHU/{course_id}",
            "code": slug,
            "active": is_active,
            "first_class": first_class,
            "weekday": DAY_NUM_TO_ZH.get(c.get("day", 0), ""),
            "start_time": start_t,
            "end_time": end_t,
            "room": c.get("room", ""),
            "total_weeks": total_weeks,
            "remind_days": 10,
            "holidays": holidays,
        })

    # (C) 印出 SHU/000-shu-courses.md YAML 片段
    if yaml_entries:
        snippet = render_shu_courses_yaml_snippet(yaml_entries)
        print("\n=== 可貼入 SHU/000-shu-courses.md 的 YAML 片段 ===")
        print(snippet)
        if args.snippet_out and not args.dry_run:
            Path(args.snippet_out).write_text(snippet + "\n", encoding="utf-8")
            print(f"\n[已另存 YAML 片段] {args.snippet_out}")

    print("\n=== 匯出完成 ===")


if __name__ == "__main__":
    main()
