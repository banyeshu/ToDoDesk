"""把备忘录 Excel 录进 TodoDesk（一次性脚本，可重复运行幂等跳过）。

工作簿约定（任意 .xlsx 文件，示例路径 path\\to\\memo.xlsx）：
- 第 1 列日期：可以是 Excel 日期/20250610 数字/「20260411（周六）」这种带注解文本；
  日期为空的后续行沿用上方最近的有效日期（合并单元格展开后的样子）。
- 第 2 列标题：空标题行（只有日期的分隔行）跳过；标题里的换行折成空格。
- 第 3 列起：任何非空单元格都是备注；多个非空列用换行拼接；时间值转成 HH:MM。
- 图片：按 xl/drawings 的锚点挂到同一行（或上方最近的标题行）的任务上；
  只导入被 drawing 引用的图片，不载入 xlsx 里的重复冗余媒体。

导入后每条是一个「已完成」历史任务：创建/完成时间均为该行日期 00:00:00，
所以历史周/月视图按当天显示，且不进入今日待办；搜索可以命中标题/备注/附件名。
来源键（文件名::工作表::行号）写入 import_records，重复运行不会重复建任务。

用法（需 openpyxl；DSH 自带运行时的 Python 已有）：
    python tools/import_memo_xlsx.py --xlsx "path\\to\\memo.xlsx" \
        --db "path\\to\\data\\tododesk.db"
    python tools/import_memo_xlsx.py ... --dry-run
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import json
import posixpath
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

_NS = {
    "s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
}
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def parse_date_value(value) -> str | None:
    """把第一列日期解析成 YYYY-MM-DD；允许 20260411、20260411\\n（周六）等。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not value.is_integer():
            return None
        s = str(int(value))
    else:
        s = str(value).strip()
    m = re.match(r"^(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})(?:\D|$)", s)
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def format_note_value(value) -> str:
    """把备注列的值转成可读文本；Excel 时间小数/时间对象转 HH:MM。"""
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, dt.time):
        return value.strftime("%H:%M")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        # 0.833333 = 20:00，0.0208333 = 00:30（工作簿里被标成文本格式的时间）
        if 0.0 <= value < 1.0:
            total_min = int(round(value * 24 * 60)) % (24 * 60)
            return f"{total_min // 60:02d}:{total_min % 60:02d}"
        if value.is_integer():
            return str(int(value))
        return f"{value:g}"
    s = str(value).strip()
    return s


def normalize_title(value) -> str:
    """标题压成单行；保留原有编号/标点，只折叠空白。"""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).strip())


def _zip_path(base_dir: str, target: str) -> str:
    target = str(target or "").replace("\\", "/")
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    return posixpath.normpath(posixpath.join(base_dir, target))


def _rels(zf: zipfile.ZipFile, path: str) -> dict[str, str]:
    """读 .rels 文件，返回 rId -> 绝对 zip 路径。"""
    if path not in zf.namelist():
        return {}
    root = ET.fromstring(zf.read(path))
    base = posixpath.dirname(posixpath.dirname(path))
    out = {}
    for rel in root:
        rid = rel.get("Id")
        target = rel.get("Target")
        if rid and target:
            out[rid] = _zip_path(base, target)
    return out


def read_drawing_anchors(xlsx: str | Path) -> list[dict]:
    """解析 drawing XML，返回每张图片的 sheet / 所在 Excel 行 / 列 / media 路径。"""
    anchors: list[dict] = []
    with zipfile.ZipFile(str(xlsx)) as zf:
        names = set(zf.namelist())
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        wb_rels = _rels(zf, "xl/_rels/workbook.xml.rels")
        sheets_el = wb.find("s:sheets", _NS)
        for sheet in (sheets_el if sheets_el is not None else ()):
            name = sheet.get("name") or ""
            rid = sheet.get(f"{_REL_NS}id")
            sheet_path = wb_rels.get(rid or "")
            if not sheet_path or sheet_path not in names:
                continue
            sheet_rels_path = posixpath.join(
                posixpath.dirname(sheet_path), "_rels",
                posixpath.basename(sheet_path) + ".rels")
            # 工作表 rels 的 base：.rels 在 worksheets/_rels/ 下，Target 是 ../drawings/...
            raw_rels = {}
            if sheet_rels_path in names:
                rr = ET.fromstring(zf.read(sheet_rels_path))
                base = posixpath.dirname(sheet_path)
                for rel in rr:
                    if str(rel.get("Type", "")).endswith("/drawing"):
                        raw_rels[rel.get("Id")] = _zip_path(base, rel.get("Target"))
            for drawing_path in raw_rels.values():
                if drawing_path not in names:
                    continue
                droot = ET.fromstring(zf.read(drawing_path))
                d_rels = _rels(zf, posixpath.join(
                    posixpath.dirname(drawing_path), "_rels",
                    posixpath.basename(drawing_path) + ".rels"))
                for order, anchor in enumerate(droot):
                    frm = anchor.find("xdr:from", _NS)
                    if frm is None:
                        continue
                    col = int(frm.findtext("xdr:col", "0", _NS))
                    row = int(frm.findtext("xdr:row", "0", _NS)) + 1
                    blip = anchor.find(".//a:blip", _NS)
                    if blip is None:
                        continue
                    embed = blip.get(f"{_REL_NS}embed")
                    media = d_rels.get(embed or "")
                    if not media:
                        continue
                    anchors.append({
                        "sheet": name, "row": row, "col": col,
                        "media": media, "order": order,
                    })
    return anchors


def read_workbook(xlsx: str | Path, with_stats: bool = False):
    """读取全部标题行，返回 [{sheet,row,date,title,note,attachments}]。

    两个工作表存在 33 组完全相同的跨表重复行（2025 工作表尾部把 2026 年初
    的内容也抄了一份）。按「日期 + 标题」去重：优先保留与日期年份相同的
    工作表版本（内容通常更新更全），缺失的备注/图片从副本补齐；标题相同
    但日期不同的行不合并。
    """
    import openpyxl

    wb = openpyxl.load_workbook(str(xlsx), read_only=True, data_only=True)
    tasks: list[dict] = []
    warnings: list[str] = []
    try:
        for ws in wb.worksheets:
            last_date = None
            for row_no, row in enumerate(ws.iter_rows(values_only=True), start=1):
                d = parse_date_value(row[0] if row else None)
                if d:
                    last_date = d
                elif row and row[0] is not None and str(row[0]).strip():
                    warnings.append(
                        f"{ws.title}!A{row_no} 日期无法解析，沿用 {last_date}: "
                        f"{row[0]!r}")
                title = normalize_title(row[1] if len(row) > 1 else None)
                if not title:
                    continue
                if not last_date:
                    raise ValueError(
                        f"{ws.title}!B{row_no} 有标题但上方没有有效日期")
                notes = []
                for value in row[2:]:
                    text = format_note_value(value)
                    if text.strip():
                        notes.append(text.strip())
                tasks.append({
                    "sheet": ws.title, "row": row_no, "date": last_date,
                    "title": title, "note": "\n".join(notes),
                    "attachments": [], "warnings": [],
                })
    finally:
        wb.close()

    raw_count = len(tasks)
    anchors = read_drawing_anchors(xlsx)
    by_sheet: dict[str, list[dict]] = {}
    for task in tasks:
        by_sheet.setdefault(task["sheet"], []).append(task)
    for sheet, items in by_sheet.items():
        items.sort(key=lambda t: t["row"])
        rows = [t["row"] for t in items]
        for a in anchors:
            if a["sheet"] != sheet:
                continue
            # 图片锚在同一任务行，或（如图片在任务下方空行）挂到上方最近的
            # 有标题行；只向前找，避免挂到后面的新任务。
            pos = bisect.bisect_right(rows, a["row"]) - 1
            if pos < 0:
                warnings.append(
                    f"{sheet}!row{a['row']} 的图片 {a['media']} 上方没有任务，已跳过")
                continue
            owner = items[pos]
            owner["attachments"].append(dict(a))
    for task in tasks:
        task["warnings"] = list(warnings)

    # 跨表/表内按日期+标题去重；标题相同但日期不同视为两次独立记录。
    grouped: dict[tuple[str, str], list[dict]] = {}
    order = []
    for task in tasks:
        key = (task["date"], task["title"])
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(task)
    unique = []
    duplicates = 0
    for key in order:
        candidates = grouped[key]
        if len(candidates) == 1:
            unique.append(candidates[0])
            continue
        duplicates += len(candidates) - 1
        year = key[0][:4]
        candidates = sorted(
            candidates,
            key=lambda t: (
                t["sheet"] == year, len(t["note"]),
                len(t["attachments"]), t["row"]),
            reverse=True)
        rep = dict(candidates[0])
        rep["attachments"] = list(rep["attachments"])
        # 合并副本里独有的图片（避免重复行拖丢附件）；同 media 只留一次。
        have_media = {a["media"] for a in rep["attachments"]}
        for other in candidates[1:]:
            for att in other["attachments"]:
                if att["media"] not in have_media:
                    rep["attachments"].append(dict(att))
                    have_media.add(att["media"])
            if not rep["note"] and other["note"]:
                rep["note"] = other["note"]
        unique.append(rep)
    tasks = unique
    for task in tasks:
        atts = sorted(task["attachments"], key=lambda x: (x["row"], x["col"], x["order"]))
        for i, a in enumerate(atts, start=1):
            ext = Path(a["media"]).suffix.lower() or ".jpeg"
            a["name"] = (
                f"备忘录-{task['date']}-{task['sheet']}第{task['row']}行-{i}{ext}")
    stats = {"raw_tasks": raw_count, "tasks": len(tasks),
             "duplicates_removed": duplicates}
    return (tasks, stats) if with_stats else tasks


def _ensure_attachments(store, task_id: int, task: dict,
                        zf: zipfile.ZipFile, temp_root: Path) -> int:
    """补齐该任务的图片附件（已存在的同名附件跳过）；返回新增数量。"""
    existing = {a["name"] for a in store.list_attachments(task_id)}
    added = 0
    for i, att in enumerate(task["attachments"], start=1):
        if att["name"] in existing:
            continue
        dest = temp_root / att["name"]
        dest.write_bytes(zf.read(att["media"]))
        info = store.import_attachment_file(task_id, str(dest), "image")
        store.add_attachment(
            task_id, att["name"], info["path"], info["kind"],
            info["size"], info.get("content_hash", ""))
        added += 1
    return added


def _backdate_activity(store, task_id: int, date: str):
    """导入产生的 create/attach_add/complete 历程统一落到该行日期。

    否则“现在”的导入操作会作为处理节点进入本周历史，旧备忘录会突然占满
    本周视图；日期归位后周/月视图只把它算在该日期当天。
    """
    store.conn.execute(
        "UPDATE activity SET ts=? WHERE task_id=?",
        (f"{date} 00:00:00", int(task_id)))
    store.conn.commit()


def import_workbook(store, xlsx: str | Path, *, dry_run: bool = False,
                    progress=None, backup: bool = True) -> dict:
    """把工作簿导入 Store；返回统计。重复调用只补齐缺失，不重复建任务。"""
    xlsx = Path(xlsx)
    tasks, read_stats = read_workbook(xlsx, with_stats=True)
    total = len(tasks)
    attachments_total = sum(len(t["attachments"]) for t in tasks)
    stats = {
        "workbook": str(xlsx), "tasks_total": total,
        "attachments_total": attachments_total,
        "added_tasks": 0, "existing_tasks": 0,
        "skipped_deleted_mappings": 0, "added_attachments": 0,
        "planned_tasks": 0, "planned_attachments": 0,
        "raw_tasks": read_stats["raw_tasks"],
        "duplicates_removed": read_stats["duplicates_removed"],
        "backup": "", "warnings": [],
    }
    seen_warn = set()
    for t in tasks:
        for w in t.get("warnings") or ():
            if w not in seen_warn:
                seen_warn.add(w)
                stats["warnings"].append(w)
    if not dry_run and backup:
        stats["backup"] = store.backup()
    if progress:
        progress(f"工作簿 {total} 条任务、{attachments_total} 张图片")
    with zipfile.ZipFile(str(xlsx)) as zf, tempfile.TemporaryDirectory(
            prefix="tododesk-memo-import-") as td:
        temp_root = Path(td)
        for index, task in enumerate(tasks, start=1):
            key = f"{xlsx.name}::{task['sheet']}::{task['row']}"
            mapped = store.import_task_id(key)
            if mapped is not None:
                if store.get_task(mapped) is None:
                    stats["skipped_deleted_mappings"] += 1
                    continue
                stats["existing_tasks"] += 1
                if not dry_run and task["attachments"]:
                    stats["added_attachments"] += _ensure_attachments(
                        store, mapped, task, zf, temp_root)
                if progress and (index % 100 == 0 or index == total):
                    progress(f"  {index}/{total} 已存在 {stats['existing_tasks']}")
                continue
            if dry_run:
                stats["planned_tasks"] += 1
                stats["planned_attachments"] += len(task["attachments"])
                continue
            created = f"{task['date']} 00:00:00"
            tid = store.add_task(task["title"], note=task["note"],
                                 created_at=created)
            try:
                n_att = _ensure_attachments(store, tid, task, zf, temp_root)
                # 历史备忘录语义 = 当天已完成；不进入今日待办，不污染本周。
                store.update_task(tid, status=1, completed_at=created)
                _backdate_activity(store, tid, task["date"])
                store.register_import_record(
                    key, tid,
                    source=f"{xlsx.name} / {task['sheet']} / 第{task['row']}行")
            except Exception:
                # 本行失败：回滚刚创建的任务（含附件行），保留原库状态。
                store.conn.execute("DELETE FROM tasks WHERE id=?", (int(tid),))
                store.conn.execute("DELETE FROM attachments WHERE task_id=?", (int(tid),))
                store.conn.execute("DELETE FROM activity WHERE task_id=?", (int(tid),))
                store.conn.commit()
                raise
            stats["added_tasks"] += 1
            stats["added_attachments"] += n_att
            if progress and (index % 50 == 0 or index == total):
                progress(f"  {index}/{total} 新增 {stats['added_tasks']} "
                         f"已存在 {stats['existing_tasks']} 图片 {stats['added_attachments']}")
    return stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="把备忘录 xlsx 导入 TodoDesk 数据库")
    ap.add_argument("--xlsx", required=True, help="备忘录工作簿路径")
    ap.add_argument("--db", required=True, help="tododesk.db 路径")
    ap.add_argument("--dry-run", action="store_true", help="只读解析并报告，不写库")
    ap.add_argument("--no-backup", action="store_true", help="导入前不自动备份")
    ap.add_argument("--report", help="把导入统计写成 JSON 文件")
    args = ap.parse_args(argv)

    from db import Store

    store = Store(args.db)
    try:
        stats = import_workbook(
            store, args.xlsx, dry_run=args.dry_run,
            progress=lambda s: print(s, flush=True),
            backup=not args.no_backup and not args.dry_run)
        if args.report:
            Path(args.report).write_text(
                json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(stats, ensure_ascii=False, indent=2), flush=True)
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
