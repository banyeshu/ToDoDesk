"""任务搜索：模糊匹配、匹配度排序、命中区间与备注摘录。

搜索是纯函数，不碰 Qt / SQLite，方便自检和 UI 高亮共用同一份命中信息：

- 多个关键词用空白分开，要求每个词都在标题 / 备注 / 附件名中命中（AND）；
- 先找连续子串（高匹配度），没有才退回「按顺序出现」的模糊子序列
  （例如「合探」可以命中「合作探查任务」）；字符跨得太散不算命中；
- 每个词取最合适的字段计分，标题权重高于备注，附件名最低；
- 总分相同按任务日期从新到旧、再按 id 从大到小稳定排序；
- 返回字段高亮区间和备注摘录，UI 不需要重复实现匹配逻辑。
"""

from __future__ import annotations

import bisect
import re
from typing import NamedTuple

FIELD_ORDER = ("title", "note", "attachment")
FIELD_WEIGHTS = {"title": 1.35, "note": 1.0, "attachment": 0.78}
_EXACT_BASE = 1000.0
_FUZZY_BASE = 320.0
_FUZZY_COMPACT_BONUS = 140.0
_FUZZY_MIN_SPAN = 16       # 两字词最多跨 16 个字符；更远视为不相关


class FieldMatch(NamedTuple):
    score: float
    ranges: tuple[tuple[int, int], ...]
    exact: bool


def split_terms(query: str) -> list[str]:
    """按空白拆关键词并转小写；中文整句没有空格时作为一个词。"""
    return [t for t in re.split(r"\s+", str(query or "").strip().lower()) if t]


def merge_ranges(ranges) -> list[tuple[int, int]]:
    """合并重叠 / 相邻区间，保持左到右顺序。"""
    out: list[tuple[int, int]] = []
    for s, e in sorted((int(s), int(e)) for s, e in ranges if e > s):
        if out and s <= out[-1][1]:
            if e > out[-1][1]:
                out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
    return out


def _exact_ranges(text: str, term: str) -> list[tuple[int, int]]:
    """所有不重叠的连续命中（用于计分与全部高亮）。"""
    out: list[tuple[int, int]] = []
    pos = 0
    while term:
        i = text.find(term, pos)
        if i < 0:
            break
        out.append((i, i + len(term)))
        pos = i + len(term)
    return out


def _best_subsequence(text: str, term: str):
    """找跨度最小的按序子序列；返回命中的字符下标列表，没有返回 None。"""
    if len(term) < 2 or not text:
        return None
    max_span = max(_FUZZY_MIN_SPAN, len(term) * 8)
    best = None
    best_span = None
    for start, ch in enumerate(text):
        if ch != term[0]:
            continue
        indices = [start]
        pos = start
        ok = True
        for want in term[1:]:
            j = text.find(want, pos + 1)
            if j < 0 or j - start + 1 > max_span:
                ok = False
                break
            indices.append(j)
            pos = j
        if ok:
            span = indices[-1] - indices[0] + 1
            if best_span is None or span < best_span:
                best, best_span = indices, span
    return best


def _indices_to_ranges(indices) -> tuple[tuple[int, int], ...]:
    """把连续下标合并为区间；不连续的字各占一小段高亮。"""
    out: list[tuple[int, int]] = []
    for i in indices:
        if out and i == out[-1][1]:
            out[-1] = (out[-1][0], i + 1)
        else:
            out.append((i, i + 1))
    return tuple(out)


def _score_text(text: str, term: str, weight: float) -> FieldMatch | None:
    """一个词在一个字段里的匹配分与高亮区间。text 须已转小写。"""
    if not text or not term:
        return None
    exact = _exact_ranges(text, term)
    if exact:
        n = len(text)
        score = _EXACT_BASE
        score += min(80.0, 80.0 * len(term) / max(1, n))
        if text.strip() == term:
            score += 120.0
        elif exact[0][0] == 0:
            score += 25.0
        score += min(20.0, 5.0 * (len(exact) - 1))
        return FieldMatch(round(score * weight, 3), tuple(exact), True)
    indices = _best_subsequence(text, term)
    if not indices:
        return None
    span = indices[-1] - indices[0] + 1
    compact = len(term) / float(span)
    score = (_FUZZY_BASE + _FUZZY_COMPACT_BONUS * compact) * weight
    return FieldMatch(round(score, 3), _indices_to_ranges(indices), False)


def _flatten_note(text: str):
    """把备注压成一行用于摘录，同时保留原字符到折叠文本的下标映射。"""
    chars: list[str] = []
    kept_orig: list[int] = []
    prev_space = False
    for i, ch in enumerate(text):
        if ch.isspace():
            if prev_space:
                continue
            chars.append(" ")
            kept_orig.append(i)
            prev_space = True
        else:
            chars.append(ch)
            kept_orig.append(i)
            prev_space = False
    return "".join(chars), kept_orig


def make_snippet(text: str, ranges, before: int = 22, after: int = 46,
                 budget: int = 92, label: str = ""):
    """围绕第一个命中截一段可读摘录，返回 {label,text,ranges}。

    ranges 是原文下标；摘录里带两侧省略号，并重新计算高亮区间。
    备注里的换行、制表符和连续空白折叠为单个空格。
    """
    text = str(text or "")
    if not text:
        return None
    ranges = merge_ranges(ranges)
    if not ranges:
        return None
    if any(ch.isspace() for ch in text):
        flat, kept = _flatten_note(text)
        mapped = []
        for s, e in ranges:
            a = bisect.bisect_left(kept, s)
            b = bisect.bisect_left(kept, e)
            if b > a:
                mapped.append((a, b))
        ranges = merge_ranges(mapped)
        if not ranges:
            return None
    else:
        flat = text
    first_s, first_e = ranges[0]
    start = max(0, first_s - before)
    end = min(len(flat), start + budget)
    if end < first_e + after:
        end = min(len(flat), first_e + after)
        start = max(0, end - budget)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(flat) else ""
    pieces = []
    if prefix:
        pieces.append(prefix)
    snip_ranges = []
    for s, e in ranges:
        if e <= start or s >= end:
            continue
        s2 = max(s, start) - start + len(prefix)
        e2 = min(e, end) - start + len(prefix)
        if e2 > s2:
            snip_ranges.append((s2, e2))
    body = flat[start:end]
    out = prefix + body + suffix
    # 摘录里首尾空白在显示上不占位；保留长度映射更稳妥，因此不改 text，
    # 只让调用方把标签和摘录放在一个水平布局里。
    return {"text": out, "ranges": merge_ranges(snip_ranges), "label": label}


def _attachment_matches(attachments, terms):
    """附件名命中：按附件顺序返回名称+区间，计分取各附件最高分。"""
    hits = []
    best_score = 0.0
    best_had = False
    for name in attachments:
        folded = str(name or "").lower()
        if not folded:
            continue
        merged = []
        got = False
        for term in terms:
            m = _score_text(folded, term, FIELD_WEIGHTS["attachment"])
            if m:
                merged.extend(m.ranges)
                got = True
                if m.score > best_score:
                    best_score = m.score
        if got:
            hits.append({"name": str(name), "ranges": merge_ranges(merged)})
            best_had = True
    return hits, best_score if best_had else None


def score_task(task: dict, query: str, attachment_names=None):
    """匹配一个任务；不匹配返回 None，匹配返回带分数/高亮/摘录的 dict。"""
    terms = split_terms(query)
    if not terms:
        return None
    title_orig = str(task.get("title") or "")
    note_orig = str(task.get("note") or "")
    title = title_orig.lower()
    note = note_orig.lower()
    attachments = [str(a) for a in (attachment_names or []) if a]
    total = 0.0
    title_ranges: list[tuple[int, int]] = []
    note_ranges: list[tuple[int, int]] = []
    matched_fields: set[str] = set()

    for term in terms:
        title_m = _score_text(title, term, FIELD_WEIGHTS["title"])
        note_m = _score_text(note, term, FIELD_WEIGHTS["note"])
        _att_hits, att_score = _attachment_matches(attachments, [term])

        candidates = []
        if title_m:
            candidates.append(("title", title_m))
        if note_m:
            candidates.append(("note", note_m))
        if att_score is not None:
            candidates.append(("attachment", FieldMatch(
                round(att_score, 3), (), False)))
        if not candidates:
            return None

        # 同一个词命中多个字段时，最佳字段决定主体分；额外字段加一点覆盖分。
        candidates.sort(key=lambda kv: kv[1].score, reverse=True)
        total += candidates[0][1].score
        total += 10.0 * (len(candidates) - 1)
        for field, m in candidates:
            matched_fields.add(field)
        if title_m:
            title_ranges.extend(title_m.ranges)
        if note_m:
            note_ranges.extend(note_m.ranges)

    title_ranges = merge_ranges(title_ranges)
    note_ranges = merge_ranges(note_ranges)
    att_hits, _ = _attachment_matches(attachments, terms)
    note_snippet = make_snippet(note_orig, note_ranges, label="备注")
    att_snippet = None
    if att_hits:
        att_snippet = make_snippet(att_hits[0]["name"], att_hits[0]["ranges"],
                                   before=10, after=32, budget=64,
                                   label="附件")
    return {
        "query": str(query or "").strip(),
        "terms": tuple(terms),
        "score": round(total, 3),
        "title_ranges": title_ranges,
        "note_ranges": note_ranges,
        "note_snippet": note_snippet,
        "attachment_snippet": att_snippet,
        "attachment_hits": att_hits,
        "matched_fields": tuple(f for f in FIELD_ORDER if f in matched_fields),
    }


def task_date_key(task: dict) -> str:
    """排序日期：优先完成日，其次创建日/计划日，均取 YYYY-MM-DD HH:MM:SS 串。"""
    for field in ("completed_at", "created_at", "due_date"):
        value = str(task.get(field) or "").strip()
        if value:
            return value[:19]
    return ""
