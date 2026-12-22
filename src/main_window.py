"""TodoDesk 主窗口 —— 无边框可拖拽的桌面便签。

包含：今日待办、逾期、已完成、周视图、月视图、搜索、设置等视图。
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import sys
import time

from PySide6.QtCore import (
    QDate, QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRect, QTime, QTimer,
    Property, Qt, Signal,
)
from PySide6.QtGui import (
    QAction, QCloseEvent, QColor, QFont, QFontMetrics, QKeySequence, QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractSpinBox, QApplication, QBoxLayout, QComboBox,
    QDialog, QFrame, QHBoxLayout, QKeySequenceEdit, QLabel, QLineEdit,
    QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
    QStackedWidget, QSystemTrayIcon, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
    QGridLayout, QCheckBox,
)

import autostart
import icons
import motion
from theme import BACKGROUNDS, DEFAULT_THEME, resolve_palette
from db import Store
from system_integration import ReminderWorker, run_elevated
from window_fx import summon_window
from task_view import FlatTaskList, TaskListView
from version import __version__
from widgets import ElidedLabel, RoundMenu, TaskRow, NoWheelComboBox, \
    NoWheelSlider, ToggleSwitch, PercentValueLabel, paint_round_card, \
    _CalendarPopup, TimeSlotPopup, move_popup_near
from dialogs import TaskDialog, TaskDetailDialog

_log = logging.getLogger(__name__)


_WAKE_MSG_CACHE: list[int] = []


def _WAKE_MSG_ID() -> int:
    """跨实例唤出用的广播消息 id（与 main.py 中注册的一致）。"""
    if not _WAKE_MSG_CACHE:
        try:
            import ctypes
            _WAKE_MSG_CACHE.append(
                ctypes.windll.user32.RegisterWindowMessageW("TodoDeskWakeUpWindow"))
        except Exception:
            _WAKE_MSG_CACHE.append(0)
    return _WAKE_MSG_CACHE[0]


class _ThemeFade(QWidget):
    """主题切换时盖在窗口上的旧界面快照，用淡出遮住样式重建的停顿。

    Qt 重建全局样式表会对每个控件重新抛光（几百毫秒），直接切会看到画面先僵一下再跳变。
    这里先把旧画面抓成一张图盖上去，重建完成后再把它淡出，视觉上就是一次平滑的交叉淡入。
    """

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._snapshot: QPixmap | None = None
        self._fade = 1.0

    def set_snapshot(self, pixmap: QPixmap):
        self._snapshot = pixmap
        self.update()

    def _get_fade(self) -> float:
        return self._fade

    def _set_fade(self, value: float):
        self._fade = max(0.0, min(1.0, float(value)))
        self.update()

    fade = Property(float, _get_fade, _set_fade)

    def paintEvent(self, event):
        if self._snapshot is None or self._snapshot.isNull():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setOpacity(self._fade)
        p.drawPixmap(0, 0, self._snapshot)
        p.end()


class _OpacityPopup(QFrame):
    """页脚「透明度」按钮的弹出面板：滑块 + 常用档位（0=不透明，100=最透）。

    1.3.87：透明顶层 + 自绘抗锯齿圆角，替代有锯齿的二值窗口区域裁剪。
    """

    changed = Signal(int)
    RAD = 12

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setObjectName("opacityPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(6)
        title = QLabel("背景透明度")
        title.setObjectName("popupTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.value_lbl = PercentValueLabel(0, 100, 0)
        self.value_lbl.setObjectName("popupValue")
        head.addWidget(self.value_lbl)
        lay.addLayout(head)

        self.slider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setMinimumWidth(210)
        self.slider.setToolTip(
            "0=不透明，100=背景最透：只把背景/卡片调透，文字始终清晰")
        self.slider.valueChanged.connect(self._on_value)
        self.value_lbl.valueEdited.connect(self.slider.setValue)
        lay.addWidget(self.slider)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        tip_of = {0: "完全不透明", 30: "背景轻透", 60: "背景明显透",
                  100: "背景最透（只剩一点底色）"}
        for pct in (0, 30, 60, 100):
            btn = QPushButton("不透明" if pct == 0 else f"{pct}%")
            btn.setObjectName("opacityPreset")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"背景透明度 {pct}%：{tip_of[pct]}（文字不透明）")
            btn.clicked.connect(lambda _=False, v=pct: self.slider.setValue(v))
            preset_row.addWidget(btn, 1)
        lay.addLayout(preset_row)

        self.hint = QLabel("")
        self.hint.setObjectName("popupHint")
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)

    def paintEvent(self, event):
        super().paintEvent(event)
        import theme
        paint_round_card(self, self.RAD, *theme.popup_round_colors())

    def _on_value(self, value: int):
        self.value_lbl.set_value(value)
        self.changed.emit(int(value))

    def set_state(self, transparency: int, hint: str):
        self.slider.blockSignals(True)
        self.slider.setValue(max(0, min(100, int(transparency))))
        self.slider.blockSignals(False)
        self.value_lbl.set_value(transparency)
        self.hint.setText(hint)


class MainWindow(QMainWindow):
    """主窗口。"""

    request_quit = Signal()

    # 尺寸上下限：最小宽度保证标题栏日期星期、设置/搜索中文标签和底部按钮
    # 都能完整显示；历史窗口另有自己的下限。
    MIN_W, MIN_H = 380, 420
    MAX_W, MAX_H = 1280, 960
    # 空闲自动淡出：到达时间后临时把整窗降到「淡出程度」（默认 30%，可在
    # 设置里调 10–90）；淡出期间鼠标飘过无变化，点窗口任意一处即恢复。
    IDLE_OPACITY = 0.30
    IDLE_OPACITY_MIN = 10
    IDLE_OPACITY_MAX = 90
    IDLE_DEFAULT_MINUTES = "2"
    IDLE_CHOICES = {
        "关闭": "0", "1 分钟": "1", "2 分钟": "2",
        "5 分钟": "5", "10 分钟": "10", "30 分钟": "30",
    }

    def __init__(self, store: Store, settings: dict):
        super().__init__()
        self.store = store
        self.settings = settings
        self.hotkey_manager = None  # main.py 启动后注入，供设置页热更新
        # 标题带版本号：用户一眼能确认当前运行的是哪一版
        self.setWindowTitle(f"今日待办 {__version__}")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        # 尺寸上下限统一在 _update_max_size 里按当前屏幕计算
        self.setMinimumSize(self.MIN_W, self.MIN_H)

        self._closing = False        # shutdown 后不再重启任何定时器
        self._drag_pos = None
        self._resize_edge = None  # 记录当前拖拽的缩放边缘
        self._current_view = "today"
        self._day_mark = dt.date.today()  # 跨天检测基准
        self._font_px = 14           # 当前 QSS 基准字号（px）
        self._last_px = None         # 上次生效的字号，避免重复重建样式
        self._pending_w = 0
        # 图标目标：主题切换时统一换色，避免深浅主题下图标发灰
        self._icon_targets: list[tuple] = []
        self._pix_targets: list[tuple] = []
        self._setting_rows: list[QWidget] = []
        self._settings_rows_compact = None
        self._adaptive_button_rows: list = []
        # 主题切换的交叉淡入（旧画面快照 + 淡出）
        self._theme_fade: _ThemeFade | None = None
        self._theme_fade_anim: QPropertyAnimation | None = None
        self._qss = ""
        self._hw_theme_dirty = False
        # 透明度分两套，互不改写：
        #   _bg_pct       —— 日常「背景透明」：只把背景色 alpha 调低，文字不透明；
        #   _idle_faded   —— 无操作淡出：所有窗口整窗降到 _idle_opacity（可调节）。
        #   淡出期间鼠标飘过无任何变化；点击窗口内任意处恢复（第一下只唤回）。
        self._bg_pct = round(self._read_normal_opacity() * 100, 1)
        self._idle_faded = False
        self._idle_opacity = self._read_idle_opacity()
        self._fade_snap: dict[int, object] = {}
        self._fade_anims: list[QPropertyAnimation] = []
        self._opacity_anim: QPropertyAnimation | None = None
        self._bg_apply_timer = QTimer(self)
        self._bg_apply_timer.setSingleShot(True)
        self._bg_apply_timer.setInterval(160)
        self._bg_apply_timer.timeout.connect(self._refresh_bg_qss)
        self._opacity_popup: _OpacityPopup | None = None
        # 右键计划的「日期日历 → 半点时间」两级弹层（复用，不重复创建）
        self._quick_calendar: _CalendarPopup | None = None
        self._quick_time_popup: TimeSlotPopup | None = None
        self._quick_plan_ctx: dict | None = None
        self._row_menu_anchor: QPoint | None = None
        self._idle_seconds = self._idle_seconds_from_settings()
        self._idle_last_reset = 0.0
        self._tool_labels_shown: bool | None = None
        self._titlebar_badge_shown: bool | None = None
        self._titlebar_title_shown: bool | None = None
        self._app_title: QLabel | None = None

        # 数据层变更合并刷新：连续勾选/编辑只重建一次
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(60)
        self._refresh_timer.timeout.connect(self.refresh_all)
        # 搜索输入防抖
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(220)
        self._search_timer.timeout.connect(self._do_search)

        # 缩放/存位置都做防抖：拖动窗口时不必每像素重建一次全局 QSS
        self._scale_timer = QTimer(self)
        self._scale_timer.setSingleShot(True)
        self._scale_timer.setInterval(120)
        self._scale_timer.timeout.connect(self._on_scale_timeout)
        self._geom_timer = QTimer(self)
        self._geom_timer.setSingleShot(True)
        self._geom_timer.setInterval(700)
        self._geom_timer.timeout.connect(self._save_geometry)
        # 空闲自动淡出计时器：有鼠标/键盘操作或编辑时重置
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self._on_idle_timeout)

        self._build_ui()
        self._build_tray_menu()
        self._restore_geometry()                      # 恢复上次位置/大小，首次居中
        self._apply_scale(self.width(), force=True)   # 内部会 apply_theme
        self.apply_opacity()
        self._restart_idle_timer()
        self._sync_pin_btn()
        self._update_theme_btn()
        # 数据层事件 → 合并刷新（替代散落各处的 refresh_all 调用）
        self._store_off = self.store.subscribe(self._on_store_changed)
        # 应用级事件过滤器：捕获所有子控件上的鼠标事件（缩放/拖动）
        QApplication.instance().installEventFilter(self)

        # 跨天自动刷新：常驻托盘时界面停在昨天的渲染，昨日创建的任务不会转「逾期」
        self._day_timer = QTimer(self)
        self._day_timer.setInterval(60_000)
        self._day_timer.timeout.connect(self._check_day_rollover)
        self._day_timer.start()
        # 倒计时心跳：行右侧「剩/逾期/用时」胶囊跟着分钟走，只重画变了的那一枚
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(30_000)
        self._tick_timer.timeout.connect(self._tick_row_times)
        self._tick_timer.start()
        self._quitting = False    # 退出流程标记（关闭事件重入保护）
        self._sync_close_hint()   # 标题栏关闭按钮提示跟随「关闭行为」设置

        # 开机自启自愈：绿色版每升一版就换目录名，旧登记指向已删除的 exe，
        # 开机时静默失败。这里在启动后把登记路径改回当前 exe。
        # 兜底脚本（1.3.71 起按需生成）：平时程序目录里不放任何 .cmd；
        # 只有登记/补登记真的被系统拒了，才在目录里现生成「开机自启设置.cmd」，
        # 权限正常的用户永远用不到它，目录保持干净。
        if self.settings.get("startup") == "1":
            QTimer.singleShot(1500, self._sync_autostart)
        elif self.settings.get("startup_want") == "1":
            # 上次勾选时权限受限没登记成：这次启动若权限正常就补上
            QTimer.singleShot(1500, self._retry_startup)
        else:
            # 用户可能双击了「开机自启设置.cmd」直接登记：把设置同步成「开」，
            # 否则开关显示没勾、实际却会自启，等于又回到「开关说的不算」的老问题。
            QTimer.singleShot(2000, self._adopt_external_startup)
        # 环境留档：受限实例（%TEMP% / 注册表都写不了）时记一行，
        # 下次再遇到「我明明双击的却提示低完整性」能直接翻日志定位。
        QTimer.singleShot(2600, self._log_boot_env)

        # ------------------------------------------------------------------ UI
    def _build_ui(self):
        central = QWidget()
        central.setMouseTracking(True)
        # 中央容器不叫 root：真正画 20px 圆角卡片的是下面留 1px 抗锯齿边的
        # body。两层都叫 root 时会在四角叠出第二圈描边/小圆角并加重底色，
        # 让大圆角外看起来还有一层矩形或小圆角。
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

        # 标题栏
        self._build_titlebar(body_lay)

        # 视图切换按钮行（今日 / 周 / 月）
        self._build_view_switch(body_lay)

        # 视图切换（隐藏原生 tab 栏，用上方自定义按钮切换）
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().hide()
        body_lay.addWidget(self.tabs, 1)

        # ---- 今日待办 ----
        self.today_page = self._build_today_page()
        self.tabs.addTab(self.today_page, "今日")

        # ---- 搜索 ----
        self.search_page = self._build_search_page()
        self.tabs.addTab(self.search_page, "搜索")

        # ---- 设置 ----
        self.settings_page = self._build_settings_page()
        self.tabs.addTab(self.settings_page, "设置")

        self.tabs.currentChanged.connect(self._on_tab_changed)

        # 底部只留「置顶」：视图切换、设置、搜索都在上方一行
        self._footer_sep = QFrame()
        self._footer_sep.setObjectName("headerSep")
        self._footer_sep.setFixedHeight(1)
        body_lay.addWidget(self._footer_sep)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addStretch(1)

        self.undo_btn = motion.FxButton("撤销")
        self.undo_btn.setObjectName("footerBtn")
        self.undo_btn.setToolTip("撤销最近的删除 / 完成 / 取消完成（Ctrl+Z）")
        self.undo_btn.setEnabled(False)
        self.undo_btn.clicked.connect(self._undo_last)
        self._bind_icon(self.undo_btn, "arrow_left", "text2", 14)
        footer.addWidget(self.undo_btn)

        self.pin_btn = motion.FxButton("置顶")
        self.pin_btn.setObjectName("footerBtn")
        self.pin_btn.setCheckable(True)
        self.pin_btn.clicked.connect(self._toggle_topmost)
        self._bind_icon(self.pin_btn, "pin", "text2", 14)
        footer.addWidget(self.pin_btn)

        # 页脚快速透明度入口：弹出滑块自选 0（不透明）–100（最透），
        # 也能看出当前是否已自动淡出
        self.opacity_btn = motion.FxButton("背景透明 0%")
        self.opacity_btn.setObjectName("footerBtn")
        self.opacity_btn.setToolTip("背景透明度：0=不透明，100=背景最透（文字始终清晰）")
        self.opacity_btn.clicked.connect(self._open_opacity_popup)
        self._bind_icon(self.opacity_btn, "eye", "text2", 14)
        footer.addWidget(self.opacity_btn)
        footer.addStretch(1)
        body_lay.addLayout(footer)

    def _build_view_switch(self, parent):
        """标题栏下方的视图切换按钮行（今日 + 历史任务）。"""
        self._view_row = QWidget()
        self._view_row.setObjectName("viewRow")
        row = QHBoxLayout(self._view_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        # Argus 式页签：选中胶囊滑动 + 图标进入时播放一次动效
        self.nav_bar = motion.NavTabBar()
        today_btn = self.nav_bar.add_tab("today", "今日", "today")
        today_btn.setChecked(True)
        today_btn.clicked.connect(lambda: self.switch_view("today"))
        history_btn = self.nav_bar.add_tab("history", "历史", "history")
        history_btn.setToolTip("历史待办（周/月视图）")
        history_btn.clicked.connect(lambda: self.open_history())
        self.view_buttons: dict[str, QPushButton] = {
            "today": today_btn, "history": history_btn}
        row.addWidget(self.nav_bar)

        row.addStretch(1)

        # 设置 / 搜索常驻视图行右侧。窗口够宽时显示中文名字，宽度不足时
        # 自动退回图标，保证不与左侧页签重叠（见 _apply_view_row_layout）。
        # 样式走 #navTool：与「今日/历史」页签同款无边框（原生 iconBtn 会带
        # Qt 默认边框，显得和页签不是一族）。glow=False 同 NavTab 无强调色光晕。
        self.btn_settings = motion.FxButton(glow=False)
        self.btn_settings.setObjectName("navTool")
        self.btn_settings.setFixedSize(30, 26)
        self.btn_settings.setToolTip("设置")
        self.btn_settings.clicked.connect(lambda: self.switch_view("settings"))
        self._bind_icon(self.btn_settings, "settings", "text2", 15)
        row.addWidget(self.btn_settings)

        self.btn_search = motion.FxButton(glow=False)
        self.btn_search.setObjectName("navTool")
        self.btn_search.setFixedSize(30, 26)
        self.btn_search.setToolTip("搜索")
        self.btn_search.clicked.connect(lambda: self.switch_view("search"))
        self._bind_icon(self.btn_search, "search", "text2", 15)
        row.addWidget(self.btn_search)

        parent.addWidget(self._view_row)

    def _ensure_history_window(self):
        """按需创建独立的历史窗口，并把当前主题样式挂上。

        不把主窗设成 Qt parent：Windows 的 owned window 永远压在 owner 之上，
        主窗用快捷键呼出时即使已经拿到前台焦点，也仍会被历史窗盖住。历史窗
        的生命周期由 ``self._history_win`` 引用管理；主窗置顶时由历史窗按
        ``settings['topmost']`` 保持同级，见 HistoryWindow._apply_host_topmost。
        """
        if getattr(self, "_history_win", None) is None:
            from history_window import HistoryWindow
            self._history_win = HistoryWindow(self.store, self.settings)
            self._history_win.destroyed.connect(lambda: setattr(self, "_history_win", None))
        # 历史窗口隐藏时不在主题切换中抛光（太贵），下次打开前在这里补上当前样式
        if getattr(self, "_qss", ""):
            self._history_win.setStyleSheet(self._qss)
        return self._history_win

    def open_history(self, mode: str = "week", at_cursor: bool = False):
        """打开历史任务窗口；快捷键传入 at_cursor=True 时在鼠标旁呼出。

        钉在桌面的周视图会以桌面小组件形态呈现；若当前是小组件而用户要打开
        月视图，由 HistoryWindow 自动退出钉住状态，月视图不走小组件形态。
        """
        hw = self._ensure_history_window()
        hw.present(mode, at_cursor=at_cursor)
        # 恢复今日按钮选中态（历史任务不是主窗口 tab）
        for key, btn in self.view_buttons.items():
            btn.setChecked(key == "today")

    def restore_pinned_history(self):
        """启动时把上次钉在桌面的周视图小组件放回桌面（不抢焦点）。"""
        if self._closing:
            return
        try:
            pinned = self.store.get_setting("history_pin_desktop", "0") == "1"
        except Exception:
            pinned = False
        if not pinned:
            return
        hw = self._ensure_history_window()
        if hw.isVisible():
            hw._sink_if_pinned()
        else:
            hw.show_desktop_widget()

    def _quick_add(self):
        title = self.quick_input.text().strip()
        if not title:
            return
        self.store.add_task(title)
        self.quick_input.clear()
        self.refresh_all()

    def _build_titlebar(self, parent):
        # 设计稿 panel-header：左标题+日期副标题，右 ＋−✕ 图标
        # 包一层 QFrame：拖拽窗口按真实控件几何判定，不再写死 78px
        self._titlebar = QFrame()
        self._titlebar.setObjectName("titleBar")
        bar = QHBoxLayout(self._titlebar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)

        self._app_badge = QLabel()
        self._app_badge.setPixmap(icons.app_pixmap(18))
        self._app_badge.setToolTip(
            f"今日待办 {__version__}\n数据目录：{self.store.storage_dir()}")
        bar.addWidget(self._app_badge)

        title = QLabel("今日待办")
        title.setObjectName("appTitle")
        title.setStyleSheet("font-weight:700;font-size:13px;")
        bar.addWidget(title)
        self._app_title = title

        self.date_lbl = QLabel()
        self.date_lbl.setObjectName("sub")
        bar.addWidget(self.date_lbl)
        bar.addStretch(1)

        self.add_btn = motion.FxButton()
        self.add_btn.setObjectName("iconBtn")
        self.add_btn.setFixedSize(30, 26)
        self._sync_add_tooltip()
        self.add_btn.clicked.connect(self.add_task)
        self._bind_icon(self.add_btn, "plus", "text", 16)
        bar.addWidget(self.add_btn)

        self.theme_btn = motion.FxButton()
        self.theme_btn.setObjectName("iconBtn")
        self.theme_btn.setFixedSize(30, 26)
        self.theme_btn.setToolTip("切换深浅主题")
        self.theme_btn.clicked.connect(self.toggle_theme)
        bar.addWidget(self.theme_btn)

        min_btn = motion.FxButton()
        min_btn.setObjectName("iconBtn")
        min_btn.setFixedSize(30, 26)
        min_btn.setToolTip("最小化")
        min_btn.clicked.connect(self.hide)
        self._bind_icon(min_btn, "minus", "text2", 16)
        bar.addWidget(min_btn)

        close_btn = motion.FxButton()
        close_btn.setObjectName("iconBtn")
        close_btn.setFixedSize(30, 26)
        close_btn.clicked.connect(self._on_close_requested)
        self._bind_icon(close_btn, "close", "text2", 16)
        self.close_btn = close_btn       # 工具提示随「关闭行为」设置变化
        bar.addWidget(close_btn)

        # panel-header 底部分隔线
        sep = QFrame()
        sep.setObjectName("headerSep")
        sep.setFixedHeight(1)
        parent.addWidget(self._titlebar)
        parent.addWidget(sep)

    # -------------------------------------------------------------- today
    def _build_today_page(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(4)

        # 增量列表：按任务 id 复用行，刷新时保持滚动位置
        self.task_view = TaskListView(self.store, self._make_row)
        self.task_view.add_requested.connect(self.add_task)
        lay.addWidget(self.task_view, 1)

        # 快速添加待办（仅今日页显示）
        quick_row = QHBoxLayout()
        quick_row.setSpacing(8)
        self.quick_input = QLineEdit()
        self.quick_input.setObjectName("quickInput")
        self.quick_input.setPlaceholderText("添加待办，回车确认…")
        self.quick_input.returnPressed.connect(self._quick_add)
        quick_row.addWidget(self.quick_input, 1)
        btn = motion.FxButton("添加")
        btn.setObjectName("primary")
        btn.clicked.connect(self._quick_add)
        quick_row.addWidget(btn)
        lay.addLayout(quick_row)
        return page

    def _build_search_page(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(6)

        # 搜索框（🔍 图标 + 输入，设计稿 .search-box）
        search_box = QWidget()
        search_box.setObjectName("searchBox")
        sb = QHBoxLayout(search_box)
        sb.setContentsMargins(10, 6, 10, 6)
        self.search_icon = QLabel()
        self._bind_pix(self.search_icon, "search", 15, "text2")
        sb.addWidget(self.search_icon)
        self.search_input = QLineEdit()
        self.search_input.setObjectName("searchInput")
        self.search_input.setPlaceholderText("搜索任务、备注、附件…（支持模糊匹配）")
        self.search_input.textChanged.connect(lambda: self._search_timer.start())
        sb.addWidget(self.search_input)
        lay.addWidget(search_box)

        # 结果排序口径直接写在列表上方：用户能预期高分优先、同日新→旧。
        self.search_summary = QLabel("")
        self.search_summary.setObjectName("searchSummary")
        self.search_summary.setWordWrap(True)
        self.search_summary.hide()
        lay.addWidget(self.search_summary)

        self.search_list = FlatTaskList(self._make_row)
        self.search_stack = QStackedWidget()
        self.search_stack.addWidget(self.search_list)

        # 空状态：一句引导 + 可点的搜索建议（点一下直接出结果）
        self.search_empty = QWidget()
        self.search_empty.setObjectName("searchEmpty")
        se = QVBoxLayout(self.search_empty)
        se.setContentsMargins(12, 28, 12, 12)
        se.setSpacing(8)
        se.addStretch(1)

        icon = QLabel()
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._bind_pix(icon, "search", 26, "text3")
        se.addWidget(icon)

        self.search_hint = QLabel("搜索任务标题、备注或附件名")
        self.search_hint.setObjectName("searchEmptyTitle")
        self.search_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.search_hint.setWordWrap(True)
        se.addWidget(self.search_hint)

        self.search_subs = QLabel("")
        self.search_subs.setObjectName("searchEmptySub")
        self.search_subs.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.search_subs.setWordWrap(True)
        se.addWidget(self.search_subs)

        self.search_chips = QWidget()
        chip_lay = QHBoxLayout(self.search_chips)
        chip_lay.setContentsMargins(0, 4, 0, 0)
        chip_lay.setSpacing(6)
        chip_lay.addStretch(1)
        for text in ("逾期", "今天", "附件", "已完成"):
            chip = QPushButton(text)
            chip.setObjectName("searchChip")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(
                lambda _=False, kw=text: self._apply_search_chip(kw))
            chip_lay.addWidget(chip)
        chip_lay.addStretch(1)
        se.addWidget(self.search_chips)
        se.addStretch(1)
        self.search_stack.addWidget(self.search_empty)
        lay.addWidget(self.search_stack, 1)
        self.search_stack.setCurrentWidget(self.search_empty)
        return page

    def _build_settings_page(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(6)

        # 自适应的设置列表：宽屏放左侧竖列表，窄屏自动改到顶部，
        # 不再用横向胶囊硬塞，也不让侧栏把设置内容挤窄。
        self.settings_nav = QWidget()
        self.settings_nav.setObjectName("settingsNavList")
        self._settings_nav_layout = QVBoxLayout(self.settings_nav)
        self._settings_nav_layout.setContentsMargins(6, 8, 6, 8)
        self._settings_nav_layout.setSpacing(2)
        self._nav_buttons: list[QPushButton] = []
        nav_items = [
            ("常规", "settings"),
            ("外观", "sun"),
            ("提醒", "bell"),
            ("快捷键", "spark"),
            ("关于", "note"),
        ]
        for idx, (label, icon_name) in enumerate(nav_items):
            btn = motion.FxButton(label)
            btn.setObjectName("settingsMenuItem")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(label)
            btn.setProperty("navIndex", idx)
            btn.setMinimumHeight(29)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding,
                              QSizePolicy.Policy.Fixed)
            self._bind_icon(btn, icon_name, "text2", 14)
            btn.clicked.connect(lambda _=False, i=idx: self._switch_settings(i))
            self._settings_nav_layout.addWidget(btn)
            self._nav_buttons.append(btn)
        self._settings_nav_layout.addStretch(1)
        if self._nav_buttons:
            self._nav_buttons[0].setChecked(True)

        # 每个分页单独放进滚动区：只有「当前这页装不下」时才出现滚动条。
        # 旧实现把 5 页塞进同一个 QStackedWidget，堆叠控件取最高那页的高度，
        # 短页面因此也能被滚轮带着上下漂（表现为「一个页面能滑动」）。
        self._settings_pages = [
            self._build_settings_general(),
            self._build_settings_appearance(),
            self._build_settings_reminder(),
            self._build_settings_shortcut(),
            self._build_settings_about(),
        ]
        self._settings_index = 0
        self._settings_scroll = QScrollArea()
        self._settings_scroll.setWidgetResizable(True)
        self._settings_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._settings_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._settings_scroll.viewport().setAutoFillBackground(False)
        self._settings_scroll.setWidget(self._settings_pages[0])
        self._settings_content = QWidget()
        self._settings_content.setObjectName("settingsContent")
        content_lay = QVBoxLayout(self._settings_content)
        content_lay.setContentsMargins(0, 0, 0, 0)
        content_lay.setSpacing(0)
        content_lay.addWidget(self._settings_scroll, 1)

        self._settings_split = QWidget()
        self._settings_split.setObjectName("settingsSplit")
        self._settings_split_layout = QBoxLayout(
            QBoxLayout.Direction.LeftToRight, self._settings_split)
        self._settings_split_layout.setContentsMargins(0, 0, 0, 0)
        self._settings_split_layout.setSpacing(10)
        self._settings_split_layout.addWidget(self.settings_nav)
        self._settings_split_layout.addWidget(self._settings_content, 1)
        lay.addWidget(self._settings_split, 1)

        self._settings_nav_width = None
        self._apply_settings_nav_layout(self.width())
        self._apply_settings_content_layout(self.width())
        return page

    def _apply_settings_nav_layout(self, width: int | None = None):
        """设置列表始终在左侧；窄窗口时收窄菜单，给右侧配置项留空间。"""
        if not hasattr(self, "_settings_split_layout"):
            return
        if width is None:
            width = self.width()
        compact = width < self.SETTINGS_NAV_COMPACT_BELOW
        nav_width = (self.SETTINGS_NAV_COMPACT_WIDTH if compact
                     else self.SETTINGS_NAV_WIDTH)
        if getattr(self, "_settings_nav_width", None) == nav_width:
            return
        self._settings_nav_width = nav_width
        self._settings_split_layout.setDirection(
            QBoxLayout.Direction.LeftToRight)
        self._settings_split_layout.setSpacing(8 if compact else 10)
        self.settings_nav.setFixedWidth(nav_width)

    def _apply_settings_content_layout(self, width: int | None = None):
        """窄窗口时配置行改为标签在上、控件在下，避免右侧内容被裁切。"""
        if not hasattr(self, "_setting_rows"):
            return
        if width is None:
            width = self.width()
        compact = width < self.SETTINGS_ROWS_STACK_BELOW
        if self._settings_rows_compact == compact:
            return
        self._settings_rows_compact = compact
        for row in self._setting_rows:
            lay = getattr(row, "_setting_layout", None)
            if lay is None:
                continue
            control = getattr(row, "_setting_control", None)
            if control is not None:
                initial_max = getattr(row, "_setting_control_initial_max",
                                      16777215)
                if compact:
                    if control.minimumWidth() != initial_max:
                        control.setMaximumWidth(min(initial_max, 130))
                else:
                    control.setMaximumWidth(initial_max)
            if compact:
                lay.setDirection(QBoxLayout.Direction.TopToBottom)
                lay.setSpacing(4)
                lay.setStretch(0, 0)
                lay.setStretch(1, 0)
            else:
                lay.setDirection(QBoxLayout.Direction.LeftToRight)
                lay.setSpacing(8)
                lay.setStretch(0, 1)
                lay.setStretch(1, 0)
            lay.invalidate()
        for lay in getattr(self, "_adaptive_button_rows", []):
            lay.setDirection(QBoxLayout.Direction.TopToBottom if compact
                             else QBoxLayout.Direction.LeftToRight)
            lay.setSpacing(6 if compact else 8)
            if lay.count():
                last = lay.count() - 1
                if lay.itemAt(last).spacerItem() is not None:
                    lay.setStretch(last, 0 if compact else 1)
            lay.invalidate()

    # ------------------------------------------------------- responsive
    def _nav_tool_label_width(self, text: str) -> int:
        """设置/搜索按钮带中文名时的宽度（图标 + 文字 + 内边距）。

        字级与 QPushButton#iconBtn 的 QSS 保持一致（fp-2、粗 600），
        否则量出来的宽度和实际渲染不匹配，会把行挤歪。
        """
        f = QFont(self.font())
        f.setPixelSize(max(10, int(self._font_px) - 2))
        f.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(f)
        return int(fm.horizontalAdvance(text) + 39)

    def _apply_view_row_layout(self, width: int | None = None):
        """页面够宽时给设置/搜索显示中文名字，不够宽时退回图标。"""
        if not hasattr(self, "btn_settings"):
            return
        if width is None:
            width = self.width()
        inner = max(0, int(width) - 28)   # body 左右边距各 14
        nav_w = self.nav_bar.sizeHint().width()
        w_set = self._nav_tool_label_width("设置")
        w_search = self._nav_tool_label_width("搜索")
        # 行内 3 个间距（页签 / 设置 / 搜索之间）
        show = inner >= nav_w + w_set + w_search + 3 * 6 + 2
        key = (show, int(self._font_px))
        if getattr(self, "_tool_label_key", None) == key:
            return
        self._tool_label_key = key
        self._tool_labels_shown = show
        for btn, text, w in ((self.btn_settings, "设置", w_set),
                             (self.btn_search, "搜索", w_search)):
            if show:
                btn.setText(text)
                btn.setFixedSize(w, 26)
            else:
                btn.setText("")
                btn.setFixedSize(30, 26)
            btn.setToolTip(text)
        if hasattr(self, "_view_row"):
            self._view_row.layout().invalidate()

    def _apply_titlebar_layout(self, width: int | None = None):
        """标题栏自适应：空间不足时先收起应用徽标，再收起应用名，保证日期星期完整。

        最小宽度下「2026-12-18 周五」必须完整显示；字体调大或缩放异常时，
        宁可暂时收起徽标/应用名，也不让日期被挤掉。
        """
        if self._app_title is None or not hasattr(self, "_app_badge"):
            return
        if width is None:
            width = self.width()
        bar_w = max(0, int(width) - 32)   # 窗口边距 + body 左右边距
        if bar_w <= 1:
            return
        gap = 8
        buttons = 4 * 30
        date_w = self.date_lbl.sizeHint().width() if self.date_lbl.text() else 0
        title_w = self._app_title.sizeHint().width()
        badge_w = self._app_badge.sizeHint().width() or 18

        def needed(show_badge: bool, show_title: bool) -> int:
            n = 1 + (1 if show_badge else 0) + (1 if show_title else 0) + 4
            return ((badge_w if show_badge else 0)
                    + (title_w if show_title else 0)
                    + date_w + buttons + n * gap)

        chosen = (False, False)
        for candidate in ((True, True), (False, True), (False, False)):
            if needed(*candidate) <= bar_w - 2:
                chosen = candidate
                break
        show_badge, show_title = chosen
        if self._titlebar_badge_shown != show_badge:
            self._titlebar_badge_shown = show_badge
            self._app_badge.setVisible(show_badge)
        if self._titlebar_title_shown != show_title:
            self._titlebar_title_shown = show_title
            self._app_title.setVisible(show_title)
        if hasattr(self, "_titlebar"):
            self._titlebar.layout().invalidate()

    def _apply_responsive_layout(self, width: int | None = None):
        self._apply_view_row_layout(width)
        self._apply_titlebar_layout(width)

    def _switch_settings(self, idx: int):
        pages = getattr(self, "_settings_pages", [])
        if not pages or not (0 <= idx < len(pages)):
            return
        sc = getattr(self, "_settings_scroll", None)
        if sc is not None and sc.widget() is not pages[idx]:
            old = sc.takeWidget()
            if old is not None:
                old.setParent(None)  # 页面对象留在 _settings_pages 里，切回来复用
            sc.setWidget(pages[idx])
        self._settings_index = idx
        for i, btn in enumerate(getattr(self, "_nav_buttons", [])):
            btn.setChecked(i == idx)
        self._fit_settings_page()
        motion.fade_in(pages[idx], 140)

    def _fit_settings_page(self):
        """当前页装得下就不让它滚：滚动位置归零，滚动条由 AsNeeded 自己隐藏。"""
        sc = getattr(self, "_settings_scroll", None)
        if sc is None or sc.widget() is None:
            return
        bar = sc.verticalScrollBar()
        if bar.maximum() <= 0:
            bar.setValue(0)

    def _settings_group(self, title: str = ""):
        """设置页的圆角分组卡片：顶部小标题 + 若干行/说明。"""
        card = QFrame()
        card.setObjectName("settingsGroup")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 11, 14, 11)
        lay.setSpacing(2)
        if title:
            lbl = QLabel(title)
            lbl.setObjectName("settingsGroupTitle")
            lay.addWidget(lbl)
            lay.addSpacing(4)
        return card, lay

    def _end_settings_group(self, card: QFrame):
        """组内最后一行设置项不画底部分隔线，收口更干净。"""
        lay = card.layout()
        if lay is None:
            return
        for i in range(lay.count() - 1, -1, -1):
            w = lay.itemAt(i).widget()
            if isinstance(w, QWidget) and w.objectName() == "settingRow":
                w.setProperty("tail", True)
                try:
                    w.style().unpolish(w)
                    w.style().polish(w)
                except Exception:
                    pass
                break

    def _build_settings_general(self):
        """常规设置：启动行为 + 数据管理。内容顶部对齐。"""
        panel = QWidget()
        page_lay = QVBoxLayout(panel)
        page_lay.setContentsMargins(4, 0, 4, 0)
        page_lay.setSpacing(10)
        card, lay = self._settings_group("窗口与启动")

        # 置顶显示
        self.topmost_check = ToggleSwitch("窗口置顶显示")
        self.topmost_check.setChecked(self.settings.get("topmost", "1") == "1")
        self.topmost_check.toggled.connect(self._on_topmost_change)
        lay.addWidget(self._setting_row("置顶显示", self.topmost_check))

        # 开机自启
        self.startup_check = ToggleSwitch("开机自启")
        self.startup_check.setChecked(self.settings.get("startup", "0") == "1")
        self.startup_check.toggled.connect(self._on_startup_change)
        # 1.3.70：开关下方那行常驻小字收进悬停提示——开关只表达「设置」，
        # 真实登记状态（已登记注册表/启动文件夹/计划任务、权限受限、待补登记）
        # 悬停这一行就能看全，页面不再被长说明撑出一段空白。
        self._startup_row = self._setting_row("开机自启", self.startup_check)
        lay.addWidget(self._startup_row)
        self._refresh_startup_hint()

        # 点关闭按钮之后做什么：用两个明确的选项，别让用户猜「关闭行为」
        self.close_mode_combo = NoWheelComboBox()
        self.close_mode_combo.addItems(["退出程序", "最小化到托盘"])
        # 默认「最小化到托盘」：点关闭不杀程序，提醒不中断（1.3.46 之后
        # 关窗卡死的根因已修，缩托盘不再留残留进程）
        self.close_mode_combo.setCurrentIndex(
            1 if self.settings.get("close_to_tray", "1") == "1" else 0)
        self.close_mode_combo.setMaximumWidth(150)
        self.close_mode_combo.currentIndexChanged.connect(self._on_close_mode_change)
        lay.addWidget(self._setting_row("点关闭按钮时", self.close_mode_combo))
        self.close_mode_hint = QLabel(
            "退出程序：直接关掉，提醒也停止。"
            "最小化到托盘：窗口收起，程序留在后台继续提醒。")
        self.close_mode_hint.setObjectName("hint")
        self.close_mode_hint.setWordWrap(True)
        lay.addWidget(self.close_mode_hint)

        # 逾期口径：默认「没截止日不算逾期」，老用户可切回按创建日判定
        self.overdue_check = ToggleSwitch("无截止日按逾期处理")
        self.overdue_check.setChecked(
            self.settings.get("overdue_no_due", "1") != "1")
        self.overdue_check.toggled.connect(self._on_overdue_rule_change)
        lay.addWidget(self._setting_row("无截止日算逾期", self.overdue_check))
        self._end_settings_group(card)
        page_lay.addWidget(card)

        # 数据管理：备份 + 导入（原页面底部全局按钮移入）
        card, lay = self._settings_group("数据与备份")
        backup_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        backup_row.setSpacing(8)
        btn_backup = QPushButton("备份数据")
        btn_backup.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        btn_backup.setMinimumWidth(0)
        btn_backup.clicked.connect(self._backup)
        backup_row.addWidget(btn_backup)
        btn_import = QPushButton("导入备份")
        btn_import.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        btn_import.setMinimumWidth(0)
        btn_import.clicked.connect(self._import_backup)
        backup_row.addWidget(btn_import)
        self._adaptive_button_rows.append(backup_row)
        lay.addLayout(backup_row)

        # 只显示文件名，完整路径放 tooltip，避免撑宽布局
        fname = os.path.basename(self.store.path)
        self.db_lbl = QLabel(f"数据库：{fname}")
        self.db_lbl.setObjectName("hint")
        self.db_lbl.setToolTip(self.store.path)
        self.db_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay.addWidget(self.db_lbl)

        # 数据存储位置（只读输入框：窄窗口下自动横向滚动/省略，不撑破布局）
        lay.addWidget(self._label("数据存储位置"))
        self.storage_path_lbl = self._path_view(self.store.storage_dir())
        lay.addWidget(self.storage_path_lbl)
        btn_storage = QPushButton("更改存储位置…")
        btn_storage.clicked.connect(self._change_storage)
        lay.addWidget(btn_storage)

        # 备份位置
        lay.addWidget(self._label("备份位置"))
        self.backup_path_lbl = self._path_view(self.store.backup_dir())
        lay.addWidget(self.backup_path_lbl)
        btn_backup_dir = QPushButton("更改备份位置…")
        btn_backup_dir.clicked.connect(self._change_backup)
        lay.addWidget(btn_backup_dir)
        self._end_settings_group(card)
        page_lay.addWidget(card)

        # 快捷方式（绿色版等效安装包能力：桌面 / 开始菜单）
        # 窄窗口下横排两个长按钮会超出，这里改纵向排列
        card, lay = self._settings_group("桌面快捷方式")
        btn_desktop = QPushButton("创建桌面快捷方式")
        btn_desktop.clicked.connect(lambda: self._create_shortcut("desktop"))
        lay.addWidget(btn_desktop)
        btn_start = QPushButton("开始菜单快捷方式")
        btn_start.clicked.connect(lambda: self._create_shortcut("startmenu"))
        lay.addWidget(btn_start)

        self._end_settings_group(card)
        page_lay.addWidget(card)
        page_lay.addStretch(1)
        return panel

    def _build_settings_appearance(self):
        """外观设置：主题模式 + 强调色 + 字体 + 透明度。内容顶部对齐。"""
        panel = QWidget()
        page_lay = QVBoxLayout(panel)
        page_lay.setContentsMargins(4, 0, 4, 0)
        page_lay.setSpacing(10)
        card, lay = self._settings_group("主题与配色")

        # 主题模式（原在常规设置，归属外观更合理）
        self.theme_combo = NoWheelComboBox()
        self.theme_combo.addItems(["深色", "浅色"])
        self.theme_combo.setCurrentIndex(0 if self.settings.get("theme", DEFAULT_THEME) == "dark" else 1)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_change)
        self.theme_combo.setMaximumWidth(150)
        lay.addWidget(self._setting_row("主题模式", self.theme_combo))

        # 背景颜色（浅色/深色主题各有一套可读性配色）
        self.bg_combo = NoWheelComboBox()
        self.bg_combo.addItems(list(BACKGROUNDS.keys()))
        cur_bg = self.settings.get("bg_style", "默认")
        idx = self.bg_combo.findText(cur_bg)
        self.bg_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.bg_combo.currentIndexChanged.connect(self._on_bg_change)
        self.bg_combo.setMaximumWidth(150)
        self.bg_combo.setToolTip("选择主窗与历史窗口的背景底色；深浅主题各有一套配色")
        lay.addWidget(self._setting_row("背景颜色", self.bg_combo))

        # 强调色
        self.accent_combo = NoWheelComboBox()
        self.accent_combo.addItems(["蓝色", "绿色", "紫色", "橙色"])
        cur = self.settings.get("accent", "蓝色")
        idx = self.accent_combo.findText(cur)
        self.accent_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.accent_combo.currentIndexChanged.connect(self._on_accent_change)
        self.accent_combo.setMaximumWidth(150)
        lay.addWidget(self._setting_row("强调色", self.accent_combo))
        self._end_settings_group(card)
        page_lay.addWidget(card)

        card, lay = self._settings_group("字体与显示")
        # 字体大小
        self.font_combo = NoWheelComboBox()
        self.font_combo.addItems(["小", "中", "大"])
        fs = self.settings.get("font_size", "中")
        idx = self.font_combo.findText(fs)
        self.font_combo.setCurrentIndex(idx if idx >= 0 else 1)
        self.font_combo.currentIndexChanged.connect(self._on_font_change)
        self.font_combo.setMaximumWidth(150)
        lay.addWidget(self._setting_row("字体大小", self.font_combo))

        # 背景透明（1.3.70 口径反转）：滑块值 = 透明度，0=不透明、100=最透。
        # 只调背景 alpha，文字保持清晰；与无操作淡出（整窗 30%）是两回事。
        self.opacity_slider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.opacity_slider.setRange(0, 100)
        self.opacity_slider.setMinimumWidth(70)
        op_val = self._bg_transparency()
        self.opacity_slider.setValue(op_val)
        self.opacity_slider.setToolTip(
            "0=不透明，100=背景最透：只把背景/卡片调透，文字始终清晰")
        op_box = QWidget()
        op_lay = QHBoxLayout(op_box)
        op_lay.setContentsMargins(0, 0, 0, 0)
        op_lay.setSpacing(6)
        op_lay.addWidget(self.opacity_slider, 1)
        self.opacity_value = PercentValueLabel(0, 100, op_val)
        op_lay.addWidget(self.opacity_value, 0)
        op_box.setMaximumWidth(190)
        self.opacity_slider.valueChanged.connect(self._on_opacity_change)
        self.opacity_value.valueEdited.connect(self.opacity_slider.setValue)
        lay.addWidget(self._setting_row("背景透明度", op_box))
        self._end_settings_group(card)
        page_lay.addWidget(card)

        card, lay = self._settings_group("自动淡出")
        # 无操作自动淡出：到时间后所有窗口降到所选「淡出程度」
        self.idle_combo = NoWheelComboBox()
        self.idle_combo.addItems(list(self.IDLE_CHOICES.keys()))
        cur_idle = self.settings.get(
            "idle_fade_minutes", self.IDLE_DEFAULT_MINUTES)
        idx = self.idle_combo.findText(
            next((k for k, v in self.IDLE_CHOICES.items() if v == cur_idle),
                 "2 分钟"))
        self.idle_combo.setCurrentIndex(idx if idx >= 0 else 2)
        self.idle_combo.setMaximumWidth(150)
        self.idle_combo.setToolTip(
            "无操作达到所选时间后，程序全部窗口淡出到下面的「淡出程度」；"
            "鼠标经过无变化，点击窗口内任意处恢复")
        self.idle_combo.currentIndexChanged.connect(self._on_idle_change)
        lay.addWidget(self._setting_row("无操作自动淡出", self.idle_combo))

        # 淡出程度：10–90%，默认 30%。数值越小越"隐形"。
        self.fade_slider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.fade_slider.setRange(self.IDLE_OPACITY_MIN,
                                  self.IDLE_OPACITY_MAX)
        self.fade_slider.setMinimumWidth(70)
        self.fade_slider.setValue(int(round(self._idle_opacity * 100)))
        self.fade_slider.setToolTip(
            "淡出后窗口保留多少不透明度：10% 近乎隐形，90% 只是轻淡；"
            "淡出时鼠标经过无变化，点击窗口内任意处恢复")
        fade_box = QWidget()
        fade_lay = QHBoxLayout(fade_box)
        fade_lay.setContentsMargins(0, 0, 0, 0)
        fade_lay.setSpacing(6)
        fade_lay.addWidget(self.fade_slider, 1)
        self.fade_value = PercentValueLabel(
            self.IDLE_OPACITY_MIN, self.IDLE_OPACITY_MAX,
            int(round(self._idle_opacity * 100)))
        fade_lay.addWidget(self.fade_value, 0)
        fade_box.setMaximumWidth(190)
        self.fade_slider.valueChanged.connect(self._on_idle_opacity_change)
        self.fade_value.valueEdited.connect(self.fade_slider.setValue)
        lay.addWidget(self._setting_row("淡出程度", fade_box))

        self.idle_hint = QLabel(self._idle_detail_hint_text())
        self.idle_hint.setObjectName("hint")
        self.idle_hint.setWordWrap(True)
        lay.addWidget(self.idle_hint)

        self._end_settings_group(card)
        page_lay.addWidget(card)
        page_lay.addStretch(1)
        return panel

    def _build_settings_reminder(self):
        """提醒设置。内容顶部对齐。"""
        panel = QWidget()
        page_lay = QVBoxLayout(panel)
        page_lay.setContentsMargins(4, 0, 4, 0)
        page_lay.setSpacing(10)
        card, lay = self._settings_group("通知与声音")

        # 声音提醒
        self.notify_check = ToggleSwitch("提醒通知")
        self.notify_check.setChecked(self.settings.get("notifications", "1") == "1")
        self.notify_check.toggled.connect(lambda v: (self.store.set_setting("notifications", "1" if v else "0"), self._update_settings()))
        lay.addWidget(self._setting_row("提醒通知", self.notify_check))

        # 提醒声音（可单独关闭，通知开着声音也可以关）
        self.sound_check = ToggleSwitch("提醒声音")
        self.sound_check.setChecked(self.settings.get("reminder_sound", "1") == "1")
        self.sound_check.toggled.connect(
            lambda v: (self.store.set_setting("reminder_sound", "1" if v else "0"),
                       self._update_settings()))
        lay.addWidget(self._setting_row("提醒声音", self.sound_check))
        self._end_settings_group(card)
        page_lay.addWidget(card)

        card, lay = self._settings_group("提醒节奏")
        # 重要事项间隔提醒：到点未完成的任务每隔 N 分钟再提醒（0=关闭）
        self.repeat_combo = NoWheelComboBox()
        self.repeat_combo.addItems(
            ["关闭", "每 5 分钟", "每 10 分钟", "每 30 分钟", "每 1 小时"])
        self.repeat_combo.setToolTip(
            "任务到点提醒后仍未完成时，按此间隔再次提醒，直到标记完成或延后")
        repeat_map = {"关闭": "0", "每 5 分钟": "5", "每 10 分钟": "10",
                      "每 30 分钟": "30", "每 1 小时": "60"}
        cur_repeat = self.store.get_setting(
            "important_repeat_interval",
            str(ReminderWorker.INTERVAL_DEFAULT))
        idx = list(repeat_map.values()).index(cur_repeat)             if cur_repeat in repeat_map.values() else 2
        self.repeat_combo.setCurrentIndex(idx)
        self.repeat_combo.currentIndexChanged.connect(self._on_repeat_change)
        self.repeat_combo.setMaximumWidth(150)
        lay.addWidget(self._setting_row("重要事项间隔提醒", self.repeat_combo))

        # 默认提醒方式
        self.remind_combo = NoWheelComboBox()
        self.remind_combo.addItems(["不提醒", "准时提醒", "提前 5 分钟", "提前 15 分钟", "提前 30 分钟", "提前 1 小时"])
        cur = self.settings.get("default_remind", "不提醒")
        idx = self.remind_combo.findText(cur)
        self.remind_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.remind_combo.currentIndexChanged.connect(self._on_remind_change)
        self.remind_combo.setMaximumWidth(150)
        lay.addWidget(self._setting_row("默认提醒", self.remind_combo))

        self._end_settings_group(card)
        page_lay.addWidget(card)
        page_lay.addStretch(1)
        return panel

    def _on_repeat_change(self, idx):
        vals = {"0": "0", "1": "5", "2": "10", "3": "30", "4": "60"}
        self.store.set_setting("important_repeat_interval", vals.get(str(idx), "10"))
        self._update_settings()

    def _build_settings_shortcut(self):
        """快捷键设置：每项带「可用 / 被占用」实时检测，冲突时禁止应用。"""
        from system_integration import DEFAULT_HOTKEYS

        panel = QWidget()
        page_lay = QVBoxLayout(panel)
        page_lay.setContentsMargins(4, 0, 4, 0)
        page_lay.setSpacing(10)
        card, lay = self._settings_group("全局快捷键")

        self._hk_edits: dict[str, QKeySequenceEdit] = {}
        self._hk_state_labels: dict[str, QLabel] = {}
        rows = [
            ("new", "新建任务"),
            ("search", "打开搜索"),
            ("show", "呼出主窗口"),
            ("week", "历史待办（周视图）"),
            ("month", "历史待办（月视图）"),
        ]
        self._hk_names = dict(rows)
        for action, desc in rows:
            e = QKeySequenceEdit()
            e.setMinimumWidth(80)
            e.setMaximumWidth(150)
            cur = self.store.get_setting(f"hotkey_{action}",
                                         DEFAULT_HOTKEYS.get(action, ""))
            e.setKeySequence(QKeySequence(cur))
            self._hk_edits[action] = e

            box = QWidget()
            vb = QVBoxLayout(box)
            vb.setContentsMargins(0, 0, 0, 0)
            vb.setSpacing(1)
            vb.addWidget(e)
            state = QLabel("待检测")
            state.setObjectName("hkState")
            state.setAlignment(Qt.AlignmentFlag.AlignRight)
            vb.addWidget(state)
            self._hk_state_labels[action] = state

            e.keySequenceChanged.connect(
                lambda *_, a=action: self._check_hotkey(a))
            lay.addWidget(self._setting_row(desc, box))

        self._hk_status = QLabel("点击输入框后按下新组合键；留空表示禁用。"
                                 "「被占用」的组合键来自其它程序（如 Word/Excel），请换一个。")
        self._hk_status.setObjectName("hint")
        self._hk_status.setWordWrap(True)
        lay.addWidget(self._hk_status)
        self._end_settings_group(card)
        page_lay.addWidget(card)

        btn_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        btn_row.setSpacing(7)
        btn_apply = QPushButton("应用更改")
        btn_apply.clicked.connect(self._apply_hotkeys)
        btn_row.addWidget(btn_apply)
        btn_reset = QPushButton("恢复默认")
        btn_reset.clicked.connect(self._reset_hotkeys)
        btn_row.addWidget(btn_reset)
        btn_row.addStretch(1)
        self._adaptive_button_rows.append(btn_row)
        page_lay.addLayout(btn_row)
        page_lay.addStretch(1)
        # 初次构建只做本地校验（格式/重复），不做系统探测：
        # 本应用的 HotkeyManager 往往已经注册了这些组合键，
        # 直接 probe 会把自己的注册误判成「被其它程序占用」。
        self._refresh_hotkey_states(probe=False)
        QTimer.singleShot(0, self._probe_hotkeys_later)
        return panel

    def _probe_hotkeys_later(self):
        """页面出现后再做系统级探测：临时释放本应用占用的键，避免自撞。"""
        manager = self.hotkey_manager
        try:
            if manager is not None:
                manager.stop()
            self._probe_guard = True
            self._refresh_hotkey_states(probe=True)
        finally:
            self._probe_guard = False
            if manager is not None:
                manager.start()

    def _set_hk_state(self, action: str, text: str, state: str):
        lbl = self._hk_state_labels.get(action)
        if lbl is None:
            return
        lbl.setText(text)
        lbl.setProperty("state", state)
        lbl.style().unpolish(lbl)
        lbl.style().polish(lbl)

    def _refresh_hotkey_states(self, probe: bool = False):
        for action in self._hk_edits:
            self._check_hotkey(action, probe=probe)

    def _check_hotkey(self, action: str, probe: bool = True) -> bool:
        """检查单个热键：格式、重复、本应用占用、其它程序占用。"""
        edit = self._hk_edits.get(action)
        if edit is None:
            return True
        seq = edit.keySequence().toString()
        if not seq:
            self._set_hk_state(action, "未设置（禁用）", "idle")
            return True

        from system_integration import parse_hotkey, probe_hotkey
        if parse_hotkey(seq) is None:
            self._set_hk_state(action, "格式不支持", "bad")
            return False

        for other, other_edit in self._hk_edits.items():
            if other != action and other_edit.keySequence().toString() == seq:
                self._set_hk_state(
                    action, "与「%s」重复" % self._hk_names.get(other, other), "bad")
                return False

        manager = self.hotkey_manager
        active = getattr(self, "_hk_active", {}) or {}
        if manager is not None:
            old = manager.bindings.get(action)
            if old == seq:
                if active.get(action, True):
                    self._set_hk_state(action, "本应用已启用", "ok")
                    return True
                self._set_hk_state(action, "被占用，请更换", "bad")
                return False
            for other, other_seq in manager.bindings.items():
                if other != action and other_seq == seq and active.get(other, True):
                    # 对方也在改走：应用时会先释放，允许
                    if self._hk_edits[other].keySequence().toString() != seq:
                        self._set_hk_state(action, "待应用（会释放）", "idle")
                        return True
                    self._set_hk_state(action, "本应用其它动作占用", "bad")
                    return False

        if not probe:
            self._set_hk_state(action, "待检测", "idle")
            return True
        ok, reason = probe_hotkey(seq)
        if ok:
            self._set_hk_state(action, reason, "ok")
        else:
            self._set_hk_state(action, "被占用，请更换", "bad")
        return ok

    def _sync_add_tooltip(self):
        key = self.store.get_setting("hotkey_new", "Ctrl+N")
        self.add_btn.setToolTip(f"新建任务 ({key})" if key else "新建任务")

    def _apply_hotkeys(self):
        from system_integration import parse_hotkey, probe_hotkey

        mapping = {a: e.keySequence().toString()
                   for a, e in self._hk_edits.items()}
        used = [v for v in mapping.values() if v]
        dup = sorted({v for v in used if used.count(v) > 1})
        if dup:
            self._hk_status.setText("存在重复热键：" + "、".join(dup) + "，请修改后重试")
            self._refresh_hotkey_states(probe=False)
            return

        manager = self.hotkey_manager
        # 先释放本应用当前占用的键，否则会把自己的绑定误判为“被占用”
        if manager is not None:
            manager.stop()
        bad = []
        for action, seq in mapping.items():
            if not seq:
                continue
            if parse_hotkey(seq) is None:
                bad.append(f"{self._hk_names.get(action, action)}={seq}（格式不支持）")
                self._set_hk_state(action, "格式不支持", "bad")
                continue
            ok, reason = probe_hotkey(seq)
            if not ok:
                bad.append(f"{self._hk_names.get(action, action)}={seq}（{reason}）")
                self._set_hk_state(action, "被占用，请更换", "bad")
            else:
                self._set_hk_state(action, "可用", "ok")

        if bad:
            if manager is not None:
                manager.start()  # 恢复旧绑定
            self._hk_status.setText(
                "以下快捷键已被其它程序占用，未应用：" + "；".join(bad)
                + "。请换成 Ctrl+Alt+… 这类组合。")
            return

        for a, v in mapping.items():
            self.store.set_setting(f"hotkey_{a}", v)
        if manager is not None:
            manager.bindings = dict(mapping)
            manager.start()
            self._hk_status.setText("正在重新注册快捷键…")
        else:
            self._hk_status.setText("已保存（重启程序后生效）")
        self._sync_add_tooltip()
        self._refresh_hotkey_states(probe=False)

    def _reset_hotkeys(self):
        from system_integration import DEFAULT_HOTKEYS

        for a, v in DEFAULT_HOTKEYS.items():
            self._hk_edits[a].setKeySequence(QKeySequence(v))
        self._apply_hotkeys()

    def on_hotkey_result(self, result: dict):
        """热键注册结果回显（HotkeyManager 注册完成后跨线程发来）。"""
        if not hasattr(self, "_hk_status"):
            return
        self._hk_active = dict(result)
        failed = [f"{self._hk_names.get(a, a)}="
                  f"{self.store.get_setting(f'hotkey_{a}', '?')}"
                  for a, ok in result.items() if not ok]
        self._refresh_hotkey_states(probe=False)
        if not failed:
            self._hk_status.setText("全部快捷键注册成功")
        else:
            self._hk_status.setText(
                "以下快捷键已被其它程序占用：" + "、".join(failed)
                + "。请改成 Ctrl+Alt+… 等组合，再点「应用更改」。")

    def _build_settings_about(self):
        """关于页：只留名称、版本、简介，紧凑居中。数据管理项已移至常规设置。"""
        panel = QWidget()
        page_lay = QVBoxLayout(panel)
        page_lay.setContentsMargins(4, 0, 4, 0)
        page_lay.setSpacing(10)
        page_lay.addStretch(1)
        card, lay = self._settings_group()
        card.setMaximumWidth(440)

        title = QLabel("今日待办")
        title.setObjectName("sectionTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(title)

        ver = QLabel(f"版本 {__version__}")
        ver.setObjectName("settingLabel")
        ver.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(ver)

        desc = QLabel("一款轻量的桌面便签式待办应用\n数据本地存储在 SQLite，支持周/月历史视图、附件、循环任务。")
        desc.setObjectName("hint")
        desc.setWordWrap(True)
        desc.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(desc)

        page_lay.addWidget(card, 0, Qt.AlignmentFlag.AlignHCenter)
        page_lay.addStretch(1)
        return panel

    def _create_shortcut(self, kind: str):
        from PySide6.QtWidgets import QMessageBox
        from system_integration import create_shortcut
        try:
            lnk = create_shortcut(kind)
            name = "桌面" if kind == "desktop" else "开始菜单"
            QMessageBox.information(self, "完成", f"已创建{name}快捷方式：\n{lnk}")
        except Exception as e:
            QMessageBox.warning(self, "创建失败", str(e))

    def _change_storage(self):
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        d = QFileDialog.getExistingDirectory(self, "选择数据存储位置", self.store.storage_dir())
        if not d:
            return
        try:
            new_path = self.store.move_storage(d)
            QMessageBox.information(self, "完成", f"数据已迁移到：\n{new_path}")
            self._update_settings()
            self.storage_path_lbl.setText(new_path)
            self.refresh_all()
        except Exception as e:
            QMessageBox.warning(self, "迁移失败", str(e))

    def _change_backup(self):
        from PySide6.QtWidgets import QFileDialog
        d = QFileDialog.getExistingDirectory(self, "选择备份位置", self.store.backup_dir())
        if not d:
            return
        self.store.set_backup_dir(d)
        self._update_settings()
        self.backup_path_lbl.setText(d)

    def _on_accent_change(self, idx):
        name = self.accent_combo.currentText()
        self.store.set_setting("accent", name)
        self._update_settings()
        self.apply_theme()
        self._flush_history_theme()

    def _on_bg_change(self, idx):
        name = self.bg_combo.currentText()
        self.store.set_setting("bg_style", name)
        self._update_settings()
        self.apply_theme()
        self._flush_history_theme()

    def _on_font_change(self, idx):
        name = self.font_combo.currentText()
        self.store.set_setting("font_size", name)
        self._update_settings()
        self._last_px = None  # 强制重新计算字号
        self._apply_scale(self.width(), force=True)

    def _on_remind_change(self, idx):
        self.store.set_setting("default_remind", self.remind_combo.currentText())
        self._update_settings()

    def _setting_row(self, label_text: str, control) -> QWidget:
        """一行设置项：左标签 + 右控件，底部 1px 分隔线（设计稿 .setting-row）。

        标签允许收缩省略，控件右对齐跟随视口收缩，窄窗口下不被裁切。
        """
        row = QWidget()
        row.setObjectName("settingRow")
        lay = QBoxLayout(QBoxLayout.Direction.LeftToRight, row)
        lay.setContentsMargins(0, 6, 0, 6)
        lay.setSpacing(8)
        lbl = ElidedLabel(label_text)
        lbl.setObjectName("settingLabel")
        lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        lbl.setSizePolicy(QSizePolicy.Policy.Expanding,
                          QSizePolicy.Policy.Preferred)
        lay.addWidget(lbl, 1)
        if isinstance(control, QCheckBox):
            control.setText("")
            control.setObjectName("switch")
            control.setFixedSize(44, 26)
        lay.addWidget(control, 0)
        row._setting_layout = lay
        row._setting_label = lbl
        row._setting_control = control
        row._setting_control_initial_max = control.maximumWidth()
        self._setting_rows.append(row)
        return row

    def _label(self, text):
        lbl = QLabel(text)
        lbl.setObjectName("formLabel")
        return lbl

    @staticmethod
    def _path_view(path: str) -> ElidedLabel:
        """路径标签：窄窗口下中间省略，完整路径放 tooltip，可选中复制。"""
        lbl = ElidedLabel(path, mode=Qt.TextElideMode.ElideMiddle)
        lbl.setObjectName("hint")
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return lbl

    def _build_tray_menu(self):
        self.tray_menu = RoundMenu()
        a_show = QAction("显示主窗口", self)
        a_show.setIcon(icons.icon_for("text2", "eye", 14))
        a_show.triggered.connect(self.show_window)
        a_add = QAction("添加任务", self)
        a_add.setIcon(icons.icon_for("text2", "plus", 14))
        a_add.triggered.connect(self.add_task)
        a_today = QAction("今日待办", self)
        a_today.setIcon(icons.icon_for("text2", "today", 14))
        a_today.triggered.connect(lambda: self.switch_view("today"))
        a_history = QAction("历史待办（周/月视图）", self)
        a_history.setIcon(icons.icon_for("text2", "history", 14))
        a_history.triggered.connect(lambda: self.open_history())
        a_settings = QAction("设置中心", self)
        a_settings.setIcon(icons.icon_for("text2", "settings", 14))
        a_settings.triggered.connect(lambda: self.switch_view("settings"))
        a_quit = QAction("退出应用", self)
        a_quit.setIcon(icons.icon_for("text2", "close", 14))
        a_quit.triggered.connect(self.quit_app)
        # 主题切换时由 _refresh_icons 按新主题文字色重刷图标
        self._tray_icon_specs = [
            (a_show, "eye"), (a_add, "plus"), (a_today, "today"),
            (a_history, "history"), (a_settings, "settings"), (a_quit, "close"),
        ]
        self.tray_menu.addAction(a_show)
        self.tray_menu.addAction(a_add)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction(a_today)
        self.tray_menu.addAction(a_history)
        self.tray_menu.addAction(a_settings)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction(a_quit)

    # ------------------------------------------------------------- actions
    def add_task(self):
        self._note_activity(force=True)
        dlg = TaskDialog(self.store, None, self)
        dlg.saved.connect(lambda t: self.refresh_all())
        dlg.finished.connect(dlg.deleteLater)   # 关闭即销毁，别越攒越多
        dlg.exec()
        self._note_activity(force=True)

    def open_detail(self, task_id: int):
        self._note_activity(force=True)
        dlg = TaskDetailDialog(self.store, task_id, self)
        dlg.updated.connect(lambda t: self.refresh_all())
        dlg.finished.connect(lambda _=0: self._note_activity(force=True))
        # 详情对话框比一般弹窗重得多（五个就地编辑面板 + 时间控件 + 历程），
        # 只挂到主窗口上当子窗口、关掉后 C++ 对象仍然活着——双击十次就是
        # 十个对话框常驻内存，这正是「后台越开越大」的来源。关闭即销毁。
        dlg.finished.connect(dlg.deleteLater)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.show()

    def switch_view(self, view: str, at_cursor: bool = False):
        idx = {"today": 0, "search": 1, "settings": 2}.get(view, 0)
        changed = self.tabs.currentIndex() != idx
        self.tabs.setCurrentIndex(idx)
        if changed:
            motion.fade_in(self.tabs.currentWidget(), 150)
        # 同步顶部视图切换按钮选中状态
        for key, btn in self.view_buttons.items():
            btn.setChecked(key == view)
        self.show_window(at_cursor=at_cursor)

    def show_window(self, at_cursor: bool = False):
        """呼出主窗口：确保显示、取消最小化、置于最前并取得焦点。

        托盘/快捷键呼出同样是「要用程序了」：如果正处于自动淡出，顺手唤回。
        快捷键传入 ``at_cursor=True``：窗口出现在鼠标附近，而不是旧位置。
        """
        if self._idle_faded:
            self._restore_opacity(animate=True)
        summon_window(self, at_cursor=at_cursor)

    def quit_app(self):
        """真正退出：先标记状态，避免关闭流程被重复触发。"""
        if getattr(self, "_quitting", False):
            return
        self._quitting = True
        try:
            self.request_quit.emit()
        except Exception:
            _log.debug("request_quit emit failed", exc_info=True)

    def _on_tab_changed(self, idx):
        self._current_view = ["today", "search", "settings"][idx]

    # ------------------------------------------------------------ refresh
    def refresh_all(self):
        self._refresh_today()
        self._do_search()
        self._update_date()
        self._sync_pin_btn()
        self._sync_undo_btn()

    def _sync_undo_btn(self):
        """撤销按钮：无可撤销动作时禁用。"""
        if hasattr(self, "undo_btn"):
            self.undo_btn.setEnabled(self.store.can_undo())

    def _undo_last(self):
        desc = self.store.undo_last()
        if desc:
            self.refresh_all()
            self._history_refresh_if_open()

    def keyPressEvent(self, event):
        """Ctrl+Z：撤销最近的删除/完成操作（文本框内的撤销由控件自身处理）。"""
        from PySide6.QtGui import QKeySequence
        if (event.matches(QKeySequence.Undo) and self.store.can_undo()
                and not isinstance(self.focusWidget(),
                                   (QLineEdit, QPlainTextEdit, QTextEdit))):
            self._undo_last()
            event.accept()
            return
        super().keyPressEvent(event)

    def _history_refresh_if_open(self):
        """若历史窗口开着，同步刷新周/月/日视图。

        改创建/完成时间、改备注、勾选完成都会走到这里：三页都重读，
        避免"刚改完，历史里还是旧数据"。
        """
        hw = getattr(self, "_history_win", None)
        if hw is None or not hw.isVisible():
            return
        refresh_all = getattr(hw, "refresh_all_pages", None)
        if callable(refresh_all):
            refresh_all()
        else:
            hw.refresh_week()
            hw.refresh_month()

    def _check_day_rollover(self):
        today = dt.date.today()
        if today != self._day_mark:
            self._day_mark = today
            self.refresh_all()

    def _update_date(self):
        today = dt.date.today()
        weeks = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
        self.date_lbl.setText(f"{today.isoformat()} {weeks[today.weekday()]}")
        self._apply_titlebar_layout()

    def _refresh_today(self):
        """把数据交给增量视图；行复用逻辑在 task_view.TaskListView 里。"""
        self.task_view.refresh({
            "today": self.store.today_tasks(),
            "planned": self.store.planned_tasks(),
            "overdue": self.store.overdue_tasks(),
            "done": self.store.done_tasks(limit=20, today_only=True),
        })

    def _make_row(self, task: dict) -> TaskRow:
        row = TaskRow(task)
        row.checked.connect(self._on_row_checked)
        row.open_requested.connect(self.open_detail)
        row.context_requested.connect(self._show_row_menu)
        return row

    def _tick_row_times(self):
        """30 秒心跳：只刷主页与搜索列表里活着的行（倒计时胶囊文案推进）。"""
        if getattr(self, "_closing", False):
            return
        for view in (getattr(self, "task_view", None),
                     getattr(self, "search_list", None)):
            if view is not None:
                try:
                    view.tick_times()
                except RuntimeError:   # 行/视图正在销毁的竞态：本轮跳过即可
                    pass

    # -------------------------------------------------- 任务行右键快捷编辑
    QUICK_REMIND = (("不提醒", 0), ("准时提醒", 1), ("提前 5 分钟", 2),
                    ("提前 15 分钟", 3), ("提前 30 分钟", 4), ("提前 1 小时", 5))
    QUICK_PLAN = (("今天", 0), ("明天", 1), ("三天后", 3))
    QUICK_START = (("今天", 0), ("明天", 1), ("三天后", 3))

    def _show_row_menu(self, task_id: int, global_pos):
        """右键菜单：计划时间 / 提醒 / 循环三类高频字段一步设好，即时落库。"""
        self._row_menu_anchor = QPoint(global_pos)
        menu = self._build_row_menu(task_id)
        if menu is not None:
            menu.exec(global_pos)

    def _build_row_menu(self, task_id: int) -> QMenu | None:
        """构造右键菜单（构建与显示分离：自检/复验只拿菜单不触发模态）。"""
        t = self.store.get_task(task_id)
        if t is None or self._closing:
            return None
        menu = RoundMenu(self)

        # 计划两项不再进二级菜单：点一下直接出日历，选完日期自动弹半点时间窗。
        # 日历会把开始限制在完成日之前、完成限制在开始日之后，时间窗再把
        # 同一天内会倒挂的半小时档置灰，因此正常操作不会造出倒挂计划。
        start_act = menu.addAction(
            icons.icon_for("text2", "calendar_start", 14), "计划开始时间")
        start_act.setToolTip(
            "打开日历选择计划开始日期，选完自动选时间（每 30 分钟一档）")
        start_act.triggered.connect(
            lambda _=False, i=task_id: QTimer.singleShot(
                0, lambda: self._open_quick_plan_picker(i, "start")))

        plan_act = menu.addAction(
            icons.icon_for("text2", "calendar", 14), "计划完成时间")
        plan_act.setToolTip(
            "打开日历选择计划完成日期，选完自动选时间（每 30 分钟一档）")
        plan_act.triggered.connect(
            lambda _=False, i=task_id: QTimer.singleShot(
                0, lambda: self._open_quick_plan_picker(i, "due")))

        clear_start_act = menu.addAction(
            icons.icon_for("text3", "close", 14), "清除计划开始")
        clear_start_act.setEnabled(bool(t.get("start_date")))
        clear_start_act.setToolTip("只取消计划开始时间，不动计划完成与提醒")
        clear_start_act.triggered.connect(
            lambda _=False, i=task_id: self._quick_set_start(i, clear=True))

        clear_plan_act = menu.addAction(
            icons.icon_for("text3", "close", 14), "清除计划完成")
        clear_plan_act.setEnabled(bool(t.get("due_date")))
        clear_plan_act.setToolTip("取消计划完成时间（提醒一并清除），不动开始时间")
        clear_plan_act.triggered.connect(
            lambda _=False, i=task_id: self._quick_set_plan(i, clear=True))

        # 提醒 / 重复仍然是子菜单。保住 Python 引用：PySide6 里临时包装
        # 被回收时可能连带删掉 C++ 对象。
        menu._quick_sub_menus = []

        rm = menu.addMenu("提醒")
        rm.menuAction().setIcon(icons.icon_for("text2", "bell", 14))
        menu._quick_sub_menus.append(rm)
        cur_idx = self._remind_idx_of(t)
        for name, idx in self.QUICK_REMIND:
            act = rm.addAction(name)
            act.setCheckable(True)
            act.setChecked(
                (idx == 0 and cur_idx == 0) or (idx > 0 and cur_idx == idx))
            act.triggered.connect(
                lambda _=False, i=task_id, k=idx: self._quick_set_remind(i, k))

        rp = menu.addMenu("重复")
        rp.menuAction().setIcon(icons.icon_for("text2", "repeat", 14))
        menu._quick_sub_menus.append(rp)
        names = {"": "不重复", "daily": "每日", "weekly": "每周",
                 "monthly": "每月"}
        cur = t.get("recurring") or ""
        for key in ("", "daily", "weekly", "monthly"):
            act = rp.addAction(names[key])
            act.setCheckable(True)
            act.setChecked(cur == key)
            act.triggered.connect(
                lambda _=False, i=task_id, k=key: self._quick_set_recur(i, k))

        menu.addSeparator()
        act = menu.addAction(icons.icon_for("text2", "eye", 14), "打开详情…")
        act.triggered.connect(lambda _=False, i=task_id: self.open_detail(i))

        act = menu.addAction(
            icons.icon("trash", 14, icons.role_color("danger")), "删除任务")
        act.triggered.connect(lambda _=False, i=task_id: self._quick_delete(i))
        return menu

    def _quick_delete(self, task_id: int):
        """右键删除：确认后落库，删除快照进撤销栈（左上角撤销按钮可找回）。"""
        t = self.store.get_task(task_id)
        if t is None or self._closing:
            return
        title = (t.get("title") or "")[:18] or "未命名"
        r = QMessageBox.question(
            self, "删除任务",
            f"确定删除「{title}」吗？\n删除后点左上角的撤销按钮可以找回。")
        if r == QMessageBox.StandardButton.Yes:
            self.store.delete_task(task_id)

    def _remind_idx_of(self, t: dict) -> int:
        """从任务还原提醒档位（与详情弹窗同一套差值口径）。"""
        ra = t.get("remind_at") or ""
        if not ra:
            return 0
        if not t.get("due_date"):
            return 1
        try:
            import datetime as dt
            due = dt.datetime.fromisoformat(
                f"{t['due_date']} {t.get('due_time') or '18:00'}:00")
            rem = dt.datetime.fromisoformat(ra)
            mins = int((due - rem).total_seconds() // 60)
            return {0: 1, 5: 2, 15: 3, 30: 4, 60: 5}.get(mins, 1)
        except ValueError:
            return 1

    def _quick_due_dt(self, t: dict) -> "dt.datetime":
        """取（或补一个默认的）计划完成时刻：提醒/循环都要锚在计划上。"""
        import datetime as dt
        if t.get("due_date"):
            try:
                return dt.datetime.fromisoformat(
                    f"{t['due_date']} {t.get('due_time') or '18:00'}:00")
            except ValueError:
                pass
        default = dt.datetime.combine(dt.date.today(), dt.time(18, 0))
        # 未设计划完成、但已有未来计划开始时：默认完成时刻放在开始之后 1 小时，
        # 避免快捷设提醒/循环顺手补出一个「开始晚于完成」的倒挂计划。
        if t.get("start_date"):
            try:
                sd = dt.datetime.combine(
                    dt.date.fromisoformat(t["start_date"]),
                    dt.time.fromisoformat(t.get("start_time") or "09:00"))
                if sd >= default:
                    return sd + dt.timedelta(hours=1)
            except ValueError:
                pass
        return default

    def _quick_due_allowed(self, t: dict, day: dt.date, due_time: str) -> bool:
        """一键改完成时间时检查是否早于已设的计划开始时间。"""
        if not t.get("start_date"):
            return True
        try:
            start_dt = dt.datetime.combine(
                dt.date.fromisoformat(t["start_date"]),
                dt.time.fromisoformat(t.get("start_time") or "09:00"))
            due_dt = dt.datetime.combine(
                day, dt.time.fromisoformat(due_time or "18:00"))
        except ValueError:
            return True
        return due_dt >= start_dt

    # ------------------------------------------------ 右键计划：日历 → 半点时间
    def _ensure_quick_plan_popups(self):
        """惰性创建右键计划的两级弹层并接好信号。"""
        if self._quick_calendar is None:
            cal = _CalendarPopup(self)
            cal.picked.connect(self._on_quick_plan_date_picked)
            self._quick_calendar = cal
        if self._quick_time_popup is None:
            pop = TimeSlotPopup(self)
            pop.picked.connect(self._on_quick_plan_time_picked)
            self._quick_time_popup = pop

    def _open_quick_plan_picker(self, task_id: int, kind: str,
                                anchor: QPoint | None = None):
        """右键计划：直接显示日历；日期选定后自动接半点时间选择。

        日历范围先挡住跨日倒挂（开始最晚到完成日、完成最早从开始日），
        同一天内的小时分钟由时间弹层置灰冲突档位（见
        _on_quick_plan_date_picked）。
        """
        if self._closing or kind not in ("start", "due"):
            return
        t = self.store.get_task(task_id)
        if t is None:
            return
        today = dt.date.today()
        if kind == "start":
            cur_date = QDate.fromString(
                t.get("start_date") or today.isoformat(), "yyyy-MM-dd")
        else:
            cur_date = QDate.fromString(
                t.get("due_date") or today.isoformat(), "yyyy-MM-dd")
        if not cur_date.isValid():
            cur_date = QDate(today.year, today.month, today.day)
        lo, hi = QDate(2000, 1, 1), QDate(2100, 12, 31)
        if kind == "start" and t.get("due_date"):
            qd = QDate.fromString(t["due_date"], "yyyy-MM-dd")
            if qd.isValid():
                hi = qd
        elif kind == "due" and t.get("start_date"):
            qs = QDate.fromString(t["start_date"], "yyyy-MM-dd")
            if qs.isValid():
                lo = qs
        # 选中的起点必须落在可选范围内：例如任务已有一个更早的完成日，
        # 打开「计划开始时间」时应落在完成日，而不是允许把开始放到今天
        # 造成倒挂。提交时还会再校验一次。
        if cur_date < lo:
            cur_date = lo
        if cur_date > hi:
            cur_date = hi
        if anchor is not None:
            at = QPoint(anchor)
        elif self._row_menu_anchor is not None:
            at = QPoint(self._row_menu_anchor)
        else:
            at = QPoint(self.x() + 80, self.y() + 110)
        self._quick_plan_ctx = {
            "task_id": task_id, "kind": kind, "date": cur_date, "anchor": at,
        }
        self._ensure_quick_plan_popups()
        if self._quick_time_popup is not None and self._quick_time_popup.isVisible():
            self._quick_time_popup.close()
        cal = self._quick_calendar
        cal.prepare(cur_date, lo, hi)
        move_popup_near(cal, at)
        cal.show()
        cal.raise_()
        cal.cal.setFocus()

    def _on_quick_plan_date_picked(self, date: QDate):
        """右键日历选定日期：算同一天的时间限制，下轮事件循环弹时间窗。"""
        ctx = self._quick_plan_ctx
        if ctx is None or not date.isValid() or self._closing:
            return
        ctx["date"] = QDate(date)
        task = self.store.get_task(ctx["task_id"])
        if task is None:
            self._quick_plan_ctx = None
            return
        kind = ctx["kind"]
        iso = date.toString("yyyy-MM-dd")
        default_time = "09:00" if kind == "start" else "18:00"
        raw_time = (task.get("start_time") if kind == "start"
                    else task.get("due_time")) or default_time
        current = QTime.fromString(raw_time, "HH:mm")
        if not current.isValid():
            current = QTime.fromString(default_time, "HH:mm")
        earliest = latest = None
        if kind == "start" and task.get("due_date") == iso:
            # 开始不能晚于结束：完成时刻之后的半点档置灰。
            latest = QTime.fromString(task.get("due_time") or "23:59", "HH:mm")
            if not latest.isValid():
                latest = None
        elif kind == "due" and task.get("start_date") == iso:
            # 完成不能早于开始：开始时刻之前的半点档置灰。
            earliest = QTime.fromString(task.get("start_time") or "09:00", "HH:mm")
            if not earliest.isValid():
                earliest = None
        at = QPoint(ctx["anchor"])

        def show_time():
            # 用户可能在这轮事件里另开了别的计划或关闭了窗口。
            if self._closing or self._quick_plan_ctx is not ctx:
                return
            self._ensure_quick_plan_popups()
            pop = self._quick_time_popup
            pop.prepare(date, current, earliest, latest, "每 30 分钟一档")
            move_popup_near(pop, at)
            pop.show()
            pop.raise_()

        # 当前日历要在 picked 信号返回后才关闭；延后一轮避免两个 Popup
        # 同时存在时 Qt 把刚打开的时间窗一起关掉。
        QTimer.singleShot(0, show_time)

    def _on_quick_plan_time_picked(self, t: QTime):
        """右键计划时间选定：日期 + 半点时间一起落库（取消任一步都不改）。"""
        ctx = self._quick_plan_ctx
        self._quick_plan_ctx = None
        if ctx is None or not t.isValid():
            return
        qd = ctx["date"]
        day = dt.date(qd.year(), qd.month(), qd.day())
        ok = self._quick_apply_plan_at(
            ctx["task_id"], ctx["kind"], day, t.toString("HH:mm"))
        if not ok and not self._closing:
            QMessageBox.information(
                self, "计划时间未修改",
                "这个时间会和另一端的计划倒挂（开始晚于结束），"
                "所以没有保存。请重新选择日期或时段。")

    def _quick_apply_plan_at(self, task_id: int, kind: str,
                             day: dt.date, time_text: str) -> bool:
        """按完整日期 + 时间写库（右键日历/时间弹层的最终提交点）。"""
        t = self.store.get_task(task_id)
        if t is None:
            return False
        if kind == "start":
            if not self._quick_start_allowed(t, day, time_text):
                return False
            self.store.update_task(
                task_id, start_date=day.isoformat(), start_time=time_text)
            return True
        if kind != "due" or not self._quick_due_allowed(t, day, time_text):
            return False
        fields = dict(due_date=day.isoformat(), due_time=time_text)
        # 已设过提醒的跟着新的计划时间挪，别留在已经过去的锚点上。
        idx = self._remind_idx_of(t)
        if idx > 0:
            delta = {1: 0, 2: 5, 3: 15, 4: 30, 5: 60}.get(idx, 0)
            try:
                base = dt.datetime.combine(day, dt.time.fromisoformat(time_text))
                fields["remind_at"] = (
                    base - dt.timedelta(minutes=delta)).strftime(
                        "%Y-%m-%d %H:%M:%S")
            except ValueError:
                pass
        self.store.update_task(task_id, **fields)
        return True

    def _quick_set_plan(self, task_id: int, days: int = 0,
                        clear: bool = False):
        t = self.store.get_task(task_id)
        if t is None:
            return
        if clear:
            self.store.update_task(task_id, due_date="", due_time="",
                                   remind_at="")
            return
        d = dt.date.today() + dt.timedelta(days=int(days))
        return self._quick_apply_plan_at(
            task_id, "due", d, t.get("due_time") or "18:00")

    def _quick_start_allowed(self, t: dict, day: dt.date,
                             start_time: str) -> bool:
        """一键设开始时间时检查是否与计划完成时间倒挂。"""
        try:
            start_dt = dt.datetime.combine(
                day, dt.time.fromisoformat(start_time or "09:00"))
        except ValueError:
            start_dt = dt.datetime.combine(day, dt.time(9, 0))
        if not t.get("due_date"):
            return True
        try:
            due_dt = dt.datetime.combine(
                dt.date.fromisoformat(t["due_date"]),
                dt.time.fromisoformat(t.get("due_time") or "23:59"))
        except ValueError:
            return True
        return start_dt <= due_dt

    def _quick_set_start(self, task_id: int, days: int = 0,
                         clear: bool = False) -> bool:
        """右键快捷设置计划开始时间；清除只动开始时间，不碰完成/提醒。"""
        t = self.store.get_task(task_id)
        if t is None:
            return False
        if clear:
            self.store.update_task(task_id, start_date="", start_time="")
            return True
        day = dt.date.today() + dt.timedelta(days=int(days))
        return self._quick_apply_plan_at(
            task_id, "start", day, t.get("start_time") or "09:00")

    def _quick_set_remind(self, task_id: int, idx: int):
        t = self.store.get_task(task_id)
        if t is None:
            return
        if idx == 0:
            self.store.update_task(task_id, remind_at="")
            return
        # 提醒必须依附计划：没计划时顺手补一个今天 18:00（与详情弹窗一致）
        due = self._quick_due_dt(t)
        delta = {1: 0, 2: 5, 3: 15, 4: 30, 5: 60}.get(idx, 0)
        import datetime as dt
        fields = dict(
            remind_at=(due - dt.timedelta(minutes=delta)
                       ).strftime("%Y-%m-%d %H:%M:%S"))
        if not t.get("due_date"):
            fields.update(due_date=due.date().isoformat(),
                          due_time=due.time().strftime("%H:%M"))
        self.store.update_task(task_id, **fields)

    def _quick_set_recur(self, task_id: int, key: str):
        t = self.store.get_task(task_id)
        if t is None:
            return
        import datetime as dt
        fields = dict(recurring=key,
                      recurring_days=("1,2,3,4,5" if key == "weekly" else ""))
        # 循环由计划日期锚定：没计划时顺手补今天 18:00（与详情弹窗一致）
        if key and not t.get("due_date"):
            due = self._quick_due_dt(t)
            fields.update(due_date=due.date().isoformat(),
                          due_time=due.time().strftime("%H:%M"))
        self.store.update_task(task_id, **fields)

    def _on_row_checked(self, task_id: int, done: bool):
        self.store.mark_done(task_id, done)
        if done:
            self.store.spawn_next_recurring(task_id)
        # 数据层已广播变更，视图由 _on_store_changed 统一刷新

    # -------------------------------------------------------------- search
    def _apply_search_chip(self, keyword: str):
        """点搜索建议：填入关键词并立即搜索。"""
        self.search_input.setText(keyword)
        self._do_search()

    def _do_search(self, *args):
        kw = self.search_input.text().strip()
        if not kw:
            self.search_list.set_tasks([])
            self.search_summary.hide()
            self.search_stack.setCurrentWidget(self.search_empty)
            self.search_hint.setText("搜索任务标题、备注或附件名")
            self.search_subs.setText("试试下面的快捷筛选，或直接输入关键词")
            self.search_chips.setVisible(True)
            return
        results = self.store.search_tasks(kw)
        self.search_list.set_tasks(results)
        if results:
            self.search_summary.setText(
                f"找到 {len(results)} 条 · 按匹配度优先，同分日期从新到旧 · "
                "标题/备注命中已高亮")
            self.search_summary.show()
            self.search_stack.setCurrentWidget(self.search_list)
            return
        # 有输入但没结果：保留空状态卡，换成"没找到"文案
        self.search_summary.hide()
        self.search_stack.setCurrentWidget(self.search_empty)
        self.search_hint.setText(f"没有找到「{kw}」相关任务")
        self.search_subs.setText("换个关键词试试，或点下面的建议")
        self.search_chips.setVisible(True)

    # ------------------------------------------------------- icons / events
    def _bind_icon(self, widget, name: str, role: str = "text2", size: int = 16):
        """给按钮挂主题化图标，主题切换时由 _refresh_icons 统一换色。

        motion.FxButton 自带悬停动效，自己管理图标名与取色，不进静态列表。
        """
        if isinstance(widget, motion.FxButton):
            widget.bind_icon(name, role, size)
            return
        self._icon_targets.append((widget, name, role, size))
        widget.setIcon(icons.icon_for(role, name, size))

    def _bind_pix(self, label: QLabel, name: str, size: int = 16,
                  role: str = "text2"):
        self._pix_targets.append((label, name, size, role))
        label.setPixmap(icons.pixmap(name, size, icons.role_color(role)))

    def _refresh_icons(self):
        for widget, name, role, size in list(self._icon_targets):
            widget.setIcon(icons.icon_for(role, name, size))
        for act, name in list(getattr(self, "_tray_icon_specs", [])):
            act.setIcon(icons.icon_for("text2", name, 14))
        for label, name, size, role in list(self._pix_targets):
            label.setPixmap(icons.pixmap(name, size, icons.role_color(role)))
        self._update_theme_btn()
        self._sync_pin_btn()

    def shutdown(self):
        """退出前停掉定时器、摘掉事件过滤器并退订数据层。

        否则窗口销毁后仍可能被 resize/move 事件重新拉起防抖定时器，
        在已关闭的数据库上反复刷新，既报错又拖慢事件循环。
        """
        self._closing = True
        try:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
        except Exception:
            _log.debug("removeEventFilter failed", exc_info=True)
        for timer in (getattr(self, "_refresh_timer", None),
                      getattr(self, "_scale_timer", None),
                      getattr(self, "_geom_timer", None),
                      getattr(self, "_search_timer", None),
                      getattr(self, "_day_timer", None),
                      getattr(self, "_idle_timer", None)):
            if timer is not None:
                timer.stop()
        self._stop_opacity_anim()
        popup = getattr(self, "_opacity_popup", None)
        if popup is not None:
            try:
                popup.close()
            except RuntimeError:
                pass
            self._opacity_popup = None
        off = getattr(self, "_store_off", None)
        if off is not None:
            try:
                off()
            except Exception:
                _log.debug("store unsubscribe failed", exc_info=True)
            self._store_off = None
        hw = getattr(self, "_history_win", None)
        if hw is not None:
            try:
                hw._save_geometry()
            except Exception:
                _log.debug("save history geometry failed", exc_info=True)

    def _on_store_changed(self, kind: str, task_id=None, **info):
        """数据层广播：合并刷新，避免勾选/编辑时多次重建界面。"""
        if self._closing:
            return
        if kind == "reloaded":
            self.settings = self.store.get_settings()
            self.apply_theme()
            self.apply_opacity()
        self._refresh_timer.start()
        # 历史窗口开着时同步刷新：改备注/改标题后，日视图里的描述不该停留在旧值
        self._history_refresh_if_open()

    def _on_close_requested(self):
        """点 X / Alt+F4 / 标题栏关闭按钮的统一下场。

        默认真正退出（否则任务管理器里一直挂着进程，用户会当成"关不掉的
        残留窗口"）；只有设置为「最小化到托盘」才缩到托盘后台跑。
        退出流程里会先隐藏窗口，用户立刻看到反应，不会"点了没动静"。
        """
        if getattr(self, "_quitting", False):
            return
        try:
            self._save_geometry()
        except Exception:
            _log.debug("save geometry failed", exc_info=True)
        try:
            to_tray = self.store.get_setting("close_to_tray", "1") == "1"
        except Exception:
            # 数据库已关闭/异常时按"退出"处理，绝不因此卡住关闭按钮
            _log.debug("read close_to_tray failed", exc_info=True)
            to_tray = False
        if to_tray:
            self._close_to_tray()
        else:
            self.hide()          # 先给反馈，再慢慢收尾
            self.quit_app()      # 由 quit_app 置退出标记并通知主程序收尾

    def _close_to_tray(self):
        """关闭到托盘：首次给出说明，避免用户以为程序没关掉。

        若系统托盘不可用（无通知区域/explorer 异常），隐藏窗口后将无处唤回，
        此时必须真正退出，否则会留下"看不见又关不掉"的残留进程。
        """
        self._save_geometry()
        tray = getattr(self, "tray", None)
        tray_ok = (tray is not None and tray.isVisible()
                   and QSystemTrayIcon.isSystemTrayAvailable())
        if not tray_ok:
            self.quit_app()
            return
        if self.store.get_setting("close_hint_shown", "0") != "1":
            self.store.set_setting("close_hint_shown", "1")
            if tray_ok:
                tray.showMessage(
                    "今日待办 仍在后台运行",
                    "已最小化到系统托盘；右键托盘图标 → 退出应用 才会真正退出。",
                    QSystemTrayIcon.MessageIcon.Information, 5000)
            else:
                QMessageBox.information(
                    self, "已最小化到托盘",
                    "今日待办 会继续在系统托盘运行，右键托盘图标 → 退出应用 才会真正退出。")
        self.hide()

    def _on_overdue_rule_change(self, checked: bool):
        self.store.set_setting("overdue_no_due", "0" if checked else "1")
        self.refresh_all()

    # -------------------------------------------------------------- settings
    def toggle_theme(self):
        """标题栏按钮：深浅主题一键切换。"""
        cur = self.settings.get("theme", DEFAULT_THEME)
        new = "light" if cur == "dark" else "dark"
        self._apply_theme_change(new)

    def _update_theme_btn(self):
        light = self.settings.get("theme", DEFAULT_THEME) == "light"
        if hasattr(self, "theme_btn"):
            name = "sun" if light else "moon"
            if isinstance(self.theme_btn, motion.FxButton):
                self.theme_btn.bind_icon(name, "text2", 16)
            else:
                self.theme_btn.setIcon(icons.icon_for("text2", name, 16))
            self.theme_btn.setToolTip("切换到深色主题" if light else "切换到浅色主题")

    def _on_theme_change(self, idx):
        theme = "dark" if idx == 0 else "light"
        self._apply_theme_change(theme)

    def _apply_theme_change(self, new: str):
        """统一处理主题切换：先持久化，再用一次交叉淡入换掉界面。"""
        try:
            self.store.set_setting("theme", new)
        except Exception:
            pass
        # 无论持久化是否成功，都更新内存设置
        self.settings["theme"] = new
        self._fade_theme_switch(new)

    def _commit_theme_change(self, new: str):
        """真正重建样式：主题 QSS、图标配色、历史窗口自绘配色。"""
        self.apply_theme()
        self._update_theme_btn()
        # 同步设置页下拉框
        if hasattr(self, "theme_combo"):
            self.theme_combo.blockSignals(True)
            self.theme_combo.setCurrentIndex(0 if new == "dark" else 1)
            self.theme_combo.blockSignals(False)
        # 历史窗口的样式重建/配色重算见 _flush_history_theme（淡入结束后补）

    def _fade_theme_switch(self, new: str):
        """盖旧画面快照 → 同步重建样式 → 快照淡出；不可见或取不到快照时直接切。"""
        if self._theme_fade is not None or not self.isVisible():
            self._commit_theme_change(new)
            self._flush_history_theme()
            return
        try:
            snapshot = self.grab()
        except Exception:
            self._commit_theme_change(new)
            self._flush_history_theme()
            return
        fade = _ThemeFade(self)
        fade.set_snapshot(snapshot)
        fade.setGeometry(self.rect())
        fade.show()
        fade.raise_()
        # 先把旧画面画进窗口后备缓冲：重建样式期间 Qt 不会重绘，屏幕停在旧画面上；
        # 重建结束后的第一次重绘就已经带着这层快照，所以不会闪出新主题。
        fade.repaint()
        self._theme_fade = fade
        try:
            self._commit_theme_change(new)
        finally:
            self._fade_overlay_out(fade)

    def _flush_history_theme(self):
        """补上被推迟的历史窗口样式重建（只在淡入结束后做一次）。"""
        if not self._hw_theme_dirty:
            return
        self._hw_theme_dirty = False
        hw = getattr(self, "_history_win", None)
        if hw is None:
            return
        qss = getattr(self, "_qss", "")
        if qss:
            hw.setStyleSheet(qss)
        hw.on_theme_changed()

    def _fade_overlay_out(self, fade: _ThemeFade):
        """快照 190ms 淡出（OutCubic），结束后销毁。"""
        anim = QPropertyAnimation(fade, b"fade", self)
        anim.setDuration(190)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def done():
            if self._theme_fade is fade:
                self._theme_fade = None
            self._theme_fade_anim = None
            fade.hide()
            fade.deleteLater()
            # 淡入结束后再补历史窗口的样式，避免点击后立刻卡住
            self._flush_history_theme()

        anim.finished.connect(done)
        self._theme_fade_anim = anim
        anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

    def _on_topmost_change(self, checked):
        self.store.set_setting("topmost", "1" if checked else "0")
        self._update_settings()
        self._apply_topmost()
        self._sync_pin_btn()
        self._sync_history_host_topmost()

    def _toggle_topmost(self):
        """底部固定按钮：切换置顶。"""
        cur = self.settings.get("topmost", "1") == "1"
        self.store.set_setting("topmost", "0" if cur else "1")
        self._update_settings()
        self._apply_topmost()
        self._sync_pin_btn()
        self._sync_history_host_topmost()

    def _sync_history_host_topmost(self):
        """主窗置顶切换后，普通历史窗同步成为同级置顶（免得被主窗盖住）。"""
        hw = getattr(self, "_history_win", None)
        if hw is not None:
            try:
                hw.sync_settings(self.settings)
            except RuntimeError:
                pass

    def _sync_pin_btn(self):
        """同步底部置顶按钮的状态（文字 + 高亮 + tooltip）。"""
        on = self.settings.get("topmost", "1") == "1"
        if hasattr(self, "pin_btn"):
            self.pin_btn.setChecked(on)
            self.pin_btn.setText("已置顶" if on else "置顶")
            self.pin_btn.setToolTip("已置顶，点击取消" if on else "点击让窗口始终置顶")
            self.pin_btn.setIcon(
                icons.icon_for("accent" if on else "text2", "pin", 14))
        if hasattr(self, "topmost_check"):
            self.topmost_check.blockSignals(True)
            self.topmost_check.setChecked(on)
            self.topmost_check.blockSignals(False)

    # ------------------------------------------------- opacity / idle fade
    # 两套透明度，口径不同，别混：
    #   背景透明（日常设置）：只缩放 QSS 背景色 alpha。界面口径「透明度 T」，
    #     0=不透明、100=最透；内部 _bg_pct 存背景 alpha 百分比，范围 10–100，
    #     T=100 时背景只剩 10% alpha——再透就完全看不见、摸不着（穿透）了，
    #     留一成底色保证窗口仍然可点可拖。
    #   无操作淡出：整窗 windowOpacity 临时降到「淡出程度」（idle_fade_opacity，
    #     默认 30%），鼠标经过无变化、点击唤回，临时状态，不改写上面两套设置。
    def _read_normal_opacity(self) -> float:
        """读取用户设置的背景 alpha（0.10–1.00）。旧档低于 10% 自动抬到 10%。"""
        try:
            raw = float(self.settings.get("opacity", "1"))
        except (TypeError, ValueError):
            raw = 1.0
        return max(0.10, min(1.0, raw))

    def _bg_transparency(self) -> int:
        """内部背景 alpha(%) → 界面口径的透明度：0=不透明，100=最透。"""
        return int(round((100.0 - float(self._bg_pct)) * 100.0 / 90.0))

    @staticmethod
    def _alpha_from_transparency(t) -> float:
        """透明度(0–100) → 背景 alpha(10–100)，与 _bg_transparency 严格互逆。"""
        return max(10.0, min(100.0, 100.0 - 0.9 * float(t)))

    def _idle_seconds_from_settings(self) -> int:
        raw = str(self.settings.get(
            "idle_fade_minutes", self.IDLE_DEFAULT_MINUTES))
        try:
            return max(0, int(raw)) * 60
        except (TypeError, ValueError):
            return int(self.IDLE_DEFAULT_MINUTES) * 60

    def _read_idle_opacity(self) -> float:
        """淡出程度：设置 idle_fade_opacity = 10–90（百分比），默认 30。"""
        try:
            raw = float(self.settings.get("idle_fade_opacity", "30"))
        except (TypeError, ValueError):
            raw = 30.0
        raw = max(float(self.IDLE_OPACITY_MIN),
                  min(float(self.IDLE_OPACITY_MAX), raw))
        return raw / 100.0

    def _idle_detail_hint_text(self) -> str:
        """设置页里那段淡出说明（随「淡出程度」即时更新）。"""
        pct = int(round(self._idle_opacity * 100))
        return (f"到达时间后所有窗口临时降到 {pct}% 不透明度（用上面的"
                "「淡出程度」调整）；淡出时鼠标经过窗口不会有任何变化，"
                "点击窗口内任意处才恢复（第一下只唤回，不会误触发按钮），"
                "也可用托盘图标或快捷键；不改写上面的背景透明度设置。")

    def _on_idle_opacity_change(self, value):
        """设置页「淡出程度」滑块：10–90%，即时生效并保存。"""
        value = max(self.IDLE_OPACITY_MIN, min(self.IDLE_OPACITY_MAX,
                                               int(value)))
        self._idle_opacity = value / 100.0
        try:
            self.store.set_setting("idle_fade_opacity", str(value))
        except Exception:
            _log.debug("persist idle fade opacity failed", exc_info=True)
        self.settings["idle_fade_opacity"] = str(value)
        if self._idle_faded:
            # 淡出进行中调整程度：立即应用到全部窗口
            self._set_all_window_opacity(self._idle_opacity, False, 0)
        self._sync_fade_controls()
        self._restart_idle_timer()

    def _sync_fade_controls(self):
        """同步「淡出程度」滑块/数值/说明文字（不触发 valueChanged）。"""
        pct = int(round(self._idle_opacity * 100))
        slider = getattr(self, "fade_slider", None)
        if slider is not None and not slider.isSliderDown():
            slider.blockSignals(True)
            slider.setValue(pct)
            slider.blockSignals(False)
        lbl = getattr(self, "fade_value", None)
        if lbl is not None:
            lbl.set_value(pct)
        hint = getattr(self, "idle_hint", None)
        if hint is not None:
            hint.setText(self._idle_detail_hint_text())
        self._sync_opacity_controls()

    def _stop_opacity_anim(self):
        anim = getattr(self, "_opacity_anim", None)
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass
            self._opacity_anim = None

    def _animate_opacity(self, target: float, ms: int = 520):
        """平滑过渡到目标不透明度；窗口不可见时直接应用。"""
        self._stop_opacity_anim()
        target = max(0.0, min(1.0, float(target)))
        if not self.isVisible() or self._closing:
            self.setWindowOpacity(target)
            return
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(max(1, int(ms)))
        anim.setStartValue(float(self.windowOpacity()))
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._opacity_anim = anim
        anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

    def _sync_opacity_controls(self):
        """同步设置滑块、页脚按钮和弹出面板上的显示值（透明度口径：0=不透明）。"""
        t = self._bg_transparency()
        slider = getattr(self, "opacity_slider", None)
        if slider is not None and not slider.isSliderDown():
            slider.blockSignals(True)
            slider.setValue(t)
            slider.blockSignals(False)
        if hasattr(self, "opacity_value"):
            self.opacity_value.set_value(t)
        btn = getattr(self, "opacity_btn", None)
        if btn is not None:
            if self._idle_faded:
                pct = int(round(self._idle_opacity * 100))
                btn.setText(f"已淡出 {pct}%")
                btn.setToolTip(
                    f"无操作：全部窗口已淡到 {pct}%；鼠标经过不会有变化，"
                    "点击窗口内任意处即恢复（第一下只唤回）；"
                    "也可用托盘图标或快捷键")
            else:
                btn.setText(f"背景透明 {t}%")
                btn.setToolTip("背景透明度：0=不透明，100=背景最透（文字始终清晰）")

    def _restart_idle_timer(self, force: bool = True):
        """重新开始空闲计时（仅在正常使用/可见且开启自动淡出时）。"""
        timer = getattr(self, "_idle_timer", None)
        if timer is None:
            return
        if self._idle_seconds <= 0 or self._closing or not self.isVisible():
            timer.stop()
            return
        timer.start(int(self._idle_seconds * 1000))
        self._idle_last_reset = time.monotonic()

    def _note_activity(self, force: bool = False):
        """有鼠标/键盘操作或编辑：退出淡出状态并推迟下次自动淡出。"""
        if self._closing or not hasattr(self, "_idle_timer"):
            return
        now = time.monotonic()
        if self._idle_faded:
            self._restore_opacity(animate=True, reset_timer=False)
        if not force and self._idle_timer.isActive():
            # 鼠标移动很密集：最多每秒重置一次计时器，避免无谓开销
            if now - getattr(self, "_idle_last_reset", 0.0) < 1.0:
                return
        self._restart_idle_timer()

    def _fade_windows(self) -> list:
        """自动淡出的覆盖范围：所有可见的主窗 / 历史窗 / 各类对话框。

        透明度弹窗 / 菜单（Popup）、消息气泡不属于「程序窗口本体」，
        不参与淡出。
        """
        out: list = []
        try:
            for w in QApplication.topLevelWidgets():
                if not isinstance(w, (QMainWindow, QDialog)):
                    continue
                try:
                    if w.isVisible() and not w.isMinimized():
                        out.append(w)
                except RuntimeError:
                    continue
        except Exception:
            return out
        return out

    def _on_idle_timeout(self):
        if self._closing or not self.isVisible() or self._idle_seconds <= 0:
            return
        popup = getattr(self, "_opacity_popup", None)
        if popup is not None and popup.isVisible():
            self._restart_idle_timer()
            return
        if QApplication.activePopupWidget() is not None:
            self._restart_idle_timer()
            return
        # 「打开着但没编辑」= 到点就淡——包括开着详情页/历史窗的情况，
        # 淡出会把所有窗口一起淡（1.3.69 起），不再是「有对话框就跳过」。
        self._enter_idle_fade(animate=True)

    def _set_all_window_opacity(self, target: float, animate: bool, ms: int):
        """把当前所有程序窗口的整窗不透明度统一调向 target。"""
        if animate and ms > 0:
            for w in self._fade_windows():
                try:
                    if w is self:
                        self._animate_opacity(target, ms)
                        continue
                    anim = QPropertyAnimation(w, b"windowOpacity", w)
                    anim.setDuration(max(1, int(ms)))
                    anim.setStartValue(float(w.windowOpacity()))
                    anim.setEndValue(float(target))
                    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                    anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
                    self._fade_anims.append(anim)
                except RuntimeError:
                    continue
            # 动画对象在播完后随窗口销毁；这里只收敛列表本身
            self._fade_anims = [a for a in self._fade_anims
                                if a is not None]
        else:
            self._stop_opacity_anim()
            for w in self._fade_windows():
                try:
                    w.setWindowOpacity(float(target))
                except RuntimeError:
                    continue

    def _enter_idle_fade(self, animate: bool = True):
        """达到无操作时间：程序所有窗口淡到「淡出程度」（默认 30% 可调）。

        1.3.72 起不再放开鼠标穿透、不再挂唤醒条：淡出的窗口照常接收事件，
        鼠标飘过不改变任何东西；点击（或滚轮/键盘）由应用级事件过滤器识别
        为「回来干活了」——第一下只负责唤回，不会落到控件上造成误操作。
        """
        if self._closing or self._idle_faded or not self.isVisible():
            return
        if not self._fade_windows():
            return
        self._idle_faded = True
        self._set_all_window_opacity(self._idle_opacity, animate, 650)
        self._sync_opacity_controls()

    def _restore_opacity(self, animate: bool = False,
                         reset_timer: bool = True):
        """从自动淡出恢复：所有窗口回到整窗不透明（背景透明设置不受影响）。"""
        if self._closing:
            return
        was_faded = self._idle_faded
        self._idle_faded = False
        if was_faded:
            self._set_all_window_opacity(1.0, animate, 230)
        else:
            self._stop_opacity_anim()
        self._sync_opacity_controls()
        if reset_timer:
            self._restart_idle_timer()

    def _set_normal_opacity(self, pct, persist: bool = True):
        """日常「背景透明」：只缩放背景 alpha，文字不透明，整窗仍 100%。

        pct 是内部口径（背景 alpha 10–100，可带小数）；界面一律经
        _alpha_from_transparency 换算后才进来。重建 QSS 会触发样式重抛光
        （几百毫秒），拖动滑块时不能逐格重建：先记数值 + 刷新显示，
        QSS 用 160ms 防抖落一次。淡出中改设置会先唤回。
        """
        pct = max(10.0, min(100.0, float(pct)))
        text = f"{pct / 100:.3f}"
        if persist:
            try:
                self.store.set_setting("opacity", text)
            except Exception:
                _log.debug("persist opacity failed", exc_info=True)
        self.settings["opacity"] = text
        self._bg_pct = pct
        if self._idle_faded:
            self._restore_opacity(animate=True, reset_timer=False)
        self._sync_opacity_controls()
        self._bg_apply_timer.start()
        self._restart_idle_timer()

    def _on_opacity_change(self, value):
        """设置页背景透明滑块：0=不透明，100=最透。"""
        self._set_normal_opacity(self._alpha_from_transparency(value))

    def _on_quick_opacity(self, value):
        """页脚透明度弹窗滑块/预设：即时生效并保存（透明度口径）。"""
        self._set_normal_opacity(self._alpha_from_transparency(value))

    def _idle_hint_text(self) -> str:
        if self._idle_seconds <= 0:
            return "当前未开启自动淡出。窗口会一直保持上面的背景透明度。"
        minutes = self._idle_seconds // 60
        pct = int(round(self._idle_opacity * 100))
        return (f"无操作 {minutes} 分钟后，程序全部窗口淡出到 {pct}%；"
                "鼠标经过不会有变化，点击窗口内任意处恢复（第一下只唤回），"
                "或用托盘图标、快捷键。")

    def _open_opacity_popup(self):
        """页脚透明度按钮：在按钮上方弹出滑块面板。"""
        if self._closing:
            return
        self._note_activity(force=True)
        popup = getattr(self, "_opacity_popup", None)
        if popup is None:
            popup = _OpacityPopup(self)
            popup.changed.connect(self._on_quick_opacity)
            self._opacity_popup = popup
        # 面板实底：不能跟着主窗背景透明度透出下面的内容
        popup.setStyleSheet(self._popup_qss())
        pct = self._bg_transparency()
        popup.set_state(pct, self._idle_hint_text())
        popup.adjustSize()
        btn = getattr(self, "opacity_btn", None)
        if btn is not None:
            top_left = btn.mapToGlobal(btn.rect().topLeft())
            x = top_left.x() + btn.width() // 2 - popup.width() // 2
            y = top_left.y() - popup.height() - 8
        else:
            x, y = self.x(), self.y()
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 8, min(x, avail.right() - popup.width() - 8))
            y = max(avail.top() + 8, min(y, avail.bottom() - popup.height() - 8))
        popup.move(x, y)
        popup.show()
        popup.raise_()

    def _on_idle_change(self, idx):
        """外观设置：修改无操作自动淡出时间（或关闭）。"""
        text = self.idle_combo.currentText()
        minutes = self.IDLE_CHOICES.get(text, self.IDLE_DEFAULT_MINUTES)
        try:
            self.store.set_setting("idle_fade_minutes", minutes)
        except Exception:
            _log.debug("persist idle fade failed", exc_info=True)
        self.settings["idle_fade_minutes"] = minutes
        self._idle_seconds = self._idle_seconds_from_settings()
        # 设置变化时先回到正常透明度，再按新时长重新计时
        self._restore_opacity(animate=False, reset_timer=False)
        if self._idle_seconds > 0:
            self._restart_idle_timer()
        else:
            self._idle_timer.stop()
        popup = getattr(self, "_opacity_popup", None)
        if popup is not None and popup.isVisible():
            popup.hint.setText(self._idle_hint_text())

    def _on_close_mode_change(self, idx: int):
        """「点关闭按钮时」切换：0=退出程序，1=最小化到托盘。"""
        val = "1" if idx == 1 else "0"
        self.store.set_setting("close_to_tray", val)
        self.settings["close_to_tray"] = val
        self._sync_close_hint()

    def _sync_close_hint(self):
        btn = getattr(self, "close_btn", None)
        if btn is None:
            return
        if self.settings.get("close_to_tray", "1") == "1":
            btn.setToolTip("最小化到托盘（程序继续在后台运行）")
        else:
            btn.setToolTip("退出程序")

    def _on_startup_change(self, checked):
        ok, detail = self._apply_startup(checked)
        if not ok:
            # 写不进去就不装成功：勾选回滚，把真实原因摆给用户看
            self.startup_check.blockSignals(True)
            self.startup_check.setChecked(not checked)
            self.startup_check.blockSignals(False)
            self.store.set_setting("startup", "1" if not checked else "0")
            self._update_settings()
            self._refresh_startup_hint()
            autostart.log_state("手动设置自启失败：" + detail,
                                self._autostart_log_dir())
            # 勾选没成功也把「想要自启」记下来：等下一次权限正常的启动自动补登记，
            # 用户只需要勾过一次，不用每次开机都自己点开关。
            self.store.set_setting("startup_want", "1" if checked else "0")
            note = autostart.permission_note()
            tip = autostart.advice_text()
            # 只有真被系统拒了才现生成兜底脚本（1.3.71：平时目录里没有它）
            generated = False
            try:
                generated = bool(autostart.write_helper_scripts())
            except Exception:
                _log.debug("生成自启兜底脚本失败", exc_info=True)
            if generated:
                tip += "\n\n（已在程序目录里生成「开机自启设置.cmd」，" \
                    "双击后按 1 即可）"
            box = QMessageBox(QMessageBox.Icon.Warning, "开机自启没设置成功",
                              f"没能{'登记' if checked else '取消'}开机自启：\n"
                              f"{detail}\n\n{tip}", parent=self)
            fix_btn = None
            open_btn = None
            if note and autostart.uac_disabled():
                # UAC 关着，提权按钮点也没用，直接给个能打开目录的
                open_btn = box.addButton("打开程序文件夹",
                                         QMessageBox.ButtonRole.AcceptRole)
            elif note:
                fix_btn = box.addButton("以管理员权限登记",
                                        QMessageBox.ButtonRole.AcceptRole)
            box.addButton("知道了", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if open_btn is not None and clicked is open_btn:
                from PySide6.QtCore import QUrl
                from PySide6.QtGui import QDesktopServices
                QDesktopServices.openUrl(
                    QUrl.fromLocalFile(str(autostart.program_dir())))
            elif fix_btn is not None and clicked is fix_btn:
                ok2, detail2 = self._elevate_autostart(checked)
                if ok2:
                    QMessageBox.information(
                        self, "已请求管理员权限",
                        "请在系统弹窗里点「是」。登记完成后回到这里，把"
                        "「开机自启」重新勾选一次即可。")
                else:
                    QMessageBox.warning(self, "提权失败", detail2)
            return
        self.store.set_setting("startup", "1" if checked else "0")
        self.store.set_setting("startup_want", "1" if checked else "0")
        self._update_settings()
        self._refresh_startup_hint()
        autostart.log_state(f"手动{'开启' if checked else '关闭'}自启成功：{detail}",
                            self._autostart_log_dir())

    def _backup(self):
        path = self.store.backup()
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.information(self, "备份完成", f"已备份到：\n{path}")

    def _import_backup(self):
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        start = self.store.backup_dir()
        path, _ = QFileDialog.getOpenFileName(
            self, "选择要导入的备份文件", start, "今日待办 备份 (*.zip *.db);;所有文件 (*.*)")
        if not path:
            return
        ret = QMessageBox.question(
            self, "导入备份",
            f"将用该备份覆盖当前全部数据（待办、历程、设置）。\n"
            f"覆盖前会自动备份当前数据，误操作可再导回。\n\n"
            f"{os.path.basename(path)}\n\n确定导入？")
        if ret != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.restore(path)
        except Exception as e:
            QMessageBox.critical(self, "导入失败", f"导入失败：\n{e}")
            return
        # 备份里的设置已生效，重新拉取并联动主题
        self._update_settings()
        self._apply_theme_change(self.settings.get("theme", DEFAULT_THEME))
        self.apply_opacity()
        if self.settings.get("startup") == "1":
            self._sync_autostart()   # 备份里开着自启，登记要跟着当前 exe 走
        self.refresh_all()
        QMessageBox.information(self, "导入完成", f"已从备份恢复：\n{path}")

    def _update_settings(self):
        self.settings = self.store.get_settings()

    def _elevate_autostart(self, enable: bool):
        """权限受限时的兜底：请管理员权限的实例去写登记。"""
        try:
            return run_elevated("--fix-autostart" if enable else "--fix-autostart-off")
        except Exception as e:
            _log.warning("请求提权登记自启失败", exc_info=True)
            return False, f"{e}"

    def _apply_startup(self, enable: bool):
        """开启/关闭开机自启，返回 (是否成功, 渠道或失败原因)。

        先写注册表 Run 键并回读校验，被拒时降级为启动文件夹快捷方式。
        旧实现是 except Exception: pass，写失败也显示已勾选，用户只能看到"不生效"。
        """
        try:
            return autostart.apply(enable)
        except Exception as e:  # 兜底：自启失败不该拖垮设置页
            logging.getLogger(__name__).warning("设置开机自启异常", exc_info=True)
            return False, f"{e}"

    def _autostart_log_dir(self) -> str:
        """自启诊断日志落在数据目录，和 tododesk.db 放一起。"""
        try:
            return os.path.dirname(os.path.abspath(self.store.path))
        except Exception:
            return ""

    def _refresh_startup_hint(self):
        """把开机自启的真实状态写进这一行的悬停提示，并让开关跟真实状态一致。

        旧实现勾选框画的是「设置值」：登记被拒时勾选当场回滚，但下次打开设置
        又按设置值画成亮的，看起来像登记成功了。
        """
        try:
            text = autostart.status_text()
        except Exception:
            text = ""
        try:
            registered = self._sync_startup_check()
            wanted = self.settings.get(
                "startup_want", self.settings.get("startup", "0")) == "1"
            if not registered and wanted:
                text = (text + "\n上次勾选没登记成功：等一次权限正常的启动会自动补登记；"
                        "登记被拒时程序会在目录里生成「开机自启设置.cmd」，双击按 1 即可。")
        except Exception:
            registered = False
        if not text:
            text = "打开后写入开机启动项，登录 Windows 时自动启动到托盘"
        for w in (getattr(self, "_startup_row", None),
                  getattr(self, "startup_check", None)):
            if w is not None:
                try:
                    w.setToolTip(text)
                except RuntimeError:
                    pass

    def _sync_startup_check(self) -> bool:
        """勾选框只反映「真的会开机启动」：写不进去就不许亮着。"""
        box = getattr(self, "startup_check", None)
        try:
            st = autostart.state()
            on = bool(st.get("run_ok") or st.get("lnk_ok") or st.get("task_ok")
                      or st.get("alive"))
        except Exception:
            return False
        if box is not None:
            box.blockSignals(True)
            box.setChecked(on)
            box.blockSignals(False)
        try:
            if (self.settings.get("startup", "0") == "1") != on:
                self.store.set_setting("startup", "1" if on else "0")
                self._update_settings()
        except Exception:
            pass
        return on

    def _sync_autostart(self):
        """自愈：设置里开着自启，就确保登记的是当前 exe（换版本目录后旧路径失效）。"""
        try:
            ok, detail = autostart.sync()
            autostart.log_state(f"启动自检：{detail}｜{autostart.diagnose()}",
                                self._autostart_log_dir())
            if ok and detail != "已就绪":
                logging.getLogger(__name__).info("开机自启已修正：%s", detail)
            elif not ok:
                logging.getLogger(__name__).warning("开机自启自愈失败：%s", detail)
                tray = getattr(self, "tray", None)
                if tray is not None and tray.isVisible():
                    if autostart.blocked_by_permissions():
                        # 真被权限拒了才现生成兜底脚本（1.3.71：平时目录干净）
                        got = False
                        try:
                            got = bool(autostart.write_helper_scripts())
                        except Exception:
                            _log.debug("生成自启兜底脚本失败", exc_info=True)
                        if got:
                            how = (f"已在程序目录生成「{autostart.HELPER_SCRIPT}」，"
                                   "双击按 1 即可登记（比在程序里点开关更省事）。")
                        else:
                            how = "可在设置里重新勾选「开机自启」补登记。"
                    else:
                        how = "可在设置里重新勾选「开机自启」补登记。"
                    tray.showMessage("开机自启没生效", f"{detail}。{how}",
                                     QSystemTrayIcon.MessageIcon.Warning, 8000)
        except Exception:
            logging.getLogger(__name__).warning("开机自启自愈异常", exc_info=True)

    def _retry_startup(self):
        """上次勾选时权限受限没登记成，这次权限正常就补上（用户只需勾一次）。"""
        try:
            if self.settings.get("startup") == "1":
                return
            ok, detail = autostart.apply(True)
            autostart.log_state(
                f"补登记自启：{detail}｜{autostart.diagnose()}",
                self._autostart_log_dir())
            if not ok:
                if autostart.blocked_by_permissions():
                    # 补登记又被权限拒：这时才把兜底脚本放进目录
                    try:
                        autostart.write_helper_scripts()
                    except Exception:
                        _log.debug("生成自启兜底脚本失败", exc_info=True)
                return
            self.store.set_setting("startup", "1")
            self.store.set_setting("startup_want", "1")
            self._update_settings()
            box = getattr(self, "startup_check", None)
            if box is not None:
                box.blockSignals(True)
                box.setChecked(True)
                box.blockSignals(False)
            self._refresh_startup_hint()
            logging.getLogger(__name__).info("开机自启补登记成功：%s", detail)
        except Exception:
            logging.getLogger(__name__).warning("补登记开机自启异常", exc_info=True)

    def _log_boot_env(self):
        """把本次启动的权限环境写进 autostart.log（一行，便于事后定位）。"""
        try:
            autostart.log_state(f"启动环境：{autostart.diagnose()}",
                                self._autostart_log_dir())
        except Exception:
            logging.getLogger(__name__).info("环境留档失败", exc_info=True)

    def _adopt_external_startup(self):
        """双击 .cmd 登记过自启：把设置补成「开」，让开关和实际状态一致。"""
        try:
            if self.settings.get("startup") == "1":
                return
            st = autostart.state()
            if not (st.get("run_ok") or st.get("lnk_ok") or st.get("task_ok")):
                return
            self.store.set_setting("startup", "1")
            self.store.set_setting("startup_want", "1")
            self._update_settings()
            box = getattr(self, "startup_check", None)
            if box is not None:
                box.blockSignals(True)
                box.setChecked(True)
                box.blockSignals(False)
            self._refresh_startup_hint()
            logging.getLogger(__name__).info("已按系统里的登记把「开机自启」同步为开")
        except Exception:
            logging.getLogger(__name__).warning("同步自启登记状态异常", exc_info=True)

    # -------------------------------------------------------------- theme
    def _popup_qss(self) -> str:
        """弹层专用 QSS：背景不随「背景透明度」缩放。

        透明度弹窗/日历/周月选择器是悬在别的内容上面的小面板，自身必须
        实底——跟着主窗的缩放色会透出背后的文字，糊成一团（1.3.70 视觉
        复验确认）。
        """
        from theme import build_qss
        c = resolve_palette(
            self.settings.get("theme", DEFAULT_THEME),
            self.settings.get("accent", "蓝色"),
            self.settings.get("bg_style", "默认"),
        )
        return build_qss(c, getattr(self, "_font_px", 14))

    def _build_window_qss(self) -> str:
        """按当前主题/强调/背景 + 背景透明度拼窗口级 QSS。

        with_bg_alpha 只缩放背景类颜色（卡片、输入框、悬停底…），
        文字色原样保留——日常「背景透明」不糊字的实现点。
        """
        from theme import build_qss, with_bg_alpha
        c = resolve_palette(
            self.settings.get("theme", DEFAULT_THEME),
            self.settings.get("accent", "蓝色"),
            self.settings.get("bg_style", "默认"),
        )
        self._palette = c
        # 弹层用原色版（背景不缩放）；build_qss 自带缓存，不重复拼串
        import theme as _theme
        _theme.POPUP_QSS = build_qss(c, getattr(self, "_font_px", 14))
        _theme.POPUP_PALETTE = c
        return build_qss(with_bg_alpha(c, getattr(self, "_bg_pct", 100)),
                         getattr(self, "_font_px", 14))

    def _refresh_bg_qss(self):
        """背景透明改完后只重建 QSS 并挂回各窗口（比整套 apply_theme 轻）。"""
        if self._closing:
            return
        qss = self._build_window_qss()
        self._qss = qss
        self.setStyleSheet(qss)
        hw = getattr(self, "_history_win", None)
        menu = getattr(self, "tray_menu", None)
        for holder in (hw, menu):
            if holder is None:
                continue
            try:
                if holder is hw and not holder.isVisible():
                    continue
                # 托盘菜单悬在桌面上：用不缩放的实底 QSS，别透出背后内容
                holder.setStyleSheet(self._popup_qss() if holder is menu
                                     else qss)
            except RuntimeError:
                pass

    def apply_theme(self):
        qss = self._build_window_qss()
        c = self._palette
        # 只把样式表挂在主窗口上：QSS 会向子控件、对话框、菜单、工具提示传播，
        # 而 QApplication.setStyleSheet 会重新抛光进程里所有窗口的所有控件
        # （含隐藏的历史窗口），实测一次要 1.5–4 秒，非常卡。
        self._qss = qss
        self.setStyleSheet(qss)
        # 历史窗口可见时也不在点击响应里抛光（544 个控件约 0.6 秒）：
        # 先标记，等主窗淡入结束再补，让主题切换手感先跟上。
        hw = getattr(self, "_history_win", None)
        if hw is not None:
            hw.sync_settings(self.settings)
        self._hw_theme_dirty = bool(hw is not None and hw.isVisible())
        menu = getattr(self, "tray_menu", None)
        if menu is not None:
            menu.setStyleSheet(self._popup_qss())
        # 输入框占位符颜色：QSS 没有对应属性，走调色板
        from PySide6.QtGui import QPalette, QColor
        app = QApplication.instance()
        if app is None:
            return
        pal = app.palette()
        pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(c["placeholder"]))
        app.setPalette(pal)
        # 图标颜色跟随主题（深色主题用亮灰，浅色用深灰）
        icons.set_theme_colors(c["text"], c["text2"], c["accent"])
        # 悬停/切换动效的取色也跟随主题（motion.FxButton / NavTabBar 自绘用）
        motion.set_theme(c)
        self._refresh_icons()
        self._apply_responsive_layout(self.width())
        self._apply_topmost()
        bg_combo = getattr(self, "bg_combo", None)
        if bg_combo is not None:
            idx = bg_combo.findText(self.settings.get("bg_style", "默认"))
            if idx >= 0:
                bg_combo.blockSignals(True)
                bg_combo.setCurrentIndex(idx)
                bg_combo.blockSignals(False)

    def _apply_topmost(self):
        """切换置顶；状态没变时不动窗口（避免样式重建时反复 show 打断交互）。"""
        on = self.settings.get("topmost", "1") == "1"
        current = bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        if current == on:
            return
        visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)
        if visible:
            self.show()

    def apply_opacity(self):
        """启动 / 导入设置后应用背景透明：只重建 QSS，不碰整窗不透明度。"""
        op = self._read_normal_opacity()
        text = f"{op:.3f}"
        if str(self.settings.get("opacity", text)) != text:
            # 旧档可能低于新下限 10%，读取时统一抬上来，避免背景彻底消失
            try:
                self.store.set_setting("opacity", text)
            except Exception:
                _log.debug("clamp opacity failed", exc_info=True)
        self.settings["opacity"] = text
        self._bg_pct = round(op * 100, 1)
        self._idle_faded = False
        self._idle_opacity = self._read_idle_opacity()
        self._stop_opacity_anim()
        self.setWindowOpacity(1.0)
        self._refresh_bg_qss()
        self._sync_opacity_controls()
        # 备份导入 / 启动时设置可能变了：同步自动淡出时长/程度并重新计时
        if hasattr(self, "_idle_timer"):
            self._idle_seconds = self._idle_seconds_from_settings()
            self._sync_idle_combo()
            self._sync_fade_controls()
            if self.isVisible():
                self._restart_idle_timer()
            else:
                self._idle_timer.stop()

    def _sync_idle_combo(self):
        combo = getattr(self, "idle_combo", None)
        if combo is None:
            return
        cur = self.settings.get(
            "idle_fade_minutes", self.IDLE_DEFAULT_MINUTES)
        label = next((k for k, v in self.IDLE_CHOICES.items() if v == cur),
                     "2 分钟")
        idx = combo.findText(label)
        if idx >= 0:
            combo.blockSignals(True)
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    # -------------------------------------------------------------- drag
    EDGE = 6      # 四边缩放热区宽度
    SETTINGS_NAV_WIDTH = 112
    SETTINGS_NAV_COMPACT_WIDTH = 84
    SETTINGS_NAV_COMPACT_BELOW = 440
    SETTINGS_ROWS_STACK_BELOW = 340
    CORNER = 18   # 右下角（原缩放入口）加大热区，保留旧手感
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
        """四边 + 四角都可缩放（原来只有右下角 16px 一个入口，很难抓到）。"""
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
        return "-".join(parts) if parts else None

    def _is_titlebar(self, pos) -> bool:
        """标题栏 + 视图切换行可拖动窗口（按真实控件几何，不写死像素）。"""
        p = pos.toPoint() if hasattr(pos, "toPoint") else pos
        for w in (getattr(self, "_titlebar", None), getattr(self, "_view_row", None)):
            if w is not None and w.isVisible():
                if w.rect().contains(w.mapFrom(self, p)):
                    return True
        return False

    def _calc_font_px(self, w: int) -> int:
        """窗口宽度 + 字号设置 → QSS 基准字号（px）。

        以默认便签宽度 380px 为锚点（保持设计稿字号）：加宽时最多放大 20%，
        收窄到 280px 时降到 88%，避免默认尺寸下文字被意外缩小。
        """
        base = {"小": 13, "中": 14, "大": 16}.get(
            self.settings.get("font_size", "中"), 14)
        if w >= 380:
            factor = 1.0 + min(1.0, (w - 380) / 520) * 0.20
        else:
            factor = 0.88 + max(0.0, (w - 280) / 100) * 0.12
        return max(11, min(20, int(round(base * factor))))

    def _apply_scale(self, w: int, force: bool = False):
        """只改 QSS 基准字号。

        原实现用 QApplication.setFont 调整字号，但 QSS 里全局 font-size:14px
        优先级更高，字号设置一直是失效的；现在统一交给 build_qss(font_px=...)，
        窗口缩放才真正生效。
        """
        px = self._calc_font_px(w)
        if not force and px == self._last_px:
            return
        self._last_px = px
        self._font_px = px
        self.apply_theme()

    def _on_scale_timeout(self):
        self._apply_scale(self._pending_w)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._closing:
            return
        if self._theme_fade is not None:
            self._theme_fade.setGeometry(self.rect())
        self._pending_w = event.size().width()
        self._scale_timer.start()
        self._apply_settings_nav_layout(self._pending_w)
        self._apply_settings_content_layout(self._pending_w)
        self._apply_responsive_layout(self._pending_w)
        self._fit_settings_page()
        if hasattr(self, "_geom_timer"):
            self._geom_timer.start()

    def moveEvent(self, event):
        super().moveEvent(event)
        if self._closing:
            return
        if hasattr(self, "_geom_timer"):
            self._geom_timer.start()

    # ---- 窗口几何：记忆 / 屏幕钳制 ----
    def _update_max_size(self, rect: QRect | None = None):
        screen = (QApplication.screenAt(rect.center()) if rect is not None
                  else self.screen()) or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        self.setMaximumSize(max(self.MIN_W, min(self.MAX_W, avail.width() - 16)),
                            max(self.MIN_H, min(self.MAX_H, avail.height() - 40)))

    def _restore_geometry(self):
        """恢复上次窗口位置/大小；无效或首次启动则按屏幕居中。"""
        avail = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        raw = self.store.get_setting("win_geom", "")
        if raw:
            try:
                x, y, w, h = (int(v) for v in raw.split(","))
                rect = QRect(x, y, w, h)
                visible = any(s.availableGeometry().intersects(rect)
                              for s in QApplication.screens())
                if visible and w > 0 and h > 0:
                    # 旧版本可能保存过比新下限更小的窗口（如 280x420）：
                    # 不丢弃位置，直接抬到当前最小尺寸，保证日期和按钮不被挤掉。
                    w = max(self.MIN_W, w)
                    h = max(self.MIN_H, h)
                    self._update_max_size(rect)
                    self.setGeometry(x, y, w, h)
                    return
            except Exception:
                pass
        w = 380
        h = min(620, avail.height() - 60)
        self._update_max_size()
        self.resize(w, h)
        self.move(avail.center().x() - w // 2,
                  avail.top() + max(16, (avail.height() - h) // 3))

    def _save_geometry(self):
        g = self.geometry()
        try:
            self.store.set_setting(
                "win_geom", f"{g.x()},{g.y()},{g.width()},{g.height()}")
        except Exception:
            pass

    def _fit_to_screen(self):
        """换屏幕 / 改缩放后把窗口拉回可用区域，避免超出屏幕。"""
        avail = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        self._update_max_size()
        w = max(self.MIN_W, min(self.width(), avail.width() - 16))
        h = max(self.MIN_H, min(self.height(), avail.height() - 40))
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)
        x = min(max(self.x(), avail.left()), avail.right() - self.width() + 1)
        y = min(max(self.y(), avail.top()), avail.bottom() - self.height() + 1)
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    def showEvent(self, event):
        super().showEvent(event)
        # 重新显示（托盘唤出 / 置顶重建窗口）时回到正常透明度并重新计时
        if hasattr(self, "_idle_timer"):
            self._restore_opacity(animate=False, reset_timer=False)
            self._restart_idle_timer()
        self._fit_to_screen()

    def hideEvent(self, event):
        # 收起到托盘时停止空闲计时并恢复透明度；下次显示从正常状态开始
        if hasattr(self, "_idle_timer"):
            self._idle_timer.stop()
            if self._idle_faded:
                self._restore_opacity(animate=False, reset_timer=False)
        super().hideEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if hasattr(self, "_idle_timer"):
            self._note_activity(force=True)

    def _local_pos(self, event):
        """将事件全局坐标转换为主窗口局部坐标。"""
        return self.mapFromGlobal(event.globalPosition().toPoint())

    _FILTER_TYPES = (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress,
                     QEvent.Type.MouseButtonRelease, QEvent.Type.KeyPress,
                     QEvent.Type.Wheel)
    # 「有人在用」只认按/滚/敲：鼠标飘过不算（1.3.69，淡出不再被 hover 误唤回）。
    # 任何本程序窗口（含详情/新建/提醒对话框）上的这些事件都算活动。
    _ACTIVITY_TYPES = (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress,
                       QEvent.Type.Wheel)

    def eventFilter(self, obj, event):
        """应用级过滤器：捕获属于本主窗口的所有鼠标事件（含子控件）。"""
        # 先按事件类型早退：主题切换时每个控件都会派发 StyleChange，
        # 若在这里做 isinstance/window() 判定，会额外拖慢样式重建近半秒。
        if event.type() not in self._FILTER_TYPES:
            return False
        try:
            if isinstance(obj, QWidget) and obj.window() is self:
                t = event.type()
                if self._idle_faded and t == QEvent.Type.MouseButtonPress:
                    # 淡出时的第一下点击只负责唤回，不落到控件上（防误触）。
                    # 判断必须在 _note_activity 之前——它会清掉 _idle_faded。
                    self._note_activity()
                    return True
                if t in self._ACTIVITY_TYPES:
                    self._note_activity()
                if t == QEvent.Type.MouseMove:
                    self._handle_mouse_move(event)
                elif t == QEvent.Type.MouseButtonPress:
                    self._handle_mouse_press(event, obj)
                elif t == QEvent.Type.MouseButtonRelease:
                    self._handle_mouse_release(event)
                elif t == QEvent.Type.KeyPress and obj in getattr(
                        self, "_nav_buttons", []):
                    # 设置列表菜单：上下方向键切换（左右也兼容）
                    key = event.key()
                    if key in (Qt.Key.Key_Left, Qt.Key.Key_Right,
                               Qt.Key.Key_Up, Qt.Key.Key_Down):
                        buttons = self._nav_buttons
                        cur = buttons.index(obj)
                        step = -1 if key in (Qt.Key.Key_Left,
                                             Qt.Key.Key_Up) else 1
                        nxt = max(0, min(len(buttons) - 1, cur + step))
                        buttons[nxt].setFocus()
                        self._switch_settings(nxt)
                        return True
            elif isinstance(obj, QWidget) \
                    and event.type() in self._ACTIVITY_TYPES:
                # 子对话框里的点击/打字同样是在「回来干活了」，退出淡出；
                # 放在主窗分支之后，避免给主窗事件多算一次。
                if self._idle_faded \
                        and event.type() == QEvent.Type.MouseButtonPress:
                    # 同样：淡出后第一下只唤回，不触发对话框里的控件
                    self._note_activity()
                    return True
                self._note_activity()
        except Exception:
            # 不吞异常：事件过滤器出错时留痕，界面其它交互照常继续
            _log.exception("eventFilter failed (obj=%r, type=%s)", obj,
                           event.type() if event else None)
        return super().eventFilter(obj, event)

    def _handle_mouse_press(self, event, obj=None):
        if event.button() == Qt.MouseButton.LeftButton:
            # 点在按钮/输入框上是要操作控件，不能顺带拖动窗口
            if isinstance(obj, (QAbstractButton, QAbstractSpinBox,
                                QLineEdit, QComboBox)):
                return
            pos = self._local_pos(event)
            self._resize_edge = self._hit_edge(pos)
            if self._resize_edge:
                self._resize_start_geom = self.geometry()
                self._resize_start_pos = event.globalPosition().toPoint()
            elif self._is_titlebar(pos):
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def _handle_mouse_move(self, event):
        pos = self._local_pos(event)
        if self._resize_edge and event.buttons() & Qt.MouseButton.LeftButton:
            # 边缘缩放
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
            if w < minw:
                if "left" in e:
                    x -= (minw - w)
                w = minw
            if h < minh:
                if "top" in e:
                    y -= (minh - h)
                h = minh
            self.setGeometry(x, y, w, h)
        elif self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        else:
            # 无拖拽时按边缘更新缩放光标
            edge = self._hit_edge(pos)
            cursor = self._CURSORS.get(edge or "")
            if cursor is not None:
                self.setCursor(cursor)
            else:
                self.unsetCursor()

    def _handle_mouse_release(self, event):
        self._drag_pos = None
        self._resize_edge = None

    # -------------------------------------------------- 跨实例唤出（Win32）
    def nativeEvent(self, event_type, message):
        """监听第二个实例广播的唤出消息，把本窗口重新显示出来。

        之前只做了"第二个实例负责唤起"，但第一个实例从不监听任何消息，
        窗口一旦隐藏到托盘就只能靠用户自己找托盘图标；
        托盘图标异常时就会变成"看不见又关不掉"的残留进程。
        """
        try:
            import ctypes
            from ctypes import wintypes
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == _WAKE_MSG_ID():
                self.show_window()
                return True, 0
        except Exception:
            pass
        return super().nativeEvent(event_type, message)

    # -------------------------------------------------------------- close
    def closeEvent(self, event: QCloseEvent):
        # Alt+F4 / 系统关闭都走这里：按设置退出或缩到托盘，并记住窗口大小位置。
        # 关键：退出流程中（数据库已关闭）系统还会再发一次 closeEvent，
        # 此时必须直接放行；若再走一遍业务逻辑会抛异常并被 ignore() 卡住，
        # 表现就是"点了关闭没反应、窗口赖着不走"。
        if getattr(self, "_quitting", False):
            self._closing = True
            event.accept()
            return
        event.ignore()
        self._on_close_requested()
