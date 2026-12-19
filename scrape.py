#!/usr/bin/env python3
"""
SHU ICS 課程表爬蟲
從世新大學教務系統 (sc01021.aspx) 撈取資訊傳播學系 (A07) 與新聞傳播學院 (AC1) 課程資料，
產出前端課表用 JSON 檔案，並可自動維護 config.json。

主要特性：
1. 自動偵測分頁溢位 (GRD_ASPager_lblPageTotal)，依星期 -> 年級 -> 班別遞迴細分，
   徹底繞過學校 ASP.NET 分頁器狀態重置問題，確保不漏課。
2. 動態抓取資傳系官網專任/兼任師資名單，針對新聞傳播學院 (AC1) 逐師查詢，
   並依備註智慧過濾他系專班（如口傳甲、電影組等），保留資傳系與全院課程。
3. 正確合併合開課程與循環課程（去重並保留不重複教師名單以 " / " 連接）。
4. 保留完整課程中英文名稱、學分、授課語言、週別、備註與課程大綱連結 (course_key)，
   同時維持與前端 index.html 100% 相容。
"""

import argparse
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://ap4.shu.edu.tw/stu1/stu1/sc01021.aspx"
SYLLABUS_BASE_URL = "https://ap4.shu.edu.tw/stu1/stu1/"

ICS_FULLTIME_URL = "https://ics.wp.shu.edu.tw/%e5%b0%88%e4%bb%bb%e5%b8%ab%e8%b3%87/"
ICS_ADJUNCT_URL = "https://ics.wp.shu.edu.tw/%e5%b8%ab%e8%b3%87%e9%99%a3%e5%ae%b9/%e5%85%bc%e4%bb%bb%e6%95%99%e5%b8%ab/"
ICS_RETIRED_URL = "https://ics.wp.shu.edu.tw/ic-retiredteachers/15589/"

# 若系網暫時無法連線時的備援師資名單
FALLBACK_ICS_FACULTY = [
    # 專任師資
    "莊道明", "余顯強", "阮明淑", "劉立民", "黃昭謀", "林頌堅", "陳俊廷", "江信昱", "藏秋艾",
    # 兼任教師
    "陳貞妃", "郭冠麟", "陳彥青", "楊志宏", "吳林展", "林亮竹", "連英佑", "江思嫺",
    "黃柏堯", "陳中宇", "梁正", "林浩欣", "凃佩君",
    # 退休教師（便於回溯爬取過去學期課程）
    "賴鼎銘", "林志鳳", "蔡順慈", "葉乃靜",
]

# AC1 備註中代表「專屬於他系」的關鍵字（若同時不含「資傳」則排除）
OTHER_DEPT_KEYWORDS = [
    "口傳", "新聞", "廣電", "廣播組", "電視組", "電視甲", "電視乙", "電視丙", "電視丁",
    "電影組", "電影甲", "電影乙", "圖傳", "公廣", "數媒", "傳管", "全媒體", "原住民",
    "全球智能", "資管", "財金", "行管", "觀光", "經濟", "企管", "社心", "英語",
    "中文", "日文", "法律",
]

# 時間表 (固定值)
TIME_SLOTS = [
    {"period": "1", "label": "1", "time": "08:10<br>~<br>09:00"},
    {"period": "2", "label": "2", "time": "09:10<br>~<br>10:00"},
    {"period": "3", "label": "3", "time": "10:10<br>~<br>11:00"},
    {"period": "4", "label": "4", "time": "11:10<br>~<br>12:00"},
    {"period": "5", "label": "5", "time": "12:10<br>~<br>13:00", "isLunch": True},
    {"period": "6", "label": "6", "time": "13:10<br>~<br>14:00"},
    {"period": "7", "label": "7", "time": "14:10<br>~<br>15:00"},
    {"period": "8", "label": "8", "time": "15:10<br>~<br>16:00"},
    {"period": "9", "label": "9", "time": "16:10<br>~<br>17:00"},
    {"period": "10", "label": "10", "time": "17:10<br>~<br>18:00"},
    {"period": "12", "label": "12-14", "time": "19:10<br>~<br>22:00"},
]

DAY_MAP = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 0}


def get_session() -> requests.Session:
    """建立並回傳 requests Session"""
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": "https://ap4.shu.edu.tw",
        "Referer": BASE_URL,
    })
    return session


def fetch_ics_faculty(timeout: int = 15, include_retired: bool = True) -> List[str]:
    """從資傳系官網抓取專任、兼任與退休師資名單，失敗時回傳備援名單"""
    names: List[str] = []
    headers = {"User-Agent": "Mozilla/5.0"}

    # 1. 專任師資
    try:
        r = requests.get(ICS_FULLTIME_URL, headers=headers, timeout=timeout)
        r.encoding = "utf-8"
        soup = BeautifulSoup(r.text, "html.parser")
        for div in soup.select("div.teacher"):
            strong = div.find("strong")
            if strong:
                n = re.sub(r"[\s\u3000\xa0]+", "", strong.get_text())
                if n and n not in names:
                    names.append(n)
    except Exception as e:
        print(f"  警告: 無法抓取專任師資頁面 ({e})", file=sys.stderr)

    # 2. 兼任教師與退休教師（HTML 結構皆為 <h3>/<span> 姓名 + 職稱）
    list_urls = [("兼任教師", ICS_ADJUNCT_URL)]
    if include_retired:
        list_urls.append(("退休教師", ICS_RETIRED_URL))

    for label, url in list_urls:
        try:
            r = requests.get(url, headers=headers, timeout=timeout)
            r.encoding = "utf-8"
            for m in re.finditer(
                r"<(?:h3|span)[^>]*>\s*([^<\n]{2,15}?)\s*(?:講師|助理教授|副教授|教授|專業技術人員)",
                r.text,
            ):
                n = re.sub(r"[\s\u3000\xa0&nbsp;]+", "", m.group(1))
                if n and n not in names:
                    names.append(n)
        except Exception as e:
            print(f"  警告: 無法抓取{label}頁面 ({e})", file=sys.stderr)

    if not names:
        print("  使用備援資傳系師資名單", file=sys.stderr)
        return list(FALLBACK_ICS_FACULTY)

    return names


def extract_form_fields(soup: BeautifulSoup) -> Dict[str, str]:
    """從 HTML 表單中提取所有啟用中的表單欄位"""
    form = soup.find("form", {"id": "Form_SC01021"})
    if not form:
        return {}

    fields: Dict[str, str] = {}
    for inp in form.find_all(["input", "select"]):
        if inp.has_attr("disabled"):
            continue
        name = inp.get("name")
        if not name:
            continue

        if inp.name == "input":
            input_type = (inp.get("type") or "text").lower()
            if input_type in ("submit", "button", "image", "reset"):
                continue
            if input_type == "checkbox":
                if inp.has_attr("checked"):
                    fields[name] = inp.get("value", "on")
            else:
                fields[name] = inp.get("value", "")
        elif inp.name == "select":
            selected = inp.find("option", selected=True)
            if selected:
                fields[name] = selected.get("value", "")
            else:
                first_opt = inp.find("option")
                if first_opt:
                    fields[name] = first_opt.get("value", "")

    return fields


def make_post(session: requests.Session, fields: Dict[str, str], event_target: str = "") -> BeautifulSoup:
    """送出 POST 請求並回傳解析後的 BeautifulSoup"""
    data = fields.copy()
    data["__EVENTTARGET"] = event_target
    data["__EVENTARGUMENT"] = ""

    encoded = urllib.parse.urlencode(data)
    resp = session.post(BASE_URL, data=encoded, timeout=30)
    resp.raise_for_status()
    resp.encoding = "utf-8"
    return BeautifulSoup(resp.text, "html.parser")


def setup_session(year: str, semester: str, delay: float = 0.5) -> Tuple[requests.Session, Dict[str, str]]:
    """建立新的乾淨 session 並設定學年、學期、學士班"""
    session = get_session()

    resp = session.get(BASE_URL, timeout=30)
    resp.raise_for_status()
    resp.encoding = "utf-8"
    soup = BeautifulSoup(resp.text, "html.parser")
    fields = extract_form_fields(soup)
    if delay > 0:
        time.sleep(delay * 0.3)

    fields["SRH_setyear_SRH"] = year
    soup = make_post(session, fields, "SRH_setyear_SRH")
    fields = extract_form_fields(soup)
    if delay > 0:
        time.sleep(delay * 0.3)

    fields["SRH_setterm_SRH"] = semester
    soup = make_post(session, fields, "SRH_setterm_SRH")
    fields = extract_form_fields(soup)
    if delay > 0:
        time.sleep(delay * 0.3)

    fields["SRH_type_no_SRH"] = "A"
    soup = make_post(session, fields, "SRH_type_no_SRH")
    fields = extract_form_fields(soup)

    return session, fields


def has_pagination_overflow(soup: BeautifulSoup) -> bool:
    """檢查回傳結果是否超過單頁 10 筆上限"""
    pager = soup.find("span", {"id": "GRD_ASPager_lblPageTotal"})
    if not pager:
        return False
    text = pager.get_text(strip=True)
    m = re.search(r"\[\s*(\d+)\s+of\s+(\d+)\s*\]", text)
    return bool(m and int(m.group(2)) > 1)


def query_once(
    year: str,
    semester: str,
    dept_code: str = "",
    day_of_wk: str = "",
    grade: str = "",
    class_no: str = "",
    teacher: str = "",
    course_code: str = "",
    delay: float = 0.5,
) -> Tuple[List[Dict], bool]:
    """
    以全新 session 執行單次條件查詢，回傳 (courses, overflow)。
    """
    session, fields = setup_session(year, semester, delay=delay)
    if dept_code:
        fields["SRH_majr_no"] = dept_code
    if day_of_wk != "":
        fields["SRH_day_of_wk_SRH"] = day_of_wk
    if grade:
        fields["SRH_grade"] = grade
    if class_no != "":
        fields["SRH_class_no"] = class_no
    if teacher:
        fields["SRH_teach_name"] = teacher
    if course_code:
        fields["SRH_disp_cr_code"] = course_code
    fields["SRH_search_button"] = "搜尋"

    soup = make_post(session, fields, "")
    courses = parse_course_table(soup)
    overflow = has_pagination_overflow(soup)
    if delay > 0:
        time.sleep(delay * 0.5)
    return courses, overflow


def query_with_subdivision(
    year: str,
    semester: str,
    dept_code: str = "",
    day_of_wk: str = "",
    grade: str = "",
    class_no: str = "",
    teacher: str = "",
    delay: float = 0.5,
) -> List[Dict]:
    """
    執行查詢；若偵測到超過 10 筆分頁上限，自動依未指定維度遞迴細分：
    星期 (1..6,0) -> 年級 (1..4) -> 班別 (0,1,2,3)
    """
    courses, overflow = query_once(
        year=year,
        semester=semester,
        dept_code=dept_code,
        day_of_wk=day_of_wk,
        grade=grade,
        class_no=class_no,
        teacher=teacher,
        delay=delay,
    )
    if not overflow:
        return courses

    results: List[Dict] = []
    if day_of_wk == "":
        for d in ["1", "2", "3", "4", "5", "6", "0"]:
            results.extend(
                query_with_subdivision(
                    year, semester, dept_code=dept_code, day_of_wk=d,
                    grade=grade, class_no=class_no, teacher=teacher, delay=delay,
                )
            )
        return results

    if not grade:
        print(f"    偵測到分頁溢位 (dept={dept_code}, day={day_of_wk})，自動依年級細分...")
        for g in ["1", "2", "3", "4"]:
            results.extend(
                query_with_subdivision(
                    year, semester, dept_code=dept_code, day_of_wk=day_of_wk,
                    grade=g, class_no=class_no, teacher=teacher, delay=delay,
                )
            )
        return results

    if class_no == "":
        print(f"    偵測到分頁溢位 (dept={dept_code}, day={day_of_wk}, grade={grade})，自動依班別細分...")
        for c in ["0", "1", "2", "3"]:
            results.extend(
                query_with_subdivision(
                    year, semester, dept_code=dept_code, day_of_wk=day_of_wk,
                    grade=grade, class_no=c, teacher=teacher, delay=delay,
                )
            )
        return results

    print(
        f"    警告: 細分至班別後仍超過 10 筆 (dept={dept_code}, day={day_of_wk}, grade={grade}, class={class_no})",
        file=sys.stderr,
    )
    return courses


def parse_course_table(soup: BeautifulSoup) -> List[Dict]:
    """解析 GRD_DataGrid 課程表格"""
    table = soup.find("table", {"id": "GRD_DataGrid"})
    if not table:
        return []

    courses = []
    rows = table.find_all("tr")
    for row in rows[1:]:
        cells = row.find_all("td")
        if len(cells) < 11:
            continue
        course = parse_course_row(cells)
        if course:
            courses.append(course)
    return courses


def clean_course_name(raw_name: str) -> str:
    """清理課名開頭多餘的 '0' 標記（如 '0數位圖像製作實務' -> '數位圖像製作實務'）與多餘空白"""
    name = re.sub(r"\s+", " ", raw_name).strip()
    name = re.sub(r"^0\s*(?=[^\d])", "", name).strip()
    return name


def parse_course_row(cells) -> Optional[Dict]:
    """解析單一課程列"""
    try:
        # 欄位: 0:開課系級, 1:課程簡碼, 2:授課語言, 3:學科名稱, 4:年別, 5:學分,
        #       6:選別, 7:授課老師, 8:星期, 9:節次, 10:教室, 11:週別, 12:備註
        class_code_raw = cells[0].get_text(" ", strip=True)
        disp_code = cells[1].get_text(strip=True)
        lang = cells[2].get_text(strip=True)
        full_name_cell = cells[3]
        year_type = cells[4].get_text(strip=True)
        credits_str = cells[5].get_text(strip=True)
        required_text = cells[6].get_text(strip=True)
        teacher = re.sub(r"\s+", "", cells[7].get_text(strip=True))
        day_text = cells[8].get_text(strip=True)
        period_text = cells[9].get_text(strip=True)
        room = cells[10].get_text(strip=True)
        week_flag = cells[11].get_text(strip=True) if len(cells) > 11 else ""
        note = cells[12].get_text(" ", strip=True) if len(cells) > 12 else ""

        # 解析課程名稱、英文名稱與大綱連結 (course_key)
        course_key = ""
        course_url = ""
        link_tag = full_name_cell.find("a")
        if link_tag:
            raw_zh = link_tag.get_text(strip=True)
            href = link_tag.get("href", "")
            m_key = re.search(r"course_key=([^&\"'\s]+)", href, re.I)
            if m_key:
                course_key = m_key.group(1)
                course_url = f"{SYLLABUS_BASE_URL}SC01021EDT.aspx?course_key={course_key}"
            # 取得 <a> 之後的英文名稱
            full_lines = [s.strip() for s in full_name_cell.stripped_strings]
            en_parts = [s for s in full_lines if s != raw_zh]
            name_en = " ".join(en_parts).strip()
        else:
            raw_text = full_name_cell.get_text(" ", strip=True)
            parts = re.split(r"\s+(?=[A-Za-z])", raw_text, maxsplit=1)
            raw_zh = parts[0].strip()
            name_en = parts[1].strip() if len(parts) > 1 else ""

        name = clean_course_name(raw_zh)
        day = DAY_MAP.get(day_text, 0)
        periods = parse_periods(period_text)
        required = "必" in required_text
        year_num, class_type, class_name = parse_class_info(class_code_raw, year_type, disp_code)

        try:
            credits: object = int(credits_str) if credits_str.isdigit() else float(credits_str)
        except ValueError:
            credits = credits_str

        course: Dict = {
            "code": disp_code,
            "name": name,
            "nameEn": name_en,
            "teacher": teacher,
            "day": day,
            "periods": periods,
            "room": room,
            "year": year_num,
            "classType": class_type,
            "required": required,
            "className": class_name,
            "credits": credits,
            "lang": lang,
            "yearType": year_type,
            "weekFlag": week_flag,
            "classCodeRaw": class_code_raw,
        }
        if course_key:
            course["courseKey"] = course_key
            course["courseUrl"] = course_url
        if note:
            course["note"] = note

        return course
    except Exception as e:
        print(f"  解析課程列時發生錯誤: {e}", file=sys.stderr)
        return None


def parse_periods(period_text: str) -> List[str]:
    """解析節次文字為列表（支援 '6,7', '6~8', '6-8'）"""
    period_text = period_text.strip()
    if not period_text:
        return []
    period_text = period_text.replace("~", "-")

    if "," in period_text:
        return [p.strip() for p in period_text.split(",") if p.strip()]

    if "-" in period_text:
        parts = period_text.split("-")
        if len(parts) == 2:
            try:
                start, end = int(parts[0]), int(parts[1])
                return [str(i) for i in range(start, end + 1)]
            except ValueError:
                pass

    return [period_text]


def parse_class_info(class_code_raw: str, year_type: str, disp_code: str = "") -> Tuple[str, str, str]:
    """解析班級資訊，統一格式並回傳 (year_num, class_type, class_name)"""
    clean_code = re.sub(r"^[A-Z0-9]+\s*", "", class_code_raw.strip()).strip()
    is_ics = ("資傳" in clean_code) or class_code_raw.startswith("A07")

    if "傳播學院" in clean_code or "學院" in clean_code:
        class_type = "common"
        class_name = "傳播學院"
    elif "共同課程" in clean_code:
        class_type = "common"
        class_name = "共同課程"
    elif "甲" in clean_code:
        class_type = "a"
        m = re.search(r"([一二三四五六七八九十]+甲)", clean_code)
        short = m.group(1) if m else clean_code
        class_name = f"資傳{short}" if (is_ics and not short.startswith("資傳")) else clean_code
    elif "乙" in clean_code:
        class_type = "b"
        m = re.search(r"([一二三四五六七八九十]+乙)", clean_code)
        short = m.group(1) if m else clean_code
        class_name = f"資傳{short}" if (is_ics and not short.startswith("資傳")) else clean_code
    elif "一年級" in clean_code:
        class_type = "common"
        class_name = "資傳一年級" if is_ics else clean_code
    elif "二年級" in clean_code:
        class_type = "common"
        class_name = "資傳二年級" if is_ics else clean_code
    elif "三年級" in clean_code:
        class_type = "common"
        class_name = "資傳三年級" if is_ics else clean_code
    elif "四年級" in clean_code:
        class_type = "common"
        class_name = "資傳四年級" if is_ics else clean_code
    else:
        class_type = "common"
        class_name = clean_code or "共同課程"

    # 解析年級（優先從開課系級取得，不覆蓋已標註年級的系上課程）
    year_num = ""
    cn_to_num = {"一": "1", "二": "2", "三": "3", "四": "4", "五": "5"}
    for cn, num in cn_to_num.items():
        if cn in clean_code:
            year_num = num
            break

    if not year_num and year_type.isdigit():
        year_num = year_type

    # 備援：若開課系級無年級（如「傳播學院」），改由課號百位數推算 (如 JCOM-130 -> 1)
    if not year_num and disp_code:
        m_yr = re.match(r"^[A-Z]+-([1-5])\d{2}-", disp_code)
        if m_yr:
            year_num = m_yr.group(1)

    return year_num, class_type, class_name


def is_ics_ac1_course(course: Dict) -> bool:
    """
    判斷新聞傳播學院 (AC1) 課程是否應收錄至公開資傳課表：
    - 備註明確提到「資傳」→ 收錄
    - 備註提到他系關鍵字且不含「資傳」→ 排除（例如：口傳甲、電影組一年級）
    - 備註空白或一般說明（如循環課、實習說明）→ 收錄
    """
    note = course.get("note", "")
    if not note:
        return True
    if "資傳" in note:
        return True
    for kw in OTHER_DEPT_KEYWORDS:
        if kw in note:
            return False
    return True


def merge_courses(raw_courses: List[Dict]) -> List[Dict]:
    """
    合併去重課程清單：
    - 以 (code, day, tuple(periods)) 作為主鍵（無 code 時以 name+className+day+periods）
    - 正確合併合開課程教師（有序去重，以 " / " 連接）
    - 解決循環課同一老師重複出現多列的問題
    """
    merged: Dict[tuple, Dict] = {}
    teachers_map: Dict[tuple, List[str]] = {}
    notes_map: Dict[tuple, List[str]] = {}

    for c in raw_courses:
        code = c.get("code", "")
        if code:
            key = (code, c.get("day", 0), tuple(c.get("periods", [])))
        else:
            key = (c.get("name", ""), c.get("className", ""), c.get("day", 0), tuple(c.get("periods", [])))

        t_list = [t.strip() for t in c.get("teacher", "").split("/") if t.strip()]
        note = c.get("note", "").strip()

        if key not in merged:
            entry = dict(c)
            merged[key] = entry
            teachers_map[key] = list(dict.fromkeys(t_list))
            notes_map[key] = [note] if note else []
        else:
            for t in t_list:
                if t not in teachers_map[key]:
                    teachers_map[key].append(t)
            if note and note not in notes_map[key]:
                notes_map[key].append(note)
            # 補齊可能缺失的欄位（例如由舊版 JSON 與即時抓取合併時）
            for field in ("courseKey", "courseUrl", "room", "nameEn", "credits", "lang", "yearType", "weekFlag", "classCodeRaw"):
                if not merged[key].get(field) and c.get(field):
                    merged[key][field] = c[field]

    result = []
    for key, entry in merged.items():
        entry["teacher"] = " / ".join(teachers_map[key])
        if notes_map[key]:
            entry["note"] = "；".join(notes_map[key])
        elif "note" in entry:
            del entry["note"]
        result.append(entry)

    # 依星期、節次、課號排序，讓 JSON diff 穩定乾淨
    result.sort(key=lambda x: (
        x.get("day", 0),
        int(x["periods"][0]) if x.get("periods") and str(x["periods"][0]).isdigit() else 99,
        x.get("code", ""),
        x.get("name", ""),
    ))
    return result


def scrape_ics_courses(year: str, semester: str, delay: float = 0.6) -> List[Dict]:
    """完整抓取資傳系 (A07) 與新聞傳播學院 (AC1) 課程並合併"""
    raw_courses: List[Dict] = []

    # 1. A07（資訊傳播學系）：依星期分批 + 自動細分
    print("[1/3] 搜尋 A07 (資訊傳播學系) 課程...")
    a07_raw: List[Dict] = []
    for d in ["1", "2", "3", "4", "5", "6", "0"]:
        day_courses = query_with_subdivision(
            year, semester, dept_code="A07", day_of_wk=d, delay=delay
        )
        if day_courses:
            print(f"  星期 {d}: {len(day_courses)} 筆")
            a07_raw.extend(day_courses)
    print(f"  A07 原始筆數: {len(a07_raw)}")
    raw_courses.extend(a07_raw)

    # 2. 取得資傳系專兼任師資名單
    print("\n[2/3] 取得資傳系專兼任師資名單...")
    faculty = fetch_ics_faculty()
    print(f"  共 {len(faculty)} 位師資")

    # 3. AC1（新聞傳播學院）：逐師查詢並依備註過濾
    print("\n[3/3] 搜尋 AC1 (新聞傳播學院) 中由資傳師資開設的課程...")
    ac1_kept = 0
    ac1_excluded = 0
    for teacher in faculty:
        t_courses = query_with_subdivision(
            year, semester, dept_code="AC1", teacher=teacher, delay=delay
        )
        for c in t_courses:
            if is_ics_ac1_course(c):
                raw_courses.append(c)
                ac1_kept += 1
            else:
                ac1_excluded += 1
                print(
                    f"  排除他系 AC1 課: {c['code']} {c['name']} ({c['teacher']}) [備註: {c.get('note', '')}]"
                )
    print(f"  AC1 保留原始列: {ac1_kept}，排除他系: {ac1_excluded}")

    return merge_courses(raw_courses)


def scrape_teacher_all_courses(year: str, semester: str, teacher: str, delay: float = 0.5) -> List[Dict]:
    """
    抓取指定教師在學士班的所有課程（不分系所，含 A07、AC1 及他系兼開課），
    並正確合併合開課程與循環課。供 Obsidian 個人匯出使用。
    """
    raw = query_with_subdivision(year, semester, teacher=teacher, delay=delay)
    merged = merge_courses(raw)
    # 確保只保留該教師確實參與授課的課程（避免部分字串誤中）
    filtered = [
        c for c in merged
        if teacher in [t.strip() for t in c.get("teacher", "").split("/")]
    ]
    return filtered


def build_output(dept_name: str, semester_label: str, all_courses: List[Dict]) -> Dict:
    """建立輸出 JSON 結構"""
    return {
        "metadata": {
            "department": dept_name,
            "semester": semester_label,
        },
        "timeSlots": TIME_SLOTS,
        "courses": all_courses,
    }


def update_config_json(year: str, semester: str, output_file: str, config_path: Path = Path("config.json")) -> None:
    """自動維護 config.json：若新學期尚未存在則新增並依學期新舊排序"""
    sem_id = f"{year}-{semester}"
    label = f"{year}學年度 第{semester}學期"
    entry = {
        "semester": sem_id,
        "label": label,
        "file": Path(output_file).name,
    }

    items: List[Dict] = []
    if config_path.exists():
        with open(config_path, "r", encoding="utf-8") as f:
            items = json.load(f)

    # 更新既有項目或新增
    updated = False
    for i, item in enumerate(items):
        if item.get("semester") == sem_id:
            items[i] = entry
            updated = True
            break
    if not updated:
        items.append(entry)

    def sort_key(item: Dict) -> Tuple[int, int]:
        parts = str(item.get("semester", "0-0")).split("-")
        try:
            return (int(parts[0]), int(parts[1]))
        except (ValueError, IndexError):
            return (0, 0)

    items.sort(key=sort_key, reverse=True)

    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"  已更新 {config_path} ({sem_id})")


def detect_default_semester() -> Tuple[str, str]:
    """若未指定學年/學期，嘗試透過 calendar_check.py 自動偵測"""
    try:
        import datetime as dt
        import calendar_check

        ics = calendar_check.fetch_ics_text()
        events = calendar_check.parse_ics_events(ics)
        semesters = calendar_check.extract_semesters(events)
        today = dt.datetime.now(calendar_check.TZ_TAIPEI).date()
        decision = calendar_check.decide_scrape_schedule(today, semesters)
        return decision["year"], decision["semester"]
    except Exception as e:
        print(f"警告: 無法從行事曆自動判斷學期 ({e})，改用預設 115-1", file=sys.stderr)
        return "115", "1"


def main():
    parser = argparse.ArgumentParser(description="SHU ICS 課程表爬蟲")
    parser.add_argument("--year", help="學年（未指定時由世新行事曆自動偵測）")
    parser.add_argument("--semester", help="學期 1 或 2（未指定時由世新行事曆自動偵測）")
    parser.add_argument("--output", help="輸出檔案路徑 (預設: course_{year}-{semester}.json)")
    parser.add_argument("--delay", type=float, default=0.6, help="請求基礎延遲秒數 (預設: 0.6)")
    parser.add_argument("--no-update-config", action="store_true", help="不要自動更新 config.json")
    args = parser.parse_args()

    if args.year and args.semester:
        year, semester = str(args.year), str(args.semester)
    else:
        det_year, det_sem = detect_default_semester()
        year = str(args.year or det_year)
        semester = str(args.semester or det_sem)

    semester_label = f"{year}學年度第{semester}學期"
    semester_file = f"{year}-{semester}"
    output_file = args.output or f"course_{semester_file}.json"

    print("=== SHU ICS 課程表爬蟲 ===")
    print(f"學期: {semester_label}")
    print(f"輸出檔案: {output_file}\n")

    all_courses = scrape_ics_courses(year, semester, delay=args.delay)
    print(f"\n合併後共 {len(all_courses)} 門課程")

    if not all_courses:
        print("警告: 查無任何課程（可能新學期尚未開放查詢），不覆寫既有檔案。", file=sys.stderr)
        sys.exit(0)

    output = build_output("資訊傳播學系", semester_label, all_courses)
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"  已寫入 {output_file}")

    if not args.no_update_config:
        update_config_json(year, semester, output_file)

    print("\n=== 完成 ===")


if __name__ == "__main__":
    main()
