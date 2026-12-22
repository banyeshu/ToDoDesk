"""TodoDesk 历史窗口自绘控件：胶囊悬停详情卡 _HoverCard 与周视图自绘板 _WeekBoard。"""

from __future__ import annotations

import datetime as dt

import shiboken6

from PySide6.QtCore import Qt, QPoint, QPointF, QRectF, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)

from db import next_occurrence
from theme import DEFAULT_THEME, resolve_palette
from widgets import paint_round_card

from history_model import _parse_date, _qcolor, _was_late_completed


class _HoverCard(QWidget):
    """周视图胶囊悬停详情卡：程序风格实底小卡，深/浅主题自适应。

    1.3.87：透明顶层 + `paint_round_card()` 自绘 10px 抗锯齿圆角；不再用
    二值 mask 裁角（会锯齿）。
    """

    detail_clicked = Signal(int)
    RAD = 10

    def __init__(self, settings: dict, parent=None):
        super().__init__(parent, Qt.WindowType.ToolTip
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.settings = settings
        self._card_palette = resolve_palette(
            settings.get("theme", DEFAULT_THEME),
            settings.get("accent", "蓝色"),
            settings.get("bg_style", "默认"))
        self._task_id = 0

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 9)
        lay.setSpacing(3)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.dot = QLabel("●")
        self.dot.setFixedSize(10, 12)
        head.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.title = QLabel()
        self.title.setObjectName("cardTitle")
        head.addWidget(self.title, 1)
        lay.addLayout(head)

        self.state = QLabel()
        self.state.setObjectName("cardLine")
        lay.addWidget(self.state)
        self.recur = QLabel()
        self.recur.setObjectName("cardLine")
        lay.addWidget(self.recur)
        self.desc = QLabel()
        self.desc.setObjectName("cardLine")
        self.desc.setWordWrap(True)
        self.desc.setMaximumWidth(300)
        lay.addWidget(self.desc)
        self.atts = QLabel()
        self.atts.setObjectName("cardLine")
        lay.addWidget(self.atts)
        self.times = QLabel()
        self.times.setObjectName("cardSub")
        lay.addWidget(self.times)
        self.link = QLabel()
        self.link.setObjectName("cardSub")
        lay.addWidget(self.link)
        self.hint = QLabel("点开展开详情与历程")
        self.hint.setObjectName("cardHint")
        self.hint.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hint.mousePressEvent = lambda e: self.detail_clicked.emit(self._task_id)
        lay.addWidget(self.hint)

    def paintEvent(self, event):
        super().paintEvent(event)
        import theme
        paint_round_card(self, self.RAD,
                         *theme.popup_round_colors(self._card_palette))

    def popup(self, ch: dict, gpos: QPoint):
        t = ch["task"]
        self._task_id = t["id"]
        state = (ch["days"][0][1] if ch["days"] else "plan")

        if t["status"] == 1:
            state_txt = ("已完成（逾期完成）" if _was_late_completed(t)
                         else "已按时完成")
        elif t.get("overdue"):
            od = t.get("overdue_span_label", "")
            state_txt = f"未完成 · 已逾期{od}" if od else "未完成 · 已逾期"
        elif (t.get("start_date")
              and t["start_date"] > dt.date.today().isoformat()):
            state_txt = "○ 待开始（计划内）"
        elif state == "due":
            state_txt = "● 今日计划完成"
        else:
            state_txt = "● 进行中（计划内）"

        self.title.setText(t["title"])
        self.state.setText(state_txt)
        recur = t.get("recurring")
        if recur:
            base = ch["due"] or _parse_date(t.get("created_at", ""))
            txt = {"monthly": "每月循环", "weekly": "每周循环",
                   "daily": "每日循环"}.get(recur, "循环")
            if base:
                if recur == "monthly":
                    txt += f" · 每月 {base.day} 号"
                # 下次出现：未完成且当期未到 = 当期日；否则滚动到未来最近循环日
                if t["status"] != 1 and base >= dt.date.today():
                    nxt = base
                else:
                    nxt = next_occurrence(
                        base, recur, t.get("recurring_days", ""))
                txt += f" · 下次 {nxt.strftime('%m-%d')}"
            self.recur.setText(txt)
        else:
            self.recur.setText("")
        self.recur.setVisible(bool(recur))
        note = (t.get("note") or "").strip()
        self.desc.setText(f"描述：{note[:80]}" if note else "描述：（无）")
        self.desc.setVisible(bool(note))
        atts = t.get("attachments") or []
        if atts:
            names = "、".join(str(a.get("name", "")) for a in atts[:4])
            if len(atts) > 4:
                names += "…"
            self.atts.setText(f"附件 {len(atts)} 个 · {names}")
        else:
            self.atts.setText("附件：无")

        times = []
        if t.get("start_date"):
            st = ch.get("start") or _parse_date(t.get("start_date") or "")
            start_txt = f"开始 {st.strftime('%m-%d')}"
            if t.get("start_time"):
                start_txt += f" {t['start_time']}"
            times.append(start_txt)
        times.append(f"创建 {t.get('created_label') or ch['created'].isoformat()}")
        if ch["due"]:
            plan = f"计划 {ch['due'].strftime('%m-%d')}"
            if t.get("due_time"):
                plan += f" {t['due_time']}"
            times.append(plan)
        if t["status"] == 1 and t.get("completed_label"):
            times.append(f"完成 {t['completed_label']}")
            if t.get("duration_span_label"):
                times.append(f"耗时 {t['duration_span_label']}")
        self.times.setText(" · ".join(times))
        self.link.setText(
            f"链路 {ch['real_start'].strftime('%m-%d')} → "
            f"{ch['real_end'].strftime('%m-%d')}")

        c = resolve_palette(
            self.settings.get("theme", DEFAULT_THEME),
            self.settings.get("accent", "蓝色"),
            self.settings.get("bg_style", "默认"),
        )
        self._card_palette = c
        accent = {"plan": c["accent"], "due": c["accent2"],
                  "overdue": c["danger"], "done": c["success"]}.get(
                      state, c["accent"])
        self.setStyleSheet(f"""
            QLabel#cardTitle {{
                color: {c['text']}; font-size: 13px; font-weight: 700;
                background: transparent; border: none;
            }}
            QLabel#cardLine {{
                color: {c['text2']}; font-size: 11px;
                background: transparent; border: none;
            }}
            QLabel#cardSub {{
                color: {c['text3']}; font-size: 10px;
                background: transparent; border: none;
            }}
            QLabel#cardHint {{
                color: {accent}; font-size: 10px;
                background: transparent; border: none;
            }}
        """)
        self.dot.setStyleSheet(f"color:{accent};font-size:9px;"
                               "background:transparent;border:none;")

        self.adjustSize()
        screen = QApplication.screenAt(gpos)
        geo = screen.availableGeometry() if screen else QApplication.primaryScreen().availableGeometry()
        x, y = gpos.x() + 16, gpos.y() + 18
        if x + self.width() > geo.right() - 8:
            x = gpos.x() - self.width() - 16
        if y + self.height() > geo.bottom() - 8:
            y = max(geo.top() + 8, gpos.y() - self.height() - 12)
        self.move(x, y)
        self.show()
        self.raise_()


class _PickerPopup(QFrame):
    """周/月快速选择弹窗的公共外壳与滚动/统计逻辑。"""

    picked = Signal(object)  # datetime.date
    RAD = 12

    def __init__(self, store, parent, title: str, object_name: str,
                 title_name: str, item_name: str, today_text: str,
                 width: int, min_height: int, max_height: int,
                 scroll_margin: int):
        super().__init__(parent, Qt.WindowType.Popup
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        # 1.3.87：透明顶层 + 自绘抗锯齿圆角（paint_round_card）。
        self.setObjectName(object_name)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.store = store
        self._today = dt.date.today()
        self._current_row = None
        self._item_name = item_name
        self._scroll_margin = scroll_margin

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 9, 10, 9)
        lay.setSpacing(6)
        title_lbl = QLabel(title)
        title_lbl.setObjectName(title_name)
        lay.addWidget(title_lbl)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        self._list = QWidget()
        self._list_lay = QVBoxLayout(self._list)
        self._list_lay.setContentsMargins(0, 0, 0, 0)
        self._list_lay.setSpacing(2)
        self.scroll.setWidget(self._list)
        lay.addWidget(self.scroll, 1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_today = QPushButton(today_text)
        btn_today.setObjectName("ghost")
        btn_today.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_today.clicked.connect(self._pick_today)
        foot.addWidget(btn_today)
        lay.addLayout(foot)

        self.setFixedWidth(width)
        self.setMinimumHeight(min_height)
        self.setMaximumHeight(max_height)

    def prepare(self, selected: dt.date, today: dt.date):
        self._today = today
        self._clear_rows()
        self._current_row = None
        self._prepare_rows(selected, today)
        self._list_lay.addStretch(1)
        self.adjustSize()

    def showEvent(self, event):
        # 弹层永远实底：主窗的「背景透明度」不该透到悬在别处内容上的面板
        import theme
        if theme.POPUP_QSS and self.styleSheet() != theme.POPUP_QSS:
            self.setStyleSheet(theme.POPUP_QSS)
        super().showEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        import theme
        paint_round_card(self, self.RAD, *theme.popup_round_colors())

    def _prepare_rows(self, selected: dt.date, today: dt.date):
        raise NotImplementedError

    def _today_target(self) -> dt.date:
        raise NotImplementedError

    def _clear_rows(self):
        while self._list_lay.count():
            item = self._list_lay.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

    def scroll_to_current(self):
        if self._current_row is not None:
            self.scroll.ensureWidgetVisible(
                self._current_row, 0, self._scroll_margin)

    def _counts(self, group) -> dict[dt.date, int]:
        groups: dict[dt.date, set] = {}
        try:
            tasks = self.store.list_tasks(include_done=True)
        except Exception:
            return {}
        for t in tasks:
            for key in ("created_at", "due_date", "completed_at"):
                raw = (t.get(key) or "")[:10]
                if not raw:
                    continue
                try:
                    d = dt.date.fromisoformat(raw)
                except ValueError:
                    continue
                groups.setdefault(group(d), set()).add(t["id"])
        return {g: len(ids) for g, ids in groups.items()}

    def _add_row(self, text: str, value: dt.date, is_current: bool,
                 tooltip: str):
        btn = QPushButton(text)
        btn.setObjectName(self._item_name)
        btn.setProperty("current", is_current)
        if is_current:
            self._current_row = btn
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tooltip)
        btn.clicked.connect(lambda _=False, v=value: self._pick(v))
        self._list_lay.addWidget(btn)

    def _pick(self, value: dt.date):
        self.picked.emit(value)
        self.close()

    def _pick_today(self):
        self._pick(self._today_target())


class WeekPickerPopup(_PickerPopup):
    """周视图的快速周列表：显示年/周与起止日期，点击直接跳转。"""

    def __init__(self, store, parent=None):
        super().__init__(
            store, parent, "快速选择周", "weekPickerPopup", "weekPickerTitle",
            "weekPickItem", "回到本周", 330, 230, 420, 80)

    def _prepare_rows(self, selected: dt.date, today: dt.date):
        counts = self._counts(
            lambda d: d - dt.timedelta(days=d.weekday()))
        today_monday = today - dt.timedelta(days=today.weekday())
        # 连续时间顺序：过去 12 周 → 当前周 → 未来 4 周
        for delta in range(-12, 5):
            monday = selected + dt.timedelta(weeks=delta)
            end = monday + dt.timedelta(days=6)
            iso = monday.isocalendar()
            if monday.month == end.month:
                span = f"{monday.month}月{monday.day}日–{end.day}日"
            else:
                span = (f"{monday.month}月{monday.day}日–"
                        f"{end.month}月{end.day}日")
            text = f"{iso.year}年 第{iso.week:02d}周   {span}"
            n = counts.get(monday, 0)
            if n:
                text += f"   {n} 项"
            if monday == today_monday:
                text += " · 本周"
            self._add_row(text, monday, monday == selected,
                          f"{monday.isoformat()} – {end.isoformat()}")

    def _today_target(self) -> dt.date:
        return self._today - dt.timedelta(days=self._today.weekday())


class MonthPickerPopup(_PickerPopup):
    """月视图的快速月列表：年月 + 任务数，点击直接跳转。"""

    def __init__(self, store, parent=None):
        super().__init__(
            store, parent, "快速选择月", "monthPickerPopup", "monthPickerTitle",
            "monthPickItem", "回到本月", 260, 240, 400, 70)

    def _prepare_rows(self, selected: dt.date, today: dt.date):
        selected = selected.replace(day=1)
        counts = self._counts(lambda d: d.replace(day=1))
        today_month = today.replace(day=1)
        # 连续时间顺序：过去 12 个月 → 当前月 → 未来 6 个月
        base = selected.year * 12 + selected.month - 1
        for delta in range(-12, 7):
            idx = base + delta
            y, m0 = divmod(idx, 12)
            first = dt.date(y, m0 + 1, 1)
            text = f"{y}年{m0 + 1}月"
            n = counts.get(first, 0)
            if n:
                text += f"   {n} 项"
            if first == today_month:
                text += " · 本月"
            self._add_row(text, first, first == selected,
                          f"{y}年{m0 + 1}月")

    def _today_target(self) -> dt.date:
        return self._today.replace(day=1)

class _WeekBoard(QWidget):
    """周视图自绘板：日期表头 + 7 列甘特式任务条。

    一条任务在它跨越的那几天里合并成一整条胶囊（甘特条）：跨几天就横跨
    几列，不再每天断开、也不再画同任务连线箭头。条的长度就是任务的持续
    区间，一眼看出哪件事拖了好几天。
    - 进行中：任务专属色实心条（文字反白）
    - 逾期未完成：条外加一圈红环，文字前缀 !
    - 已完成：整条向背景褪色、文字变淡，统一带 ✓（不用删除线）
    - 本周之前开始 / 之后仍在延续：首尾带 …
    悬停任一条：该条描边加亮加粗、填充略增强，其余条保持原样，弹出详情卡。
    点击条打开详情；点击表头日期查看当天待办。
    """

    clicked = Signal(int)
    detail_clicked = Signal(int)  # 悬停卡「展开详情」入口
    day_clicked = Signal(str)  # ISO 日期

    CAP_H = 26
    GAP = 7
    HEAD_H = 64.0
    TOP = HEAD_H + 8
    MIN_COL_W = 78.0

    STATE_COLORS_DARK = {
        # state: (填充, 边框, 强调色)
        "plan":    ("rgba(74,144,217,0.14)", "rgba(74,144,217,0.42)", "#4a90d9"),
        "due":     ("rgba(74,144,217,0.30)", "rgba(74,144,217,0.70)", "#7fb7f0"),
        "overdue": ("rgba(239,68,68,0.22)",  "rgba(239,68,68,0.62)",  "#ef4444"),
        "done":    ("rgba(34,197,94,0.18)",  "rgba(34,197,94,0.55)",  "#66bb6a"),
        "touch":   ("rgba(245,158,11,0.16)", "rgba(245,158,11,0.50)", "#f59e0b"),
    }
    STATE_COLORS_LIGHT = {
        "plan":    ("rgba(37,99,235,0.12)",  "rgba(37,99,235,0.40)",  "#2563eb"),
        "due":     ("rgba(37,99,235,0.22)",  "rgba(37,99,235,0.62)",  "#1d4ed8"),
        "overdue": ("rgba(220,38,38,0.13)",  "rgba(220,38,38,0.45)",  "#dc2626"),
        "done":    ("rgba(22,163,74,0.13)",  "rgba(22,163,74,0.45)",  "#16a34a"),
        "touch":   ("rgba(217,119,6,0.14)",  "rgba(217,119,6,0.45)",  "#d97706"),
    }

    _CHAIN_PALETTE = ("#3b82f6", "#8b5cf6", "#ec4899", "#f59e0b",
                      "#10b981", "#06b6d4", "#f97316")

    def _chain_color(self, ch: dict) -> str:
        """每条任务固定一个专属颜色（按任务 id 哈希），一条一个色。"""
        tid = ch["task"]["id"]
        return self._CHAIN_PALETTE[hash(tid) % len(self._CHAIN_PALETTE)]

    def _chain_is_done(self, ch: dict) -> bool:
        return ch["task"]["status"] == 1

    @staticmethod
    def _chain_overdue(ch: dict) -> bool:
        """整条链里只要有一天的状态是逾期，条上就带红环与 ! 前缀。"""
        return any(info[1] == "overdue" for info in ch.get("days", ()))

    def _panel_bg(self) -> str:
        """当前主题的面板底色（完成条褪色目标）。"""
        t = resolve_palette(
            self.settings.get("theme", DEFAULT_THEME),
            self.settings.get("accent", "蓝色"),
            self.settings.get("bg_style", "默认"),
        )
        return t.get("panel", "#1e1f22")

    def _state_colors(self) -> dict:
        return (self.STATE_COLORS_LIGHT
                if self.settings.get("theme", DEFAULT_THEME) == "light"
                else self.STATE_COLORS_DARK)

    def __init__(self, settings: dict, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.week_start = dt.date.today()
        self.today = dt.date.today()
        self.chains: list[dict] = []
        self._bars: list[tuple[dict, int, int, int]] = []  # 链, 首列, 末列, 车道
        self._span_by_tid: dict[int, tuple[int, int]] = {}
        self._day_caps: list[list[tuple[dict, tuple]]] = [[] for _ in range(7)]
        self._hit_rects: list[tuple[QRectF, dict]] = []
        self._stats: list[tuple[int, int, int, int]] = [(0, 0, 0, 0)] * 7
        self._hover_id = None
        self._card: _HoverCard | None = None
        self._col_ws: list[float] = [self.MIN_COL_W] * 7  # 内容需求列宽
        self._col_xs: list[float] = [0.0] * 7             # 列起点 x（含拉伸）
        self._col_rows = 0
        self._scale = 1.0
        self._compact = False
        self.setMouseTracking(True)
        self.setAutoFillBackground(False)
        self.setMinimumHeight(60)

    def set_data(self, week_start: dt.date, today: dt.date, chains: list[dict]):
        self.week_start = week_start
        self.today = today
        self.chains = chains
        self._hover_id = None
        self._hide_card()
        self._layout()
        self._measure_cols()
        self._apply_width()
        h = self.TOP + self._col_rows * (self.CAP_H + self.GAP) + 6
        self.setMinimumHeight(max(60, h))
        self.updateGeometry()

    def relayout(self):
        """主题切换后重算与重绘（配色随 settings.theme 实时读取）。"""
        self._hide_card()
        self._measure_cols()
        self._apply_width()

    def set_compact(self, on: bool):
        """桌面小组件：列宽不再被长标题撑开，文字按列宽省略。

        普通历史窗口仍按标题长度分配列宽（必要时横向滚动）；小组件要的是
        固定一周七列都能同时看到：优先给长标题留宽，超出组件宽度时按比例
        压缩额外宽度，实在放不下的标题在条内省略。
        """
        on = bool(on)
        if self._compact == on:
            return
        self._compact = on
        self._measure_cols()
        self._apply_width()

    # ------------------------------------------------------------ 列宽
    def _measure_cols(self):
        """按任务条文字算列宽：单日任务当天吃满，跨天任务把文字量摊到各列。"""
        fm = QFontMetrics(self._font(False))
        ws = [float(self.MIN_COL_W)] * 7
        for ch, first, last, _lane in self._bars:
            # 左右留白合计 38px（端点圆点/菱形），再留 4px 取整余量，避免
            # 恰好卡在边界的标题被 Qt 的 elidedText 多省掉一个字。
            need = fm.horizontalAdvance(self._bar_text(ch)) + 42.0
            span = last - first + 1
            have = sum(ws[first:last + 1])
            if need > have and span > 0:
                extra = (need - have) / span
                for col in range(first, last + 1):
                    ws[col] += extra
        if self._compact:
            # 小组件：优先保留长标题需要的列宽；放不下时把「超出基础列宽」
            # 的部分等比压缩，而不是直接让整张周板横向滚动或被长标题撑开。
            available = max(1.0, float(self.width()))
            base = self.MIN_COL_W * 7
            total = sum(ws)
            if available >= base and total > available:
                need_extra = total - base
                if need_extra > 0:
                    ratio = max(0.0, min(1.0, (available - base) / need_extra))
                    ws = [self.MIN_COL_W + (w - self.MIN_COL_W) * ratio
                          for w in ws]
        self._col_ws = ws

    def _apply_width(self):
        """窗口宽于内容需求时等比拉伸列宽，否则按内容宽度横向滚动。"""
        total = sum(self._col_ws)
        self.setMinimumWidth(int(total) if total else 0)
        self._scale = max(1.0, self.width() / total) if total > 0 else 1.0
        xs, acc = [], 0.0
        for w in self._col_ws:
            xs.append(acc)
            acc += w * self._scale
        self._col_xs = xs
        self.update()

    def _col_w(self, col: int) -> float:
        return self._col_ws[col] * self._scale

    def _col_at(self, x: float) -> int | None:
        for col in range(7):
            if self._col_xs[col] <= x < self._col_xs[col] + self._col_w(col):
                return col
        return None

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._compact:
            self._measure_cols()
        self._apply_width()

    # ------------------------------------------------------------ 布局
    def _layout(self):
        """把每条链压缩成一条甘特条：首列..末列，按车道自上而下避让。

        车道贪心：条与已有车道上的条在列区间上不重叠就复用该车道，
        否则下移一行。同一天开始的条优先占上面的车道，视觉更整齐。
        """
        spans = []
        for ch in self.chains:
            days = ch.get("days") or []
            if not days:
                continue
            cols = [info[0] for info in days]
            first, last = min(cols), max(cols)
            spans.append((first, last,
                          str(ch["task"].get("due_time") or ""),
                          str(ch["task"].get("title") or ""), ch))
        spans.sort(key=lambda s: (s[0], s[1], s[2], s[3]))

        lane_ends: list[int] = []   # 每条车道已占用的最后一列
        self._bars = []
        self._day_caps = [[] for _ in range(7)]
        self._span_by_tid = {}
        for first, last, _time, _title, ch in spans:
            lane = 0
            while lane < len(lane_ends) and lane_ends[lane] >= first:
                lane += 1
            if lane == len(lane_ends):
                lane_ends.append(last)
            else:
                lane_ends[lane] = last
            self._bars.append((ch, first, last, lane))
            self._span_by_tid[ch["task"]["id"]] = (first, last)
            for info in ch["days"]:
                self._day_caps[info[0]].append((ch, info))
        self._col_rows = len(lane_ends)
        for col in range(7):
            self._day_caps[col].sort(
                key=lambda pair: self._lane_of(pair[0]))
        self._compute_stats()

    def _lane_of(self, ch: dict) -> int:
        for bar_ch, _f, _l, lane in self._bars:
            if bar_ch is ch:
                return lane
        return 0

    def _compute_stats(self):
        """表头角标统计：按天累计覆盖到当天的条（待办 / 逾期 / 完成 / 处理）。"""
        stats = []
        for col in range(7):
            day = self.week_start + dt.timedelta(days=col)
            n_todo = n_over = n_done = n_touch = 0
            for ch in self.chains:
                span = self._span_by_tid.get(ch["task"]["id"])
                if span is None or not (span[0] <= col <= span[1]):
                    continue
                t = ch["task"]
                due = ch.get("due")
                if t.get("status") == 1:
                    if ch.get("done") == day:
                        n_done += 1
                    elif due == day:
                        n_todo += 1
                elif due is not None and due < day:
                    n_over += 1
                else:
                    n_todo += 1
                if day in ch.get("touches", ()):
                    n_touch += 1
            stats.append((n_todo, n_over, n_done, n_touch))
        self._stats = stats

    def _bar_rect(self, lane: int, first: int, last: int) -> QRectF:
        x1 = self._col_xs[first] + 5.0
        x2 = self._col_xs[last] + self._col_w(last) - 5.0
        y = self.TOP + lane * (self.CAP_H + self.GAP)
        return QRectF(x1, y, max(30.0, x2 - x1), float(self.CAP_H))

    def _bar_text(self, ch: dict) -> str:
        """任务条的完整文字：状态前缀 + 标题 + 跨周/提前完成标记。"""
        t = ch["task"]
        cont_l = (ch.get("real_start") is not None
                  and ch["real_start"] < self.week_start)
        cont_r = (ch.get("real_end") is not None
                  and ch["real_end"] > self.week_start + dt.timedelta(days=6))
        prefix = "… " if cont_l else ""
        if t.get("recurring"):
            prefix += "↻ "
        if t.get("status") == 1:
            # 已完成：整条统一打勾（逾期补完成不再叠 ! ）
            prefix += "✓ "
        elif self._chain_overdue(ch):
            prefix += "! "
        text = prefix + t["title"] + (" …" if cont_r else "")
        due, done = ch.get("due"), ch.get("done")
        if (t.get("status") == 1 and due is not None and done is not None
                and done < due and due <= self.week_start + dt.timedelta(days=6)):
            text += " ·提前完成"
        return text

    # ------------------------------------------------------------ 兼容接口
    def _caps_text(self, ch: dict, info: tuple) -> str:
        """单日胶囊文本（旧接口保留：测试与悬停卡按天取文案时用）。"""
        _col, state, _is_start, _is_due, _seg = info
        t = ch["task"]
        # 任务一旦完成，整条链（计划日/处理日/完成日）都带 ✓，不只完成当天
        chain_done = t.get("status") == 1
        first = info is ch["days"][0]
        last = info is ch["days"][-1]
        cont_l = ch["real_start"] < self.week_start
        cont_r = ch["real_end"] > self.week_start + dt.timedelta(days=6)
        prefix = "… " if (first and cont_l) else ""
        if t.get("recurring"):
            prefix += "↻ "
        if (self.week_start + dt.timedelta(days=_col)
                in ch.get("touches", ())):
            prefix += "✎ "
        if chain_done:
            prefix += "✓ "
        elif state == "overdue":
            prefix += "! "
        elif state == "done":
            prefix += "✓ "
        text = prefix + t["title"] + (" …" if (last and cont_r) else "")
        if (state == "due" and info[3] and t.get("status") == 1
                and ch.get("done") is not None and ch.get("due") is not None
                and ch["done"] < ch["due"]):
            text += " ·已提前完成"
        return text

    @staticmethod
    def _font(strike: bool) -> QFont:
        f = QFont()
        f.setPointSizeF(8.5)
        f.setBold(True)
        f.setStrikeOut(strike)
        return f

    @staticmethod
    def _mix(a: QColor, b: QColor, w: float) -> QColor:
        """把 a 向 b 混合 w（0=纯 a，1=纯 b），保留 a 的 alpha。"""
        return QColor(
            int(a.red() * (1 - w) + b.red() * w),
            int(a.green() * (1 - w) + b.green() * w),
            int(a.blue() * (1 - w) + b.blue() * w),
            a.alpha())

    @staticmethod
    def _on_color(bg: QColor) -> QColor:
        """深底配浅字、浅底配深字：保证实心条上的标题始终清晰。"""
        lum = (0.299 * bg.red() + 0.587 * bg.green()
               + 0.114 * bg.blue()) / 255.0
        return QColor("#14202e") if lum > 0.60 else QColor("#ffffff")

    # ------------------------------------------------------------ 绘制
    def paintEvent(self, event):
        try:
            self._paint_all(event)
        except Exception:
            import traceback
            with open("_painterr.txt", "w", encoding="utf-8") as f:
                f.write(traceback.format_exc())
            raise

    def _paint_all(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = resolve_palette(
            self.settings.get("theme", DEFAULT_THEME),
            self.settings.get("accent", "蓝色"),
            self.settings.get("bg_style", "默认"),
        )
        w = float(self.width())
        h = float(self.height())
        if w < 14:
            return

        # 今日列底色（表头下贯通）+ 列分隔线
        today_col = (self.today - self.week_start).days
        if 0 <= today_col < 7:
            p.fillRect(QRectF(self._col_xs[today_col], self.HEAD_H,
                              self._col_w(today_col), h - self.HEAD_H),
                       _qcolor(c["today_col_bg"]))
        p.setPen(QPen(_qcolor(c["grid_line"]), 1))
        for i in range(1, 7):
            x = round(self._col_xs[i])
            p.drawLine(QPointF(x, self.HEAD_H), QPointF(x, h))

        self._paint_header(p, c)

        self._hit_rects = []
        if not self.chains:
            f = QFont()
            f.setPointSizeF(9.0)
            p.setFont(f)
            p.setPen(_qcolor(c["text3"]))
            p.drawText(QRectF(0, self.HEAD_H + 30, w, 40),
                       Qt.AlignmentFlag.AlignCenter, "本周无任务")
            return

        # 甘特条：一条任务一条，按车道自上而下
        for ch, first, last, lane in self._bars:
            rect = self._bar_rect(lane, first, last)
            self._paint_bar(p, c, rect, ch, (first, last))
            self._hit_rects.append((rect, ch))

    def _paint_header(self, p: QPainter, c: dict):
        """自绘日期表头：与月视图单元格风格一致 + 每日统计角标。"""
        f_num = QFont()
        f_num.setPointSizeF(10.0)
        f_num.setBold(True)
        f_wk = QFont()
        f_wk.setPointSizeF(7.5)
        f_bd = QFont()
        f_bd.setPointSizeF(7.0)
        f_bd.setBold(True)
        names = ["一", "二", "三", "四", "五", "六", "日"]
        sc = self._state_colors()
        for col in range(7):
            day = self.week_start + dt.timedelta(days=col)
            is_today = day == self.today
            cell = QRectF(self._col_xs[col] + 3.0, 4.0,
                          self._col_w(col) - 6.0, self.HEAD_H - 8.0)
            if is_today:
                p.setBrush(_qcolor(c["today_cell_bg"]))
                p.setPen(QPen(_qcolor(c["today_cell_border"]), 1))
                p.drawRoundedRect(cell, 8.0, 8.0)
            p.setFont(f_num)
            p.setPen(_qcolor(c["text"] if is_today
                             else (c["text3"] if col >= 5 else c["text2"])))
            p.drawText(QRectF(cell.left(), cell.top() + 3.0,
                              cell.width(), 18.0),
                       Qt.AlignmentFlag.AlignCenter, f"{day.month:02d}/{day.day:02d}")
            p.setFont(f_wk)
            p.setPen(_qcolor(c["today_week_color"] if is_today else c["text3"]))
            p.drawText(QRectF(cell.left(), cell.top() + 20.0,
                              cell.width(), 13.0),
                       Qt.AlignmentFlag.AlignCenter,
                       "今天" if is_today else f"周{names[col]}")
            # 第三行：统计角标（蓝待办 / 红逾期 / 绿完成 / 橙处理）
            n_todo, n_over, n_done, n_touch = self._stats[col]
            badges = [(n_todo, sc["plan"][2], "个待办"),
                      (n_over, sc["overdue"][2], "个逾期"),
                      (n_done, sc["done"][2], "个完成"),
                      (n_touch, sc["touch"][2], "个处理")]
            shown = [(n, colr, tip) for n, colr, tip in badges if n > 0]
            if shown:
                dia, gap = 12.0, 4.0
                total = len(shown) * dia + (len(shown) - 1) * gap
                bx = cell.center().x() - total / 2.0
                by = cell.top() + 36.0
                for n, colr, _tip in shown:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(_qcolor(colr))
                    p.drawEllipse(QPointF(bx + dia / 2, by + dia / 2),
                                  dia / 2, dia / 2)
                    p.setFont(f_bd)
                    p.setPen(QColor("#ffffff"))
                    p.drawText(QRectF(bx, by - 1.0, dia, dia),
                               Qt.AlignmentFlag.AlignCenter, str(n))
                    bx += dia + gap

    def _paint_bar(self, p: QPainter, c: dict, rect: QRectF,
                    ch: dict, span: tuple[int, int]):
        first, last = span
        t = ch["task"]
        tid = t["id"]
        hovered = self._hover_id == tid
        is_done_chain = t.get("status") == 1
        overdue = self._chain_overdue(ch)

        chain_q = _qcolor(self._chain_color(ch))
        bg_q = _qcolor(self._panel_bg())
        if is_done_chain:
            # 完成：浅色填充（向背景褪色，色相保留），文字单独压淡；
            # 悬停时略增强填充，让当前条更醒目
            fill_q = self._mix(bg_q, chain_q, 0.36 if hovered else 0.24)
            fill_q.setAlpha(240)
            text_fill_q = fill_q
            border_col = self._mix(chain_q, bg_q, 0.34)
        else:
            state_q = _qcolor(self._state_colors()["plan"][0])
            fill_q = self._mix(chain_q, state_q, 0.14)
            text_fill_q = fill_q
            if hovered:
                # 悬停时填充略增强（深色主题提亮、浅色主题略加深）；
                # 文字/标记的明暗仍按原填充判断，避免悬停瞬间黑白反转
                tint = (QColor("#ffffff") if bg_q.lightness() < 128
                        else QColor("#000000"))
                fill_q = self._mix(fill_q, tint, 0.12)
            border_col = self._mix(fill_q, QColor("#000000"), 0.16)
        base = (_qcolor(self._state_colors()["overdue" if overdue else "plan"][2])
                if hovered else border_col)
        pen_w = 1.9 if hovered else (1.3 if last > first else 1.1)
        p.setPen(QPen(base, pen_w))
        p.setBrush(fill_q)
        p.drawRoundedRect(rect, self.CAP_H / 2.0, self.CAP_H / 2.0)

        # 逾期未完成：条内再套一圈红环
        if overdue and not is_done_chain:
            ring = QRectF(rect).adjusted(1.6, 1.6, -1.6, -1.6)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_qcolor(self._state_colors()["overdue"][2]), 1.6))
            p.drawRoundedRect(ring, (self.CAP_H - 3.2) / 2.0,
                              (self.CAP_H - 3.2) / 2.0)

        cy = rect.center().y()
        if is_done_chain:
            mark_q = chain_q
        else:
            mark_q = self._on_color(text_fill_q)
            mark_q.setAlpha(int(mark_q.alpha() * 0.92))

        # 条在周内开始：左端小圆点（本周之前就开始的条用 … 表示，不画点）
        starts_here = (ch.get("real_start") is not None
                       and ch["real_start"] >= self.week_start)
        if starts_here:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(mark_q)
            p.drawEllipse(QPointF(rect.left() + 10.0, cy), 3.0, 3.0)

        # 计划完成日：条内对应列右缘画小菱形
        due = ch.get("due")
        due_col = None
        if due is not None:
            dc = (due - self.week_start).days
            if first <= dc <= last:
                due_col = dc
        if due_col is not None:
            dx = self._col_xs[due_col] + self._col_w(due_col) - 12.0
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(mark_q)
            p.drawPolygon(QPolygonF([
                QPointF(dx, cy - 3.5), QPointF(dx + 3.5, cy),
                QPointF(dx, cy + 3.5), QPointF(dx - 3.5, cy),
            ]))

        left_pad = 18.0 if starts_here else 11.0
        right_pad = 20.0 if due_col is not None else 12.0
        f = self._font(False)
        fm = QFontMetrics(f)
        text = fm.elidedText(self._bar_text(ch),
                             Qt.TextElideMode.ElideRight,
                             int(max(10.0, rect.width() - left_pad - right_pad)))
        p.setFont(f)
        if is_done_chain:
            txt_q = self._mix(_qcolor(c["text"]), chain_q, 0.28)
            txt_q.setAlpha(int(txt_q.alpha() * 0.62))
            p.setPen(txt_q)
        else:
            on = self._on_color(text_fill_q)
            on.setAlpha(int(on.alpha() * 0.95))
            p.setPen(on)
        p.drawText(QRectF(rect.left() + left_pad, rect.top(),
                          rect.width() - left_pad - 2.0, rect.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)

    # ------------------------------------------------------------ 交互
    def _chain_at(self, pos) -> dict | None:
        for rect, ch in self._hit_rects:
            if rect.contains(pos):
                return ch
        return None

    def _show_card(self, ch: dict, gpos):
        if self._card is None or not shiboken6.isValid(self._card):
            self._card = _HoverCard(self.settings)
            self._card.detail_clicked.connect(self.detail_clicked)
        else:
            self._card.settings = self.settings
        self._card.popup(ch, gpos)

    def _hide_card(self):
        if self._card is not None:
            if not shiboken6.isValid(self._card):
                self._card = None
                return
            self._card.hide()

    def mouseMoveEvent(self, e):
        ch = self._chain_at(e.position())
        over_head = e.position().y() <= self.HEAD_H
        self.setCursor(Qt.CursorShape.PointingHandCursor
                       if (ch is not None or over_head)
                       else Qt.CursorShape.ArrowCursor)
        if ch is not None:
            tid = ch["task"]["id"]
            if self._hover_id != tid:
                self._hover_id = tid
                self.update()
                # 进入新条时弹出一次并固定位置，避免跟随鼠标闪烁
                self._show_card(ch, e.globalPosition().toPoint())
        else:
            if self._hover_id is not None:
                self._hover_id = None
                self.update()
            self._hide_card()

    def leaveEvent(self, e):
        self.setCursor(Qt.CursorShape.ArrowCursor)
        if self._hover_id is not None:
            self._hover_id = None
            self.update()
        self._hide_card()

    def hideEvent(self, e):
        self._hide_card()
        super().hideEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            pos = e.position()
            # 表头：点日期看当天待办
            if pos.y() <= self.HEAD_H:
                col = self._col_at(pos.x())
                if col is not None:
                    self._hide_card()
                    self.day_clicked.emit(
                        (self.week_start + dt.timedelta(days=col)).isoformat())
                    return
            ch = self._chain_at(pos)
            if ch is not None:
                self._hide_card()
                self.clicked.emit(ch["task"]["id"])
                return
        super().mousePressEvent(e)


class _ClickableLabel(QLabel):
    """可点击的标签：用于右侧议程标题，长标题可换行而不撑出横向滚动。"""

    clicked = Signal()

    def mouseReleaseEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _MonthCell(QWidget):
    """滴答清单式月视图日期格：日期圆点 + 当日任务行 + 溢出「+N」。

    自绘而不是每格铺 QLabel，42 个复用控件只换数据、不重建子控件；
    有任务时显示标题（单行省略），单击任务开详情，单击空白选中日期，
    双击日期/「+N」进当天详情。今天用强调色圆形日期，选中日期用强调描边。
    """

    day_clicked = Signal(str)
    more_clicked = Signal(str)
    task_clicked = Signal(int)

    PAD_X = 7.0
    DATE_TOP = 5.0
    DATE_DIA = 22.0
    ROW_H = 18.0
    ROW_GAP = 1.0

    def __init__(self, settings: dict, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.setObjectName("monthCell")
        self.setProperty("date_iso", "")
        self.setMouseTracking(True)
        self._date: dt.date | None = None
        self._other = False
        self._today = False
        self._selected = False
        self._items: list[dict] = []
        self._shown: list[dict] = []
        self._row_rects: list[tuple[QRectF, dict]] = []
        self._more_rect = QRectF()
        self._hover_tid = None
        self._hover_more = False
        self._base_tip = ""

    # ------------------------------------------------------------ data
    def set_data(self, date: dt.date | None, other: bool, today: bool,
                 selected: bool, items: list[dict]):
        self._date = date
        self._other = bool(other)
        self._today = bool(today)
        self._selected = bool(selected)
        self._items = list(items or [])
        self._hover_tid = None
        self._hover_more = False
        iso = "" if (other or date is None) else date.isoformat()
        self.setProperty("date_iso", iso)
        self.setProperty("today", bool(today))
        self.setProperty("selected", bool(selected))
        if date is None or other:
            self._base_tip = ""
        else:
            n = len(self._items)
            lines = [f"{date.month}月{date.day}日 · 共 {n} 项"]
            if n:
                lines.append("单击任务查看详情")
            lines.append("单击空白选中日期 · 双击看当天详情")
            self._base_tip = "\n".join(lines)
        self.setToolTip(self._base_tip)
        self.update()

    def set_selected(self, selected: bool):
        selected = bool(selected)
        if self._selected == selected:
            return
        self._selected = selected
        self.setProperty("selected", selected)
        self.update()

    # ------------------------------------------------------------ paint
    @staticmethod
    def _mix_color(a: QColor, b: QColor, t: float) -> QColor:
        t = max(0.0, min(1.0, float(t)))
        return QColor(
            round(a.red() * (1 - t) + b.red() * t),
            round(a.green() * (1 - t) + b.green() * t),
            round(a.blue() * (1 - t) + b.blue() * t),
            round(a.alpha() * (1 - t) + b.alpha() * t),
        )

    @staticmethod
    def _font(pt: float, bold: bool = False) -> QFont:
        f = QFont()
        f.setPointSizeF(pt)
        f.setBold(bold)
        return f

    def _palette(self) -> dict:
        return resolve_palette(
            self.settings.get("theme", DEFAULT_THEME),
            self.settings.get("accent", "蓝色"),
            self.settings.get("bg_style", "默认"),
        )

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = self._palette()
        w, h = float(self.width()), float(self.height())
        if w < 20 or h < 20 or self._date is None:
            return
        self._row_rects = []
        self._more_rect = QRectF()

        accent = _qcolor(c["accent"])
        text = _qcolor(c["text"])
        text2 = _qcolor(c["text2"])
        text3 = _qcolor(c["text3"])
        panel = _qcolor(c["panel"])
        is_dark = _qcolor(c["bg"]).lightness() < 128
        states = (_WeekBoard.STATE_COLORS_DARK if is_dark
                  else _WeekBoard.STATE_COLORS_LIGHT)
        state_color = {
            "pending": _qcolor(states["plan"][2]),
            "overdue": _qcolor(states["overdue"][2]),
            "done": _qcolor(states["done"][2]),
            "touch": _qcolor(states["touch"][2]),
        }

        # ---- 日期格卡片 ----
        if not self._other:
            fill = QColor(panel)
            if self._selected:
                fill = self._mix_color(fill, accent, 0.11)
            elif self._today:
                fill = self._mix_color(fill, accent, 0.06)
            border = _qcolor(c["panel_border"])
            pen_w = 1.0
            if self._selected:
                border = accent
                pen_w = 1.6
            elif self._today:
                tc = QColor(accent)
                tc.setAlpha(150)
                border = tc
                pen_w = 1.1
            p.setPen(QPen(border, pen_w))
            p.setBrush(fill)
            p.drawRoundedRect(QRectF(0.8, 0.8, w - 1.6, h - 1.6), 9.0, 9.0)

        # ---- 日期数字：今天用实心强调色圆 ----
        circle = QRectF(self.PAD_X, self.DATE_TOP,
                        self.DATE_DIA, self.DATE_DIA)
        if self._today and not self._other:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(accent)
            p.drawEllipse(circle)
            num_color = QColor("#ffffff")
            num_bold = True
        else:
            weekend = self._date.weekday() >= 5
            num_color = QColor(text3 if self._other
                               else (c["danger2"] if weekend else text2))
            if self._other:
                num_color.setAlpha(130)
            num_bold = False
        p.setFont(self._font(9.2, num_bold))
        p.setPen(num_color)
        p.drawText(circle, Qt.AlignmentFlag.AlignCenter, str(self._date.day))

        if self._other:
            return

        # ---- 行数：按格高动态决定，最多 4 行；更多放顶部 +N ----
        row_top = self.DATE_TOP + self.DATE_DIA + 2.0
        row_bottom = h - 2.0
        step = self.ROW_H + self.ROW_GAP
        max_rows = int(max(0.0, (row_bottom - row_top + self.ROW_GAP) // step))
        max_rows = max(0, min(4, max_rows))
        self._shown = self._items[:max_rows]
        overflow = max(0, len(self._items) - len(self._shown))

        if overflow > 0:
            bf = self._font(7.6, True)
            fm = QFontMetrics(bf)
            label = f"+{overflow}"
            bw = float(fm.horizontalAdvance(label) + 11)
            bh = 16.0
            self._more_rect = QRectF(w - self.PAD_X - bw, 8.0, bw, bh)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_qcolor(c["hover2"]))
            p.drawRoundedRect(self._more_rect, 8.0, 8.0)
            p.setFont(bf)
            p.setPen(_qcolor(c["text2"]))
            p.drawText(self._more_rect, Qt.AlignmentFlag.AlignCenter, label)

        # ---- 当日任务行 ----
        title_font = self._font(8.3, False)
        fm = QFontMetrics(title_font)
        for idx, item in enumerate(self._shown):
            tid = int(item.get("id", 0))
            state = str(item.get("state") or "pending")
            rect = QRectF(self.PAD_X, row_top + idx * step, w - 2 * self.PAD_X,
                          self.ROW_H)
            self._row_rects.append((rect, item))
            if self._hover_tid == tid:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(_qcolor(c["hover"]))
                p.drawRoundedRect(rect, 5.0, 5.0)

            col = state_color.get(state, state_color["pending"])
            cx = rect.left() + 6.0
            cy = rect.center().y()
            r = 4.8
            if state == "done":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(cx, cy), r, r)
                pen = QPen(QColor("#ffffff"), 1.35)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                p.drawLine(QPointF(cx - 2.2, cy + 0.1),
                           QPointF(cx - 0.7, cy + 1.6))
                p.drawLine(QPointF(cx - 0.7, cy + 1.6),
                           QPointF(cx + 2.3, cy - 1.5))
            else:
                fill = QColor(col)
                fill.setAlpha(38 if state in ("overdue", "touch") else 22)
                p.setPen(QPen(col, 1.45))
                p.setBrush(fill)
                p.drawEllipse(QPointF(cx, cy), r, r)

            title = str(item.get("title") or "未命名").replace("\n", " ")
            avail = max(8.0, rect.width() - 19.0)
            elided = fm.elidedText(title, Qt.TextElideMode.ElideRight, int(avail))
            p.setFont(title_font)
            if state == "done":
                tc = QColor(text3)
                tc.setAlpha(220)
            elif state == "overdue":
                tc = _qcolor(c["danger2"])
            elif state == "touch":
                tc = QColor(text2)
            else:
                tc = QColor(text)
            p.setPen(tc)
            p.drawText(QRectF(rect.left() + 17.0, rect.top(),
                              rect.width() - 18.0, rect.height()),
                       Qt.AlignmentFlag.AlignVCenter
                       | Qt.AlignmentFlag.AlignLeft, elided)

    # ------------------------------------------------------------ 交互
    def _hit(self, pos) -> tuple[str, object]:
        if self._other or self._date is None:
            return "none", None
        for rect, item in self._row_rects:
            if rect.contains(pos):
                return "task", item
        if not self._more_rect.isEmpty() and self._more_rect.contains(pos):
            return "more", self._date.isoformat()
        return "day", self._date.isoformat()

    def mouseMoveEvent(self, event):
        kind, payload = self._hit(event.position())
        tid = int(payload.get("id", 0)) if kind == "task" else None
        more = kind == "more"
        if tid != self._hover_tid or more != self._hover_more:
            self._hover_tid = tid
            self._hover_more = more
            self.update()
        self.setCursor(Qt.CursorShape.PointingHandCursor
                       if kind in ("task", "more", "day")
                       else Qt.CursorShape.ArrowCursor)
        if kind == "task":
            self.setToolTip(f"{payload.get('title') or '未命名'}\n单击查看详情")
        elif kind == "more":
            self.setToolTip(f"查看当天全部 {len(self._items)} 项")
        else:
            self.setToolTip(self._base_tip)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hover_tid is not None or self._hover_more:
            self._hover_tid = None
            self._hover_more = False
            self.update()
        self.setToolTip(self._base_tip)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            kind, payload = self._hit(event.position())
            if kind == "task":
                self.task_clicked.emit(int(payload["id"]))
                event.accept()
                return
            if kind == "more":
                self.more_clicked.emit(str(payload))
                event.accept()
                return
            if kind == "day":
                self.day_clicked.emit(str(payload))
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            kind, payload = self._hit(event.position())
            if kind in ("more", "day") and payload:
                self.more_clicked.emit(str(payload))
                event.accept()
                return
            if kind == "task":
                # 第一次按下已经打开了任务详情，双击的第二下不再切去当天详情。
                event.accept()
                return
        super().mouseDoubleClickEvent(event)
