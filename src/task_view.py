"""任务列表视图：按分组增量更新。

原来的做法是每次刷新 deleteLater 整棵列表再重建，任务一多就卡、滚动位置
也会跳回顶部。这里把「行」按任务 id 复用，只在内容变化时 refresh，
并且只在顺序真的变化时重排，刷新前后保持滚动位置。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout,
                               QWidget)

from widgets import EmptyHint, SectionTitle, TaskRow
import icons


def task_signature(t: dict) -> tuple:
    """判断 TaskRow 是否需要重绘的轻量签名（比 dict 比较快）。"""
    atts = tuple((a.get("name"), a.get("kind"), bool(a.get("exists")))
                 for a in (t.get("attachments") or []))
    return (
        t.get("title"), t.get("status"), t.get("priority"),
        t.get("start_date"), t.get("start_time"), t.get("start_label"),
        t.get("due_date"), t.get("due_time"), t.get("due_label"),
        t.get("recurring"), t.get("recurring_days"), t.get("starred"),
        t.get("overdue"), t.get("overdue_span_label"),
        t.get("duration_span_label"), t.get("created_label"),
        t.get("completed_label"), t.get("note"), t.get("remind_at"), atts,
        # 搜索高亮/摘录会随关键词变化；同一批任务换了命中位置也必须 refresh。
        repr(t.get("_search") or {}),
    )


class _RowPool:
    """某个布局里的行池：按 id 复用、按新顺序重排、移除多余行。"""

    def __init__(self, layout: QVBoxLayout, make_row):
        self.layout = layout
        self.make_row = make_row
        self.rows: dict[int, TaskRow] = {}
        self.order: list[int] = []
        self.sigs: dict[int, tuple] = {}

    def sync(self, tasks: list[dict]):
        ids = [t["id"] for t in tasks]

        for tid in list(self.rows):
            if tid not in ids:
                row = self.rows.pop(tid)
                self.layout.removeWidget(row)
                row.setParent(None)
                row.deleteLater()
                self.sigs.pop(tid, None)
                if tid in self.order:
                    self.order.remove(tid)

        for t in tasks:
            tid = t["id"]
            sig = task_signature(t)
            row = self.rows.get(tid)
            if row is None:
                row = self.make_row(t)
                self.rows[tid] = row
                self.sigs[tid] = sig
            elif self.sigs.get(tid) != sig:
                row.refresh(t)
                self.sigs[tid] = sig

        if self.order != ids:
            for tid in ids:
                self.layout.removeWidget(self.rows[tid])
            for idx, tid in enumerate(ids):
                self.layout.insertWidget(idx, self.rows[tid])
            self.order = list(ids)
        return ids


class TaskSection(QWidget):
    """可折叠分组：标题 + 行容器 + 空状态提示。"""

    def __init__(self, title: str, accent: str, empty_text: str = "",
                 collapsed_key: str = "", store=None, expanded: bool = True,
                 parent=None):
        super().__init__(parent)
        self.store = store
        self._accent = accent
        self._collapsed_key = collapsed_key

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self.title = SectionTitle(title, 0, accent, expanded=expanded)
        lay.addWidget(self.title)

        self.body = QWidget()
        self.box = QVBoxLayout(self.body)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(6)
        lay.addWidget(self.body)

        self.empty = EmptyHint(empty_text) if empty_text else None
        if self.empty is not None:
            self.box.addWidget(self.empty)

        self.pool = _RowPool(self.box, self._make_row)
        self._make = None
        self.title.toggled.connect(self._on_toggled)

        if self._collapsed_key and self.store is not None:
            collapsed = self.store.get_setting(self._collapsed_key, "0") == "1"
            self.title.set_expanded(not collapsed)
            self.body.setVisible(not collapsed)
        else:
            self.body.setVisible(expanded)

    # 行工厂在绑定 TaskListView 时注入（行信号要连到窗口）
    def set_row_factory(self, factory):
        self._make = factory

    def _make_row(self, task):
        return self._make(task) if self._make else TaskRow(task)

    def _on_toggled(self, expanded: bool):
        self.body.setVisible(expanded)
        if self._collapsed_key and self.store is not None:
            self.store.set_setting(self._collapsed_key, "0" if expanded else "1")

    def set_accent(self, accent: str):
        if accent == self._accent:
            return
        self._accent = accent
        self.title.label.setProperty("accent", accent)
        self.title.badge.setProperty("accent", accent)
        for w in (self.title.label, self.title.badge):
            w.style().unpolish(w)
            w.style().polish(w)

    def set_tasks(self, tasks: list[dict]):
        self.pool.sync(tasks)
        self.title.badge.setText(str(len(tasks)))
        self.title.badge.setFixedSize(
            max(16, self.title.badge.sizeHint().width() + 6), 16)
        if self.empty is not None:
            self.empty.setVisible(not tasks)
            if not tasks:
                # 空提示始终排在行后面
                self.box.removeWidget(self.empty)
                self.box.addWidget(self.empty)


class EmptyHero(QWidget):
    """今日页整体空状态卡：图标 + 一句话 + 新建按钮。

    四个分组全空时只显示这一张卡，避免"每个分组各一行小字"造成大片留白。
    """

    def __init__(self, on_add, parent=None):
        super().__init__(parent)
        self.setObjectName("emptyHero")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 26, 18, 26)
        lay.setSpacing(10)

        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.icon)

        title = QLabel("今天还没有安排")
        title.setObjectName("emptyHeroTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(title)

        sub = QLabel("从一件小事开始，写下今天最想完成的一件事")
        sub.setObjectName("emptyHeroSub")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setWordWrap(True)
        lay.addWidget(sub)

        self.btn = QPushButton("新建待办")
        self.btn.setObjectName("primary")
        self.btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn.clicked.connect(on_add)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.btn)
        row.addStretch(1)
        lay.addLayout(row)

        self._on_add = on_add
        self._refresh_icon()

    def _refresh_icon(self):
        self.icon.setPixmap(icons.pixmap("today", 30, icons.role_color("accent")))


class TaskListView(QWidget):
    """今日页：今日 / 计划 / 逾期 / 完成 四个增量分组。"""

    add_requested = Signal()

    def __init__(self, store, make_row, parent=None):
        super().__init__(parent)
        self.store = store
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)

        self.container = QWidget()
        self.container.setAutoFillBackground(False)
        self.container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.box = QVBoxLayout(self.container)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(0)

        self.sections: dict[str, TaskSection] = {}
        specs = [
            ("today", "今日", "blue", "今日没有任务，点击右上角 ＋ 新建", "today_collapsed", True),
            ("planned", "计划", "blue", "暂无计划待办", "planned_collapsed", True),
            ("overdue", "逾期", "red", "", "", True),
            ("done", "完成", "gray", "", "", False),
        ]
        for key, title, accent, empty, ckey, expanded in specs:
            sec = TaskSection(title, accent, empty, ckey, store, expanded)
            sec.set_row_factory(make_row)
            self.sections[key] = sec
            self.box.addWidget(sec)

        self.empty_hero = EmptyHero(lambda: self.add_requested.emit())
        self.empty_hero.hide()
        self.box.addWidget(self.empty_hero)
        self.box.addStretch(1)
        self.scroll.setWidget(self.container)
        lay.addWidget(self.scroll)

    def refresh(self, groups: dict):
        """groups: {today: [...], planned: [...], overdue: [...], done: [...]}"""
        bar = self.scroll.verticalScrollBar()
        pos = bar.value()

        self.sections["today"].set_tasks(groups.get("today", []))
        self.sections["planned"].set_tasks(groups.get("planned", []))
        overdue = groups.get("overdue", [])
        self.sections["overdue"].set_tasks(overdue)
        self.sections["overdue"].set_accent("red" if overdue else "gray")
        self.sections["overdue"].setVisible(bool(overdue))
        self.sections["planned"].set_accent("blue")
        self.sections["done"].set_tasks(groups.get("done", []))

        total = sum(len(groups.get(k, []) or [])
                    for k in ("today", "planned", "overdue", "done"))
        # 全空：收起四个空分组，只留一张引导卡，避免整屏散落的"暂无"提示
        all_empty = total == 0
        self.empty_hero.setVisible(all_empty)
        for sec in self.sections.values():
            sec.setVisible(not all_empty)
        if all_empty:
            self.empty_hero.raise_()

        # 行高变化会异步生效，下一轮事件循环再还原滚动位置
        QTimer.singleShot(0, lambda: bar.setValue(min(pos, bar.maximum())))

    def tick_times(self):
        """倒计时心跳入口：推进所有活着的行右侧时间胶囊（文案没变不重绘）。"""
        for sec in self.sections.values():
            for row in sec.pool.rows.values():
                try:
                    row.tick_times()
                except RuntimeError:
                    pass


class FlatTaskList(QWidget):
    """搜索结果等扁平列表：同样复用行，避免每次输入重建整棵树。"""

    def __init__(self, make_row, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)

        self.container = QWidget()
        self.container.setAutoFillBackground(False)
        self.container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.box = QVBoxLayout(self.container)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(6)

        self.pool = _RowPool(self.box, make_row)
        self.box.addStretch(1)
        self.scroll.setWidget(self.container)
        lay.addWidget(self.scroll)

    def set_tasks(self, tasks: list[dict]):
        bar = self.scroll.verticalScrollBar()
        pos = bar.value()
        self.pool.sync(tasks)
        QTimer.singleShot(0, lambda: bar.setValue(min(pos, bar.maximum())))

    def tick_times(self):
        """同 TaskListView.tick_times：搜索结果的行也走 30 秒心跳。"""
        for row in self.pool.rows.values():
            try:
                row.tick_times()
            except RuntimeError:
                pass
