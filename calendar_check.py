#!/usr/bin/env python3
"""
世新大學 Google 行事曆解析與自動排程判斷模組

功能：
1. 從世新大學行事曆頁面 (Student-Calender.aspx) 動態取得公開 Google Calendar ID（含備援 ID）
2. 下載公開 iCal (.ics) feed，解析各學期的開學日、學期起訖、期中/期末考與國定假日
3. 依據雙階段排程策略判斷今天是否應該執行爬蟲：
   - 階段一（開學前）：開學日前 70 天 ～ 開學日（預設每週一、四執行）
   - 階段二（開學第一週後）：開學日後 7 天 ～ 21 天（加退選底定期間自動重新抓取定版）
"""

import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import urllib.parse
from typing import Dict, List, Optional, Tuple

import requests

STUDENT_CALENDAR_PAGE = "https://www.shu.edu.tw/Student-Calender.aspx"
FALLBACK_CALENDAR_ID = "mail.shu.edu.tw_plj3kmbqs09fno88uebl0ht760@group.calendar.google.com"

TZ_TAIPEI = dt.timezone(dt.timedelta(hours=8))

# 排程視窗設定
PRE_SEMESTER_DAYS = 70          # 開學前幾天開始定期預抓（涵蓋開學前約 2 個月起開放查詢的課表）
PRE_SEMESTER_WEEKDAYS = {0, 3}  # 週一(0)、週四(3)（0=Mon..6=Sun）
POST_WEEK1_START = 7            # 開學第一週後（+7 天）
POST_WEEK1_END = 21             # 至第 3 週結束（+21 天）
POST_WEEK1_WEEKDAYS = {0, 3}    # 開學第一週後於週一、週四執行（且第 7、14、21 天一定執行）

CN_NUM_MAP = {
    "〇": 0, "零": 0, "一": 1, "二": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def discover_calendar_id(timeout: int = 15) -> str:
    """從 Student-Calender.aspx 擷取第一個 Google Calendar ID，失敗時回傳備援 ID"""
    try:
        resp = requests.get(
            STUDENT_CALENDAR_PAGE,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=timeout,
        )
        resp.encoding = "utf-8"
        m = re.search(r"calendar\.google\.com/calendar/embed\?[^\"'<\s]+", resp.text)
        if m:
            embed_url = m.group(0).replace("&amp;", "&")
            qs = urllib.parse.parse_qs(urllib.parse.urlparse("https://" + embed_url).query)
            srcs = qs.get("src", [])
            for src in srcs:
                # 可能是 base64 編碼或直接 email 格式
                if "@" in src:
                    return src
                try:
                    pad = src + "=" * (-len(src) % 4)
                    decoded = base64.b64decode(pad).decode("utf-8")
                    if "group.calendar.google.com" in decoded:
                        return decoded
                except Exception:
                    continue
    except Exception as e:
        print(f"[calendar_check] 無法從學校網頁解析行事曆 ID，改用備援 ID: {e}", file=sys.stderr)
    return FALLBACK_CALENDAR_ID


def fetch_ics_text(calendar_id: Optional[str] = None, timeout: int = 20) -> str:
    """下載 Google Calendar 公開 .ics 文字內容"""
    cid = calendar_id or discover_calendar_id(timeout=timeout)
    ics_url = f"https://calendar.google.com/calendar/ical/{urllib.parse.quote(cid)}/public/basic.ics"
    resp = requests.get(ics_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
    resp.raise_for_status()
    resp.encoding = "utf-8"
    return resp.text


def parse_ics_events(ics_text: str) -> List[Dict]:
    """解析 .ics 中的 VEVENT 為結構化事件清單"""
    # RFC 5545 line unfolding
    unfolded = re.sub(r"\r?\n[ \t]", "", ics_text)
    events = []

    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", unfolded, re.S):
        summary_m = re.search(r"^SUMMARY(?:;[^:]*)?:(.*)$", block, re.M)
        dtstart_m = re.search(r"^DTSTART(?:;[^:]*)?:(\d{8})", block, re.M)
        dtend_m = re.search(r"^DTEND(?:;[^:]*)?:(\d{8})", block, re.M)

        if not summary_m or not dtstart_m:
            continue

        summary = summary_m.group(1).strip().replace("\\,", ",").replace("\\n", " ")
        start_date = dt.datetime.strptime(dtstart_m.group(1), "%Y%m%d").date()
        if dtend_m:
            raw_end = dt.datetime.strptime(dtend_m.group(1), "%Y%m%d").date()
            # iCal 全天事件的 DTEND 是 exclusive
            end_date = raw_end - dt.timedelta(days=1) if raw_end > start_date else start_date
        else:
            end_date = start_date

        events.append({
            "summary": summary,
            "start": start_date,
            "end": end_date,
        })

    events.sort(key=lambda e: (e["start"], e["summary"]))
    return events


def infer_semester_from_start_date(d: dt.date) -> Tuple[str, str]:
    """從開學日推算民國學年度與學期 (year, semester)"""
    roc_year = d.year - 1911
    if d.month >= 8:
        # 8~12 月開學：該民國學年第 1 學期（例如 2026-09-14 -> 115-1）
        return str(roc_year), "1"
    else:
        # 1~7 月開學：前一民國學年第 2 學期（例如 2027-02-22 -> 115-2）
        return str(roc_year - 1), "2"


def extract_semesters(events: List[Dict]) -> List[Dict]:
    """從事件清單中萃取出各學期的開學日與重要日程"""
    semesters: Dict[str, Dict] = {}

    for ev in events:
        summary = ev["summary"]
        start = ev["start"]
        if "開學日" in summary and ("正式上課" in summary or "上課" in summary or "開學" in summary):
            # 排除暑假/寒假或非正式開學（僅保留 1~3 月與 8~10 月的正式開學日）
            if start.month not in (1, 2, 3, 8, 9, 10):
                continue
            year, term = infer_semester_from_start_date(start)
            sem_id = f"{year}-{term}"
            # 若同一學期出現多筆，取最早那筆正式開學日
            if sem_id not in semesters or start < semesters[sem_id]["start_date"]:
                semesters[sem_id] = {
                    "year": year,
                    "semester": term,
                    "semester_id": sem_id,
                    "start_date": start,
                    "summary": summary,
                    "holidays": [],
                    "midterm": None,
                    "final": None,
                }

    # 補充各學期內的期中考、期末考與放假日
    for sem_id, info in semesters.items():
        s_start = info["start_date"]
        s_end = s_start + dt.timedelta(days=140)  # 約 20 週內
        holidays = []
        for ev in events:
            if not (s_start <= ev["start"] <= s_end):
                continue
            sm = ev["summary"]
            if "期中考試" in sm or "期中考" in sm:
                if not info["midterm"]:
                    info["midterm"] = f"{ev['start'].isoformat()} ~ {ev['end'].isoformat()}"
            elif "期末考試" in sm or "期末考" in sm:
                if not info["final"]:
                    info["final"] = f"{ev['start'].isoformat()} ~ {ev['end'].isoformat()}"
            if any(k in sm for k in ["放假", "停課", "補假", "調整放假", "國定假日", "春假", "清明", "中秋", "國慶", "元旦", "和平紀念日", "兒童節", "端午", "校慶補假"]):
                cur = ev["start"]
                while cur <= ev["end"]:
                    if s_start <= cur <= s_end:
                        holidays.append({
                            "date": cur.isoformat(),
                            "summary": sm,
                        })
                    cur += dt.timedelta(days=1)
        # 依日期去重
        seen_h = set()
        uniq_h = []
        for h in holidays:
            if h["date"] not in seen_h:
                seen_h.add(h["date"])
                uniq_h.append(h)
        info["holidays"] = uniq_h

    return sorted(semesters.values(), key=lambda x: x["start_date"])


def get_semester_calendar_info(year: str, semester: str, events: Optional[List[Dict]] = None) -> Optional[Dict]:
    """查詢指定學年與學期的行事曆資訊（含開學日、放假日、期中期末）"""
    if events is None:
        ics = fetch_ics_text()
        events = parse_ics_events(ics)
    semesters = extract_semesters(events)
    target_id = f"{year}-{semester}"
    for s in semesters:
        if s["semester_id"] == target_id:
            return s
    return None


def decide_scrape_schedule(
    today: dt.date,
    semesters: List[Dict],
    force: bool = False,
) -> Dict:
    """
    依據雙階段排程策略決定今天是否應執行爬蟲以及目標學期：
    1. 開學第一週後（開學日 +7 ~ +21 天）優先定版抓取
    2. 開學前（開學日 -70 ~ 0 天）定期預抓新學期課表
    3. 其他時間不自動爬取（但回傳最接近的當前/下一個學期供參考）
    """
    if not semesters:
        # 行事曆完全查無資料時，以日期推算學期
        y, t = infer_semester_from_start_date(today)
        return {
            "today": today.isoformat(),
            "should_scrape": force,
            "phase": "fallback",
            "year": y,
            "semester": t,
            "semester_id": f"{y}-{t}",
            "start_date": None,
            "reason": "無法從行事曆取得開學日，僅於手動強制執行時爬取",
        }

    # 1. 檢查是否處於任一學期的「開學第一週後」視窗 (+7 ~ +21 天)
    for sem in reversed(semesters):
        delta = (today - sem["start_date"]).days
        if POST_WEEK1_START <= delta <= POST_WEEK1_END:
            is_trigger_day = (
                force
                or delta in (7, 8, 14, 21)
                or today.weekday() in POST_WEEK1_WEEKDAYS
            )
            return {
                "today": today.isoformat(),
                "should_scrape": is_trigger_day,
                "phase": "post_week1",
                "year": sem["year"],
                "semester": sem["semester"],
                "semester_id": sem["semester_id"],
                "start_date": sem["start_date"].isoformat(),
                "days_since_start": delta,
                "reason": (
                    f"開學第一週後定版視窗（開學日 {sem['start_date']} 後第 {delta} 天）"
                    if is_trigger_day
                    else f"位於開學後第 {delta} 天，非排程執行日（週一/週四/第7,14,21天）"
                ),
            }

    # 2. 檢查是否處於任一學期的「開學前」視窗 (-42 ~ 0 天)
    for sem in semesters:
        delta = (today - sem["start_date"]).days
        if -PRE_SEMESTER_DAYS <= delta <= 0:
            is_trigger_day = force or delta == 0 or today.weekday() in PRE_SEMESTER_WEEKDAYS
            return {
                "today": today.isoformat(),
                "should_scrape": is_trigger_day,
                "phase": "pre_semester",
                "year": sem["year"],
                "semester": sem["semester"],
                "semester_id": sem["semester_id"],
                "start_date": sem["start_date"].isoformat(),
                "days_since_start": delta,
                "reason": (
                    f"開學前預抓視窗（距離開學日 {sem['start_date']} 尚餘 {-delta} 天）"
                    if is_trigger_day
                    else f"位於開學前 {-delta} 天，非排程執行日（週一/週四）"
                ),
            }

    # 3. 都不在視窗內：找出目前進行中（最近已開學）或下一個學期作為參考
    past_or_current = [s for s in semesters if s["start_date"] <= today]
    ref = past_or_current[-1] if past_or_current else semesters[0]
    delta = (today - ref["start_date"]).days
    return {
        "today": today.isoformat(),
        "should_scrape": force,
        "phase": "idle",
        "year": ref["year"],
        "semester": ref["semester"],
        "semester_id": ref["semester_id"],
        "start_date": ref["start_date"].isoformat(),
        "days_since_start": delta,
        "reason": f"目前為非爬取期間（最近學期 {ref['semester_id']} 開學日 {ref['start_date']}，已過 {delta} 天）",
    }


def write_github_outputs(decision: Dict, github_output_path: str) -> None:
    """將判斷結果寫入 GitHub Actions $GITHUB_OUTPUT"""
    with open(github_output_path, "a", encoding="utf-8") as f:
        f.write(f"should_scrape={'true' if decision['should_scrape'] else 'false'}\n")
        f.write(f"phase={decision['phase']}\n")
        f.write(f"year={decision['year']}\n")
        f.write(f"semester={decision['semester']}\n")
        f.write(f"semester_id={decision['semester_id']}\n")
        f.write(f"start_date={decision.get('start_date') or ''}\n")
        f.write(f"reason={decision['reason']}\n")


def export_calendar_events_json(events: List[Dict], semesters: List[Dict], output_path: str) -> Dict:
    """產出供前端課表使用的精簡世新行事曆 JSON（涵蓋近年與未來學期）"""
    sem_map: Dict[str, Dict] = {}
    recent_sems = [s for s in semesters if s["start_date"].year >= 2025]

    for s in recent_sems:
        sd = s["start_date"]
        ed = sd + dt.timedelta(days=125)  # 約 18 週
        sem_map[s["semester_id"]] = {
            "year": s["year"],
            "semester": s["semester"],
            "start_date": sd.isoformat(),
            "end_date": ed.isoformat(),
            "midterm": s["midterm"],
            "final": s["final"],
        }

    # 依日期整理所有學期區間內的校方行事曆事件
    by_date: Dict[str, List[Dict]] = {}
    min_date = min((s["start_date"] for s in recent_sems), default=dt.date(2025, 8, 1)) - dt.timedelta(days=14)
    max_date = max((s["start_date"] for s in recent_sems), default=dt.date(2027, 7, 31)) + dt.timedelta(days=140)

    holiday_kws = ("放假", "停課", "補假", "調整放假", "國定假日", "春假", "清明", "中秋", "國慶", "元旦", "和平紀念日", "兒童節", "端午", "校慶補假")

    for ev in events:
        if ev["end"] < min_date or ev["start"] > max_date:
            continue
        is_holiday = any(k in ev["summary"] for k in holiday_kws)
        cur = ev["start"]
        while cur <= ev["end"]:
            if min_date <= cur <= max_date:
                d_str = cur.isoformat()
                lst = by_date.setdefault(d_str, [])
                if not any(x["summary"] == ev["summary"] for x in lst):
                    lst.append({
                        "summary": ev["summary"],
                        "isHoliday": is_holiday,
                    })
            cur += dt.timedelta(days=1)

    payload = {
        "updated": dt.datetime.now(TZ_TAIPEI).isoformat(timespec="seconds"),
        "semesters": sem_map,
        "eventsByDate": dict(sorted(by_date.items())),
    }
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return payload


def main():
    parser = argparse.ArgumentParser(description="世新大學 Google 行事曆檢查與排程判斷")
    parser.add_argument("--date", help="模擬指定日期 (YYYY-MM-DD)，預設為台灣時間今日")
    parser.add_argument("--force", action="store_true", help="強制回傳 should_scrape=true")
    parser.add_argument("--list", action="store_true", help="列出行事曆中所有解析到的學期開學日")
    parser.add_argument("--export-json", help="將近年學期與校方行事曆事件匯出為前端用 JSON (如 calendar_events.json)")
    parser.add_argument("--github-output", help="輸出結果到指定的 GITHUB_OUTPUT 檔案路徑")
    args = parser.parse_args()

    if args.date:
        today = dt.datetime.strptime(args.date, "%Y-%m-%d").date()
    else:
        today = dt.datetime.now(TZ_TAIPEI).date()

    ics_text = fetch_ics_text()
    events = parse_ics_events(ics_text)
    semesters = extract_semesters(events)

    if args.export_json:
        payload = export_calendar_events_json(events, semesters, args.export_json)
        print(
            f"已匯出 {args.export_json}（{len(payload['semesters'])} 個學期，{len(payload['eventsByDate'])} 天有校方事件）",
            file=sys.stderr,
        )

    if args.list:
        for s in semesters:
            if s["start_date"].year >= 2024:
                print(
                    f"{s['semester_id']} | 開學日: {s['start_date']} | "
                    f"期中: {s['midterm'] or '-'} | 期末: {s['final'] or '-'} | "
                    f"假日數: {len(s['holidays'])}"
                )
        return

    decision = decide_scrape_schedule(today, semesters, force=args.force)
    print(json.dumps(decision, ensure_ascii=False, indent=2))

    gh_out = args.github_output or os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        write_github_outputs(decision, gh_out)


if __name__ == "__main__":
    main()
