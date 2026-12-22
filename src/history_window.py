"""TodoDesk 历史任务窗口 —— 独立窗口承载周视图 / 月视图 / 当天详情。

- 周视图：点击任务打开详情
- 月视图：点击日期切换到「当天详情」（待办/逾期/已完成）
- 可切换周月显示
"""

from __future__ import annotations

import datetime as dt

from PySide6.QtCore import Qt, QEvent, QRect, QTimer
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QMainWindow, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
    QVBoxLayout, QWidget,
)

import icons
import motion
from db import Store
from widgets import ElidedLabel, TaskRow, SectionTitle, EmptyHint
from dialogs import TaskDetailDialog

from history_model import _days_in_month, _parse_date, history_start_date
from history_widgets import (
    MonthPickerPopup, WeekPickerPopup, _ClickableLabel, _MonthCell, _WeekBoard,
)
from window_fx import clear_topmost, summon_window


class HistoryWindow(QMainWindow):
    """历史任务窗口。"""

    # 周视图头部（月份徽章 + 周胶囊 + 翻周导航 + 刷新/置顶）在最小宽度下不重叠
    MIN_W = 480
    MIN_H = 480
    # 桌面小组件：更紧凑的默认宽度与最小宽度；高度随本周任务行数自适应。
    WIDGET_MIN_W = 580
    WIDGET_DEFAULT_W = 860
    WIDGET_MIN_H = 150
    WIDGET_MARGIN = 24

    def __init__(self, store: Store, settings: dict, parent=None):
        super().__init__(parent)
        self.store = store
        self.settings = settings
        self.setWindowTitle("历史待办")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(self.MIN_W, self.MIN_H)

        self._drag_pos = None
        self._resize_edge = None
        self._week_offset = 0
        self._month_cursor = dt.date.today().replace(day=1)
        self._month_selected = dt.date.today()
        self._month_wide = False
        self._day_back_to = "month"
        self._pin_on = False
        self._widget_mode = False
        self._widget_summoned = False
        self._geom_save_timer = QTimer(self)
        self._geom_save_timer.setSingleShot(True)
        self._geom_save_timer.setInterval(500)
        self._geom_save_timer.timeout.connect(self._save_geometry)

        self._build_ui()
        self._week_popup = WeekPickerPopup(self.store, self)
        self._week_popup.picked.connect(self._jump_to_week)
        self._month_popup = MonthPickerPopup(self.store, self)
        self._month_popup.picked.connect(self._jump_to_month)
        self._apply_pin(initial=True)   # 先决定普通窗口 / 桌面小组件形态
        self._restore_geometry()        # 普通窗口或小组件各自恢复自己的位置
        self._sync_week_legend()   # 恢复出的是窄窗时，图例先别露出来被裁断
        self.refresh_week()
        # 月视图的 42 个日期格（约 300 个控件、约 230ms）不阻塞打开：
        # 先让用户看到周视图，再用空闲时间预热。
        if not self._widget_mode:
            QTimer.singleShot(120, self._prewarm_month)
        # 应用级事件过滤器（捕获子控件上的鼠标事件）
        QApplication.instance().installEventFilter(self)

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        central = QWidget()
        central.setMouseTracking(True)
        # 只让离窗口边 1px 的 body 画圆角卡片；中央容器如果也叫 root，
        # 小组件 16px 圆角外还会叠出一圈 20px 的底/描边，像多了一个圆角矩形。
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)

        body = QFrame()
        body.setObjectName("root")
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(14, 10, 14, 12)
        body_lay.setSpacing(8)
        outer.addWidget(body)
        self._body_frame = body
        self._body_lay = body_lay

        # 标题栏：标题 + 周月切换 + 关闭。整个装进容器，钉桌面时一起收起，
        # 让周视图只留下小组件自身的紧凑头部。
        self._app_bar = QWidget()
        bar = QHBoxLayout(self._app_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        badge = QLabel()
        badge.setPixmap(icons.app_pixmap(18))
        badge.setToolTip("今日待办")
        bar.addWidget(badge)
        title = QLabel("历史待办")
        title.setStyleSheet("font-weight:700;font-size:14px;")
        bar.addWidget(title)
        bar.addStretch(1)

        self.week_btn = motion.FxButton("周视图")
        self.week_btn.setObjectName("viewBtn")
        self.week_btn.setCheckable(True)
        self.week_btn.setChecked(True)
        self.week_btn.bind_icon("today", "text2", 14)
        self.week_btn.clicked.connect(lambda: self._switch_mode("week"))
        bar.addWidget(self.week_btn)

        self.month_btn = motion.FxButton("月视图")
        self.month_btn.setObjectName("viewBtn")
        self.month_btn.setCheckable(True)
        self.month_btn.bind_icon("calendar", "text2", 14)
        self.month_btn.clicked.connect(lambda: self._switch_mode("month"))
        bar.addWidget(self.month_btn)

        self.back_btn = motion.FxButton("返回")
        self.back_btn.setObjectName("iconBtn")
        self.back_btn.bind_icon("arrow_left", "text2", 13)
        self.back_btn.clicked.connect(lambda: self._switch_mode("week"))
        self.back_btn.setVisible(False)  # 默认周视图不显示
        bar.addWidget(self.back_btn)

        self._close_btn = motion.FxButton()
        self._close_btn.setObjectName("iconBtn")
        self._close_btn.setFixedSize(30, 26)
        self._close_btn.bind_icon("close", "text2", 15)
        self._close_btn.setToolTip("关闭")
        self._close_btn.clicked.connect(self.close)
        bar.addWidget(self._close_btn)
        body_lay.addWidget(self._app_bar)

        sep = QFrame()
        sep.setObjectName("headerSep")
        sep.setFixedHeight(1)
        body_lay.addWidget(sep)
        self._header_sep = sep

        # 视图栈
        self.stack = QStackedWidget()
        body_lay.addWidget(self.stack, 1)

        # 只立即构建周视图；月视图与当天详情改为首次切换时再建。
        # 月视图含 42 个日期格 × 7 个子控件（约 300 个控件），
        # 打开历史时全部创建会白等 200ms 以上。
        self.stack.addWidget(self._build_week_page())   # 0
        self._month_page = None
        self._day_page = None
        self.stack.addWidget(QWidget())                 # 1 占位
        self.stack.addWidget(QWidget())                 # 2 占位

    def _prewarm_month(self):
        """空闲预热月视图，避免用户第一次点「月视图」时等待。"""
        try:
            if self._month_page is None:
                self._ensure_month_page()
        except Exception:
            pass

    def _ensure_month_page(self):
        """按需创建月视图页，并替换占位控件。"""
        if self._month_page is None:
            self._month_page = self._build_month_page()
            self.stack.removeWidget(self.stack.widget(1))
            self.stack.insertWidget(1, self._month_page)
        return self._month_page

    def _ensure_day_page(self):
        """按需创建当天详情页。"""
        if self._day_page is None:
            self._day_page = self._build_day_page()
            self.stack.removeWidget(self.stack.widget(2))
            self.stack.insertWidget(2, self._day_page)
        return self._day_page

    # ------------------------------------------------------------- week
    def _build_week_page(self):
        page = QWidget()
        self._week_page = page
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(6)

        # 头部：月份徽章 + 周信息 + 翻周导航。单独成容器，小组件模式可以
        # 只拖这一条（不会误拖任务条），普通窗口仍保留整窗标题栏拖动。
        self._week_head = QWidget()
        head = QHBoxLayout(self._week_head)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self._widget_grip = QLabel("⋮⋮")
        self._widget_grip.setObjectName("widgetGrip")
        self._widget_grip.setToolTip("拖动桌面小组件")
        self._widget_grip.setCursor(Qt.CursorShape.OpenHandCursor)
        self._widget_grip.setVisible(False)
        head.addWidget(self._widget_grip)
        self.month_badge = QLabel()
        self.month_badge.setObjectName("weekBadge")
        self.month_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.addWidget(self.month_badge)
        self.week_lbl = QPushButton()
        self.week_lbl.setObjectName("weekPill")
        self.week_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.week_lbl.setToolTip("点击选择要跳转的周")
        self.week_lbl.clicked.connect(self._open_week_picker)
        head.addWidget(self.week_lbl)
        head.addStretch(1)
        prev = motion.FxButton("‹")
        prev.setObjectName("iconBtn")
        prev.clicked.connect(lambda: self._week_shift(-1))
        next_ = motion.FxButton("›")
        next_.setObjectName("iconBtn")
        next_.clicked.connect(lambda: self._week_shift(1))
        today_btn = motion.FxButton("今天")
        today_btn.setObjectName("ghost")
        today_btn.clicked.connect(self._week_today)
        head.addWidget(prev)
        head.addWidget(today_btn)
        head.addWidget(next_)

        self.refresh_btn = motion.FxButton()
        self.refresh_btn.setObjectName("iconBtn")
        self.refresh_btn.setFixedSize(30, 26)
        self.refresh_btn.bind_icon("refresh", "text2", 15)
        self.refresh_btn.setToolTip("刷新历史数据（F5）")
        self.refresh_btn.clicked.connect(self._on_refresh_clicked)
        head.addWidget(self.refresh_btn)

        self.pin_btn = motion.FxButton()
        self.pin_btn.setObjectName("iconBtn")
        self.pin_btn.setFixedSize(30, 26)
        self.pin_btn.setCheckable(True)
        self.pin_btn.bind_icon("pin", "text2", 15)
        self.pin_btn.setToolTip("钉在桌面：固定到桌面层，会被正常使用中的窗口盖住")
        self.pin_btn.clicked.connect(self._toggle_pin)
        head.addWidget(self.pin_btn)

        # 小组件专属的「收起」：只隐藏窗口，不解除钉桌面；图钉仍用来恢复
        # 完整历史窗口。普通窗口用标题栏里原来的关闭按钮。
        self.widget_close_btn = motion.FxButton()
        self.widget_close_btn.setObjectName("iconBtn")
        self.widget_close_btn.setFixedSize(28, 26)
        self.widget_close_btn.bind_icon("close", "text2", 14)
        self.widget_close_btn.setToolTip("收起桌面小组件（保持钉在桌面）")
        self.widget_close_btn.clicked.connect(self.close)
        self.widget_close_btn.setVisible(False)
        head.addWidget(self.widget_close_btn)
        lay.addWidget(self._week_head)

        # 周视图主体：单个自绘板（日期表头 + 甘特式连续任务条）
        # 列宽按胶囊内容自适应，内容超宽时横向滚动
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.viewport().setAutoFillBackground(False)
        self.week_board = _WeekBoard(self.settings)
        self.week_board.setAutoFillBackground(False)
        self.week_board.clicked.connect(self._open_detail)
        self.week_board.detail_clicked.connect(self._open_detail)
        self.week_board.day_clicked.connect(
            lambda iso: self._show_day(iso, back_to="week"))
        scroll.setWidget(self.week_board)
        lay.addWidget(scroll, 1)

        # 图例四条在窄窗口放不下会被截断：收进容器，窗口够宽才显示。
        self.week_legend = QWidget()
        legend = QHBoxLayout(self.week_legend)
        legend.setContentsMargins(0, 0, 0, 0)
        for color, text in [("#3b82f6", "彩色条 = 任务跨度"),
                            ("#ef4444", "红环 = 逾期未完成"),
                            ("#66bb6a", "淡色 + ✓ = 已完成"),
                            ("#9aa1b8", "… = 延续到本周外")]:
            dot = QLabel("●")
            dot.setStyleSheet(f"color:{color};font-size:8px;")
            txt = QLabel(text)
            txt.setObjectName("legendText")
            legend.addWidget(dot)
            legend.addWidget(txt)
            legend.addSpacing(18)
        legend.addStretch(1)
        lay.addWidget(self.week_legend)
        return page

    # ------------------------------------------------------------- month
    def _build_month_page(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(6)

        head = QHBoxLayout()
        self.month_lbl = QPushButton()
        self.month_lbl.setObjectName("monthPickerBtn")
        self.month_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.month_lbl.setToolTip("点击选择月份")
        self.month_lbl.clicked.connect(self._open_month_picker)
        head.addWidget(self.month_lbl)
        head.addStretch(1)
        p = motion.FxButton("‹")
        p.setObjectName("iconBtn")
        p.clicked.connect(lambda: self._month_shift(-1))
        n = motion.FxButton("›")
        n.setObjectName("iconBtn")
        n.clicked.connect(lambda: self._month_shift(1))
        today_btn = motion.FxButton("今天")
        today_btn.setObjectName("ghost")
        today_btn.clicked.connect(self._month_today)
        head.addWidget(p)
        head.addWidget(today_btn)
        head.addWidget(n)
        lay.addLayout(head)

        # 月历 + 选中日议程放进滚动区：窗口高度不够时日期格保持可读的
        # 最低高度（能放下日期和至少一行任务），由外层滚动，而不是把标题
        # 压成一条缝。
        self.month_board = QWidget()
        self.month_board.setObjectName("monthBoard")
        body = QHBoxLayout(self.month_board)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)

        self.month_grid = QGridLayout()
        self.month_grid.setContentsMargins(0, 0, 0, 0)
        self.month_grid.setHorizontalSpacing(5)
        self.month_grid.setVerticalSpacing(5)
        for col in range(7):
            self.month_grid.setColumnStretch(col, 1)
        for row in range(1, 7):
            self.month_grid.setRowStretch(row, 1)

        # 表头和 42 个日期格只创建一次，切月时只更新内容，避免每次重建控件
        for col, d in enumerate(["一", "二", "三", "四", "五", "六", "日"]):
            lbl = QLabel(d)
            lbl.setObjectName("dayLabel")
            lbl.setProperty("weekend", col >= 5)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setFixedHeight(24)
            self.month_grid.addWidget(lbl, 0, col)
        self.month_cells = []
        for row in range(1, 7):
            for col in range(7):
                cell = self._create_month_cell()
                self.month_grid.addWidget(cell, row, col)
                self.month_cells.append(cell)

        body.addLayout(self.month_grid, 1)

        # 选中日议程：宽窗口显示在右侧；窄窗口隐藏，日历格本身仍显示任务。
        self.month_agenda = QFrame()
        self.month_agenda.setObjectName("monthAgenda")
        self.month_agenda.setFixedWidth(244)
        ag = QVBoxLayout(self.month_agenda)
        ag.setContentsMargins(12, 10, 12, 10)
        ag.setSpacing(6)
        self.agenda_title = QLabel("当天任务")
        self.agenda_title.setObjectName("monthAgendaTitle")
        self.agenda_title.setWordWrap(True)
        ag.addWidget(self.agenda_title)

        self.agenda_summary = QLabel("")
        self.agenda_summary.setObjectName("agendaSummary")
        self.agenda_summary.setWordWrap(True)
        ag.addWidget(self.agenda_summary)

        self.agenda_scroll = QScrollArea()
        self.agenda_scroll.setWidgetResizable(True)
        self.agenda_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.agenda_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.agenda_scroll.viewport().setAutoFillBackground(False)
        self.agenda_body = QWidget()
        self.agenda_lay = QVBoxLayout(self.agenda_body)
        self.agenda_lay.setContentsMargins(0, 0, 0, 0)
        self.agenda_lay.setSpacing(3)
        self.agenda_lay.addStretch(1)
        self.agenda_scroll.setWidget(self.agenda_body)
        ag.addWidget(self.agenda_scroll, 1)

        self.agenda_more = QPushButton("查看当天详情")
        self.agenda_more.setObjectName("ghost")
        self.agenda_more.clicked.connect(
            lambda: self._show_day(self._month_selected.isoformat()))
        ag.addWidget(self.agenda_more)
        body.addWidget(self.month_agenda)

        self.month_scroll = QScrollArea()
        self.month_scroll.setObjectName("monthScroll")
        self.month_scroll.setWidgetResizable(True)
        self.month_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.month_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.month_scroll.viewport().setAutoFillBackground(False)
        self.month_scroll.setWidget(self.month_board)
        lay.addWidget(self.month_scroll, 1)

        return page

    # -------------------------------------------------------------- day
    def _build_day_page(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(6)

        head = QHBoxLayout()
        self.day_back_btn = QPushButton("← 返回月视图")
        self.day_back_btn.setObjectName("ghost")
        self.day_back_btn.clicked.connect(
            lambda: self._switch_mode(self._day_back_to))
        head.addWidget(self.day_back_btn)
        self.day_lbl = QLabel()
        self.day_lbl.setStyleSheet("font-weight:700;font-size:14px;")
        head.addWidget(self.day_lbl)
        head.addStretch(1)
        lay.addLayout(head)

        self.day_summary = QLabel("")
        self.day_summary.setObjectName("agendaSummary")
        self.day_summary.setWordWrap(True)
        lay.addWidget(self.day_summary)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setAutoFillBackground(False)
        self.day_container = QWidget()
        self.day_container.setAutoFillBackground(False)
        self.day_lay = QVBoxLayout(self.day_container)
        self.day_lay.setContentsMargins(0, 0, 0, 0)
        self.day_lay.setSpacing(6)
        self.day_lay.addStretch(1)
        scroll.setWidget(self.day_container)
        lay.addWidget(scroll, 1)
        return page

    # ------------------------------------------------------------- logic
    def _switch_mode(self, mode: str):
        if mode not in ("week", "month"):
            mode = "week"
        # 桌面小组件只承载周视图；要切到月视图就退出钉住，回到普通历史窗口。
        if mode != "week" and self._widget_mode:
            try:
                self.store.set_setting("history_pin_desktop", "0")
            except Exception:
                pass
            self._apply_pin(False)
        changed = (mode == "week" and self.stack.currentIndex() != 0) or (
            mode == "month" and self.stack.currentIndex() != 1)
        self.week_btn.setChecked(mode == "week")
        self.month_btn.setChecked(mode == "month")
        self.back_btn.setVisible(mode != "week" and not self._widget_mode)
        if mode == "week":
            self.stack.setCurrentIndex(0)
            self.refresh_week()
        elif mode == "month":
            # 首次进入月视图时才创建这 42 个日期格
            self._ensure_month_page()
            # 先刷新再显示：避免 setCurrentIndex 触发 resizeEvent 导致重复重建
            self.refresh_month()
            self.stack.setCurrentIndex(1)
        if changed:
            motion.fade_in(self.stack.currentWidget(), 150)

    def _week_start(self) -> dt.date:
        today = dt.date.today() + dt.timedelta(weeks=self._week_offset)
        return today - dt.timedelta(days=today.weekday())

    def _week_shift(self, delta):
        self._week_offset += delta
        self.refresh_week()

    def _open_week_picker(self):
        """在周信息胶囊下方弹出快速周列表。"""
        start = self._week_start()
        self._week_popup.prepare(start, dt.date.today())
        self._week_popup.adjustSize()
        pos = self.week_lbl.mapToGlobal(self.week_lbl.rect().bottomLeft())
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        w, h = self._week_popup.width(), self._week_popup.height()
        x = max(avail.left(), min(pos.x(), avail.right() - w))
        y = pos.y() + 4
        if y + h > avail.bottom():
            top = self.week_lbl.mapToGlobal(self.week_lbl.rect().topLeft())
            y = max(avail.top(), top.y() - h - 4)
        self._week_popup.move(x, y)
        self._week_popup.show()
        QTimer.singleShot(0, self._week_popup.scroll_to_current)

    def _jump_to_week(self, monday: dt.date):
        today = dt.date.today()
        today_monday = today - dt.timedelta(days=today.weekday())
        self._week_offset = (monday - today_monday).days // 7
        self.refresh_week()

    def _week_today(self):
        self._week_offset = 0
        self.refresh_week()

    def _open_month_picker(self):
        """在月份按钮下方弹出快速月列表。"""
        self._month_popup.prepare(self._month_cursor, dt.date.today())
        self._month_popup.adjustSize()
        pos = self.month_lbl.mapToGlobal(self.month_lbl.rect().bottomLeft())
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        w, h = self._month_popup.width(), self._month_popup.height()
        x = max(avail.left(), min(pos.x(), avail.right() - w))
        y = pos.y() + 4
        if y + h > avail.bottom():
            top = self.month_lbl.mapToGlobal(self.month_lbl.rect().topLeft())
            y = max(avail.top(), top.y() - h - 4)
        self._month_popup.move(x, y)
        self._month_popup.show()
        QTimer.singleShot(0, self._month_popup.scroll_to_current)

    def _jump_to_month(self, first: dt.date):
        self._month_cursor = first.replace(day=1)
        self.refresh_month()

    def _month_shift(self, delta):
        y = self._month_cursor.year
        m = self._month_cursor.month + delta
        if m < 1:
            m = 12
            y -= 1
        elif m > 12:
            m = 1
            y += 1
        self._month_cursor = dt.date(y, m, 1)
        self.refresh_month()

    def _month_today(self):
        self._month_cursor = dt.date.today().replace(day=1)
        self.refresh_month()

    def refresh_week(self):
        start = self._week_start()
        week_end = start + dt.timedelta(days=6)
        today = dt.date.today()

        # 头部：月份徽章 + 「YYYY年 第N周」胶囊
        iso_y, iso_w, _ = (start + dt.timedelta(days=3)).isocalendar()
        self.month_badge.setText(f"{start.month:02d}")
        if self._widget_mode:
            today_monday = today - dt.timedelta(days=today.weekday())
            lead = "本周" if start == today_monday else f"第{iso_w}周"
            self.week_lbl.setText(
                f"{lead} · {start.month:02d}/{start.day:02d} – "
                f"{week_end.month:02d}/{week_end.day:02d}  ▾")
        else:
            self.week_lbl.setText(f"{iso_y}年 第{iso_w}周  ▾")
        self.week_lbl.setToolTip(
            f"{start.isoformat()} - {week_end.isoformat()}\n点击选择其它周")

        # 胶囊链：每个任务在其占用的每天一枚胶囊，交给自绘板渲染
        # （日期表头由自绘板绘制，列宽随胶囊内容自适应）
        self.week_board.set_data(start, today, self._week_chains(start, week_end, today))
        if self._widget_mode and self.isVisible():
            # 换周/增删任务会改变行数：小组件高度跟着内容收紧或伸展。
            self._fit_to_screen()

    def _week_chains(self, start: dt.date, week_end: dt.date,
                     today: dt.date) -> list[dict]:
        """构建周视图胶囊链。

        占用天数规则：
        - 已完成：创建日 / 截止日 / 完成日 + 完成前的处理日（跨周也能看到哪天编辑过；
          完成后的 edit 不再计入，避免改完成时间/补备注把条形拉长）
        - 循环未完成：循环日 + 处理日（未来循环期不显示，到当天才出现）
        - 非计划未完成：创建日 → 今天连续每天一枚
        - 计划任务未完成：创建日 / 计划日 / 今天 + 处理日；
          中间空白天仅连线不占胶囊；提前完成时「完成日 → 计划日」段为虚线存档箭头

        days 元素为五元组 (列号, 状态, 是否创建日, 是否计划日, 到达段样式 solid/archive)。
        """
        chains: list[dict] = []
        # 处理节点：未完成任务在周内的变更日（备注/附件/字段等）。
        # 计划/逾期链在处理日多一枚琥珀 ✎ 节点 = 当天动过但没完成
        tmap = self.store.activity_touch_days(start.isoformat(),
                                              week_end.isoformat())
        # 只取与本周相关的任务：其余任务不查询、不转换
        for t in self.store.tasks_for_week_view(
                start.isoformat(), week_end.isoformat(), today.isoformat()):
            created = _parse_date(t.get("created_at", ""))
            # 计划开始日优先：今天记下、明天才开始的活，历史条不能从创建日
            # 起画。没有计划开始的老任务仍退回创建日，行为完全不变。
            anchor = history_start_date(t, created)
            planned_start = (anchor if str(t.get("start_date") or "").strip()
                             else None)
            due = None
            if t.get("due_date"):
                try:
                    due = dt.date.fromisoformat(t["due_date"])
                except ValueError:
                    pass
            done_d = None
            if t["status"] == 1 and t.get("completed_at"):
                done_d = _parse_date(t["completed_at"])
            ts_week = {dt.date.fromisoformat(x)
                       for x in tmap.get(t["id"], ())}
            touch_set = ts_week

            if planned_start is not None:
                # ---- 计划开始日已设：历史条 = 计划开始 ↔ 结束 ----
                # 创建日完全退出条形起点的计算；处理日也只收进生命周期内，
                # 否则“今天设置/编辑一个明天才开始的任务”会把条再次拉到今天。
                if t["status"] == 1:
                    # 完成：计划区间 + 实际完成；完成在计划外也保留实际节点，
                    # 但用开始日顶替创建日。
                    points = {planned_start}
                    if due is not None and due >= planned_start:
                        points.add(due)
                    if done_d is not None and done_d >= planned_start:
                        points.add(done_d)
                    life_end = max(points)
                    touch_set = {d for d in ts_week
                                 if planned_start <= d <= life_end}
                    first, last = planned_start, life_end
                    # 整段连续，跨周/跨月翻看时中间周也能看到计划区间；
                    # 实际完成日/计划完成日仍作为特殊状态节点。
                    full_span = True
                else:
                    # 循环任务未来一期不从开始日前预告；一旦开始日到了，
                    # 和其他计划任务同样显示开始→结束（逾期则续到今日）。
                    if t.get("recurring") and planned_start > today:
                        continue
                    life_end = (max(planned_start, due, today)
                                if due is not None else max(planned_start, today))
                    touch_set = {d for d in ts_week
                                 if planned_start <= d <= life_end}
                    first, last = planned_start, life_end
                    full_span = True
            elif t.get("recurring"):
                if t["status"] == 1:
                    # 已完成保留完成前的处理日，跨周翻看时能看到“哪天动过”；
                    # 完成后的记录已在 activity_touch_days 按生命周期过滤掉。
                    key_days = sorted({done_d or anchor} | touch_set)
                    first, last = key_days[0], key_days[-1]
                    full_span = False
                else:
                    day = due or anchor
                    if day > today:
                        continue  # 未来循环期不预告，到当天才出现
                    # 循环链不回溯周期日之前的处理记录
                    touch_set = {d for d in ts_week if day <= d <= today}
                    if touch_set:
                        key_days = sorted({day} | touch_set)
                        first, last = key_days[0], key_days[-1]
                        full_span = False
                    else:
                        first = last = day
                        full_span = True
            elif due is None:
                # 无截止日：未完成时从创建日连续画到今天，直接显示“执行了几天”；
                # 已完成仍只保留创建日 + 完成日两个关键点，避免长历史铺满。
                if t["status"] == 1:
                    end = done_d or anchor
                    key_days = sorted({anchor, end} | touch_set)
                    first, last = key_days[0], key_days[-1]
                    full_span = False
                else:
                    first, last = anchor, max(today, anchor)
                    full_span = True
            else:
                # 计划任务：取关键日（去重排序）；处理日并入关键日
                if t["status"] == 1:
                    end = done_d or anchor
                    key_days = sorted({anchor, due, end} | touch_set)
                else:
                    base = ({anchor, due} if due >= today
                            else {anchor, due, today})
                    key_days = sorted(base | (touch_set - {anchor, due}))
                first, last = key_days[0], key_days[-1]
                full_span = False

            # 裁剪到本周，完全不在本周的任务跳过
            s, e = max(first, start), min(last, week_end)
            if s > e:
                continue

            days = []
            early_done = (t["status"] == 1 and due is not None
                          and done_d is not None and done_d < due)
            if full_span:
                cur = s
                while cur <= e:
                    if planned_start is not None and t["status"] == 1:
                        if done_d and cur == done_d:
                            state = "done"
                        elif due is not None and cur == due:
                            state = "due"
                        elif (due is not None and cur > due
                              and (done_d is None or cur < done_d)):
                            state = "overdue"
                        else:
                            state = "plan"
                    else:
                        state = self._capsule_state(t, cur, anchor, due, done_d)
                    # 连续条带里标出“当天处理过”的节点（未逾期时用琥珀色）
                    if (state == "plan" and cur in touch_set
                            and cur not in (anchor, today)):
                        state = "touch"
                    days.append((
                        (cur - start).days,
                        state,
                        cur == anchor,
                        bool(due and cur == due),
                        "archive" if (early_done and cur == due) else "solid",
                    ))
                    cur += dt.timedelta(days=1)
            else:
                for d in key_days:
                    if not (start <= d <= week_end):
                        continue
                    if d == anchor and d != due and not (
                            t["status"] == 1 and d == done_d):
                        state = "plan"
                    elif t["status"] == 1 and done_d and d == done_d:
                        state = "done"
                    elif d == due:
                        # 已完成任务的计划日恒为计划态（提前完成为空洞存档胶囊）
                        state = "due" if t["status"] == 1 else (
                            "overdue" if due < today else "due")
                    elif d in touch_set and not (
                            d == today and (due is None or due < today)):
                        state = "touch"  # 处理节点：当天动过但未完成
                    else:
                        state = "overdue"  # 逾期滞留端点（今天，含当天也动过）
                    seg = "archive" if (early_done and d == due) else "solid"
                    days.append((
                        (d - start).days, state,
                        d == anchor, d == due, seg,
                    ))

            if not days:
                # 关键日全在本周之外（跨整周计划任务）：无胶囊可画。
                # 空 days 会让排序/布局取 days[0] 抛 IndexError，跳过
                continue
            chains.append({
                "task": t, "days": days,
                "real_start": first, "real_end": last,
                "created": created, "start": anchor,
                "due": due, "done": done_d,
                "touches": touch_set,
            })

        # 排序：起始日早的在上（逾期链自然靠前），未完成在前，同日按截止时间
        chains.sort(key=lambda ch: (
            ch["days"][0][0], ch["task"]["status"], ch["task"].get("due_time", "")))
        return chains

    def _capsule_state(self, t: dict, day: dt.date, created: dt.date,
                       due, done_d) -> str:
        """单日胶囊状态：plan 当日/计划内，due 计划日，overdue 逾期，done 当天完成。"""
        if t["status"] == 1:
            if done_d and day == done_d:
                return "done"
            if due:
                return "overdue" if day > due else "plan"
            return "overdue" if day > created else "plan"
        if due:
            if day > due:
                return "overdue"
            if day == due:
                # 循环任务仅此一枚胶囊，任务已逾期时直接标红
                return "overdue" if (t.get("recurring") and t.get("overdue")) else "due"
            return "plan"
        # 无截止日：overdue_no_due=True 表示“不算逾期”，显示为持续待办（蓝色）
        if self.store.overdue_no_due:
            return "plan"
        return "overdue" if day > created else "plan"

    def _select_month_day(self, date_iso: str):
        """月视图单击日期：更新选中态和右侧议程，不跳走。"""
        if not date_iso:
            return
        try:
            self._month_selected = dt.date.fromisoformat(date_iso)
        except ValueError:
            return
        for i in range(self.month_grid.count()):
            w = self.month_grid.itemAt(i).widget()
            if w is None or not w.property("date_iso"):
                continue
            sel_now = w.property("date_iso") == date_iso
            if hasattr(w, "set_selected"):
                w.set_selected(sel_now)
            else:
                w.setProperty("selected", sel_now)
                w.style().unpolish(w)
                w.style().polish(w)
        self._refresh_month_agenda()

    def _refresh_month_agenda(self):
        """右侧选中日明细：分类汇总 + 当天相关任务列表。"""
        if not hasattr(self, "agenda_lay"):
            return
        while self.agenda_lay.count():
            item = self.agenda_lay.takeAt(0)
            w = item.widget()
            if w:
                w.setParent(None)
                w.deleteLater()

        sel = getattr(self, "_month_selected", dt.date.today())
        sel_iso = sel.isoformat()
        context = self._month_day_context(sel_iso)
        counts = context["counts"]
        weekday = "一二三四五六日"[sel.weekday()]
        self.agenda_title.setText(
            f"{sel.month}月{sel.day}日 周{weekday} · 共 {counts['total']} 项")
        if hasattr(self, "agenda_summary"):
            self.agenda_summary.setText(self._category_summary(counts))

        # 日期格只做汇总，点选后按同一口径取回全部相关任务（最新状态）。
        tasks = context["tasks"]
        carry_ids = context["carry_ids"]
        ongoing_ids = context["ongoing_ids"]
        if not tasks:
            hint = QLabel("这天没有任务")
            hint.setObjectName("hint")
            hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.agenda_lay.addWidget(hint)
            self.agenda_lay.addStretch(1)
            return

        def order(t):
            tid = t["id"]
            due = t.get("due_date") or ""
            if t.get("status") == 1:
                group = 4
            elif tid in carry_ids:
                group = 0
            elif due == sel_iso:
                group = 1
            elif tid in ongoing_ids:
                group = 2
            else:
                group = 3
            return (group, due, -tid)

        tasks.sort(key=order)

        def meta_for(t):
            due = t.get("due_date") or ""
            tags = []
            if due:
                tags.append(f"计划 {due[5:]}")
            else:
                tags.append("无计划日")
            if (t.get("created_at") or "")[:10] == sel_iso:
                tags.append(f"创建 {sel_iso[5:]}")
            if (t.get("completed_at") or "")[:10] == sel_iso:
                tags.append(f"完成 {sel_iso[5:]}")
            return " · ".join(tags)

        for t in tasks[:20]:
            tid = t["id"]
            if t.get("status") == 1:
                mark = "✓ "
                kind = "done"
            elif tid in carry_ids:
                mark = "! "
                kind = "overdue"
            else:
                mark = "● "
                kind = "pending"
            meta = meta_for(t)
            row = QFrame()
            row.setObjectName("agendaTask")
            row_lay = QVBoxLayout(row)
            row_lay.setContentsMargins(8, 6, 8, 5)
            row_lay.setSpacing(2)
            title_lbl = _ClickableLabel(mark + t["title"])
            title_lbl.setObjectName("agendaItemLabel")
            title_lbl.setProperty("kind", kind)
            title_lbl.setWordWrap(True)
            title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored,
                                    QSizePolicy.Policy.Preferred)
            title_lbl.setToolTip(t["title"] + ("\n" + meta if meta else ""))
            title_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
            title_lbl.clicked.connect(
                lambda task_id=tid: self._open_detail(task_id))
            row_lay.addWidget(title_lbl)
            meta_lbl = QLabel(meta)
            meta_lbl.setObjectName("agendaMeta")
            meta_lbl.setWordWrap(True)
            meta_lbl.setSizePolicy(QSizePolicy.Policy.Ignored,
                                   QSizePolicy.Policy.Preferred)
            meta_lbl.setToolTip(t["title"] + "\n" + meta)
            row_lay.addWidget(meta_lbl)
            self.agenda_lay.addWidget(row)
        if len(tasks) > 20:
            more = QLabel(f"还有 {len(tasks) - 20} 项…")
            more.setObjectName("hint")
            self.agenda_lay.addWidget(more)
        self.agenda_lay.addStretch(1)

    def _open_detail(self, task_id: int):
        dlg = TaskDetailDialog(self.store, task_id, self)
        dlg.updated.connect(lambda t: self._on_updated())
        dlg.show()

    def refresh_all_pages(self):
        """重读数据并刷新周/月/日三页。

        外部（主窗口或详情页）改完任务后统一走这里：只刷周/月的话，
        正停在当天详情页时会继续显示改之前的旧行/旧时间。
        """
        # 月视图页是懒加载的（打开窗口 120ms 后预热）；外部刷新可能早于预热，
        # 先确保页面存在，否则 refresh_month 会碰到还没创建的日期格
        if self._month_page is None:
            self._ensure_month_page()
        self.refresh_week()
        self.refresh_month()
        if self.stack.currentIndex() == 2 and getattr(self, "_day_date", None):
            self._show_day(self._day_date, self._day_back_to)

    def _on_updated(self):
        self.refresh_all_pages()

    def _on_refresh_clicked(self):
        """刷新按钮：重读数据并刷新周/月/日三页。"""
        self.refresh_all_pages()

    def keyPressEvent(self, event):
        """F5：与刷新按钮一致，重读历史三页。"""
        if event.key() == Qt.Key.Key_F5:
            self._on_refresh_clicked()
            event.accept()
            return
        super().keyPressEvent(event)

    def on_theme_changed(self):
        """主题/背景切换后重绘周视图板（配色随 settings 实时读取）。"""
        self.week_board.relayout()
        for cell in getattr(self, "month_cells", ()):
            cell.settings = self.settings
            cell.update()

    def sync_settings(self, settings: dict):
        """主窗更新设置时，同步自绘板配色与「钉在桌面」状态。"""
        self.settings = settings
        self.week_board.settings = settings
        for cell in getattr(self, "month_cells", ()):
            cell.settings = settings
            cell.update()
        self._apply_pin()

    # ------------------------------------------------------------- pin
    def _pin_enabled(self) -> bool:
        """是否钉在桌面：优先读持久化的 history_pin_desktop。

        1.3.66 及以前这个按钮是「置顶贴图」（history_topmost），语义正好
        反了；迁移时把当时的置顶状态原样接力成「钉在桌面」，用户的开关不丢。
        """
        saved = self.store.get_setting("history_pin_desktop", None)
        if saved is None:
            legacy = self.store.get_setting("history_topmost", None)
            saved = "1" if str(legacy) == "1" else "0"
            self.store.set_setting("history_pin_desktop", saved)
        return str(saved) == "1"

    def _remember_pin(self, on: bool):
        """把钉桌面状态写回内存 settings（含主窗共享的那份快照）。"""
        value = "1" if on else "0"
        self.settings["history_pin_desktop"] = value
        p_settings = getattr(self.parent(), "settings", None)
        if isinstance(p_settings, dict) and p_settings is not self.settings:
            p_settings["history_pin_desktop"] = value

    def _apply_pin(self, on: bool | None = None, *, initial: bool = False):
        """应用「钉在桌面」：切换为紧凑的周视图桌面小组件。

        开钉不再只是把完整历史窗口压到底层，而是：
        - 收起应用标题栏、周/月页签、刷新与图例，只留一周的查看与翻周控件；
        - 宽度可拖拽，高度随本周任务行数自适应；普通窗口和小组件分别记忆位置；
        - 不设置任何置顶位；窗口显示/被激活时沉到普通窗口之下，像桌面部件。
        沉底调用只在事件循环里做，不在 nativeEvent 回调中碰 ctypes，避免 Qt
        回调重入 Win32 导致进程崩溃。
        """
        if on is None:
            on = self._pin_enabled()
        on = bool(on)
        self._pin_on = on
        self._remember_pin(on)
        # 只会在进入桌面小组件时清掉宿主置顶继承；普通历史窗口的层级
        # 由 _apply_host_topmost() 跟随主窗 topmost 设置。
        if on and self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint:
            visible = self.isVisible()
            geo = self.geometry()
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
            if visible:
                self.show()
                self.setGeometry(geo)
        if on != self._widget_mode:
            # 在切换形态之前用自己的 _widget_mode 把旧形态的位置存好。
            if not initial and self.isVisible():
                self._save_geometry()
            self._widget_summoned = False
            self._widget_mode = on
            self._apply_widget_chrome()
            if not initial:
                self._restore_geometry()
                # 无论从周视图还是月视图进入/退出小组件，都重刷一次周视图：
                # 头部的周信息文案、紧凑列宽和自动高度要随形态立即切换。
                self._switch_mode("week")
        elif initial:
            self._apply_widget_chrome()
        if on and self.isVisible() and not self._widget_summoned:
            self._sink_to_bottom()
        self._sync_pin_btn(on)
        self._apply_host_topmost()

    def _apply_widget_chrome(self):
        """按当前形态显示/隐藏窗口装饰，并更新样式属性。"""
        on = bool(self._widget_mode)
        self._app_bar.setVisible(not on)
        self._header_sep.setVisible(not on)
        self._widget_grip.setVisible(on)
        self.widget_close_btn.setVisible(on)
        self.refresh_btn.setVisible(not on)
        self.back_btn.setVisible((not on) and self.stack.currentIndex() != 0)
        if on:
            self._body_lay.setContentsMargins(10, 8, 10, 10)
        else:
            self._body_lay.setContentsMargins(14, 10, 14, 12)
        for widget, name, value in (
                (self._body_frame, "desktopWidget", on),
                (self._week_head, "widget", on),
                (self.month_badge, "widget", on),
                (self.week_lbl, "widget", on)):
            widget.setProperty(name, value)
            try:
                widget.style().unpolish(widget)
                widget.style().polish(widget)
            except Exception:
                pass
            widget.update()
        if hasattr(self, "week_board"):
            self.week_board.set_compact(on)
        self._sync_week_legend()
        self._update_max_size()

    def _apply_host_topmost(self):
        """主窗置顶时，普通历史窗口保持同级；钉桌面的小组件始终不置顶。

        历史窗口不再以主窗为 owner（owned window 会永远压住 owner），
        所以主窗 topmost=1 的旧行为改由本方法显式维持，保证：
        - 主窗置顶：打开历史窗时它也能出现在主窗之上，切回主窗后主窗在上；
        - 主窗不置顶：两扇窗可自由按最新快捷键/点击切换上下；
        - 钉桌面小组件：绝不带 StaysOnTop，继续沉到桌面层。
        """
        want = (not self._widget_mode
                and str(self.settings.get("topmost", "1")) == "1")
        current = bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        if current == want:
            return
        visible = self.isVisible()
        geo = self.geometry()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, want)
        if visible:
            self.show()
            self.setGeometry(geo)
            if self._pin_on and not self._widget_summoned:
                self._sink_to_bottom()

    def present(self, mode: str = "week", at_cursor: bool = False):
        """打开/唤出历史窗口；钉桌面的周视图保持小组件形态。

        快捷键传入 at_cursor=True 时跟随鼠标落点。若当前钉着小组件而用户要
        开月视图，先解除钉住并回到普通历史窗口（月视图不适合小组件）。
        """
        self._switch_mode(mode)
        if self._widget_mode:
            # 明确呼出的小组件暂时浮到普通窗口之上；失焦后再沉回桌面层。
            self._widget_summoned = True
        # 钉桌面的小组件平时不能置顶；被快捷键召唤时短暂压过“主窗置顶”，
        # 失焦后 _after_widget_deactivate 会撤掉临时置顶再沉底。
        ok = summon_window(self, at_cursor=at_cursor,
                           hold_topmost=bool(self._widget_mode))
        if self._widget_mode and not ok:
            self._widget_summoned = False
            self._sink_if_pinned()

    def show_desktop_widget(self):
        """启动时恢复桌面小组件：显示但不抢焦点，随后沉到桌面层。"""
        if not self._widget_mode:
            self.present("week")
            return
        self._widget_summoned = False
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        try:
            self.show()
        finally:
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        self._sink_to_bottom()

    def _sink_to_bottom(self):
        """立即把窗口按到 Z 序最底（不抢焦点）。"""
        try:
            import ctypes

            ctypes.windll.user32.SetWindowPos(
                int(self.winId()), 0xFFFF0000, 0, 0, 0, 0,   # HWND_BOTTOM
                0x0001 | 0x0002 | 0x0010)   # NOMOVE | NOSIZE | NOACTIVATE
        except Exception:
            pass

    def _sink_if_pinned(self):
        """激活/还原后重新沉底（由事件过滤器排到本轮事件处理之后）。"""
        if (getattr(self, "_pin_on", False) and self.isVisible()
                and not getattr(self, "_widget_summoned", False)):
            self._sink_to_bottom()

    def _toggle_pin(self, checked=None):
        """切换「钉在桌面」并持久化到 history_pin_desktop。"""
        if checked is None:
            on = not self._pin_enabled()
        else:
            on = bool(checked)
        value = "1" if on else "0"
        self.store.set_setting("history_pin_desktop", value)
        self._apply_pin(on)

    def _sync_pin_btn(self, on: bool | None = None):
        """同步钉桌面按钮的勾选态、图标配色（开=强调色/关=次文字色）与 tooltip。"""
        if not hasattr(self, "pin_btn"):
            return
        if on is None:
            on = self._pin_enabled()
        on = bool(on)
        self._pin_on = on
        self.pin_btn.blockSignals(True)
        self.pin_btn.setChecked(on)
        self.pin_btn.blockSignals(False)
        self.pin_btn.bind_icon("pin", "accent" if on else "text2", 15)
        self.pin_btn.setToolTip(
            "已钉在桌面：周视图桌面小组件（只显示本周）；点击恢复完整历史窗口" if on
            else "钉在桌面：把周视图变成紧凑的桌面小组件")

    def _sync_week_legend(self):
        """小组件不显示图例；普通窗口宽度不足 680 时也隐藏，避免被边缘截断。"""
        if hasattr(self, "week_legend"):
            self.week_legend.setVisible(
                (not getattr(self, "_widget_mode", False)) and self.width() >= 680)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_week_legend()
        self._schedule_geometry_save()
        # 宽窄跨过阈值时切换「显示右侧议程」/「只保留日期格」
        if (hasattr(self, "stack") and self.stack.currentIndex() == 1
                and hasattr(self, "_month_wide")):
            want = self.width() >= 760
            if want != self._month_wide:
                self.refresh_month()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._schedule_geometry_save()

    def _schedule_geometry_save(self):
        """拖动/改宽后稍等片刻就把当前形态的位置写回设置。"""
        timer = getattr(self, "_geom_save_timer", None)
        if timer is not None and self.isVisible():
            timer.start()

    def refresh_month(self):
        y, m = self._month_cursor.year, self._month_cursor.month
        self.month_lbl.setText(f"{y}年{m}月  ▾")
        self.month_lbl.setToolTip(f"{y}年{m}月\n点击选择其它月份")

        first = dt.date(y, m, 1)
        dim = _days_in_month(y, m)
        last = dt.date(y, m, dim)
        today = dt.date.today()

        # 宽屏：右侧显示选中日明细；窄屏日历格保留分类数量，隐藏右侧栏
        self._month_wide = self.width() >= 760
        self.month_agenda.setVisible(self._month_wide)
        sel = getattr(self, "_month_selected", today)
        if (sel.year, sel.month) != (y, m):
            sel = (today if (today.year, today.month) == (y, m)
                   else first)
            self._month_selected = sel

        # 轻量查询：月视图只算结转，不需要逾时时长等派生信息
        # （全量 overdue_tasks() 上千条任务时单次 300ms）
        overdue_tasks = self.store.overdue_light()
        # 结转逾期：从逾期发生次日起到今天，每天累积计数（含有计划/无计划），
        # 供月视图的逾期分类使用，切换/打开月视图时随 refresh 重算。
        carry_ids: dict[str, set[int]] = {}
        for t in overdue_tasks:
            try:
                od_start = (dt.date.fromisoformat(t["due_date"])
                            if t["due_date"]
                            else history_start_date(t))
            except ValueError:
                continue
            cur = od_start + dt.timedelta(days=1)
            end = min(today, last)
            while cur <= end:
                key = cur.isoformat()
                carry_ids.setdefault(key, set()).add(t["id"])
                cur += dt.timedelta(days=1)

        # 处理节点：未完成任务当天有变更记录
        touch_ids: dict[str, set[int]] = {}
        for _tid, days_iso in self.store.activity_touch_days(
                first.isoformat(), last.isoformat()).items():
            for ds in days_iso:
                touch_ids.setdefault(ds, set()).add(_tid)

        # 一次查出整月任务并分组，避免 31 次逐日 SQL
        by_day = self._month_task_map(first, last)
        # 未完成任务从历史起点（计划开始日/创建日）起连续归入当天（或到截止日前），跨月时把上月
        # 带入的任务接上，这样跨月进行中的日子也能计入当日任务。
        _ongoing_counts, ongoing_day = self._month_ongoing_spans(
            first, last, by_day)
        # 当天编辑/备注/附件有变更的任务也要进入当日总数和右侧明细。
        touch_tasks = self.store.tasks_touched_between(
            first.isoformat(), last.isoformat())
        touch_task_map = {t["id"]: t for t in touch_tasks}
        task_cache: dict[int, dict] = {}

        grid_start = first - dt.timedelta(days=first.weekday())
        rows_needed = (first.weekday() + dim + 6) // 7
        for pos, cell in enumerate(self.month_cells):
            row = pos // 7
            if row >= rows_needed:
                cell.hide()
                continue
            d = grid_start + dt.timedelta(days=pos)
            other = (d.year, d.month) != (y, m)
            iso = d.isoformat()
            items = []
            if not other:
                items, _combined = self._month_day_entries(
                    iso, by_day, ongoing_day, carry_ids.get(iso, set()),
                    touch_ids, touch_task_map, task_cache)
            self._update_month_cell(
                cell, d, items, other, is_today=(d == today),
                selected=(not other and d == sel))
            cell.show()
        self._refresh_month_agenda()

    def _month_day_entries(self, iso: str, by_day: dict, ongoing_day: dict,
                           carry: set, touch_ids: dict,
                           touch_task_map: dict, task_cache: dict):
        """某天日历格里的任务行和去重后的任务集合（与右侧议程同一批任务）。

        优先展示逾期结转 -> 当天待办/进行中 -> 当天处理 -> 已完成；
        单元格只画放得下的前几行，其余由 _MonthCell 用「+N」提示。
        """
        combined: dict[int, dict] = {}
        planned_ids: set[int] = set()
        ongoing_ids: set[int] = set()
        for t in by_day.get(iso, []):
            combined[t["id"]] = t
            planned_ids.add(t["id"])
        for t in ongoing_day.get(iso, []):
            combined.setdefault(t["id"], t)
            ongoing_ids.add(t["id"])
        for tid in carry:
            if tid in combined:
                continue
            t = touch_task_map.get(tid) or task_cache.get(tid)
            if t is None:
                t = self.store.get_task(tid)
                if t is not None:
                    task_cache[tid] = t
            if t is not None:
                combined[tid] = t
        for tid in touch_ids.get(iso, set()):
            if tid in combined:
                continue
            t = touch_task_map.get(tid)
            if t is not None:
                combined[tid] = t

        entries = []
        for tid, t in combined.items():
            if t.get("status") == 1:
                state = "done"
            elif tid in carry:
                state = "overdue"
            elif tid in planned_ids or tid in ongoing_ids:
                state = "pending"
            else:
                state = "touch"
            entries.append({
                "id": tid,
                "title": t.get("title") or "未命名",
                "state": state,
            })
        priority = {"overdue": 0, "pending": 1, "touch": 2, "done": 3}
        entries.sort(key=lambda e: (priority[e["state"]], -int(e["id"])))
        return entries, list(combined.values())

    def _month_task_map(self, first: dt.date, last: dt.date) -> dict[str, list]:
        """一次查询整月相关任务，按天分组；避免逐日扫描数据库。"""
        today_iso = dt.date.today().isoformat()
        try:
            # 轻量查询：月视图只要标题/状态/日期，跳过逾期时长等派生计算
            tasks = self.store.tasks_for_month_light(
                first.isoformat(), last.isoformat())
        except Exception:
            return {}
        out: dict[str, dict] = {}
        for t in tasks:
            due = t.get("due_date") or ""
            # 未来循环期不预告（到当天才出现）
            if (t.get("recurring") and due > today_iso
                    and not (t.get("start_date")
                             and t["start_date"] <= today_iso)):
                continue
            start_day = history_start_date(t).isoformat()
            completed = (t.get("completed_at") or "")[:10]

            def add(day: str):
                if day and first.isoformat() <= day <= last.isoformat():
                    out.setdefault(day, {})[t["id"]] = t

            if due:
                add(due)
            if not due:
                add(start_day)
            elif t["status"] == 0 and due > today_iso:
                add(start_day)
            if t["status"] == 1 and completed:
                add(completed)
        return {d: list(v.values()) for d, v in out.items()}

    @staticmethod
    def _empty_month_counts() -> dict:
        return {
            "total": 0, "pending": 0, "overdue": 0, "done": 0,
        }

    @staticmethod
    def _month_day_counts(tasks: list, ongoing_tasks: list,
                          carry_ids: set, touched_tasks: list) -> dict:
        """某日期互不重叠的任务数量：总数、待办、逾期、已完成。

        分类只看任务**当前最新状态**：
        - 已完成：status=1；
        - 逾期：status=0 且截至当天仍在逾期结转；
        - 待办：其余 status=0 的任务。
        三类之和恒等于当日去重总数，避免「总数 4 / 已完成 4 / 处理 3」
        这种互相重叠、看不出关系的一组数字。
        """
        all_tasks: dict[int, dict] = {}
        for t in tasks:
            all_tasks[t["id"]] = t
        for t in ongoing_tasks:
            all_tasks.setdefault(t["id"], t)
        for t in touched_tasks:
            all_tasks.setdefault(t["id"], t)
        carry = set(carry_ids)
        total_ids = set(all_tasks) | carry
        done_ids = {tid for tid, t in all_tasks.items()
                    if t.get("status") == 1}
        overdue_ids = {tid for tid in total_ids
                       if tid in carry and tid not in done_ids}
        pending_ids = total_ids - done_ids - overdue_ids
        return {
            "total": len(total_ids),
            "pending": len(pending_ids),
            "overdue": len(overdue_ids),
            "done": len(done_ids & total_ids),
        }

    @staticmethod
    def _category_summary(counts: dict) -> str:
        """把当日任务数量写成简洁的一行，只列非零类别。"""
        parts = []
        for key, label in (("pending", "待办"), ("overdue", "逾期"),
                           ("done", "已完成")):
            if counts.get(key):
                parts.append(f"{label} {counts[key]}")
        return " · ".join(parts)

    def _month_day_context(self, date_iso: str) -> dict:
        """截至该日期的相关任务集合，状态一律取当前最新状态。

        与月视图日期格的分类数量同一口径：当天计划/创建/完成、
        跨天进行中、逾期结转、当天有编辑的任务，按任务 id 去重；
        展示时再按当前状态归入「待办 / 逾期 / 已完成」。
        右侧明细和当天详情都用它，避免日期格显示「总 4」而点进去
        只剩完成当天的 3 项。
        """
        today_iso = self.store.today()
        tasks = [
            t for t in self.store.tasks_for_date_light(date_iso)
            if not (t.get("recurring")
                    and (t.get("due_date") or "") > today_iso
                    and not (t.get("start_date")
                             and t["start_date"] <= today_iso))
        ]
        ongoing = []
        if date_iso <= today_iso:
            for t in self.store.tasks_ongoing_on(date_iso):
                if (t.get("due_date") or "") == date_iso:
                    continue
                ongoing.append(t)
        overdue = self.store.tasks_overdue_on(date_iso)
        touched = self.store.tasks_touched_between(date_iso, date_iso)
        carry_ids = {t["id"] for t in overdue}
        ongoing_ids = {t["id"] for t in ongoing}
        counts = self._month_day_counts(
            tasks, ongoing, carry_ids, touched)
        by_id: dict[int, dict] = {}
        for t in tasks:
            by_id[t["id"]] = t
        for t in ongoing:
            by_id.setdefault(t["id"], t)
        for t in overdue:
            by_id.setdefault(t["id"], t)
        for t in touched:
            by_id.setdefault(t["id"], t)
        for tid, t in by_id.items():
            t["overdue"] = bool(tid in carry_ids and t.get("status") != 1)
        return {
            "tasks": list(by_id.values()),
            "counts": counts,
            "carry_ids": carry_ids,
            "ongoing_ids": ongoing_ids,
        }


    def _month_ongoing_spans(self, first: dt.date, last: dt.date,
                             by_day: dict[str, list],
                             today: dt.date | None = None) -> tuple[dict, dict]:
        """月视图的跨天进行中归日：每天仍有哪些任务在推进。

        规则与周视图同源：未完成任务从历史起点（计划开始日/创建日）起连续
        占用，直到今天（未到的日子不预告）；有计划日的到截止日前一天为止，截止日
        当天不再算进行中。跨月时把上月带入的任务接上。
        返回 (每天进行中数量, 每天进行中任务列表)。
        """
        if today is None:
            try:
                today = dt.date.fromisoformat(self.store.today())
            except (ValueError, AttributeError):
                today = dt.date.today()
        cap = min(today, last)
        cands: dict[int, dict] = {}
        for tasks in by_day.values():
            for t in tasks:
                if t["status"] == 0:
                    cands[t["id"]] = t
        try:
            for t in self.store.tasks_ongoing_before(first.isoformat()):
                cands[t["id"]] = t
        except Exception:
            pass
        counts: dict[str, int] = {}
        day_tasks: dict[str, list] = {}
        for t in cands.values():
            start_day = history_start_date(t)
            if not start_day:
                continue
            due = None
            if t.get("due_date"):
                try:
                    due = dt.date.fromisoformat(t["due_date"])
                except ValueError:
                    due = None
            start = max(start_day, first)
            end = min(cap, due - dt.timedelta(days=1)) if due else cap
            if start > end:
                continue
            cur = start
            while cur <= end:
                key = cur.isoformat()
                counts[key] = counts.get(key, 0) + 1
                day_tasks.setdefault(key, []).append(t)
                cur += dt.timedelta(days=1)
        return counts, day_tasks

    def _create_month_cell(self) -> QWidget:
        """创建一次滴答清单式日期格；之后只换数据，不再反复 new/delete。"""
        cell = _MonthCell(self.settings)
        cell.setMinimumSize(52, 70)
        cell.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        cell.day_clicked.connect(self._select_month_day)
        cell.more_clicked.connect(
            lambda iso: self._show_day(iso, back_to="month"))
        cell.task_clicked.connect(self._open_detail)
        return cell

    def _update_month_cell(self, cell: _MonthCell, d: dt.date,
                           items: list[dict], other: bool, is_today: bool,
                           selected: bool):
        """刷新一个日期格：日期、今天/选中态和当天任务行。"""
        cell.set_data(d, other, is_today, selected,
                      [] if other else items)
        cell.setCursor(Qt.CursorShape.PointingHandCursor if not other
                       else Qt.CursorShape.ArrowCursor)

    def _show_day(self, date_iso: str, back_to: str = "month"):
        """切换到当天详情视图（back_to 记录来源视图，返回按钮回到对应视图）。"""
        self._ensure_day_page()   # 首次进入当天详情时才创建这一页
        self._day_back_to = back_to
        self._day_date = date_iso
        context = self._month_day_context(date_iso)
        counts = context["counts"]
        carry_ids = context["carry_ids"]
        self.day_lbl.setText(
            f"{date_iso} · 共 {counts['total']} 项")
        if hasattr(self, "day_summary"):
            self.day_summary.setText(self._category_summary(counts))
        self.day_back_btn.setText(
            "← 返回周视图" if back_to == "week" else "← 返回月视图")

        while self.day_lay.count():
            item = self.day_lay.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

        pending, overdue, done = [], [], []
        for light in context["tasks"]:
            t = self.store.get_task(light["id"])
            if t is None:
                continue
            if t["status"] == 1:
                done.append(t)
            elif t["id"] in carry_ids:
                overdue.append(t)
            else:
                pending.append(t)
        pending.sort(key=lambda t: (t["due_date"] or "9999-99-99", -t["id"]))
        overdue.sort(key=lambda t: (t["due_date"] or "", -t["id"]))
        done.sort(key=lambda t: (t["completed_at"] or "", -t["id"]), reverse=True)

        self.day_lay.addWidget(SectionTitle("待办", len(pending), "blue", expanded=True))
        if not pending:
            self.day_lay.addWidget(EmptyHint("当天无待办"))
        for t in pending:
            self.day_lay.addWidget(self._make_row(t))

        if overdue:
            self.day_lay.addWidget(SectionTitle("逾期任务", len(overdue), "red", expanded=True))
            for t in overdue:
                self.day_lay.addWidget(self._make_row(t))

        if done:
            self.day_lay.addWidget(SectionTitle("已完成", len(done), "gray", expanded=True))
            for t in done:
                self.day_lay.addWidget(self._make_row(t))

        self.day_lay.addStretch(1)
        self.stack.setCurrentIndex(2)

    def _make_row(self, task: dict) -> TaskRow:
        row = TaskRow(task)
        row.checked.connect(self._on_row_checked)
        row.open_requested.connect(self._open_detail)
        return row

    def _on_row_checked(self, task_id: int, done: bool):
        self.store.mark_done(task_id, done)
        if done:
            self.store.spawn_next_recurring(task_id)
        self._on_updated()

    # -------------------------------------------------------------- drag
    EDGE = 6      # 四边缩放热区
    CORNER = 18   # 右下角加大热区
    _CURSORS = {
        "left": Qt.CursorShape.SizeHorCursor,
        "right": Qt.CursorShape.SizeHorCursor,
        "top": Qt.CursorShape.SizeVerCursor,
        "bottom": Qt.CursorShape.SizeVerCursor,
        "top-left": Qt.CursorShape.SizeFDiagCursor,
        "bottom-right": Qt.CursorShape.SizeFDiagCursor,
        "top-right": Qt.CursorShape.SizeBDiagCursor,
        "bottom-left": Qt.CursorShape.SizeBDiagCursor,
    }

    def _hit_edge(self, pos) -> str | None:
        """四边 + 四角都可缩放（与主窗口一致）。"""
        r = self.rect()
        try:
            x = float(pos.x())
            y = float(pos.y())
        except Exception:
            return None
        if x >= r.width() - self.CORNER and y >= r.height() - self.CORNER:
            return "bottom-right"
        left, right = x <= self.EDGE, x >= r.width() - self.EDGE
        top, bottom = y <= self.EDGE, y >= r.height() - self.EDGE
        parts = []
        if top:
            parts.append("top")
        elif bottom:
            parts.append("bottom")
        if left:
            parts.append("left")
        elif right:
            parts.append("right")
        edge = "-".join(parts) if parts else None
        if self._widget_mode and edge:
            # 小组件高度由本周行数决定，只允许从左右边改宽度；上下边不做
            # 垂直缩放，避免拖完立刻被自动高度弹回去。
            horizontal = [p for p in edge.split("-") if p in ("left", "right")]
            edge = "-".join(horizontal) if horizontal else None
        return edge

    # ---- 窗口几何：记忆 / 屏幕钳制 ----
    def _update_max_size(self):
        avail = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        if self._widget_mode:
            min_w = min(self.WIDGET_MIN_W, max(320, avail.width() - 16))
            max_w = max(min_w, min(1280, avail.width() - 16))
            max_h = max(self.WIDGET_MIN_H, avail.height() - 40)
            self.setMinimumWidth(min_w)
            self.setMinimumHeight(self.WIDGET_MIN_H)
            self.setMaximumWidth(max_w)
            self.setMaximumHeight(max_h)
        else:
            self.setMinimumSize(self.MIN_W, self.MIN_H)
            self.setMaximumSize(max(self.MIN_W, min(1280, avail.width() - 16)),
                                max(self.MIN_H, min(900, avail.height() - 40)))

    def _widget_target_height(self, avail: QRect | None = None) -> int:
        """小组件高度 = 紧凑头部 + 本周任务行数，最多占满可用屏幕高度。"""
        if avail is None:
            avail = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        board = self.week_board
        rows = max(1, int(getattr(board, "_col_rows", 0) or 0))
        board_h = board.TOP + rows * (board.CAP_H + board.GAP) + 6
        if not board.chains:
            # 空周提示画在表头下方，别被按空行数收紧的高度裁掉。
            board_h = max(board_h, board.HEAD_H + 66)
        head_h = (self._week_head.sizeHint().height()
                  if hasattr(self, "_week_head") else 30)
        margins = self._body_lay.contentsMargins()
        # 外层上下各 1px 边距 + QFrame 1px 边框（不进入 contentsRect）
        # + 正文上下边距 + 周页顶部 4px + 头部 + 头部与周板的 6px 间距。
        chrome = (2 + 2 + margins.top() + margins.bottom() + 4 + head_h + 6)
        return int(max(self.WIDGET_MIN_H,
                       min(chrome + board_h, avail.height() - 40)))

    def _restore_geometry(self):
        if self._widget_mode:
            self._restore_widget_geometry()
            return
        avail = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        raw = self.store.get_setting("hist_geom", "")
        if raw:
            try:
                x, y, w, h = (int(v) for v in raw.split(","))
                rect = QRect(x, y, w, h)
                visible = any(s.availableGeometry().intersects(rect)
                              for s in QApplication.screens())
                if visible and w > 0 and h > 0:
                    # 旧版本可能保存过小于新下限的窗口：抬到最小尺寸，
                    # 保留位置，避免升级后窗口位置被重置
                    w = max(self.MIN_W, w)
                    h = max(self.MIN_H, h)
                    self._update_max_size()
                    self.setGeometry(x, y, w, h)
                    return
            except Exception:
                pass
        self._update_max_size()
        w = min(820, avail.width() - 40)
        h = min(620, avail.height() - 60)
        self.resize(w, h)
        self.move(avail.center().x() - w // 2,
                  avail.top() + max(16, (avail.height() - h) // 4))

    def _restore_widget_geometry(self):
        """恢复小组件位置/宽度；首次开钉放在主屏右上角，高度按内容收紧。"""
        primary = self.screen() or QApplication.primaryScreen()
        avail = primary.availableGeometry()
        raw = self.store.get_setting("hist_widget_geom", "")
        if raw:
            try:
                x, y, w = (int(v) for v in raw.split(",")[:3])
                probe = QRect(x, y, max(1, w), 120)
                target_screen = QApplication.screenAt(probe.center())
                if (target_screen is not None and w > 0
                        and target_screen.availableGeometry().intersects(probe)):
                    avail = target_screen.availableGeometry()
                    self._update_max_size()
                    w = max(self.minimumWidth(), min(w, self.maximumWidth()))
                    h = self._widget_target_height(avail)
                    self.setGeometry(x, y, w, h)
                    self._fit_to_screen()
                    return
            except Exception:
                pass
        self._update_max_size()
        w = max(self.minimumWidth(),
                min(self.WIDGET_DEFAULT_W, avail.width() - 48))
        w = min(w, avail.width() - 16)
        h = self._widget_target_height(avail)
        self.resize(w, h)
        self._fit_to_screen()
        # 首次定位在主屏右上角；之后位置由用户拖动并记忆。
        x = avail.x() + avail.width() - w - self.WIDGET_MARGIN
        y = avail.y() + self.WIDGET_MARGIN
        self.move(max(avail.left(), x), max(avail.top(), y))

    def _save_geometry(self):
        g = self.geometry()
        try:
            key = "hist_widget_geom" if self._widget_mode else "hist_geom"
            self.store.set_setting(
                key, f"{g.x()},{g.y()},{g.width()},{g.height()}")
        except Exception:
            pass

    def _fit_to_screen(self):
        avail = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        self._update_max_size()
        if self._widget_mode:
            w = max(self.minimumWidth(), min(self.width(), avail.width() - 16))
            h = self._widget_target_height(avail)
            h = max(self.minimumHeight(), min(h, avail.height() - 40))
        else:
            w = max(self.MIN_W, min(self.width(), avail.width() - 16))
            h = max(self.MIN_H, min(self.height(), avail.height() - 40))
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)
        max_x = max(avail.left(), avail.right() - self.width() + 1)
        max_y = max(avail.top(), avail.bottom() - self.height() + 1)
        x = min(max(self.x(), avail.left()), max_x)
        y = min(max(self.y(), avail.top()), max_y)
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_to_screen()
        if getattr(self, "_pin_on", False) and not self._widget_summoned:
            self._sink_to_bottom()

    def closeEvent(self, event):
        self._save_geometry()
        super().closeEvent(event)

    def _local_pos(self, event):
        return self.mapFromGlobal(event.globalPosition().toPoint())

    _FILTER_TYPES = (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress,
                     QEvent.Type.MouseButtonRelease)

    def eventFilter(self, obj, event):
        """应用级过滤器：捕获属于本窗口的所有鼠标事件（含子控件）。"""
        # 钉在桌面：Qt 没有可靠的跨主题「永远最底」窗口标志，真正的沉底由
        # SetWindowPos(HWND_BOTTOM) 完成。这里只在激活/还原后重新沉底，而且
        # 延后到事件循环下一轮——旧版在 nativeEvent 里用 ctypes 解析
        # WM_WINDOWPOSCHANGING 指针并再次调用 Win32，钉住的历史窗一打开就会
        # 踩到 _ctypes 访问冲突（0xc0000005）直接崩溃。不要再把 ctypes 搬回
        # nativeEvent。
        if obj is self and getattr(self, "_pin_on", False):
            et = event.type()
            if et == QEvent.Type.WindowActivate:
                # 通过快捷键明确呼出时先浮在上面；普通激活 / 还原才沉底。
                if not self._widget_summoned:
                    QTimer.singleShot(0, self._sink_if_pinned)
            elif et == QEvent.Type.WindowDeactivate:
                # 延到下一轮再确认：Win32 前台激活过程中可能夹着一次假失焦，
                # 真正切到别的窗口后才会 isActiveWindow()==False。
                if self._widget_summoned:
                    QTimer.singleShot(0, self._after_widget_deactivate)
            elif et == QEvent.Type.WindowStateChange:
                if not self._widget_summoned:
                    QTimer.singleShot(0, self._sink_if_pinned)
        if event.type() not in self._FILTER_TYPES:
            return False
        try:
            if isinstance(obj, QWidget) and obj.window() is self:
                t = event.type()
                if t == QEvent.Type.MouseMove:
                    self._mouse_move(event)
                elif t == QEvent.Type.MouseButtonPress:
                    self._mouse_press(event, obj)
                elif t == QEvent.Type.MouseButtonRelease:
                    self._mouse_release(event)
        except Exception:
            pass
        return super().eventFilter(obj, event)

    def _after_widget_deactivate(self):
        """呼出后真正失焦：清掉暂留标记，把小组件放回桌面层。"""
        if not getattr(self, "_widget_summoned", False):
            return
        if self.isActiveWindow():
            return
        try:
            clear_topmost(int(self.winId()))
        except Exception:
            pass
        self._widget_summoned = False
        self._sink_if_pinned()

    def _mouse_press(self, event, obj=None):
        if event.button() == Qt.MouseButton.LeftButton:
            if isinstance(obj, QAbstractButton):
                return
            pos = self._local_pos(event)
            self._resize_edge = self._hit_edge(pos)
            if self._resize_edge:
                self._resize_start_geom = self.geometry()
                self._resize_start_pos = event.globalPosition().toPoint()
            elif self._widget_mode:
                # 小组件只有顶部这一条可以拖；点任务条/日期绝不起拖。
                head = self._week_head
                if obj is head or (isinstance(obj, QWidget)
                                   and head.isAncestorOf(obj)):
                    self._drag_pos = (event.globalPosition().toPoint()
                                      - self.frameGeometry().topLeft())
            elif pos.y() <= 70:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def _mouse_move(self, event):
        pos = self._local_pos(event)
        if self._resize_edge and event.buttons() & Qt.MouseButton.LeftButton:
            delta = event.globalPosition().toPoint() - self._resize_start_pos
            g = self._resize_start_geom
            x, y, w, h = g.x(), g.y(), g.width(), g.height()
            e = self._resize_edge
            if "left" in e:
                x = g.x() + delta.x()
                w = g.width() - delta.x()
            if "right" in e:
                w = g.width() + delta.x()
            if "top" in e:
                y = g.y() + delta.y()
                h = g.height() - delta.y()
            if "bottom" in e:
                h = g.height() + delta.y()
            minw, minh = self.minimumWidth(), self.minimumHeight()
            maxw, maxh = self.maximumWidth(), self.maximumHeight()
            if w < minw:
                if "left" in e:
                    x -= (minw - w)
                w = minw
            if h < minh:
                if "top" in e:
                    y -= (minh - h)
                h = minh
            if w > maxw:
                w = maxw
            if h > maxh:
                h = maxh
            self.setGeometry(x, y, w, h)
        elif self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        else:
            cursor = self._CURSORS.get(self._hit_edge(pos) or "")
            if cursor is not None:
                self.setCursor(cursor)
            else:
                self.unsetCursor()

    def _mouse_release(self, event):
        self._drag_pos = None
        self._resize_edge = None
