"""Argus 风格的悬停 / 切换动效工具。

参考 Ray-lea/Argus 的 src-gpui/src/frontend/icon_motion.rs：
- 图标只在指针「进入控件」时播放一次整体变换（旋转 / 摆动 / 位移 / 弹跳），
  播完回到静止姿态，不循环、不抢注意力；
- 悬停底色、选中胶囊都用缓动淡入，而不是瞬间切换；
- 位移幅度都在 2px 级，追求「精致」而不是「花哨」。

本模块不改变任何布局，只做绘制与图标帧动画，因此可以安全地挂到现有控件上。
"""

from __future__ import annotations

import math
import re
import weakref

from PySide6.QtCore import (QEvent, QObject, QPointF, QPropertyAnimation, QRectF,
                            QSize, Qt, QTimer, QVariantAnimation, QEasingCurve,
                            Signal)
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QPushButton, QWidget

import icons

# ------------------------------------------------------------------ 颜色
# 由主题切换时写入（MainWindow.apply_theme），控件直接读这里，无需逐个通知。
COLORS: dict[str, QColor] = {
    "text": QColor("#f0f2f7"),
    "text2": QColor("#9aa1b8"),
    "text3": QColor("#6b7286"),
    "accent": QColor("#3b82f6"),
    "accent2": QColor("#60a5fa"),
    "chip": QColor(59, 130, 246, 38),
    "hover": QColor(255, 255, 255, 13),
    "panel": QColor(35, 39, 54, 210),
    "success": QColor("#22c55e"),
    "danger": QColor("#ef4444"),
    "check_bg": QColor(255, 255, 255, 26),
    "btn_bg": QColor(15, 23, 42, 15),
}

_RGBA = re.compile(r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)")


def qcolor(spec, fallback: str = "#8b93a7") -> QColor:
    """把 QSS 色值（#rrggbb / rgba()）转成 QColor。"""
    if isinstance(spec, QColor):
        return QColor(spec)
    s = str(spec or "").strip()
    m = _RGBA.match(s)
    if m:
        r, g, b = (int(float(m.group(i))) for i in (1, 2, 3))
        a = 255 if m.group(4) is None else int(float(m.group(4)) * 255)
        return QColor(r, g, b, max(0, min(255, a)))
    c = QColor(s)
    if c.isValid():
        return c
    return QColor(fallback)


def set_theme(c: dict) -> None:
    """主题变化时刷新动效用到的颜色。"""
    for key, src in (("text", "text"), ("text2", "text2"), ("text3", "text3"),
                     ("accent", "accent"), ("accent2", "accent2"),
                     ("chip", "chip"), ("hover", "hover"),
                     ("panel", "panel"), ("success", "success"),
                     ("danger", "danger"), ("check_bg", "check_bg"),
                     ("btn_bg", "btn_bg")):
        if src in c:
            COLORS[key] = qcolor(c[src])
    for btn in list(_BUTTONS):
        try:
            btn.refresh_theme()
        except RuntimeError:
            pass


def role_color(role: str) -> QColor:
    return QColor(COLORS.get(role, COLORS["text2"]))


# ------------------------------------------------------------------ 缓动
def ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def there_and_back(t: float) -> float:
    """0 → 1 → 0 的钟形曲线（Argus 的 there_and_back）。"""
    return math.sin(math.pi * ease_out(t))


# (kind, 参数, 时长ms)
MOTIONS: dict[str, tuple] = {
    "settings": ("spin", -60.0, 460),
    "sun": ("spin", 180.0, 460),
    "moon": ("swing", -40.0, 460),
    "today": ("swing", 16.0, 440),
    "history": ("swing", -38.0, 440),
    "calendar": ("swing", 14.0, 440),
    "search": ("nudge", 1.6, 0.0, 420),
    "plus": ("pop", 320.0),
    "minus": ("nudge", 0.0, 1.4, 420),
    "close": ("swing", -8.0, 420),
    "pin": ("swing", -18.0, 440),
    "arrow_left": ("nudge", -1.8, 0.0, 420),
    "arrow_right": ("nudge", 1.8, 0.0, 420),
    "trash": ("swing", -10.0, 420),
    "star": ("pop", 320.0),
    "bell": ("swing", 18.0, 440),
    "clock": ("swing", 16.0, 440),
    "repeat": ("spin", -240.0, 480),
    "refresh": ("spin", 180.0, 460),
    "eye": ("pop", 320.0),
    "folder": ("swing", -8.0, 420),
    "file": ("pop", 320.0),
    "image": ("pop", 320.0),
}


def pose(name: str, t: float) -> tuple[float, float, float, float]:
    """返回 (rot, dx, dy, scale)，t 为 0..1 的播放进度。"""
    spec = MOTIONS.get(name)
    if not spec:
        return (0.0, 0.0, 0.0, 1.0)
    amp = there_and_back(t)
    kind = spec[0]
    if kind == "spin":
        return (spec[1] * amp, 0.0, 0.0, 1.0 + 0.04 * amp)
    if kind == "swing":
        return (spec[1] * amp, 0.0, 0.0, 1.0 + 0.03 * amp)
    if kind == "nudge":
        return (0.0, spec[1] * amp, spec[2] * amp, 1.0)
    # pop
    return (0.0, 0.0, 0.0, 1.0 + 0.10 * amp)


def _duration(name: str) -> int:
    spec = MOTIONS.get(name)
    if not spec:
        return 380
    return int(spec[-1])


# ------------------------------------------------------------------ 动效帧缓存
# 悬停动画如果每帧现画（QImage + QPainter + 转 QIcon），一次 440ms 的播放就要
# 现渲 ~27 帧，鼠标快速扫过列表时全是现画的帧——CPU 尖峰直接表现为「卡」。
# 把姿态量化到 1/24 步后按 (图标, 尺寸, 颜色, 步) 缓存：同一种图标动画只在第一次
# 播放时现画，之后全是从缓存里换帧，播放过程零绘制开销。缓存有上限，超了整批
# 清掉重建（图标种类有限，实际很少触顶）。
FRAME_STEPS = 24
_FRAME_CACHE: dict[tuple, QIcon] = {}
_FRAME_CACHE_MAX = 900


def cached_icon(name: str, size: int, role: str, phase: float) -> QIcon:
    """按播放进度取（并缓存）一帧图标。phase 量化到 1/FRAME_STEPS 步。"""
    color = role_color(role)
    q = round(phase * FRAME_STEPS) / FRAME_STEPS
    key = (name, size, role, color.name(QColor.NameFormat.HexArgb), q)
    ic = _FRAME_CACHE.get(key)
    if ic is None:
        rot, dx, dy, scale = pose(name, q)
        pm = frame_pixmap(name, size, color, rot, dx, dy, scale)
        ic = QIcon(pm)
        if len(_FRAME_CACHE) >= _FRAME_CACHE_MAX:
            _FRAME_CACHE.clear()
        _FRAME_CACHE[key] = ic
    return ic


# ------------------------------------------------------------------ 图标帧
def frame_pixmap(name: str, size: int, color: QColor, rot: float,
                 dx: float, dy: float, scale: float) -> QPixmap:
    """把图标按姿态渲染成一帧位图（用于 QPushButton.setIcon 动画）。"""
    from PySide6.QtGui import QGuiApplication

    dpr = 1.0
    app = QGuiApplication.instance()
    if app is not None and app.primaryScreen() is not None:
        dpr = app.primaryScreen().devicePixelRatio() or 1.0
    px = max(8, int(round(size * dpr)))
    image = QImage(px, px, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    if isinstance(color, str):
        color = QColor(color)
    p = QPainter(image)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        s = (px / 24.0) * scale
        p.translate(px / 2.0 + dx * dpr, px / 2.0 + dy * dpr)
        if rot:
            p.rotate(rot)
        p.scale(s, s)
        p.translate(-12.0, -12.0)
        icons._draw(name, p, color.name(QColor.NameFormat.HexArgb))
    finally:
        p.end()
    pm = QPixmap.fromImage(image)
    pm.setDevicePixelRatio(dpr)
    return pm


# ------------------------------------------------------------------ 悬停进度
class HoverAnim(QObject):
    """控件的悬停进度 0..1（缓动），进入控件的瞬间额外发出 entered。"""

    entered = Signal()
    changed = Signal(float)

    def __init__(self, widget: QWidget, duration: int = 170, parent=None):
        super().__init__(parent or widget)
        self.widget = widget
        self.value = 0.0
        self._timer = QVariantAnimation(self)
        self._timer.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._timer.valueChanged.connect(self._on_value)
        self._leave = QTimer(self)
        self._leave.setSingleShot(True)
        self._leave.setInterval(35)
        self._leave.timeout.connect(self._check_leave)
        widget.installEventFilter(self)

    def _animate(self, target: float, duration: int):
        self._timer.stop()
        self._timer.setStartValue(self.value)
        self._timer.setEndValue(float(target))
        self._timer.setDuration(max(1, int(duration)))
        self._timer.start()

    def _on_value(self, v):
        self.value = float(v)
        self.changed.emit(self.value)
        try:
            self.widget.update()
        except RuntimeError:
            pass

    def _check_leave(self):
        try:
            inside = self.widget.rect().contains(
                self.widget.mapFromGlobal(self.widget.cursor().pos()))
        except RuntimeError:
            return
        if not inside:
            self._animate(0.0, 150)

    def eventFilter(self, obj, ev):
        et = ev.type()
        if et == QEvent.Type.Enter:
            self._leave.stop()
            if self.value < 0.02:
                self.entered.emit()
            self._animate(1.0, 170)
        elif et == QEvent.Type.Leave:
            self._leave.start()
        return False


# ------------------------------------------------------------------ 按钮
_BUTTONS: "weakref.WeakSet[FxButton]" = weakref.WeakSet()


class FxButton(QPushButton):
    """带 Argus 式悬停动效的按钮：底色淡入 + 图标一次性变换。

    仍然是普通 QPushButton，QSS 的 objectName / 状态样式全部照旧生效，
    只在 QSS 绘制完成后再叠一层非常轻的强调色光晕，并把图标换成动画帧。
    """

    def __init__(self, text: str = "", parent=None, glow: bool = True):
        super().__init__(text, parent)
        self._base_icon = QIcon()
        self._motion_name = ""
        self._motion_role = "text2"
        self._motion_size = 16
        self._phase = 0.0
        self._phase_anim: QVariantAnimation | None = None
        self._glow = glow
        self._hover = HoverAnim(self)
        self._hover.entered.connect(self._play_icon)
        self._hover.changed.connect(lambda _v: self.update())
        _BUTTONS.add(self)

    # 记录图标名，主题切换后重新取色
    def bind_icon(self, name: str, role: str = "text2", size: int = 16):
        self._motion_name = name
        self._motion_role = role
        self._motion_size = size
        self.refresh_theme()
        return self

    def refresh_theme(self):
        if not self._motion_name:
            return
        self._base_icon = icons.icon_for(self._motion_role, self._motion_name,
                                         self._motion_size)
        self.setIcon(self._base_icon)

    def setIcon(self, icon):  # noqa: N802 (Qt 命名)
        self._base_icon = icon
        super().setIcon(icon)

    def _play_icon(self):
        if not self._motion_name:
            return
        dur = _duration(self._motion_name)
        if self._phase_anim is None:
            self._phase_anim = QVariantAnimation(self)
            self._phase_anim.valueChanged.connect(self._on_phase)
            self._phase_anim.finished.connect(self._on_phase_done)
        self._phase_anim.stop()
        self._phase_anim.setStartValue(0.0)
        self._phase_anim.setEndValue(1.0)
        self._phase_anim.setDuration(dur)
        self._phase_anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._phase_anim.start()

    def _on_phase(self, v):
        self._phase = float(v)
        # 从缓存换帧：第一次播放现画，之后只是换图标对象，不再重复渲染
        super().setIcon(cached_icon(self._motion_name, self._motion_size,
                                    self._motion_role, self._phase))

    def _on_phase_done(self):
        self._phase = 0.0
        super().setIcon(self._base_icon)

    def paintEvent(self, event):
        super().paintEvent(event)
        t = self._hover.value
        if not self._glow or t <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        wash = QColor(COLORS["accent"])
        wash.setAlphaF(min(0.10, 0.10 * t))
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setBrush(wash)
        p.drawRoundedRect(r, 7, 7)
        p.end()


class NavTab(FxButton):
    """顶部视图切换里的单个页签（透明底，选中胶囊由 NavTabBar 绘制）。"""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent, glow=False)
        self.setObjectName("navTab")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        # 完全自绘：悬停淡色底 + 页签文字（选中色由 QSS 的 :checked 决定）
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = self._hover.value
        if t > 0.01:
            hover = QColor(COLORS["hover"])
            hover.setAlphaF(min(0.9, (hover.alphaF() or 0.06) * 1.0 * t + 0.0))
            base = QColor(255, 255, 255, 14) if COLORS["text"].lightness() > 128 \
                else QColor(15, 23, 42, 12)
            base.setAlphaF(min(1.0, base.alphaF() * t))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(base)
            p.drawRoundedRect(QRectF(self.rect()), 7, 7)
        p.end()
        super().paintEvent(event)


class NavTabBar(QWidget):
    """横向页签栏：选中胶囊滑动 + 图标悬停动效（Argus 的顶部页签观感）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QHBoxLayout

        self.setObjectName("navTabBar")
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(2)
        self.tabs: dict[str, NavTab] = {}
        self._pill = QRectF()
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._on_anim)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setDuration(190)
        # 切到「设置 / 搜索」这类不属于页签的页面时，胶囊淡出而不是停在原处
        self._fade = 1.0
        self._fade_anim = QVariantAnimation(self)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.setDuration(150)
        self._fade_anim.valueChanged.connect(self._on_fade)

    def add_tab(self, key: str, text: str, icon_name: str = "") -> NavTab:
        btn = NavTab(text)
        if icon_name:
            btn.bind_icon(icon_name, "text2", 15)
        btn.clicked.connect(lambda: self._select(key))
        btn.toggled.connect(lambda _c: self._sync())
        self._lay.addWidget(btn)
        self.tabs[key] = btn
        return btn

    def _select(self, key: str):
        for k, btn in self.tabs.items():
            btn.setChecked(k == key)
        self._sync()

    def _sync(self):
        target = None
        for btn in self.tabs.values():
            if btn.isChecked():
                target = QRectF(btn.geometry())
                break
        if target is None:
            self._animate_fade(0.0)
            return
        self._animate_fade(1.0)
        start = QRectF(self._pill) if not self._pill.isNull() else QRectF(target)
        self._anim.stop()
        self._anim.setStartValue(start)
        self._anim.setEndValue(target)
        self._anim.start()
        if start.isNull():
            self._pill = target
            self.update()

    def _on_anim(self, v):
        try:
            self._pill = QRectF(v)
        except TypeError:
            return
        self.update()

    def _on_fade(self, v):
        try:
            self._fade = float(v)
        except (TypeError, ValueError):
            return
        self.update()

    def _animate_fade(self, target: float):
        target = max(0.0, min(1.0, float(target)))
        if abs(self._fade - target) < 0.001:
            return
        self._fade_anim.stop()
        self._fade_anim.setStartValue(float(self._fade))
        self._fade_anim.setEndValue(target)
        self._fade_anim.start()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._pill.isNull() or self._fade <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        chip = QColor(COLORS["accent"])
        chip.setAlphaF(0.16 * self._fade)
        p.setBrush(chip)
        p.drawRoundedRect(self._pill.adjusted(-1, 1, 1, -1), 7, 7)
        # 底部 2px 圆角强调条（Argus 页签下划线）
        bar = QRectF(self._pill.left() + 8, self._pill.bottom() - 3,
                     max(10.0, self._pill.width() - 16), 2)
        underline = QColor(COLORS["accent"])
        underline.setAlphaF(self._fade)
        p.setBrush(underline)
        p.drawRoundedRect(bar, 1, 1)
        p.end()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        btn = next((b for b in self.tabs.values() if b.isChecked()), None)
        if btn is not None:
            self._pill = QRectF(btn.geometry())
            self.update()


def install_hover_row(widget: QWidget, rounded: float = 8.0) -> HoverAnim:
    """给列表行挂悬停进度（行自己 paintEvent 里用 anim.value 画底色）。"""
    return HoverAnim(widget)


def fade_in(widget: QWidget, ms: int = 150) -> None:
    """页面/卡片切换时淡入一次（播完移除透明度效果，避免影响后续绘制与滚动）。"""
    if widget is None:
        return
    from PySide6.QtWidgets import QGraphicsOpacityEffect

    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(max(40, int(ms)))
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _clear():
        try:
            widget.setGraphicsEffect(None)
        except RuntimeError:
            pass

    anim.finished.connect(_clear)
    widget._fade_anim = anim  # 保持引用，避免动画对象被回收
    anim.start()
