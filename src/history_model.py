"""TodoDesk 历史窗口数据辅助函数：日期解析/月份天数/主题色解析/逾期判定/胶囊链提示文案。

纯计算，不 import 任何 Qt 控件（仅用 QtGui.QColor 解析颜色字符串）。
"""

from __future__ import annotations

import datetime as dt

from PySide6.QtGui import QColor


def _days_in_month(y: int, m: int) -> int:
    if m == 12:
        nxt = dt.date(y + 1, 1, 1)
    else:
        nxt = dt.date(y, m + 1, 1)
    return (nxt - dt.date(y, m, 1)).days


def _parse_date(s: str) -> dt.date:
    try:
        return dt.datetime.strptime(s[:10], "%Y-%m-%d").date()
    except Exception:
        return dt.date.today()


def history_start_date(t: dict, created: dt.date | None = None) -> dt.date:
    """历史图起点：有计划开始日就用它，没有才退回创建日。

    这是 1.3.80 的核心口径：今天记下来、明天才开工的活，历史条不应从
    创建日（今天）开始，而是从计划开始日（明天）开始。创建时间仍保留在
    任务字段与悬停卡里，只是不再决定历史条的起点。
    """
    raw = str(t.get("start_date") or "").strip()
    if raw:
        try:
            return dt.date.fromisoformat(raw[:10])
        except ValueError:
            pass
    if created is not None:
        return created
    return _parse_date(t.get("created_at", ""))


def _qcolor(spec: str) -> QColor:
    """解析主题色字符串：支持 rgba(r,g,b,a)（a 为 0-1 浮点）与 #hex。

    QColor 构造器无法解析 CSS 风格 rgba 浮点透明度（会得到无效色→画成黑色），
    这里手动解析保证胶囊/表头/分隔线颜色与主题定义一致。
    """
    s = spec.strip()
    if s.startswith("rgba(") and s.endswith(")"):
        try:
            r, g, b, a = (x.strip() for x in s[5:-1].split(","))
            return QColor(int(r), int(g), int(b), round(float(a) * 255))
        except ValueError:
            pass
    return QColor(s)


def _was_late_completed(t: dict) -> bool:
    """已完成任务是否「逾期完成」：完成日晚于截止日（无截止日则晚于创建日）。"""
    if t["status"] != 1 or not t.get("completed_at"):
        return False
    comp_d = _parse_date(t["completed_at"])
    if t.get("due_date"):
        return comp_d > dt.date.fromisoformat(t["due_date"])
    return comp_d > _parse_date(t.get("created_at", ""))


def _chain_tooltip(ch: dict) -> str:
    """胶囊链悬停提示：标题/描述/附件/计划开始/创建/逾期天数/完成情况。"""
    t = ch["task"]
    parts = [t["title"]]
    note = (t.get("note") or "").strip()
    parts.append(f"描述：{note[:80]}" if note else "描述：（无）")
    atts = t.get("attachments") or []
    if atts:
        names = "、".join(str(a.get("name", "")) for a in atts[:5])
        if len(atts) > 5:
            names += "…"
        parts.append(f"附件：{len(atts)} 个 · {names}")
    else:
        parts.append("附件：无")
    if t.get("start_date"):
        start = ch.get("start") or _parse_date(t.get("start_date") or "")
        start_txt = f"计划开始：{start.strftime('%m-%d')}"
        if t.get("start_time"):
            start_txt += f" {t['start_time']}"
        parts.append(start_txt)
    parts.append(f"创建：{t.get('created_label') or ch['created'].isoformat()}")
    if ch["due"]:
        plan = f"计划完成：{ch['due'].strftime('%m-%d')}"
        if t.get("due_time"):
            plan += f" {t['due_time']}"
        parts.append(plan)
    if t["status"] == 1:
        if _was_late_completed(t):
            od_days = ((ch["done"] - (ch["due"] or ch.get("start")
                                      or ch["created"])).days
                       if ch["done"] else 0)
            parts.append(f"状态：已完成（逾期 {od_days} 天完成）")
        else:
            parts.append("状态：已按时完成")
        if t.get("completed_label"):
            parts.append(f"完成：{t['completed_label']}")
        if t.get("duration_span_label"):
            parts.append(f"耗时：{t['duration_span_label']}")
    elif t.get("overdue"):
        od = t.get("overdue_span_label", "")
        parts.append(f"状态：未完成，已逾期{od}" if od else "状态：未完成，已逾期")
    else:
        if (t.get("start_date")
                and t["start_date"] > dt.date.today().isoformat()):
            parts.append("状态：○ 待开始（计划内）")
        else:
            parts.append("状态：● 进行中（计划内）")
    if ch.get("touches"):
        parts.append("处理：" + "、".join(
            d.strftime("%m-%d") for d in sorted(ch["touches"])))
    parts.append(f"链路：{ch['real_start'].strftime('%m-%d')} → "
                 f"{ch['real_end'].strftime('%m-%d')}")
    parts.append("点击查看详情")
    return "\n".join(parts)
