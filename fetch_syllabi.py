#!/usr/bin/env python3
"""
批次抓取各學期課程大綱（SC01021EDT.aspx），輸出為 syllabi_<semester>.json，
供前端網頁版提供「一鍵下載課綱 .md」功能（避免前端直接請求校方系統遭 CORS 阻擋）。

使用方式：
  python3 fetch_syllabi.py --semester 115-1
  python3 fetch_syllabi.py --all
  python3 fetch_syllabi.py --all --refresh
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List

import export_obsidian


def fetch_semester_syllabi(
    semester_id: str,
    repo_dir: Path,
    cache_dir: Path,
    delay: float = 0.5,
    refresh: bool = False,
) -> Path:
    course_file = repo_dir / f"course_{semester_id}.json"
    if not course_file.exists():
        raise FileNotFoundError(f"找不到 {course_file}")

    with open(course_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    courses: List[Dict] = data.get("courses", [])

    out_file = repo_dir / f"syllabi_{semester_id}.json"
    existing: Dict[str, Dict] = {}
    if out_file.exists() and not refresh:
        try:
            with open(out_file, "r", encoding="utf-8") as f:
                existing = json.load(f).get("syllabi", {})
        except Exception:
            existing = {}

    keys = []
    seen = set()
    for c in courses:
        ck = str(c.get("courseKey") or "").strip()
        if ck and ck not in seen:
            seen.add(ck)
            keys.append(ck)

    print(f"[{semester_id}] 共 {len(courses)} 門課，{len(keys)} 個不重複 courseKey")
    syllabi: Dict[str, Dict] = {}
    fetched_new = 0
    reused = 0

    for idx, ck in enumerate(keys, 1):
        if ck in existing and not refresh:
            syllabi[ck] = existing[ck]
            reused += 1
            continue

        syl = export_obsidian.fetch_syllabus(
            ck, cache_dir=cache_dir, delay=delay, refresh=refresh
        )
        if syl:
            syllabi[ck] = syl
            fetched_new += 1
            if fetched_new % 10 == 0 or idx == len(keys):
                print(f"  進度: {idx}/{len(keys)} (新抓 {fetched_new}，沿用 {reused})")

    payload = {
        "semester": semester_id,
        "count": len(syllabi),
        "syllabi": syllabi,
    }
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"  已寫入 {out_file.name}（共 {len(syllabi)} 份大綱，新抓 {fetched_new}，沿用 {reused}）")
    return out_file


def main() -> None:
    parser = argparse.ArgumentParser(description="批次抓取課程大綱並輸出為 syllabi_<semester>.json")
    parser.add_argument("--semester", help="指定學期（例如 115-1）")
    parser.add_argument("--all", action="store_true", help="抓取 config.json 中所有學期")
    parser.add_argument("--delay", type=float, default=0.5, help="每次請求間隔秒數（預設 0.5）")
    parser.add_argument("--refresh", action="store_true", help="強制重新抓取所有大綱")
    args = parser.parse_args()

    repo_dir = Path(__file__).resolve().parent
    cache_dir = repo_dir / ".cache" / "syllabi"

    semesters: List[str] = []
    if args.all:
        cfg_path = repo_dir / "config.json"
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        semesters = [item["semester"] for item in cfg if item.get("semester")]
    elif args.semester:
        semesters = [args.semester]
    else:
        parser.error("請指定 --semester <學期> 或 --all")

    for sem in semesters:
        try:
            fetch_semester_syllabi(
                sem,
                repo_dir=repo_dir,
                cache_dir=cache_dir,
                delay=args.delay,
                refresh=args.refresh,
            )
        except Exception as e:
            print(f"錯誤 ({sem}): {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
