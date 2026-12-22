"""TodoDesk 对话框：添加/编辑任务、任务详情。"""

from __future__ import annotations

import os
import uuid
import datetime as dt
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QDate, QTime, QTimer, QRectF, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractSpinBox, QCheckBox, QComboBox, QDateEdit,
    QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QPushButton, QApplication, QScrollArea,
    QSizePolicy, QTextEdit, QTimeEdit, QToolButton, QVBoxLayout, QWidget,
)

from db import Store, next_occurrence, _fmt_dt as _fmt_short
import icons
import motion
from theme import DEFAULT_THEME
from widgets import (
    Chip, NoWheelComboBox, NoWheelDateEdit, NoWheelTimeEdit, NoteFormatBar,
    Tick, note_html_payload, set_note_content,
)


def _fit_dialog_to_screen(dlg: QDialog, max_w: int | None, max_h: int):
    """按所在屏幕限制弹窗尺寸。

    高缩放（125%/150%）或小屏时写死的最大高度会超出屏幕可用区，
    弹窗底部（附件区/按钮）被截出屏幕外；收缩到屏幕内后由内部滚动区兜底。
    """
    screen = dlg.screen() or QApplication.primaryScreen()
    avail = screen.availableGeometry()
    if max_w:
        dlg.setMaximumWidth(min(max_w, avail.width() - 40))
    dlg.setMaximumHeight(min(max_h, avail.height() - 60))


_INTERACTIVE = (QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QDateEdit, QTimeEdit,
                QAbstractButton, QAbstractSpinBox, QScrollArea, QToolButton)


def _is_interactive(w) -> bool:
    """拖拽移动窗口时排除真正需要点击的控件。

    逐个向上查父控件：日期框里的日历按钮、按钮里的文字标签等都要算交互区，
    否则点日历按钮会被当成拖拽手势，日历弹不出来。
    """
    while w is not None:
        if isinstance(w, _INTERACTIVE):
            return True
        w = w.parentWidget()
    return False


def _clamp_to_screen(dlg: QDialog):
    """把弹窗位置钳制在屏幕可用区内（父窗口贴边时弹窗不溢出）。"""
    screen = dlg.screen() or QApplication.primaryScreen()
    avail = screen.availableGeometry()
    geo = dlg.frameGeometry()
    x = min(max(geo.x(), avail.left()), avail.right() - geo.width() + 1)
    y = min(max(geo.y(), avail.top()), avail.bottom() - geo.height() + 1)
    if (x, y) != (geo.x(), geo.y()):
        dlg.move(x, y)


def _plan_window_invalid(start_date: str, start_time: str,
                         due_date: str, due_time: str) -> bool:
    """计划开始时刻是否晚于计划完成时刻；任一端未设即视为有效。"""
    if not start_date or not due_date:
        return False
    try:
        s = dt.datetime.combine(dt.date.fromisoformat(start_date),
                                dt.time.fromisoformat(start_time or "09:00"))
        e = dt.datetime.combine(dt.date.fromisoformat(due_date),
                                dt.time.fromisoformat(due_time or "23:59"))
    except (TypeError, ValueError):
        return False
    return s > e


class TaskDialog(QDialog):
    """添加 / 编辑任务对话框（模块 03）。"""

    saved = Signal(dict)  # 发出保存后的任务 dict

    def __init__(self, store: Store, task: dict | None = None, parent=None):
        super().__init__(parent)
        self.store = store
        self.task = task
        self._attachments = []  # (name, path, kind)
        self._result = None
        self._drag_pos = None  # 无边框窗口拖拽移动
        self._orig_created = ""    # 原始时间戳（保留秒，未改时原样写回）
        self._orig_completed = ""

        self.setWindowTitle("编辑任务" if task else "添加任务")
        self.setModal(True)
        # 透明背景 + 圆角卡片，与主窗口风格一致
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumWidth(420)
        self._build_ui()
        if task:
            self._load_task(task)
        # 只在当前对话框存活期间监听 Ctrl+V；文本输入框仍走正常文本粘贴
        self._app = QApplication.instance()
        if self._app:
            self._app.installEventFilter(self)

    def _build_ui(self):
        # 对话框最大尺寸限制：按所在屏幕收缩（高缩放/小屏时底部不被截）
        self.setMinimumWidth(460)
        self.setSizeGripEnabled(True)
        _fit_dialog_to_screen(self, 560, 680)

        # 外层透明，内层 #root 卡片（圆角磨砂）
        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        card = QFrame()
        card.setObjectName("root")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer.addWidget(card)
        root = QVBoxLayout(card)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(8)

        # ---- 滚动内容区 ----
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        content = QWidget()
        content.setAutoFillBackground(False)
        content_lay = QVBoxLayout(content)
        content_lay.setContentsMargins(4, 0, 4, 0)
        content_lay.setSpacing(10)

        # 标题
        self.title_input = QLineEdit()
        self.title_input.setPlaceholderText("准备做什么？")
        content_lay.addWidget(self._label("标题"))
        content_lay.addWidget(self.title_input)

        # 备注
        self.note_input = QTextEdit()
        self.note_input.setAcceptRichText(True)
        self.note_input.setPlaceholderText("补充描述…")
        self.note_input.setFixedHeight(64)
        self.note_format_bar = NoteFormatBar(
            self.note_input,
            dark=self.store.get_setting("theme", DEFAULT_THEME) == "dark")
        note_head = QHBoxLayout()
        note_head.setContentsMargins(0, 0, 0, 0)
        note_head.addWidget(self._label("备注"))
        note_head.addStretch(1)
        note_head.addWidget(self.note_format_bar)
        content_lay.addLayout(note_head)
        content_lay.addWidget(self.note_input)

        # 计划开始时间（可选）：与下面的计划完成时间共同描述计划区间
        self.start_check = Tick("设置计划开始时间")
        self.start_check.toggled.connect(self._on_start_toggle)
        content_lay.addWidget(self.start_check)
        row_start = QHBoxLayout()
        row_start.setSpacing(12)
        cs1 = QVBoxLayout()
        cs1.addWidget(self._label("计划开始日期"))
        self.start_date = NoWheelDateEdit()
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("yyyy-MM-dd")
        self.start_date.setMinimumDate(QDate(2000, 1, 1))
        self.start_date.setDate(QDate.currentDate())
        cs1.addWidget(self.start_date)
        cs2 = QVBoxLayout()
        cs2.addWidget(self._label("计划开始时间"))
        self.start_time = NoWheelTimeEdit()
        self.start_time.setDisplayFormat("HH:mm")
        self.start_time.setTime(QTime(9, 0))
        cs2.addWidget(self.start_time)
        self.start_widgets = [self.start_date, self.start_time]
        row_start.addLayout(cs1, 1)
        row_start.addLayout(cs2, 1)
        content_lay.addLayout(row_start)
        self.start_check.setChecked(False)
        self._on_start_toggle(False)

        # 计划完成时间（默认无，勾选后启用）
        self.due_check = Tick("设置计划完成时间")
        self.due_check.toggled.connect(self._on_due_toggle)
        content_lay.addWidget(self.due_check)
        # 循环锚点说明：循环任务的计划完成日期即循环锚点（每月按此"日"号）
        self.due_hint = QLabel("循环由计划完成日期锚定：每月=按此日期的“日”号循环；每周=按选定星期；每日=顺延一天")
        self.due_hint.setObjectName("formHint")
        self.due_hint.hide()
        content_lay.addWidget(self.due_hint)

        row2 = QHBoxLayout()
        row2.setSpacing(12)
        c3 = QVBoxLayout()
        c3.addWidget(self._label("计划完成日期"))
        self.due_date = NoWheelDateEdit()
        self.due_date.setCalendarPopup(True)
        self.due_date.setDisplayFormat("yyyy-MM-dd")
        self.due_date.setMinimumDate(QDate.currentDate())
        self.due_date.setDate(QDate.currentDate())
        c3.addWidget(self.due_date)
        c4 = QVBoxLayout()
        c4.addWidget(self._label("计划完成时间"))
        self.due_time = NoWheelTimeEdit()
        self.due_time.setDisplayFormat("HH:mm")
        self.due_time.setTime(QTime(18, 0))
        c4.addWidget(self.due_time)
        self.due_widgets = [self.due_date, self.due_time]
        # 新建/编辑弹窗和详情页走同一套：从日历点完日期，延迟到日历关闭后
        # 自动弹 48 个半点时段；时间框仍可继续精确输入。
        self.start_date.datePicked.connect(
            lambda d: self._open_plan_time_picker(self.start_time, d))
        self.due_date.datePicked.connect(
            lambda d: self._open_plan_time_picker(self.due_time, d))
        row2.addLayout(c3, 1)
        row2.addLayout(c4, 1)
        content_lay.addLayout(row2)
        # 默认无计划完成时间，禁用日期时间控件
        self.due_check.setChecked(False)
        self._on_due_toggle(False)

        # 提醒 + 循环
        row3 = QHBoxLayout()
        row3.setSpacing(12)
        c5 = QVBoxLayout()
        c5.addWidget(self._label("提醒"))
        self.remind = NoWheelComboBox()
        self.remind.addItems(["不提醒", "准时提醒", "提前 5 分钟", "提前 15 分钟", "提前 30 分钟", "提前 1 小时"])
        c5.addWidget(self.remind)
        c6 = QVBoxLayout()
        c6.addWidget(self._label("循环"))
        self.recurring = NoWheelComboBox()
        self.recurring.addItems(["不循环", "每日", "每周", "每月"])
        self.recurring.currentTextChanged.connect(self._on_recurring_change)
        c6.addWidget(self.recurring)
        row3.addLayout(c5, 1)
        row3.addLayout(c6, 1)
        content_lay.addLayout(row3)

        # 循环自定义：每周哪几天（选择"每周"时显示）
        self.weekdays_label = QLabel("每周重复日")
        self.weekdays_label.setObjectName("formLabel")
        content_lay.addWidget(self.weekdays_label)
        self.weekday_row = QHBoxLayout()
        self.weekday_row.setSpacing(4)
        self.weekday_checks: list[QCheckBox] = []
        for i, name in enumerate(["一", "二", "三", "四", "五", "六", "日"]):
            cb = Tick(name)
            cb.setProperty("weekday", i + 1)  # 1..7
            cb.setChecked(i < 5)  # 默认工作日
            self.weekday_row.addWidget(cb)
            self.weekday_checks.append(cb)
        self.weekday_row.addStretch(1)
        content_lay.addLayout(self.weekday_row)
        # 默认不循环，隐藏星期选择
        self.weekdays_label.hide()
        for cb in self.weekday_checks:
            cb.hide()

        # ---- 时间记录：创建 / 完成时间可修正，历史视图按它们归日 ----
        content_lay.addWidget(self._label("时间记录"))
        self.time_hint = QLabel("只修正归档时间；改完历史视图按新时间重新归日")
        self.time_hint.setObjectName("formHint")
        self.time_hint.setWordWrap(True)

        self.created_box = QWidget()
        cbox = QHBoxLayout(self.created_box)
        cbox.setContentsMargins(0, 0, 0, 0)
        cbox.setSpacing(8)
        cbox.addWidget(self._label("创建"))
        self.created_date = NoWheelDateEdit()
        self.created_date.setDisplayFormat("yyyy-MM-dd")
        self.created_date.setMinimumDate(QDate(2000, 1, 1))
        self.created_date.setMaximumDate(QDate.currentDate())
        self.created_date.setToolTip("任务创建日期（不能晚于今天）")
        self.created_time = NoWheelTimeEdit()
        self.created_time.setDisplayFormat("HH:mm")
        self.created_time.setFixedWidth(96)
        self.created_time.setToolTip("任务创建时间")
        cbox.addWidget(self.created_date, 1)
        cbox.addWidget(self.created_time, 0)
        content_lay.addWidget(self.created_box)

        # 完成时间只在已完成的任务上出现（未完成任务没有完成时间）
        self.done_box = QWidget()
        dbox = QHBoxLayout(self.done_box)
        dbox.setContentsMargins(0, 0, 0, 0)
        dbox.setSpacing(8)
        dbox.addWidget(self._label("完成"))
        self.done_date = NoWheelDateEdit()
        self.done_date.setDisplayFormat("yyyy-MM-dd")
        self.done_date.setMinimumDate(QDate(2000, 1, 1))
        self.done_date.setMaximumDate(QDate.currentDate())
        self.done_date.setToolTip("任务完成日期（不能晚于今天）")
        self.done_time = NoWheelTimeEdit()
        self.done_time.setDisplayFormat("HH:mm")
        self.done_time.setFixedWidth(96)
        self.done_time.setToolTip("任务完成时间")
        dbox.addWidget(self.done_date, 1)
        dbox.addWidget(self.done_time, 0)
        content_lay.addWidget(self.done_box)
        self.created_date.datePicked.connect(
            lambda d: self._open_plan_time_picker(self.created_time, d))
        self.done_date.datePicked.connect(
            lambda d: self._open_plan_time_picker(self.done_time, d))
        self.done_box.hide()
        content_lay.addWidget(self.time_hint)

        # 附件（统一入口：拖拽、粘贴或选择上传）
        content_lay.addWidget(self._label("附件（拖拽 / Ctrl+V 粘贴图片 / 点击添加）"))
        self._build_drop_zone(content_lay)

        self.attach_list = QVBoxLayout()
        content_lay.addLayout(self.attach_list)
        content_lay.addStretch(1)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        # 底部按钮（固定在滚动区外，始终可见）
        footer = QHBoxLayout()
        footer.setContentsMargins(4, 0, 4, 0)
        footer.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        save = QPushButton("保存")
        save.setObjectName("primary")
        save.clicked.connect(self._on_save)
        footer.addWidget(cancel)
        footer.addWidget(save)
        root.addLayout(footer)

    def _build_drop_zone(self, parent_layout):
        """拖拽上传区域：支持拖入文件/文件夹，也可点击选择。"""
        self.drop_zone = QFrame()
        self.drop_zone.setObjectName("dropZone")
        self.drop_zone.setAcceptDrops(True)
        dz_lay = QVBoxLayout(self.drop_zone)
        dz_lay.setContentsMargins(12, 8, 12, 8)
        hint = QLabel("拖拽文件/图片，Ctrl+V 粘贴，或点击添加")
        hint.setObjectName("hint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dz_lay.addWidget(hint)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_paste = QPushButton("粘贴图片")
        btn_paste.setToolTip("从剪贴板粘贴截图或图片（Ctrl+V）")
        btn_paste.clicked.connect(self._paste_from_button)
        self.paste_btn = btn_paste
        btn_add = QPushButton("添加附件")
        btn_add.setObjectName("primary")
        btn_add.setIcon(icons.icon_for("text", "attach", 14))
        btn_add.clicked.connect(self._pick_any)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_paste)
        btn_row.addWidget(btn_add)
        btn_row.addStretch(1)
        dz_lay.addLayout(btn_row)
        parent_layout.addWidget(self.drop_zone)

    # ---- 无边框窗口拖拽移动 ----
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            # 只在非交互控件上触发拖拽（card 背景、label 等空白区域）
            w = self.childAt(event.position().toPoint())
            interactive = _is_interactive(w)
            if not interactive:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        _clamp_to_screen(self)

    def keyPressEvent(self, event):
        """回车保存（备注框内回车仍是换行），Esc 由 QDialog 默认取消。"""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            focus = self.focusWidget()
            if not isinstance(focus, (QPlainTextEdit, QTextEdit, QPushButton)):
                self._on_save()
                event.accept()
                return
        super().keyPressEvent(event)

    # ---- 文件拖放 ----
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls()]
        self._add_attachment_paths(paths)
        event.acceptProposedAction()

    def _on_due_toggle(self, checked: bool):
        for w in self.due_widgets:
            w.setEnabled(checked)

    def _on_start_toggle(self, checked: bool):
        for w in self.start_widgets:
            w.setEnabled(checked)

    def _open_plan_time_picker(self, time_edit, date: QDate):
        """选完计划日期后，日历关闭再弹时间段，避免两个 Popup 抢抓取。"""
        def show_it():
            try:
                time_edit.open_time_popup(
                    date, note="每 30 分钟一档 · 右侧时间框可输入精确分钟")
            except RuntimeError:
                pass
        QTimer.singleShot(0, show_it)

    def _on_recurring_change(self, text: str):
        show = (text == "每周")
        self.weekdays_label.setVisible(show)
        for cb in self.weekday_checks:
            cb.setVisible(show)
        recur = {"每日": "daily", "每周": "weekly", "每月": "monthly"}.get(text)
        if recur:
            # 循环必须锚定计划完成日期：自动勾选并提示锚点语义
            if not self.due_check.isChecked():
                self.due_check.setChecked(True)
            self.due_hint.setVisible(True)
        else:
            self.due_hint.setVisible(False)

    def _label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("formLabel")
        return lbl

    def _load_task(self, t: dict):
        self.title_input.setText(t["title"])
        set_note_content(self.note_input, t["note"], t.get("note_html", ""))
        self.note_format_bar.sync_state()
        # 计划开始时间（老任务没有该字段 → 默认不启用）
        has_start = bool(t.get("start_date"))
        self.start_check.setChecked(has_start)
        if has_start:
            qs = QDate.fromString(t["start_date"], "yyyy-MM-dd")
            if qs.isValid():
                self.start_date.setDate(qs)
            if t.get("start_time"):
                try:
                    self.start_time.setTime(
                        QTime.fromString(t["start_time"], "HH:mm"))
                except Exception:
                    pass
        else:
            self.start_date.setDate(QDate.currentDate())
            self.start_time.setTime(QTime(9, 0))
        has_due = bool(t["due_date"])
        self.due_check.setChecked(has_due)
        if has_due:
            qd = QDate.fromString(t["due_date"], "yyyy-MM-dd")
            if qd.isValid():
                # 逾期任务的历史计划日早于今天：先放宽下限再回填，
                # 否则 QDateEdit 会把旧日期静默夹到"今天"，编辑一次就改坏数据
                if qd < QDate.currentDate():
                    self.due_date.setMinimumDate(qd)
                self.due_date.setDate(qd)
            if t["due_time"]:
                try:
                    self.due_time.setTime(QTime.fromString(t["due_time"], "HH:mm"))
                except Exception:
                    pass
        # 提醒：根据 remind_at 与计划完成时间的差值还原下拉项
        ra = t.get("remind_at", "")
        self.remind.setCurrentIndex(self._remind_idx_from_task(t, ra))
        self.recurring.setCurrentText({
            "": "不循环", "daily": "每日", "weekly": "每周", "monthly": "每月"
        }.get(t["recurring"], "不循环"))
        # 每周自定义天数
        rd = t.get("recurring_days", "")
        if rd:
            days = {int(x) for x in rd.split(",") if x.strip().isdigit()}
            for cb in self.weekday_checks:
                cb.setChecked(cb.property("weekday") in days)
        # 时间记录：回填原始创建/完成时间，未改时原样保留（含秒）
        self._orig_created = t.get("created_at", "") or ""
        self._orig_completed = t.get("completed_at", "") or ""
        self._set_time_edits(self.created_date, self.created_time,
                             self._orig_created)
        if t.get("status") == 1:
            self._set_time_edits(self.done_date, self.done_time,
                                 self._orig_completed or self._orig_created)
            self.done_box.show()
        else:
            self.time_hint.setText(
                "只修正归档时间；未完成的任务没有完成时间，"
                "勾选完成后可再回来修改")
        # 已有附件
        for a in self.store.list_attachments(t["id"]):
            self._attachments.append((a["name"], a["path"], a["kind"]))
        self._refresh_attach_list()

    def _remind_idx_from_task(self, t: dict, remind_at: str) -> int:
        """根据 remind_at 与截止时间差值还原提醒下拉项索引。

        下拉项：0 不提醒 / 1 准时 / 2 提前5 / 3 提前15 / 4 提前30 / 5 提前60 分钟
        """
        if not remind_at:
            return 0
        # 无计划完成时间无法计算差值，回退为"准时提醒"
        if not t.get("due_date"):
            return 1
        try:
            d = dt.date.fromisoformat(t["due_date"])
            tm = dt.time.fromisoformat(t["due_time"]) if t.get("due_time") else dt.time(23, 59, 59)
            due_dt = dt.datetime.combine(d, tm)
            rem_dt = dt.datetime.strptime(remind_at, "%Y-%m-%d %H:%M:%S")
            delta_min = int(round((due_dt - rem_dt).total_seconds() / 60))
        except Exception:
            return 1
        # 容差 ±1 分钟，避免保存时取整导致漂移
        mapping = {0: 1, 5: 2, 15: 3, 30: 4, 60: 5}
        for k, idx in mapping.items():
            if abs(delta_min - k) <= 1:
                return idx
        # 差值不匹配预设项，回退为"准时提醒"
        return 1

    # ---- 创建/完成时间 ----
    @staticmethod
    def _split_dt(s: str):
        """YYYY-MM-DD HH:MM:SS → (QDate, QTime)；解析失败返回 None。"""
        try:
            d = dt.datetime.strptime((s or "")[:19], "%Y-%m-%d %H:%M:%S")
        except Exception:
            return None
        return QDate(d.year, d.month, d.day), QTime(d.hour, d.minute, d.second)

    @staticmethod
    def _set_time_edits(date_edit, time_edit, raw: str):
        got = TaskDialog._split_dt(raw)
        if got is None:
            return
        qd, qt = got
        # 历史时间可能早于默认下限（2000 年）/晚于今天：先放宽范围再回填，
        # 否则控件会把旧值静默夹到边界上，等于一打开编辑就改坏数据
        if qd < date_edit.minimumDate():
            date_edit.setMinimumDate(qd)
        if qd > date_edit.maximumDate():
            date_edit.setMaximumDate(qd)
        date_edit.setDate(qd)
        time_edit.setTime(qt)

    def _compose_dt(self, date_edit, time_edit, original: str) -> str:
        """把两个控件拼回时间戳；分钟没变时保留原始秒，避免无意义抖动。"""
        base = (date_edit.date().toString("yyyy-MM-dd") + " "
                + time_edit.time().toString("HH:mm") + ":00")
        if original and original[:16] == base[:16]:
            return original
        return base

    # ---- 剪贴板粘贴 ----
    def _staging_dir(self) -> Path:
        d = Path(self.store.storage_dir()) / ".paste-staging"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _add_attachment_paths(self, paths: list[str]):
        for path in paths:
            if not path or not os.path.exists(path):
                continue
            if os.path.isdir(path):
                self._attachments.append(
                    (os.path.basename(path.rstrip("\\/")), path, "folder"))
            else:
                kind = "image" if path.lower().endswith(
                    (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")) else "file"
                self._attachments.append((os.path.basename(path), path, kind))
        self._refresh_attach_list()

    def _paste_from_button(self):
        if not self._paste_clipboard():
            QMessageBox.information(self, "粘贴图片",
                                    "剪贴板中没有图片或文件。")

    def _paste_clipboard(self) -> bool:
        """把剪贴板中的图片/文件附上；纯文本返回 False，不抢文本粘贴。"""
        cb = QApplication.clipboard()
        md = cb.mimeData()
        if md and md.hasUrls():
            paths = [u.toLocalFile() for u in md.urls() if u.toLocalFile()]
            if paths:
                self._add_attachment_paths(paths)
                return True
        img = cb.image()
        if img.isNull() and md and md.hasImage():
            data = md.imageData()
            if isinstance(data, QImage):
                img = data
        if img.isNull():
            return False
        stage = self._staging_dir()
        name = (f"粘贴图片-{dt.datetime.now():%Y%m%d-%H%M%S}-"
                f"{uuid.uuid4().hex[:6]}.png")
        path = stage / name
        if not img.save(str(path), "PNG"):
            QMessageBox.warning(self, "粘贴失败", "无法保存剪贴板图片。")
            return False
        self._attachments.append((name, str(path), "image"))
        self._refresh_attach_list()
        return True

    def _cleanup_staging(self):
        stage = Path(self.store.storage_dir()) / ".paste-staging"
        if not stage.is_dir():
            return
        for p in stage.iterdir():
            try:
                if p.is_file():
                    p.unlink()
            except OSError:
                pass
        try:
            stage.rmdir()
        except OSError:
            pass

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.KeyPress:
            mods = event.modifiers()
            if (event.key() == Qt.Key.Key_V
                    and mods & (Qt.KeyboardModifier.ControlModifier
                                | Qt.KeyboardModifier.MetaModifier)):
                focus = QApplication.focusWidget()
                w = focus
                while w is not None:
                    if isinstance(w, (QLineEdit, QPlainTextEdit, QTextEdit)):
                        return super().eventFilter(obj, event)
                    w = w.parentWidget()
                if self._paste_clipboard():
                    event.accept()
                    return True
        return super().eventFilter(obj, event)

    def done(self, result):
        app = QApplication.instance()
        if app:
            app.removeEventFilter(self)
        self._cleanup_staging()
        super().done(result)

    def _pick_any(self):
        """统一附件入口：弹出菜单选择文件或文件夹。"""
        from widgets import RoundMenu
        menu = RoundMenu(self)
        act_file = menu.addAction(icons.icon_for("text2", "attach", 14),
                                  "选择文件 / 图片")
        act_folder = menu.addAction(icons.icon_for("text2", "folder", 14),
                                    "选择文件夹")
        chosen = menu.exec(self.cursor().pos())
        if chosen is act_file:
            self._pick_files()
        elif chosen is act_folder:
            self._pick_folder()

    def _pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择文件/图片", "",
            "所有文件 (*.*);;图片 (*.png *.jpg *.jpeg *.gif *.bmp *.webp)",
        )
        for f in files:
            kind = "image" if f.lower().endswith(
                (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")) else "file"
            self._attachments.append((os.path.basename(f), f, kind))
        self._refresh_attach_list()

    def _pick_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择文件夹")
        if folder:
            self._attachments.append((os.path.basename(folder), folder, "folder"))
        self._refresh_attach_list()

    def _refresh_attach_list(self):
        while self.attach_list.count():
            item = self.attach_list.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for i, (name, path, kind) in enumerate(self._attachments):
            row = QHBoxLayout()
            row.setSpacing(6)
            exists = bool(path) and os.path.exists(path)
            icon_name = {"image": "image", "folder": "folder",
                         "file": "file"}.get(kind, "file")
            color = icons.role_color("text2") if exists else "#ef4444"
            ic = QLabel()
            ic.setPixmap(icons.pixmap(icon_name, 14, color))
            ic.setToolTip("文件存在" if exists else "文件已失效")
            row.addWidget(ic)
            lbl = QLabel(name)
            lbl.setToolTip(path + ("" if exists else "（文件已失效）"))
            row.addWidget(lbl, 1)
            rm = QPushButton("")
            rm.setObjectName("ghost")
            rm.setFixedWidth(28)
            rm.setIcon(icons.icon_for("text2", "close", 12))
            rm.setToolTip("移除")
            rm.clicked.connect(lambda _=False, idx=i: self._remove_attach(idx))
            row.addWidget(rm)
            self.attach_list.addLayout(row)

    def _remove_attach(self, idx: int):
        if 0 <= idx < len(self._attachments):
            self._attachments.pop(idx)
            self._refresh_attach_list()

    def _on_save(self):
        title = self.title_input.text().strip()
        if not title:
            QMessageBox.warning(self, "提示", "请输入任务标题")
            return
        # 计划完成时间：未勾选则留空（默认无）
        if self.due_check.isChecked():
            due_date = self.due_date.date().toString("yyyy-MM-dd")
            due_time = self.due_time.time().toString("HH:mm")
        else:
            due_date = ""
            due_time = ""
        if self.start_check.isChecked():
            start_date = self.start_date.date().toString("yyyy-MM-dd")
            start_time = self.start_time.time().toString("HH:mm")
        else:
            start_date = ""
            start_time = ""
        if _plan_window_invalid(start_date, start_time, due_date, due_time):
            QMessageBox.warning(self, "时间不对",
                                "计划开始时间不能晚于计划完成时间。")
            return
        remind_idx = self.remind.currentIndex()
        # 计算提醒时间
        remind_at = ""
        if remind_idx > 0 and due_date:
            try:
                d = dt.date.fromisoformat(due_date)
                t = dt.time.fromisoformat(due_time)
                base = dt.datetime.combine(d, t)
                delta = {0: 0, 1: 0, 2: 5, 3: 15, 4: 30, 5: 60}[remind_idx]
                remind_at = (base - dt.timedelta(minutes=delta)).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                pass
        recurring = {"不循环": "", "每日": "daily", "每周": "weekly", "每月": "monthly"}[self.recurring.currentText()]
        # 每周自定义天数（1..7）
        recurring_days = ""
        if recurring == "weekly":
            days = [str(cb.property("weekday")) for cb in self.weekday_checks if cb.isChecked()]
            recurring_days = ",".join(days)

        # 时间记录：创建时间总能改；已完成任务的完成时间也能改。
        # 只校验"被改过"的时间：老数据里如果本来就有异常值（比如改过系统时钟），
        # 不能因为改标题顺带保存就被永久卡住。
        created_at = self._compose_dt(self.created_date, self.created_time,
                                      self._orig_created)
        created_touched = created_at != self._orig_created
        now_s = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if created_touched and created_at > now_s:
            QMessageBox.warning(self, "时间不对", "创建时间不能晚于现在。")
            return
        fields = dict(
            title=title,
            note=self.note_input.toPlainText().strip(),
            note_html=note_html_payload(self.note_input),
            start_date=start_date,
            start_time=start_time,
            due_date=due_date,
            due_time=due_time,
            remind_at=remind_at,
            recurring=recurring,
            recurring_days=recurring_days,
            created_at=created_at,
        )
        if self.task and self.task.get("status") == 1:
            completed_at = self._compose_dt(self.done_date, self.done_time,
                                            self._orig_completed)
            if completed_at != self._orig_completed or created_touched:
                if completed_at > now_s:
                    QMessageBox.warning(
                        self, "时间不对", "完成时间不能晚于现在。")
                    return
                if completed_at < created_at:
                    QMessageBox.warning(self, "时间不对",
                                        "完成时间不能早于创建时间。")
                    return
            fields["completed_at"] = completed_at

        if self.task:
            self.store.update_task(self.task["id"], **fields)
            # 附件走差异对比：只删移除的、加新增的，避免"全删全加"产生噪音历程
            task_id = self.task["id"]
            existing = {(a["name"], a["kind"]): a["id"]
                        for a in self.store.list_attachments(task_id)}
            keep_ids = set()
            for name, _path, kind in self._attachments:
                if (name, kind) in existing:
                    keep_ids.add(existing[(name, kind)])
                    continue
                try:
                    info = self.store.import_attachment_file(task_id, _path, kind)
                    self.store.add_attachment(
                        task_id, info["name"], info["path"], info["kind"], info["size"],
                        info.get("content_hash", ""))
                except Exception:
                    self.store.add_attachment(task_id, name, _path, kind, "")
            for (name, _kind), aid in existing.items():
                if aid not in keep_ids:
                    self.store.delete_attachment(aid)
        else:
            task_id = self.store.add_task(**fields)
            for name, path, kind in self._attachments:
                try:
                    info = self.store.import_attachment_file(task_id, path, kind)
                    self.store.add_attachment(
                        task_id, info["name"], info["path"], info["kind"], info["size"],
                        info.get("content_hash", ""))
                except Exception:
                    self.store.add_attachment(task_id, name, path, kind, "")

        self._result = self.store.get_task(task_id)
        self.saved.emit(self._result)
        self.accept()

    def result(self):
        return self._result


class TaskDetailDialog(QDialog):
    """任务详情 + 编辑合并页（模块 02/03/09/10/11）。

    双击任务打开后：顶部留窗口拖拽栏；标题、勾选、附件和任务历程直接可编辑；
    标题下方是一排字段按钮（📅计划 / 🔔提醒 / ↻循环 / 🕐创建 / ✓完成，按钮上
    直接显示当前值；计划用一句文字描述开始→结束，未设置时显示「未设置计划时间」），
    点哪个就在按钮行下方（备注框上方）就地展开哪个字段的编辑区，
    一次只展开一个——原来要第二个弹窗才能改的字段全部在这一页改完。
    附件区是一个可见的拖放框：拖入、点击选择、Ctrl+V 粘贴都可以。
    所有修改先暂存，点「保存退出」才写库；「取消编辑」丢弃并关闭。
    """

    updated = Signal(dict)

    def __init__(self, store: Store, task_id: int, parent=None):
        super().__init__(parent)
        self.store = store
        self.task_id = task_id
        self.task = store.get_task(task_id)
        self._drag_pos = None  # 无边框窗口拖拽移动
        self._pending_removed_attachments: set[int] = set()
        self._added_attachments: list[dict] = []
        self._staged_files: set[str] = set()
        self._saved_state: dict = {}
        self._done_time_active = False
        self._orig_created = ""
        self._orig_completed = ""
        self._dirty = False
        self._closing_ok = False
        self._open_key = None
        self._scroll: QScrollArea | None = None
        self._app = None
        self.setWindowTitle("任务详情")
        self.setModal(False)
        # 透明背景 + 圆角卡片，与主窗口风格一致
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumWidth(480)
        self.setAcceptDrops(True)
        self._build_ui()
        self._refresh()
        self._mark_clean()
        # 只在当前对话框存活期间监听 Ctrl+V / Ctrl+S；文本框仍走正常编辑
        self._app = QApplication.instance()
        if self._app:
            self._app.installEventFilter(self)

    # ---- 无边框窗口拖拽移动 ----
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            w = self.childAt(event.position().toPoint())
            # 附件拖放框的空格 = 添加附件的入口（不触发窗口拖拽）
            if w is getattr(self, "drop_zone", None) or \
                    w is getattr(self, "attach_hint", None):
                self._pick_attachments()
                event.accept()
                return
            interactive = _is_interactive(w)
            if not interactive:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        _clamp_to_screen(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_strip()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        # 外层透明，内层 #root 卡片（圆角磨砂）
        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        card = QFrame()
        card.setObjectName("root")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        card.setAcceptDrops(True)
        outer.addWidget(card)
        root = QVBoxLayout(card)
        root.setContentsMargins(18, 6, 18, 16)
        root.setSpacing(10)
        _fit_dialog_to_screen(self, 620, 800)

        # ---- 顶部窗口栏（拖拽区 + 关闭）----
        # 标题不再顶到窗口边缘：先留一条透明带（中间小把手，按住可移动窗口），
        # 关闭按钮放在这一行的右上角——和标题分线，不挤在同一水平线上。
        # 1.3.70：左侧垫一枚和 ✕ 同宽的隐形占位，把手才真正水平居中
        #（以前右边被 ✕ 占掉 28px，小把手看着偏左，像一条没贴完的杠）。
        grab = QWidget()
        grab.setFixedHeight(30)
        grab.setToolTip("按住此处移动窗口")
        grab_lay = QHBoxLayout(grab)
        grab_lay.setContentsMargins(0, 1, 0, 0)
        grab_lay.setSpacing(0)
        left_gap = QWidget()
        left_gap.setFixedWidth(28)
        grab_lay.addWidget(left_gap)
        grab_lay.addStretch(1)
        drag_pill = QLabel()
        drag_pill.setObjectName("dragPill")
        drag_pill.setFixedSize(46, 5)
        grab_lay.addWidget(drag_pill)
        grab_lay.addStretch(1)
        close_btn = QPushButton("✕")
        close_btn.setObjectName("iconBtn")
        close_btn.setFixedSize(28, 28)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("关闭（有未保存修改时会询问）")
        close_btn.clicked.connect(self._request_close)
        grab_lay.addWidget(close_btn)
        root.addWidget(grab)

        # ---- 固定标题行（勾选 + 可编辑标题） ----
        top = QHBoxLayout()
        top.setSpacing(6)
        self.check = Tick()
        self.check.setToolTip("标记完成（保存后生效）")
        self.check.toggled.connect(self._on_toggle)
        top.addWidget(self.check)
        self.title_input = QLineEdit()
        self.title_input.setObjectName("detailTitleEdit")
        self.title_input.setPlaceholderText("任务标题")
        self.title_input.setToolTip("点击修改标题（保存后生效）")
        self.title_input.textChanged.connect(self._on_title_changed)
        self.title_lbl = self.title_input   # 旧代码/测试兼容名
        top.addWidget(self.title_input, 1)
        root.addLayout(top)

        # ---- 字段图标按钮行（敬业签式单页编辑）：计划 / 提醒 / 循环 / 创建 / 完成 ----
        # 按钮上显示当前值；点开哪个，就在按钮行下方（备注框上方）展开哪个字段的
        # 编辑区，一次只展开一个。原来要第二个弹窗才能改的字段，这里全部就地可改。
        self._open_key = None
        strip = QHBoxLayout()
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(6)
        self.plan_btn = self._strip_btn(
            "plan", "calendar", "计划时间：点击就地修改开始/结束")
        self.remind_btn = self._strip_btn(
            "remind", "bell", "提醒：点击就地修改（依附计划完成时间）")
        self.repeat_btn = self._strip_btn(
            "repeat", "repeat", "循环规则：点击就地修改")
        self.created_btn = self._strip_btn(
            "created", "clock", "创建时间：点击修正归档时间")
        self.done_btn = self._strip_btn(
            "done", "check", "完成时间：点击修正归档时间")
        self.done_btn.setVisible(False)
        for b in (self.plan_btn, self.remind_btn, self.repeat_btn,
                  self.created_btn, self.done_btn):
            strip.addWidget(b)
        strip.addStretch(1)
        root.addLayout(strip)
        self._strip_row = strip

        # ---- 可滚动内容区（历程条目多时不撑爆屏幕） ----
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        scroll.viewport().setAcceptDrops(True)
        self._scroll = scroll
        content = QWidget()
        content.setAutoFillBackground(False)
        content.setAcceptDrops(True)
        content_lay = QVBoxLayout(content)
        content_lay.setContentsMargins(0, 0, 0, 0)
        content_lay.setSpacing(10)

        # 展开编辑区：五个字段面板（计划面板含开始+结束），一次只展开一个；都没展开时
        # 备注框就紧贴上面的按钮行。
        self.editors = self._build_editors()
        content_lay.addWidget(self.editors)

        # 备注（框加大：底线 110px，内容区有余量时优先长高）
        self.note = QTextEdit()
        self.note.setAcceptRichText(True)
        self.note.setPlaceholderText("补充描述…")
        self.note.setMinimumHeight(110)
        self.note.setSizePolicy(QSizePolicy.Policy.Preferred,
                                QSizePolicy.Policy.Expanding)
        self.note.textChanged.connect(self._on_note_changed)
        self.note_format_bar = NoteFormatBar(
            self.note,
            dark=self.store.get_setting("theme", DEFAULT_THEME) == "dark")
        note_head = QHBoxLayout()
        note_head.setContentsMargins(0, 0, 0, 0)
        note_head.addWidget(self._label("备注"))
        note_head.addStretch(1)
        note_head.addWidget(self.note_format_bar)
        content_lay.addLayout(note_head)
        content_lay.addWidget(self.note, 2)

        # 字数统计（右下角，紧贴备注框下方）
        note_row = QHBoxLayout()
        note_row.setContentsMargins(0, 0, 0, 0)
        note_row.addStretch(1)
        self.note_count = QLabel("0 字")
        self.note_count.setObjectName("hint")
        note_row.addWidget(self.note_count)
        content_lay.addLayout(note_row)

        # 附件（标题右侧回形针图标：添加文件/文件夹/粘贴图片）
        att_head = QHBoxLayout()
        att_head.setContentsMargins(0, 0, 0, 0)
        att_head.setSpacing(6)
        att_head.addWidget(self._label("附件（双击打开）"))
        att_head.addStretch(1)
        self.add_attach_btn = QPushButton()
        self.add_attach_btn.setObjectName("iconBtn")
        self.add_attach_btn.setFixedSize(30, 26)
        self.add_attach_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_attach_btn.setIcon(icons.icon_for("text2", "attach", 15))
        self.add_attach_btn.setToolTip(
            "添加附件：选择文件/文件夹或粘贴图片；也可以把文件拖进窗口，或按 Ctrl+V")
        self.add_attach_btn.clicked.connect(self._pick_attachments)
        att_head.addWidget(self.add_attach_btn)
        content_lay.addLayout(att_head)
        # 附件区做成可见的拖放框：空着时是一个虚线方框（可拖入/点击/Ctrl+V），
        # 放入附件后框体保留，条目排在框内，提示行自动隐藏。
        self.drop_zone = QFrame()
        self.drop_zone.setObjectName("dropZone")
        self.drop_zone.setAcceptDrops(True)
        self.drop_zone.setCursor(Qt.CursorShape.PointingHandCursor)
        self.drop_zone.setToolTip("拖入文件或文件夹；点击选择；图片可 Ctrl+V 粘贴")
        dz_lay = QVBoxLayout(self.drop_zone)
        dz_lay.setContentsMargins(10, 8, 10, 8)
        dz_lay.setSpacing(4)
        self.attach_box = QVBoxLayout()
        self.attach_box.setSpacing(4)
        dz_lay.addLayout(self.attach_box)
        self.attach_hint = QLabel("把文件 / 文件夹拖到这里 · 点击选择 · Ctrl+V 粘贴图片")
        self.attach_hint.setObjectName("hint")
        self.attach_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dz_lay.addWidget(self.attach_hint)
        content_lay.addWidget(self.drop_zone)

        # 任务历程（变更时间线）
        content_lay.addWidget(self._label("任务历程"))
        self.timeline_box = QVBoxLayout()
        self.timeline_box.setSpacing(4)
        content_lay.addLayout(self.timeline_box)
        content_lay.addStretch(1)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        # 底部
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.del_btn = QPushButton("删除")
        self.del_btn.clicked.connect(self._delete)
        footer.addWidget(self.del_btn)
        self.dirty_lbl = QLabel("未保存")
        self.dirty_lbl.setObjectName("hint")
        self.dirty_lbl.setToolTip("详情里有尚未保存的修改")
        self.dirty_lbl.hide()
        footer.addWidget(self.dirty_lbl)
        footer.addStretch(1)
        self.cancel_btn = QPushButton("取消编辑")
        self.cancel_btn.setToolTip("丢弃详情里尚未保存的全部修改并关闭")
        self.cancel_btn.clicked.connect(lambda _=False: self._cancel_edit())
        footer.addWidget(self.cancel_btn)
        self.save_btn = QPushButton("保存退出")
        self.save_btn.setObjectName("primary")
        self.save_btn.setToolTip("把详情和更多详情里的修改写入任务并关闭（Ctrl+S）")
        self.save_btn.clicked.connect(lambda _=False: self._save_detail())
        footer.addWidget(self.save_btn)
        root.addLayout(footer)

        # 计划按钮显示「开始 → 结束」文字描述后默认加宽一点，保证宽屏下
        # 5 枚按钮仍直接显示当前值；窄窗再按既有响应式规则退回字段名/纯图标。
        self.resize(620, 640)

    def _strip_btn(self, key: str, icon_name: str, tip: str):
        """按钮行的一枚图标按钮（悬停播一次图标动效，风格同周视图头部按钮）。"""
        btn = motion.FxButton()
        btn.setObjectName("iconBtn")
        btn.setFixedHeight(28)
        btn.setCheckable(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.bind_icon(icon_name, "text2", 15)
        btn.setToolTip(tip)
        btn.setProperty("baseTip", tip)
        btn.clicked.connect(lambda _=False, k=key: self._open_field(k))
        return btn

    def _build_editors(self) -> QWidget:
        """按钮行点开后的就地编辑区：计划（开始+结束）/ 提醒 / 循环 / 创建 / 完成 五个面板。

        字段与保存逻辑和原「编辑更多…」弹窗完全一致，只是入口改成标题下方的
        图标按钮：点哪个展开哪个，一次一个，不再弹第二个页面。
        """
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        def editor() -> tuple[QWidget, QVBoxLayout]:
            w = QWidget()
            w.setObjectName("fieldEditor")
            w.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            v = QVBoxLayout(w)
            v.setContentsMargins(12, 10, 12, 10)
            v.setSpacing(8)
            return w, v

        # 每个字段面板右下角的「恢复原值」：只想撤销这一项时不必「取消编辑」
        # 全丢（1.3.70：改完创建/完成时间发现报"不能晚于现在"，以前只能全部推倒重来）
        self._reset_btns: dict[str, QPushButton] = {}

        def reset_row(v2: QVBoxLayout, key: str):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.addStretch(1)
            btn = QPushButton("恢复原值")
            btn.setObjectName("ghost")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip("只把这一项改回打开详情时（或上次保存后）的值，其他修改不动")
            btn.clicked.connect(lambda _=False, k=key: self._reset_field(k))
            row.addWidget(btn)
            v2.addLayout(row)
            self._reset_btns[key] = btn

        # ---- 计划时间：开始 + 结束（完成）成对编辑 ----
        # 不再放「设置计划...」勾选框（多此一举）：日期/时间随时可改，
        # 改了就代表启用对应计划；start_check / due_check 退居内部状态位。
        self.plan_box, v = editor()
        self.start_check = Tick("设置计划开始时间")
        self.start_check.toggled.connect(self._on_start_toggle)
        self.start_check.hide()
        self.due_check = Tick("设置计划完成时间")
        self.due_check.toggled.connect(self._on_due_toggle)
        self.due_check.hide()
        plan_hint = QLabel(
            "开始、结束都可单独留空；直接改日期或时间即启用对应计划。"
            "开始不能晚于结束，提醒依附结束时间。")
        plan_hint.setObjectName("formHint")
        plan_hint.setWordWrap(True)
        v.addWidget(plan_hint)

        v.addWidget(self._label("计划开始"))
        srow = QHBoxLayout()
        srow.setSpacing(12)
        sc1 = QVBoxLayout()
        sc1.addWidget(self._label("计划开始日期"))
        self.start_date = NoWheelDateEdit()
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("yyyy-MM-dd")
        self.start_date.setMinimumDate(QDate(2000, 1, 1))
        self.start_date.setDate(QDate.currentDate())
        sc1.addWidget(self.start_date)
        sc2 = QVBoxLayout()
        sc2.addWidget(self._label("计划开始时间"))
        self.start_time = NoWheelTimeEdit()
        self.start_time.setDisplayFormat("HH:mm")
        self.start_time.setTime(QTime(9, 0))
        sc2.addWidget(self.start_time)
        self.start_widgets = [self.start_date, self.start_time]
        srow.addLayout(sc1, 1)
        srow.addLayout(sc2, 1)
        v.addLayout(srow)

        v.addWidget(self._label("计划完成（结束）"))
        row2 = QHBoxLayout()
        row2.setSpacing(12)
        c3 = QVBoxLayout()
        c3.addWidget(self._label("计划完成日期"))
        self.due_date = NoWheelDateEdit()
        self.due_date.setCalendarPopup(True)
        self.due_date.setDisplayFormat("yyyy-MM-dd")
        self.due_date.setMinimumDate(QDate.currentDate())
        self.due_date.setDate(QDate.currentDate())
        c3.addWidget(self.due_date)
        c4 = QVBoxLayout()
        c4.addWidget(self._label("计划完成时间"))
        self.due_time = NoWheelTimeEdit()
        self.due_time.setDisplayFormat("HH:mm")
        self.due_time.setTime(QTime(18, 0))
        c4.addWidget(self.due_time)
        self.due_widgets = [self.due_date, self.due_time]
        row2.addLayout(c3, 1)
        row2.addLayout(c4, 1)
        v.addLayout(row2)

        clr_row = QHBoxLayout()
        clr_row.setContentsMargins(0, 0, 0, 0)
        clr_row.addStretch(1)
        self.clear_start_btn = QPushButton("清除开始")
        self.clear_start_btn.setObjectName("ghost")
        self.clear_start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_start_btn.setToolTip("仅取消计划开始时间，不影响计划结束与提醒")
        self.clear_start_btn.clicked.connect(self._clear_start)
        clr_row.addWidget(self.clear_start_btn)
        self.clear_plan_btn = QPushButton("清除结束")
        self.clear_plan_btn.setObjectName("ghost")
        self.clear_plan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_plan_btn.setToolTip(
            "仅取消计划结束（完成）时间（依附它的提醒会一并清除），不影响开始时间")
        self.clear_plan_btn.clicked.connect(self._clear_plan)
        clr_row.addWidget(self.clear_plan_btn)
        v.addLayout(clr_row)
        reset_row(v, "plan")
        lay.addWidget(self.plan_box)

        # ---- 提醒 ----
        self.remind_box, v = editor()
        v.addWidget(self._label("提醒"))
        self.remind = NoWheelComboBox()
        self.remind.addItems(
            ["不提醒", "准时提醒", "提前 5 分钟", "提前 15 分钟",
             "提前 30 分钟", "提前 1 小时"])
        v.addWidget(self.remind)
        remind_hint = QLabel("提醒依附计划完成时间；未设计划时不会弹提醒。")
        remind_hint.setObjectName("formHint")
        remind_hint.setWordWrap(True)
        v.addWidget(remind_hint)
        reset_row(v, "remind")
        lay.addWidget(self.remind_box)

        # ---- 循环（含每周重复日） ----
        self.repeat_box, v = editor()
        v.addWidget(self._label("循环"))
        self.recurring = NoWheelComboBox()
        self.recurring.addItems(["不循环", "每日", "每周", "每月"])
        v.addWidget(self.recurring)
        self.due_hint = QLabel(
            "循环由计划完成日期锚定：每月=按此日期的“日”号循环；"
            "每周=按选定星期；每日=顺延一天")
        self.due_hint.setObjectName("formHint")
        self.due_hint.setWordWrap(True)
        self.due_hint.hide()
        v.addWidget(self.due_hint)
        self.weekdays_label = QLabel("每周重复日")
        self.weekdays_label.setObjectName("formLabel")
        v.addWidget(self.weekdays_label)
        self.weekday_row = QHBoxLayout()
        self.weekday_row.setSpacing(4)
        self.weekday_checks: list[QCheckBox] = []
        for i, name in enumerate(["一", "二", "三", "四", "五", "六", "日"]):
            cb = Tick(name)
            cb.setProperty("weekday", i + 1)  # 1..7
            cb.setChecked(i < 5)
            cb.toggled.connect(lambda *_: self._update_dirty())
            self.weekday_row.addWidget(cb)
            self.weekday_checks.append(cb)
        self.weekday_row.addStretch(1)
        v.addLayout(self.weekday_row)
        self.weekdays_label.hide()
        for cb in self.weekday_checks:
            cb.hide()
        reset_row(v, "repeat")
        lay.addWidget(self.repeat_box)

        # ---- 时间记录：创建 / 完成时间可修正，历史视图按它们归日 ----
        self.created_box, v = editor()
        head = QLabel("时间记录")
        head.setObjectName("formLabel")
        v.addWidget(head)
        crow = QHBoxLayout()
        crow.setContentsMargins(0, 0, 0, 0)
        crow.setSpacing(8)
        crow.addWidget(self._label("创建"))
        self.created_date = NoWheelDateEdit()
        self.created_date.setDisplayFormat("yyyy-MM-dd")
        self.created_date.setMinimumDate(QDate(2000, 1, 1))
        self.created_date.setMaximumDate(QDate.currentDate())
        self.created_date.setToolTip("任务创建日期（不能晚于今天）")
        self.created_time = NoWheelTimeEdit()
        self.created_time.setDisplayFormat("HH:mm")
        self.created_time.setFixedWidth(96)
        self.created_time.setToolTip("任务创建时间")
        crow.addWidget(self.created_date, 1)
        crow.addWidget(self.created_time, 0)
        v.addLayout(crow)
        reset_row(v, "created")
        lay.addWidget(self.created_box)

        # 完成时间只在「任务原本已完成且仍勾选完成」时出现（未完成任务没有完成时间）
        self.done_box, v = editor()
        drow = QHBoxLayout()
        drow.setContentsMargins(0, 0, 0, 0)
        drow.setSpacing(8)
        drow.addWidget(self._label("完成"))
        self.done_date = NoWheelDateEdit()
        self.done_date.setDisplayFormat("yyyy-MM-dd")
        self.done_date.setMinimumDate(QDate(2000, 1, 1))
        self.done_date.setMaximumDate(QDate.currentDate())
        self.done_date.setToolTip("任务完成日期（不能晚于今天）")
        self.done_time = NoWheelTimeEdit()
        self.done_time.setDisplayFormat("HH:mm")
        self.done_time.setFixedWidth(96)
        self.done_time.setToolTip("任务完成时间")
        drow.addWidget(self.done_date, 1)
        drow.addWidget(self.done_time, 0)
        v.addLayout(drow)
        reset_row(v, "done")
        lay.addWidget(self.done_box)

        # 时间修正的提示条：创建/完成面板任一展开时共用显示
        self.time_hint = QLabel(
            "只修正归档时间；改完历史视图按新时间重新归日")
        self.time_hint.setObjectName("formHint")
        self.time_hint.setWordWrap(True)
        self.time_hint.hide()
        lay.addWidget(self.time_hint)
        # 即时预警：晚于现在 / 完成早于创建这类会被保存拒绝的问题，
        # 改一下就当场标出来，不用点了保存才知道、再想退回去只能全部取消
        self.time_warn = QLabel("")
        self.time_warn.setObjectName("timeWarn")
        self.time_warn.setWordWrap(True)
        self.time_warn.hide()
        lay.addWidget(self.time_warn)

        for w in (self.plan_box, self.remind_box, self.repeat_box,
                  self.created_box, self.done_box):
            w.hide()

        # 任一字段变化都反映到「未保存」状态并同步按钮上的当前值（不自动写库）
        for w in (self.created_date, self.created_time,
                  self.done_date, self.done_time):
            w.dateChanged.connect(lambda *_: self._strip_changed())
            w.timeChanged.connect(lambda *_: self._strip_changed())
        # 计划的开始日期/时间：直接改 = 启用计划开始
        self.start_date.dateChanged.connect(self._on_start_edited)
        self.start_date.timeChanged.connect(self._on_start_edited)
        self.start_date.datePicked.connect(
            lambda d: self._open_plan_time_picker("start", d))
        self.start_time.dateChanged.connect(self._on_start_edited)
        self.start_time.timeChanged.connect(self._on_start_edited)
        # 计划的日期/时间：直接改 = 启用计划（无需先勾「设置计划完成时间」）
        self.due_date.dateChanged.connect(self._on_due_edited)
        self.due_date.timeChanged.connect(self._on_due_edited)
        self.due_date.datePicked.connect(
            lambda d: self._open_plan_time_picker("due", d))
        self.created_date.datePicked.connect(
            lambda d: self._open_plan_time_picker("created", d))
        self.done_date.datePicked.connect(
            lambda d: self._open_plan_time_picker("done", d))
        self.due_time.dateChanged.connect(self._on_due_edited)
        self.due_time.timeChanged.connect(self._on_due_edited)
        self.remind.currentIndexChanged.connect(lambda *_: self._strip_changed())
        self.recurring.currentTextChanged.connect(self._on_recurring_change)
        self._on_start_toggle(False)
        self._on_due_toggle(False)
        return box

    def _label(self, text):
        lbl = QLabel(text)
        lbl.setObjectName("formLabel")
        return lbl

    # ------------------------------------------------------------- loading
    def _info_text(self, t: dict) -> str:
        """完整的「计划 · 循环 · 下次出现 · 创建 · 完成」摘要，用作按钮行 tooltip。"""
        parts = []
        if t.get("start_date"):
            parts.append(f"计划开始 {t['start_date']} {t.get('start_time') or ''}".strip())
        if t["due_date"]:
            parts.append(f"计划完成 {t['due_date']} {t['due_time']}".strip())
        if t.get("recurring"):
            rules = {"daily": "每日循环", "weekly": "每周循环",
                     "monthly": "每月循环"}
            rule = rules.get(t["recurring"], "循环")
            try:
                d = dt.date.fromisoformat(t["due_date"])
                if t["recurring"] == "monthly":
                    rule += f"（每月 {d.day} 号）"
                elif t["recurring"] == "weekly" and t.get("recurring_days"):
                    names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
                    wd = "/".join(names[int(x) - 1]
                                  for x in t["recurring_days"].split(",")
                                  if x.strip().isdigit())
                    if wd:
                        rule += f"（{wd}）"
                # 下次出现：未完成且当期未到 = 当期日；否则滚动到未来最近循环日
                if t["status"] != 1 and d >= dt.date.today():
                    nxt = d
                else:
                    nxt = next_occurrence(
                        d, t["recurring"], t.get("recurring_days", ""))
                parts.append(f"{rule} · 下次出现 {nxt.isoformat()}")
            except ValueError:
                parts.append(rule)
        if t["created_at"]:
            parts.append(f"创建 {t['created_at']}")
        if t["completed_at"]:
            parts.append(f"完成 {t['completed_at']}")
        return " · ".join(parts)

    def _load_into_form(self, t: dict):
        """把任务字段回填到所有控件（不触发未保存状态）。"""
        self.task = t
        self._orig_created = t.get("created_at", "") or ""
        self._orig_completed = t.get("completed_at", "") or ""
        widgets = [self.check, self.title_input, self.note, self.due_check,
                   self.start_check, self.start_date, self.start_time,
                   self.due_date, self.due_time, self.remind, self.recurring,
                   self.created_date, self.created_time, self.done_date,
                   self.done_time, *self.weekday_checks]
        for w in widgets:
            w.blockSignals(True)
        try:
            self.check.setChecked(t["status"] == 1)
            self.title_input.setText(t["title"])
            set_note_content(self.note, t["note"], t.get("note_html", ""))
            self.note_count.setText(f"{len(self.note.toPlainText())} 字")

            # 计划开始时间
            has_start = bool(t.get("start_date"))
            self.start_check.setChecked(has_start)
            today_qd = QDate.currentDate()
            if has_start:
                qs = QDate.fromString(t["start_date"], "yyyy-MM-dd")
                if qs.isValid():
                    self.start_date.setDate(qs)
                if t.get("start_time"):
                    try:
                        self.start_time.setTime(
                            QTime.fromString(t["start_time"], "HH:mm"))
                    except Exception:
                        pass
                else:
                    self.start_time.setTime(QTime(9, 0))
            else:
                self.start_date.setDate(today_qd)
                self.start_time.setTime(QTime(9, 0))

            # 计划时间
            has_due = bool(t["due_date"])
            self.due_check.setChecked(has_due)
            if has_due:
                qd = QDate.fromString(t["due_date"], "yyyy-MM-dd")
                if qd.isValid():
                    # 逾期任务的历史计划日早于今天：先放宽下限再回填，
                    # 否则 QDateEdit 会把旧日期静默夹到"今天"，编辑一次就改坏数据
                    if qd < today_qd:
                        self.due_date.setMinimumDate(qd)
                    else:
                        self.due_date.setMinimumDate(today_qd)
                    self.due_date.setDate(qd)
                if t["due_time"]:
                    try:
                        self.due_time.setTime(
                            QTime.fromString(t["due_time"], "HH:mm"))
                    except Exception:
                        pass
                else:
                    self.due_time.setTime(QTime(18, 0))
            else:
                self.due_date.setMinimumDate(today_qd)
                self.due_date.setDate(today_qd)
                self.due_time.setTime(QTime(18, 0))

            # 提醒：根据 remind_at 与计划完成时间的差值还原下拉项
            ra = t.get("remind_at", "")
            self.remind.setCurrentIndex(
                TaskDialog._remind_idx_from_task(self, t, ra))
            self.recurring.setCurrentText({
                "": "不循环", "daily": "每日", "weekly": "每周",
                "monthly": "每月",
            }.get(t["recurring"], "不循环"))
            # 每周自定义天数；无自定义时恢复默认工作日
            rd = t.get("recurring_days", "")
            if rd:
                days = {int(x) for x in rd.split(",") if x.strip().isdigit()}
                for cb in self.weekday_checks:
                    cb.setChecked(cb.property("weekday") in days)
            else:
                for i, cb in enumerate(self.weekday_checks):
                    cb.setChecked(i < 5)

            # 时间记录：回填原始创建/完成时间，未改时原样保留（含秒）
            if self._orig_created:
                TaskDialog._set_time_edits(
                    self.created_date, self.created_time, self._orig_created)
            else:
                now = dt.datetime.now()
                self.created_date.setDate(QDate(now.year, now.month, now.day))
                self.created_time.setTime(QTime(now.hour, now.minute))
            fallback_done = self._orig_completed or self._orig_created
            if fallback_done:
                TaskDialog._set_time_edits(
                    self.done_date, self.done_time, fallback_done)
            else:
                now = dt.datetime.now()
                self.done_date.setDate(QDate(now.year, now.month, now.day))
                self.done_time.setTime(QTime(now.hour, now.minute))
        finally:
            for w in widgets:
                w.blockSignals(False)
        self._on_start_toggle(self.start_check.isChecked())
        self._on_due_toggle(self.due_check.isChecked())
        self._on_recurring_change(self.recurring.currentText())
        self._sync_done_box()
        self._apply_open_state()
        self._sync_strip()
        self._refresh_timeline()
        self.note_format_bar.sync_state()

    def _refresh(self):
        t = self.store.get_task(self.task_id)
        if not t:
            self._closing_ok = True
            self.close()
            return
        self._load_into_form(t)
        self._refresh_attach()

    # ------------------------------------------------------------- dirty
    def _form_state(self) -> dict:
        recurring = {"不循环": "", "每日": "daily", "每周": "weekly",
                     "每月": "monthly"}[self.recurring.currentText()]
        days = ""
        if recurring == "weekly":
            days = ",".join(str(cb.property("weekday"))
                            for cb in self.weekday_checks if cb.isChecked())
        start_on = self.start_check.isChecked()
        due_on = self.due_check.isChecked()
        return {
            "title": self.title_input.text().strip(),
            "note": self.note.toPlainText().strip(),
            "note_html": note_html_payload(self.note),
            "done": bool(self.check.isChecked()),
            "start_date": (self.start_date.date().toString("yyyy-MM-dd")
                           if start_on else ""),
            "start_time": (self.start_time.time().toString("HH:mm")
                           if start_on else ""),
            "due_date": (self.due_date.date().toString("yyyy-MM-dd")
                         if due_on else ""),
            "due_time": (self.due_time.time().toString("HH:mm")
                         if due_on else ""),
            "remind_idx": int(self.remind.currentIndex()),
            "recurring": recurring,
            "recurring_days": days,
            "created_at": TaskDialog._compose_dt(
                self, self.created_date, self.created_time,
                self._orig_created),
            "completed_at": (TaskDialog._compose_dt(
                self, self.done_date, self.done_time, self._orig_completed)
                if self._done_time_active else ""),
        }

    def _is_dirty(self) -> bool:
        return bool(
            self._form_state() != self._saved_state
            or self._pending_removed_attachments
            or self._added_attachments
        )

    def _update_dirty(self):
        if not hasattr(self, "note"):
            return          # 控件还在构建中（编辑器先于备注框创建），先不判定
        self._dirty = self._is_dirty()
        lbl = getattr(self, "dirty_lbl", None)
        if lbl is not None:
            lbl.setVisible(self._dirty)
        self._refresh_time_warn()

    def _refresh_time_warn(self):
        """时间字段改坏时当场用红字说明，而不是等点保存才弹模态框。"""
        warn = getattr(self, "time_warn", None)
        if warn is None or not hasattr(self, "created_date"):
            return
        msgs: list[str] = []
        now_s = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        created = TaskDialog._compose_dt(
            self, self.created_date, self.created_time, self._orig_created)
        created_touched = created != self._orig_created
        if created_touched and created > now_s:
            msgs.append("创建时间晚于现在")
        if self._done_time_active:
            done = TaskDialog._compose_dt(
                self, self.done_date, self.done_time, self._orig_completed)
            # 与保存时的判定一致：任一被改过就复查整对关系，
            # 光挪创建也能把「完成早于创建」挪出来
            if done != self._orig_completed or created_touched:
                if done > now_s:
                    msgs.append("完成时间晚于现在")
                elif done < created:
                    msgs.append("完成时间早于创建时间")
        # 计划区间：开始晚于完成时当场预警，保存时同样会拒绝
        if self.start_check.isChecked() and self.due_check.isChecked():
            if _plan_window_invalid(
                    self.start_date.date().toString("yyyy-MM-dd"),
                    self.start_time.time().toString("HH:mm"),
                    self.due_date.date().toString("yyyy-MM-dd"),
                    self.due_time.time().toString("HH:mm")):
                msgs.append("计划开始时间晚于计划完成时间")
        # 提醒依附计划完成时间：算出实际提醒点，过去的只提醒不拦保存
        past_remind = False
        ri = int(self.remind.currentIndex())
        if ri > 0 and self.due_check.isChecked():
            try:
                base = dt.datetime.combine(
                    self.due_date.date().toPython(),
                    self.due_time.time().toPython())
                delta = {1: 0, 2: 5, 3: 15, 4: 30, 5: 60}.get(ri, 0)
                if (base - dt.timedelta(minutes=delta)).strftime(
                        "%Y-%m-%d %H:%M:%S") < now_s:
                    past_remind = True
            except (ValueError, AttributeError):
                pass
        if msgs:
            warn.setText("⚠ " + "；".join(msgs) +
                         "：保存会被拒绝，点本面板的「恢复原值」可只撤销这一项")
            warn.setVisible(True)
        elif past_remind:
            warn.setText("提示：计划/提醒时间早于现在，到点不会再弹提醒")
            warn.setVisible(True)
        else:
            warn.setText("")
            warn.setVisible(False)

    def _mark_clean(self):
        self._saved_state = self._form_state()
        self._update_dirty()

    def _discard_pending(self):
        """丢弃本次全部修改：字段回到打开时的状态，附件恢复原样。"""
        self._pending_removed_attachments.clear()
        self._cleanup_staged_files()
        self._added_attachments.clear()
        if self.task is not None:
            self._load_into_form(self.task)
        self._refresh_attach()
        self._mark_clean()

    # ------------------------------------------------------------- timeline
    TIMELINE_ICONS = {
        "create": "spark", "complete": "check", "uncomplete": "history",
        "edit": "edit", "note": "note", "attach_add": "attach",
        "attach_del": "trash", "star": "star",
    }

    def _refresh_timeline(self):
        while self.timeline_box.count():
            item = self.timeline_box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        items = self.store.activity_timeline(self.task_id)
        if not items:
            hint = QLabel("暂无历程")
            hint.setObjectName("hint")
            self.timeline_box.addWidget(hint)
            return
        # 按时间正序：创建在最上，往下依次发展直到完成/至今
        for it in items:
            item_row = QWidget()
            h = QHBoxLayout(item_row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)
            ic = QLabel()
            ic.setPixmap(icons.pixmap(
                self.TIMELINE_ICONS.get(it["kind"], "dot"), 13,
                icons.role_color("text2")))
            ic.setToolTip(it["kind"])
            lbl = QLabel(f"{_fmt_short(it['ts'])}  {it['detail']}")
            lbl.setObjectName("timelineItem")
            lbl.setWordWrap(True)
            lbl.setToolTip(it["ts"])
            h.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
            h.addWidget(lbl, 1)
            self.timeline_box.addWidget(item_row)
        if self.task and not self.check.isChecked():
            now_lbl = QLabel("进行中 …")
            now_lbl.setObjectName("hint")
            self.timeline_box.addWidget(now_lbl)

    # ---------------------------------------------------------- attachments
    def _refresh_attach(self):
        while self.attach_box.count():
            item = self.attach_box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        rows: list[dict] = []
        for a in self.store.list_attachments(self.task_id):
            if a["id"] in self._pending_removed_attachments:
                continue
            rows.append({
                "id": a["id"], "name": a["name"], "path": a["path"],
                "kind": a["kind"], "exists": a["exists"], "is_new": False,
            })
        for a in self._added_attachments:
            rows.append({
                "id": None, "name": a["name"], "path": a["path"],
                "kind": a["kind"], "exists": os.path.exists(a["path"]),
                "is_new": True, "added": a,
            })
        # 空列表时不再单独写「无附件」文字行，拖放框内的提示行兜底
        self.attach_hint.setVisible(not rows)
        if not rows:
            return
        for a in rows:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)
            icon_name = {"image": "image", "folder": "folder",
                         "file": "file"}.get(a["kind"], "file")
            color = icons.role_color("text2") if a["exists"] else "#ef4444"
            ic = QLabel()
            ic.setPixmap(icons.pixmap(icon_name, 14, color))
            h.addWidget(ic)
            text = a["name"] + ("" if a["exists"] else "（已失效）")
            if a["kind"] == "image" and a["exists"]:
                lbl = _ImageLabel(text, a["path"])
            else:
                lbl = QLabel(text)
            if not a["exists"]:
                lbl.setStyleSheet("color:#fca5a5;")
            lbl.setCursor(Qt.CursorShape.PointingHandCursor)
            lbl.setToolTip(a["path"] + ("" if a["exists"] else "（文件已失效）"))
            lbl.mouseDoubleClickEvent = lambda e, p=a["path"]: self._open_path(p)
            h.addWidget(lbl, 1)
            if a.get("is_new"):
                tag = QLabel("待保存")
                tag.setObjectName("hint")
                tag.setToolTip("保存退出后才会写入任务")
                h.addWidget(tag)
            dot = QLabel("●")
            dot.setStyleSheet(
                f"color:{'#22c55e' if a['exists'] else '#ef4444'};font-size:7px;")
            h.addWidget(dot)
            rm = QToolButton()
            rm.setText("×")
            rm.setObjectName("ghost")
            rm.setToolTip("移除附件")
            rm.clicked.connect(
                lambda _=False, item=a: self._remove_attachment(item))
            h.addWidget(rm)
            self.attach_box.addWidget(row)

    def _remove_attachment(self, attachment: dict):
        # 本次新加、还没保存的附件：直接从暂存列表撤掉
        src = attachment.get("added")
        if src is not None:
            try:
                self._added_attachments.remove(src)
            except ValueError:
                pass
            if src.get("staged"):
                self._delete_staged_file(src.get("path", ""))
            self._refresh_attach()
            self._update_dirty()
            return
        if attachment.get("exists"):
            answer = QMessageBox.question(
                self, "移除附件",
                (f"确定移除附件「{attachment['name']}」吗？\n\n"
                 "只会从任务中移除记录，不会删除原文件。\n"
                 "点「保存退出」后生效；「取消编辑」可撤销。"))
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._pending_removed_attachments.add(attachment["id"])
        self._refresh_attach()
        self._update_dirty()

    def _open_path(self, path):
        if not path or not os.path.exists(path):
            QMessageBox.warning(self, "提示", "文件不存在或路径已失效")
            return
        # 图片用内置预览窗口打开，其他文件用系统默认程序
        if path.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")):
            self._show_image_preview(path)
            return
        try:
            os.startfile(path)  # noqa: Windows 专用
        except Exception as e:
            QMessageBox.warning(self, "打开失败", str(e))

    def _show_image_preview(self, path: str):
        """内置图片预览窗口。"""
        pix = QPixmap(path)
        if pix.isNull():
            QMessageBox.warning(self, "提示", "无法加载图片")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("图片预览")
        dlg.setModal(True)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(8, 8, 8, 8)
        # 缩放到合理尺寸（最大 800x600）
        scaled = pix.scaled(800, 600, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        lbl = QLabel()
        lbl.setPixmap(scaled)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(lbl)
        info = QLabel(f"{os.path.basename(path)}  {pix.width()}×{pix.height()}")
        info.setObjectName("hint")
        info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(info)
        dlg.exec()

    # ---- 添加附件：文件 / 文件夹 / 粘贴 ----
    def _staging_dir(self) -> Path:
        d = Path(self.store.storage_dir()) / ".paste-staging"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _delete_staged_file(self, path: str):
        if not path:
            return
        self._staged_files.discard(path)
        try:
            p = Path(path)
            if p.is_file():
                p.unlink()
            stage = self._staging_dir()
            if stage.is_dir() and not any(stage.iterdir()):
                stage.rmdir()
        except OSError:
            pass

    def _cleanup_staged_files(self):
        for path in list(self._staged_files):
            try:
                p = Path(path)
                if p.is_file():
                    p.unlink()
            except OSError:
                pass
        self._staged_files.clear()
        try:
            stage = Path(self.store.storage_dir()) / ".paste-staging"
            if stage.is_dir() and not any(stage.iterdir()):
                stage.rmdir()
        except OSError:
            pass

    def _add_attachment_paths(self, paths: list[str]):
        added = False
        for path in paths:
            if not path or not os.path.exists(path):
                continue
            if os.path.isdir(path):
                kind = "folder"
                name = os.path.basename(path.rstrip("\\/"))
            else:
                kind = "image" if path.lower().endswith(
                    (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")) else "file"
                name = os.path.basename(path)
            self._added_attachments.append({
                "name": name, "path": path, "kind": kind, "staged": False,
            })
            added = True
        if added:
            self._refresh_attach()
            self._update_dirty()

    def _pick_attachments(self):
        """附件图标：弹出菜单选择文件 / 文件夹 / 粘贴图片。"""
        from widgets import RoundMenu
        menu = RoundMenu(self)
        act_file = menu.addAction(icons.icon_for("text2", "attach", 14),
                                  "选择文件 / 图片")
        act_folder = menu.addAction(icons.icon_for("text2", "folder", 14),
                                    "选择文件夹")
        act_paste = menu.addAction(icons.icon_for("text2", "image", 14),
                                   "粘贴剪贴板图片")
        btn = self.add_attach_btn
        chosen = menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))
        if chosen is act_file:
            self._pick_files()
        elif chosen is act_folder:
            self._pick_folder()
        elif chosen is act_paste and not self._paste_clipboard():
            QMessageBox.information(self, "粘贴图片",
                                    "剪贴板中没有图片或文件。")

    def _pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择文件/图片", "",
            "所有文件 (*.*);;图片 (*.png *.jpg *.jpeg *.gif *.bmp *.webp)",
        )
        self._add_attachment_paths(files)

    def _pick_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择文件夹")
        if folder:
            self._add_attachment_paths([folder])

    def _paste_clipboard(self) -> bool:
        """把剪贴板中的图片/文件附上；纯文本返回 False，不抢文本粘贴。"""
        cb = QApplication.clipboard()
        md = cb.mimeData()
        if md and md.hasUrls():
            paths = [u.toLocalFile() for u in md.urls() if u.toLocalFile()]
            if paths:
                self._add_attachment_paths(paths)
                return True
        img = cb.image()
        if img.isNull() and md and md.hasImage():
            data = md.imageData()
            if isinstance(data, QImage):
                img = data
        if img.isNull():
            return False
        stage = self._staging_dir()
        name = (f"粘贴图片-{dt.datetime.now():%Y%m%d-%H%M%S}-"
                f"{uuid.uuid4().hex[:6]}.png")
        path = stage / name
        if not img.save(str(path), "PNG"):
            QMessageBox.warning(self, "粘贴失败", "无法保存剪贴板图片。")
            return False
        self._added_attachments.append({
            "name": name, "path": str(path), "kind": "image", "staged": True,
        })
        self._staged_files.add(str(path))
        self._refresh_attach()
        self._update_dirty()
        return True

    # ---- 文件拖放 ----
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls()]
        self._add_attachment_paths(paths)
        event.acceptProposedAction()

    # ------------------------------------------------------------- events
    def eventFilter(self, obj, event):
        """对话框存活期间：非文本焦点下 Ctrl+V 粘贴附件，Ctrl+S 保存退出。"""
        if event.type() in (QEvent.Type.DragEnter, QEvent.Type.DragMove,
                            QEvent.Type.Drop):
            # 拖拽落在弹窗的任意子控件上（标题、备注、空白区）都当作添加附件
            if isinstance(obj, QWidget) and obj.window() is self:
                md = event.mimeData()
                if md is not None and md.hasUrls():
                    if event.type() == QEvent.Type.Drop:
                        paths = [u.toLocalFile() for u in md.urls()
                                 if u.toLocalFile()]
                        self._add_attachment_paths(paths)
                    event.acceptProposedAction()
                    return True
            return super().eventFilter(obj, event)
        if event.type() == QEvent.Type.KeyPress:
            fw = QApplication.focusWidget()
            if fw is None or not (fw is self or self.isAncestorOf(fw)):
                return super().eventFilter(obj, event)
            mods = event.modifiers()
            ctrl = mods & (Qt.KeyboardModifier.ControlModifier
                           | Qt.KeyboardModifier.MetaModifier)
            if event.key() == Qt.Key.Key_V and ctrl:
                w = fw
                while w is not None:
                    if isinstance(w, (QLineEdit, QPlainTextEdit, QTextEdit)):
                        return super().eventFilter(obj, event)
                    w = w.parentWidget()
                if self._paste_clipboard():
                    event.accept()
                    return True
            elif event.key() == Qt.Key.Key_S and ctrl:
                self._save_detail()
                event.accept()
                return True
        return super().eventFilter(obj, event)

    def done(self, result):
        self._detach_app_filter()
        self._cleanup_staged_files()
        super().done(result)

    def _detach_app_filter(self):
        app = QApplication.instance()
        if app and self._app is not None:
            app.removeEventFilter(self)
            self._app = None

    # ------------------------------------------------ 字段按钮行（单页编辑）
    STRIP_KEYS = ("plan", "remind", "repeat", "created", "done")

    def _strip_box(self, key: str):
        return getattr(self, key + "_box")

    def _strip_btn_of(self, key: str):
        return getattr(self, key + "_btn")

    def _open_field(self, key: str):
        """点按钮展开该字段的编辑区；再点同一个收起；点别的切换过去。"""
        self._open_key = None if self._open_key == key else key
        self._apply_open_state()

    def _apply_open_state(self):
        """一次只展开一个编辑面板；完成面板仅在完成时间可修正时可展开。"""
        key = self._open_key
        if key == "done" and not self._done_time_active:
            key = self._open_key = None
        for k in self.STRIP_KEYS:
            box = self._strip_box(k)
            if box is None:
                continue
            if not box.isWidgetType():
                continue
            box.setVisible(k == key and (k != "done" or self._done_time_active))
            btn = self._strip_btn_of(k)
            btn.blockSignals(True)
            btn.setChecked(k == key)
            btn.blockSignals(False)
        if hasattr(self, "time_hint"):
            self.time_hint.setVisible(key in ("created", "done"))
        if key and self._scroll is not None:
            box = self._strip_box(key)
            QTimer.singleShot(0, lambda: self._scroll.ensureWidgetVisible(box, 0, 12))

    def _strip_font(self) -> QFont:
        f = QFont(self.font())
        px = f.pixelSize()
        if px <= 0:
            px = int(round(f.pointSizeF() * 96 / 72))
        f.setPixelSize(max(10, px - 2))
        f.setWeight(QFont.Weight.DemiBold)
        return f

    def _strip_values(self) -> dict:
        start_on = self.start_check.isChecked()
        start = (f"{self.start_date.date().toString('M-d')} "
                 f"{self.start_time.time().toString('HH:mm')}") if start_on else ""
        due_on = self.due_check.isChecked()
        end = (f"{self.due_date.date().toString('M-d')} "
               f"{self.due_time.time().toString('HH:mm')}") if due_on else ""
        # 开始/结束合成一句文字描述；两项都没设时不再显示两枚「未计划」
        if start_on and due_on:
            plan = f"{start}→{end}"
        elif start_on:
            plan = f"开始 {start} · 结束未设置"
        elif due_on:
            plan = f"开始未设置 · 结束 {end}"
        else:
            plan = "未设置计划时间"
        shorten = {"准时提醒": "准时", "提前 5 分钟": "提前5分",
                   "提前 15 分钟": "提前15分", "提前 30 分钟": "提前30分",
                   "提前 1 小时": "提前1小时"}
        remind = shorten.get(self.remind.currentText(),
                             self.remind.currentText())
        created = (f"{self.created_date.date().toString('M-d')} "
                   f"{self.created_time.time().toString('HH:mm')}")
        done = (f"{self.done_date.date().toString('M-d')} "
                f"{self.done_time.time().toString('HH:mm')}")
        return {"plan": plan, "remind": remind,
                "repeat": self.recurring.currentText(),
                "created": created, "done": done}

    def _sync_strip(self):
        """按钮上显示当前值；窗口太窄先退成字段名，再退成纯图标。"""
        if not hasattr(self, "plan_btn"):
            return
        vals = self._strip_values()
        fm = QFontMetrics(self._strip_font())
        names = {"plan": "计划", "remind": "提醒", "repeat": "循环",
                 "created": "创建", "done": "完成"}

        def shown(k):
            return k != "done" or not self.done_btn.isHidden()

        width_of = {}
        for mode in (2, 1, 0):
            total = 0
            for k in self.STRIP_KEYS:
                s = vals[k] if mode == 2 else (names[k] if mode == 1 else "")
                w = 15 + (6 + fm.horizontalAdvance(s) if s else 0) + 16
                width_of[k] = (w, s)
                if shown(k):
                    total += w
            n = sum(1 for k in self.STRIP_KEYS if shown(k))
            total += max(0, n - 1) * 6
            if total <= max(0, self.width() - 36):
                break
        for k in self.STRIP_KEYS:
            w, s = width_of[k]
            btn = self._strip_btn_of(k)
            btn.setText(s)
            btn.setFixedWidth(30 if not s else w)
            tip = btn.property("baseTip") or ""
            btn.setToolTip(f"{tip}\n当前：{vals[k]}" if tip else vals[k])

    def _strip_changed(self):
        self._update_dirty()
        self._sync_strip()

    def _on_toggle(self, checked):
        # 只改详情内存状态，保存时才写库，取消编辑可完整回退
        self._sync_done_box()
        self._update_dirty()
        self._refresh_timeline()

    def _sync_done_box(self):
        """完成时间只在「原本已完成且当前仍勾选」时可修正；按钮也只在这种任务上出现。"""
        is_done = bool(self.task and self.task.get("status") == 1)
        # 老数据可能缺少 completed_at：这种任务不显示完成时间行，
        # 避免把回填的默认时间当成修改写回去。
        active = bool(self.check.isChecked() and is_done
                      and self._orig_completed)
        self._done_time_active = active
        self.done_btn.setVisible(active)
        if active:
            self.time_hint.setText(
                "只修正归档时间；改完历史视图按新时间重新归日")
        elif self.check.isChecked():
            self.time_hint.setText(
                "新完成的任务按保存时刻记录完成时间；保存后可再回来修改")
        else:
            self.time_hint.setText(
                "取消完成后完成时间会清除；再次勾选并保存即可恢复为已完成")
        self._apply_open_state()
        self._sync_strip()

    def _on_title_changed(self):
        self._update_dirty()

    def _on_note_changed(self):
        # 字数统计即时更新；是否保存由底部按钮决定
        text = self.note.toPlainText()
        self.note_count.setText(f"{len(text)} 字")
        self._update_dirty()

    def _on_due_toggle(self, checked: bool):
        # 日期/时间控件始终可用：勾选框已隐藏，checked 只是「有没有计划」的
        # 内部状态位（编辑日期自动置真、清除计划置假）。
        self._update_dirty()
        self._sync_strip()
        btn = getattr(self, "clear_plan_btn", None)
        if btn is not None:
            btn.setEnabled(checked)

    def _on_start_toggle(self, checked: bool):
        # 同计划完成：开始时间也以隐藏状态位记录「有没有计划开始」，改日期即启用。
        self._update_dirty()
        self._sync_strip()
        btn = getattr(self, "clear_start_btn", None)
        if btn is not None:
            btn.setEnabled(checked)

    def _on_due_edited(self, *_a):
        """改了计划日期/时间 = 启用计划，不用再先点「设置计划完成时间」。"""
        if not self.due_check.isChecked():
            self.due_check.setChecked(True)
        else:
            self._strip_changed()

    def _on_start_edited(self, *_a):
        """改了计划开始日期/时间 = 启用计划开始。"""
        if not self.start_check.isChecked():
            self.start_check.setChecked(True)
        else:
            self._strip_changed()

    def _open_plan_time_picker(self, which: str, date: QDate):
        """详情页：日历选好任一日期后，自动弹出半小时间隔的时间选择。

        延时到日历自身关闭后再弹，避免两个 Qt::Popup 争夺抓取。时间输入框
        本身保留，选完仍可继续输入精确到分钟的数值。
        """
        time_edit = {
            "start": self.start_time, "due": self.due_time,
            "created": self.created_time, "done": self.done_time,
        }.get(which, self.due_time)
        self._open_time_picker(time_edit, date)

    def _open_time_picker(self, time_edit, date: QDate):
        """日历关闭后下一轮事件循环再弹时段，避免两个 Popup 抢鼠标抓取。"""

        def show_it():
            try:
                time_edit.open_time_popup(
                    date, note="每 30 分钟一档 · 右侧时间框可输入精确分钟")
            except RuntimeError:
                pass  # 详情窗口已先关闭，控件随之销毁

        QTimer.singleShot(0, show_it)

    def _clear_start(self):
        """一键取消计划开始时间，不影响计划完成与提醒。"""
        if self.start_check.isChecked():
            self.start_check.setChecked(False)
        else:
            self._update_dirty()
            self._sync_strip()

    def _clear_plan(self):
        """一键取消计划：内部状态位翻假，提醒因失去锚点自动清除（保存时）。"""
        if self.due_check.isChecked():
            self.due_check.setChecked(False)   # toggled → _on_due_toggle
        else:
            self._update_dirty()
            self._sync_strip()

    def _on_recurring_change(self, text: str):
        show = (text == "每周")
        self.weekdays_label.setVisible(show)
        for cb in self.weekday_checks:
            cb.setVisible(show)
        recur = {"每日": "daily", "每周": "weekly", "每月": "monthly"}.get(text)
        if recur:
            # 循环必须锚定计划完成日期：自动勾选并提示锚点语义
            if not self.due_check.isChecked():
                self.due_check.setChecked(True)
            self.due_hint.setVisible(True)
        else:
            self.due_hint.setVisible(False)
        self._update_dirty()
        self._sync_strip()

    # -------------------------------------------------- 单字段恢复原值
    def _reset_field(self, key: str):
        """只把这一个字段退回打开详情/上次保存时的值，其他修改不动。

        动过的时间常会被校验拒掉（"不能晚于现在"），以前没有反悔入口，
        只能「取消编辑」全部推倒——这里给每个面板一枚「恢复原值」。
        """
        st = self._saved_state
        widgets = [self.start_check, self.start_date, self.start_time,
                   self.due_check, self.due_date, self.due_time, self.remind,
                   self.recurring, self.created_date, self.created_time,
                   self.done_date, self.done_time, *self.weekday_checks]
        for w in widgets:
            w.blockSignals(True)
        try:
            if key in ("plan", "start"):
                # 计划面板同时含开始/结束：恢复原值把两端一起退回保存态
                start_on = bool(st.get("start_date"))
                self.start_check.setChecked(start_on)
                if start_on:
                    qs = QDate.fromString(st["start_date"], "yyyy-MM-dd")
                    self.start_date.setDate(
                        qs if qs.isValid() else QDate.currentDate())
                    ts = QTime.fromString(st.get("start_time", ""), "HH:mm")
                    self.start_time.setTime(ts if ts.isValid() else QTime(9, 0))
                else:
                    self.start_date.setDate(QDate.currentDate())
                    self.start_time.setTime(QTime(9, 0))
                due_on = bool(st.get("due_date"))
                self.due_check.setChecked(due_on)
                if due_on:
                    qd = QDate.fromString(st["due_date"], "yyyy-MM-dd")
                    if qd.isValid():
                        today_qd = QDate.currentDate()
                        # 逾期任务的旧计划日早于下限：先放宽再回填（同回填逻辑）
                        self.due_date.setMinimumDate(
                            qd if qd < today_qd else today_qd)
                        self.due_date.setDate(qd)
                        t = QTime.fromString(st.get("due_time", ""), "HH:mm")
                        self.due_time.setTime(
                            t if t.isValid() else QTime(18, 0))
                else:
                    self.due_date.setMinimumDate(QDate.currentDate())
                    self.due_date.setDate(QDate.currentDate())
                    self.due_time.setTime(QTime(18, 0))
            elif key == "remind":
                self.remind.setCurrentIndex(int(st.get("remind_idx", 0)))
            elif key == "repeat":
                self.recurring.setCurrentText({
                    "": "不循环", "daily": "每日", "weekly": "每周",
                    "monthly": "每月",
                }.get(st.get("recurring", ""), "不循环"))
                days_txt = st.get("recurring_days", "")
                if days_txt:
                    days = {int(x) for x in days_txt.split(",")
                            if x.strip().isdigit()}
                    for cb in self.weekday_checks:
                        cb.setChecked(cb.property("weekday") in days)
                else:
                    for i, cb in enumerate(self.weekday_checks):
                        cb.setChecked(i < 5)
            elif key == "created":
                if st.get("created_at"):
                    TaskDialog._set_time_edits(self.created_date,
                                               self.created_time,
                                               st["created_at"])
            elif key == "done":
                val = st.get("completed_at") or self._orig_completed
                if val:
                    TaskDialog._set_time_edits(self.done_date,
                                               self.done_time, val)
        finally:
            for w in widgets:
                w.blockSignals(False)
        if key in ("plan", "start"):
            self._on_start_toggle(self.start_check.isChecked())
            self._on_due_toggle(self.due_check.isChecked())
        elif key == "repeat":
            self._on_recurring_change(self.recurring.currentText())
        else:
            self._update_dirty()
            self._sync_strip()

    # -------------------------------------------------------------- saving
    def _save_detail(self, close: bool = True) -> bool:
        """保存详情 + 更多详情里的全部字段、完成状态与附件变更。"""
        title = self.title_input.text().strip()
        if not title:
            QMessageBox.warning(self, "提示", "请输入任务标题")
            self.title_input.setFocus()
            return False
        latest = self.store.get_task(self.task_id)
        if latest is None:
            self._closing_ok = True
            self.close()
            return False

        note = self.note.toPlainText().strip()
        done = self.check.isChecked()
        was_done = latest.get("status") == 1

        # 计划开始时间（未启用则留空）
        if self.start_check.isChecked():
            start_date = self.start_date.date().toString("yyyy-MM-dd")
            start_time = self.start_time.time().toString("HH:mm")
        else:
            start_date = ""
            start_time = ""
        # 计划完成时间（未勾选则留空）
        if self.due_check.isChecked():
            due_date = self.due_date.date().toString("yyyy-MM-dd")
            due_time = self.due_time.time().toString("HH:mm")
        else:
            due_date = ""
            due_time = ""
        if _plan_window_invalid(start_date, start_time, due_date, due_time):
            QMessageBox.warning(
                self, "时间不对",
                "计划开始时间不能晚于计划完成时间。\n"
                "点「计划」编辑区里的「恢复原值」可把开始/结束一起退回保存态。")
            return False
        # 提醒时间
        remind_idx = self.remind.currentIndex()
        remind_at = ""
        if remind_idx > 0 and due_date:
            try:
                d = dt.date.fromisoformat(due_date)
                t = dt.time.fromisoformat(due_time)
                base = dt.datetime.combine(d, t)
                delta = {0: 0, 1: 0, 2: 5, 3: 15, 4: 30, 5: 60}[remind_idx]
                remind_at = (base - dt.timedelta(minutes=delta)).strftime(
                    "%Y-%m-%d %H:%M:%S")
            except Exception:
                pass
        recurring = {"不循环": "", "每日": "daily", "每周": "weekly",
                     "每月": "monthly"}[self.recurring.currentText()]
        recurring_days = ""
        if recurring == "weekly":
            recurring_days = ",".join(
                str(cb.property("weekday")) for cb in self.weekday_checks
                if cb.isChecked())

        # 时间记录：创建时间总能改；已完成任务的完成时间也能改。
        # 只校验"被改过"的时间，和原编辑弹窗保持一致。
        created_at = TaskDialog._compose_dt(
            self, self.created_date, self.created_time, self._orig_created)
        created_touched = created_at != self._orig_created
        now_s = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if created_touched and created_at > now_s:
            QMessageBox.warning(
                self, "时间不对",
                "创建时间不能晚于现在。\n"
                "点「创建」编辑区里的「恢复原值」可只撤销这一项。")
            return False

        fields = dict(
            title=title,
            note=note,
            note_html=note_html_payload(self.note),
            start_date=start_date,
            start_time=start_time,
            due_date=due_date,
            due_time=due_time,
            remind_at=remind_at,
            recurring=recurring,
            recurring_days=recurring_days,
            created_at=created_at,
        )
        if was_done and done:
            completed_at = TaskDialog._compose_dt(
                self, self.done_date, self.done_time, self._orig_completed)
            if completed_at != self._orig_completed or created_touched:
                if completed_at > now_s:
                    QMessageBox.warning(
                        self, "时间不对",
                        "完成时间不能晚于现在。\n"
                        "点「完成」编辑区里的「恢复原值」可只撤销这一项。")
                    return False
                if completed_at < created_at:
                    QMessageBox.warning(
                        self, "时间不对",
                        "完成时间不能早于创建时间。\n"
                        "「恢复原值」可只撤销其中一项，不必全部重填。")
                    return False
            fields["completed_at"] = completed_at

        # 1) 字段更新；2) 完成状态切换（保留撤销记录并生成下一期循环）；
        # 3) 附件先删后加。顺序保证循环下一期读到的是新计划日期。
        self.store.update_task(self.task_id, **fields)
        if was_done != done:
            self.store.mark_done(self.task_id, done)
            if done:
                self.store.spawn_next_recurring(self.task_id)

        for attachment_id in sorted(self._pending_removed_attachments):
            self.store.delete_attachment(attachment_id)
        for item in self._added_attachments:
            try:
                info = self.store.import_attachment_file(
                    self.task_id, item["path"], item["kind"])
                self.store.add_attachment(
                    self.task_id, info["name"], info["path"], info["kind"],
                    info["size"], info.get("content_hash", ""))
            except Exception:
                try:
                    self.store.add_attachment(
                        self.task_id, item["name"], item["path"],
                        item["kind"], "")
                except Exception:
                    _log_dialog_attach_failure()

        self._pending_removed_attachments.clear()
        self._added_attachments.clear()
        self._cleanup_staged_files()

        task = self.store.get_task(self.task_id)
        if task is not None:
            self.updated.emit(task)
        if close:
            self._mark_clean()
            self._closing_ok = True
            self.accept()
            return True
        self._refresh()
        self._mark_clean()
        return True

    # --------------------------------------------------------- close/cancel
    def _cancel_edit(self):
        """丢弃本次全部未保存修改（字段 + 附件）并关闭。"""
        self._discard_pending()
        self._closing_ok = True
        self.reject()

    def _ask_unsaved(self, save_label: str, discard_label: str) -> str:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("未保存的修改")
        box.setText("详情里有尚未保存的修改。")
        save = box.addButton(save_label, QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton(discard_label, QMessageBox.ButtonRole.DestructiveRole)
        back = box.addButton("返回", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save)
        box.setEscapeButton(back)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save:
            return "save"
        if clicked is discard:
            return "discard"
        return "cancel"

    def _request_close(self):
        if not self._is_dirty():
            self._cancel_edit()
            return
        choice = self._ask_unsaved("保存退出", "取消编辑")
        if choice == "save":
            self._save_detail()
        elif choice == "discard":
            self._cancel_edit()

    def reject(self):
        """Esc / 窗口管理器关闭都先走未保存询问，避免悄悄丢修改。"""
        if getattr(self, "_closing_ok", False):
            super().reject()
            return
        if self._is_dirty():
            self._request_close()
            return
        self._closing_ok = True
        super().reject()

    def closeEvent(self, event):
        if self._closing_ok or not self._is_dirty():
            # 干净关闭（点右上角 X）不走 done()，这里同样摘掉事件过滤器并清理暂存
            self._detach_app_filter()
            self._cleanup_staged_files()
            event.accept()
            return
        event.ignore()
        self._request_close()

    def keyPressEvent(self, event):
        if (event.key() == Qt.Key.Key_S
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self._save_detail()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self._request_close()
            event.accept()
            return
        super().keyPressEvent(event)

    def _delete(self):
        r = QMessageBox.question(self, "删除任务", "确定删除该任务吗？")
        if r == QMessageBox.StandardButton.Yes:
            self._cleanup_staged_files()
            self.store.delete_task(self.task_id)
            self.updated.emit({"id": self.task_id, "deleted": True})
            self._closing_ok = True
            self.accept()


def _log_dialog_attach_failure():
    """附件导入全部失败时留个底，不打断保存流程。"""
    try:
        import logging
        logging.getLogger(__name__).warning("保存附件失败", exc_info=True)
    except Exception:
        pass


class _RoundedPreview(QLabel):
    """图片悬停预览：透明顶层 + 自绘 8px 抗锯齿圆角，不再用二值 mask。"""

    RAD = 8

    def __init__(self, pixmap: QPixmap, parent=None):
        super().__init__(parent)
        self._pix = pixmap
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.ToolTip
            | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(pixmap.width() + 16, pixmap.height() + 16)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, float(self.RAD), float(self.RAD))
        p.fillPath(path, QColor("#11141d"))
        p.setClipPath(path)
        p.drawPixmap(8, 8, self._pix)
        p.setClipping(False)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 51), 1.0))
        p.drawPath(path)
        p.end()


class _ImageLabel(QLabel):
    """图片附件标签：鼠标悬停时在旁边显示预览窗口。"""

    def __init__(self, text: str, path: str, parent=None):
        super().__init__(text, parent)
        self._path = path
        self._preview = None
        self.setMouseTracking(True)

    def enterEvent(self, event):
        self._show_preview()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hide_preview()
        super().leaveEvent(event)

    def _show_preview(self):
        if self._preview or not os.path.exists(self._path):
            return
        pix = QPixmap(self._path)
        if pix.isNull():
            return
        # 缩放预览到最大 360 宽 / 260 高
        scaled = pix.scaled(360, 260, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        self._preview = _RoundedPreview(scaled)
        # 定位在鼠标下方
        from PySide6.QtGui import QCursor
        pos = QCursor.pos()
        self._preview.move(pos.x() + 16, pos.y() + 16)
        self._preview.show()

    def _hide_preview(self):
        if self._preview:
            self._preview.close()
            self._preview.deleteLater()
            self._preview = None
