"""TodoDesk 可复用控件。

- TaskRow   单个任务行（复选框 / 标题 / 标签 / 时间）
- Tick      自绘完成复选框（勾选后带白色对勾）
- SectionTitle  分组标题（今天 / 逾期 / 已完成）
- Chip      状态标签
- NoWheel*  日期/时间/下拉/滑块的禁滚轮版本（悬停滚轮不改值，只滚动表单）
"""

from __future__ import annotations

import re

from PySide6.QtCore import (QEvent, QDate, QEasingCurve, QLocale, QPoint,
                            QPointF, QRect, QRectF, QSize, QTime, Qt,
                            QVariantAnimation, Signal)
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QIcon, QPainter,
                           QPainterPath, QPalette, QPen, QPixmap,
                           QTextCharFormat, QTextCursor, QWheelEvent,
                           QIntValidator)
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QCalendarWidget, QCheckBox, QComboBox,
    QDateEdit, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QPushButton, QSizePolicy, QSlider, QTextEdit, QTimeEdit, QToolButton,
    QVBoxLayout, QWidget,
)

import icons
import motion


class ElidedLabel(QLabel):
    """单行文本：窗口变窄时自动加省略号，不再把布局撑出横向滚动条。"""

    def __init__(self, text: str = "", parent=None,
                 mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight):
        super().__init__(text, parent)
        self._full_text = text
        self._mode = mode
        self.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Preferred)
        self.setToolTip(text)
        self._apply_elide()

    def setText(self, text: str):
        self._full_text = text
        self.setToolTip(text)
        self._apply_elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self):
        # 布局尚未完成时宽度极小，此时省略会把路径缩成一个点；
        # 保留原文，等 resizeEvent 后再按真实宽度处理。
        if self.width() < 40:
            super().setText(self._full_text)
            return
        fm = self.fontMetrics()
        super().setText(fm.elidedText(
            self._full_text, self._mode, max(24, self.width())))


class HighlightLabel(QLabel):
    """单行可省略文字 + 命中区间高亮；搜索标题与备注摘录共用。

    文本本身仍按完整内容保存（`text()` 返回原文），只在绘制时按实际宽度
    做右侧省略。高亮区间是原文下标，支持「合探」这种不连续模糊命中——
    每个命中字符底部铺强调色淡底，文字颜色继续吃主题 QSS（完成态仍变灰）。
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__("", parent)
        self._full_text = str(text or "")
        self._ranges: list[tuple[int, int]] = []
        self.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Preferred)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setToolTip(self._full_text)

    def setText(self, text: str):
        self._full_text = str(text or "")
        self._ranges = []
        self.setToolTip(self._full_text)
        self.updateGeometry()
        self.update()

    def text(self) -> str:
        return self._full_text

    def set_highlights(self, ranges):
        """设置命中区间（原文下标）；自动裁剪越界、合并相邻区间。"""
        n = len(self._full_text)
        out = []
        for s, e in ranges or ():
            s, e = max(0, int(s)), min(n, int(e))
            if e > s:
                out.append((s, e))
        self._ranges = out
        self.update()

    def highlights(self) -> list[tuple[int, int]]:
        return list(self._ranges)

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self.font())
        return QSize(max(1, fm.horizontalAdvance(self._full_text)),
                     max(16, fm.height()))

    def minimumSizeHint(self) -> QSize:
        return QSize(0, self.sizeHint().height())

    def paintEvent(self, event):
        # 先让 QLabel 画 QSS 的底色/边框；文字由下面自绘，避免重复一遍。
        super().paintEvent(event)
        full = self._full_text
        if not full:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setFont(self.font())
        fm = painter.fontMetrics()
        rect = self.contentsRect()
        if rect.width() <= 0:
            painter.end()
            return
        elided = fm.elidedText(full, Qt.TextElideMode.ElideRight,
                               rect.width())
        truncated = elided != full
        if truncated:
            core = elided[:-1] if elided.endswith("…") else elided
            vis_len = min(len(full), len(core))
        else:
            vis_len = len(full)
        ranges = []
        for s, e in sorted(self._ranges):
            s, e = max(0, s), min(vis_len, e)
            if e > s:
                if ranges and s <= ranges[-1][1]:
                    ranges[-1] = (ranges[-1][0], max(ranges[-1][1], e))
                else:
                    ranges.append((s, e))
        color = self.palette().color(QPalette.ColorRole.WindowText)
        base_y = rect.y() + (rect.height() - fm.height()) // 2 + fm.ascent()
        x = float(rect.x())
        pos = 0

        def draw(part: str):
            nonlocal x
            if not part:
                return
            painter.setPen(color)
            painter.drawText(QPointF(x, float(base_y)), part)
            x += fm.horizontalAdvance(part)

        for s, e in ranges:
            draw(full[pos:s])
            hit = full[s:e]
            w = fm.horizontalAdvance(hit)
            bg = QColor(motion.COLORS["accent"])
            bg.setAlpha(72)
            top = float(base_y - fm.ascent()) - 1.0
            painter.save()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(
                QRectF(x - 1.0, top, w + 2.0, fm.height() + 2.0), 3.0, 3.0)
            painter.restore()
            draw(hit)
            pos = e
        draw(full[pos:vis_len])
        if truncated:
            draw("…")
        painter.end()


class PercentValueLabel(QLabel):
    """可双击直接输入数值的百分比标签（滑块右侧的 "30%" 等）。

    平时与普通数值标签无异；双击后原地出现一个小输入框，输入 0–100 之类的
    整数并回车（或失焦）即提交，Esc 取消，超范围会钳到允许区间。这样细调
    淡出程度 / 背景透明度时不必靠鼠标一点点拖滑块。
    """

    valueEdited = Signal(int)

    def __init__(self, minimum: int = 0, maximum: int = 100,
                 value: int = 0, parent=None):
        super().__init__(parent)
        self._min = int(minimum)
        self._max = int(maximum)
        self._value = self._clamp(value)
        self._editing = False
        self.setObjectName("hint")
        self.setMinimumWidth(48)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"双击可直接输入数值（{self._min}–{self._max}%）")
        self._edit = QLineEdit(self)
        self._edit.setObjectName("percentEditor")
        self._edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._edit.setValidator(QIntValidator(self._min, self._max, self._edit))
        self._edit.setMaxLength(4)
        self._edit.setToolTip(f"输入 {self._min}–{self._max} 的数值，回车确认，Esc 取消")
        self._edit.hide()
        self._edit.installEventFilter(self)
        self._refresh_text()

    def _clamp(self, value) -> int:
        try:
            n = int(round(float(value)))
        except (TypeError, ValueError):
            n = self._min
        return max(self._min, min(self._max, n))

    def value(self) -> int:
        return self._value

    def _refresh_text(self):
        super().setText(f"{self._value}%")

    def set_value(self, value):
        """外部（滑块/设置同步）更新显示；编辑中不打断用户正在输入的内容。"""
        self._value = self._clamp(value)
        if not self._editing:
            self._refresh_text()

    def setText(self, text):  # noqa: N802 (Qt 命名；兼容旧的 setText("%") 调用)
        raw = str(text or "").strip().rstrip("%").strip()
        try:
            self.set_value(int(raw))
        except ValueError:
            super().setText(str(text))

    def is_editing(self) -> bool:
        return self._editing

    def begin_edit(self):
        if self._editing or not self.isEnabled():
            return
        self._editing = True
        self._edit.setGeometry(self.rect())
        self._edit.setText(str(self._value))
        self._edit.show()
        self._edit.raise_()
        self._edit.setFocus(Qt.FocusReason.MouseFocusReason)
        self._edit.selectAll()

    def _commit_edit(self):
        if not self._editing:
            return
        raw = self._edit.text().strip().rstrip("%").strip()
        self._editing = False
        self._edit.hide()
        try:
            val = self._clamp(int(raw))
        except ValueError:
            self._refresh_text()
            return
        changed = val != self._value
        self._value = val
        self._refresh_text()
        if changed:
            self.valueEdited.emit(val)

    def _cancel_edit(self):
        if not self._editing:
            return
        self._editing = False
        self._edit.hide()
        self._refresh_text()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self.begin_edit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._editing:
            self._edit.setGeometry(self.rect())

    def eventFilter(self, obj, event):
        if obj is self._edit:
            et = event.type()
            if et == QEvent.Type.KeyPress:
                if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self._commit_edit()
                    return True
                if event.key() == Qt.Key.Key_Escape:
                    self._cancel_edit()
                    return True
            elif et == QEvent.Type.FocusOut and self._editing:
                self._commit_edit()
        return super().eventFilter(obj, event)


class Chip(QLabel):
    """圆角状态标签（设计稿 .tag：9px / 3px 圆角）。"""

    def __init__(self, text: str, kind: str = "today", parent=None):
        super().__init__(text, parent)
        self.setObjectName("chip")
        self._kind = kind
        self.setProperty("chipKind", kind)
        # 内联颜色兜底（属性选择器失效时仍可读）
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)


def _add_months(t, n: int):
    """日历意义上的加月（12-31 +1 月 = 1-31，月末自动夹取）。"""
    import calendar
    import datetime as dt
    y = t.year + (t.month - 1 + n) // 12
    m = (t.month - 1 + n) % 12 + 1
    d = min(t.day, calendar.monthrange(y, m)[1])
    return dt.datetime(y, m, d, t.hour, t.minute, t.second)


def two_unit_span(start, end) -> str:
    """自适应两级时长：月+日 / 日+时 / 时+分 / 分（紧凑写法，无空格）。

    月份按日历月计（本月 8 号到下月 8 号 = 1 个月），余量按自然日/小时
    落到下一级，避免"30 天≈1 月"的近似与直觉对不上。start/end 顺序颠倒
    时自动交换，最短显示 1 分。
    """
    import datetime as dt
    if end < start:
        start, end = end, start
    total_min = max(0, int((end - start).total_seconds() // 60))
    months = 0
    while months < 1200 and _add_months(start, months + 1) <= end:
        months += 1
    if months:
        rem_days = (end.date() - _add_months(start, months).date()).days
        return f"{months}月{rem_days}日" if rem_days else f"{months}月"
    days = total_min // 1440
    if days:
        hours = (total_min % 1440) // 60
        return f"{days}日{hours}时" if hours else f"{days}日"
    hours = total_min // 60
    if hours:
        mins = total_min % 60
        return f"{hours}时{mins}分" if mins else f"{hours}时"
    return f"{max(1, total_min)}分"


def paint_round_card(widget: QWidget, radius: int,
                     bg_color: str, border_color: str) -> None:
    """在透明顶层窗口里画出抗锯齿的实底圆角卡片（不再用二值窗口 mask）。

    QSS 的 border-radius 只在子控件/有底色的普通控件上可靠；顶层透明窗口
    自己写 background 常不绘制。这里用 QPainter 填充圆角并描 1px 预合成
    实色边，边缘由 painter 抗锯齿，和窗口外的真实透明像素自然衔接。
    """
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    rect = QRectF(widget.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
    path = QPainterPath()
    path.addRoundedRect(rect, float(radius), float(radius))
    painter.fillPath(path, QColor(bg_color))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(border_color), 1.0))
    painter.drawPath(path)
    painter.end()


class RoundMenu(QMenu):
    """圆润弹出菜单：透明顶层 + QSS 实底圆角（painter 抗锯齿）。

    1.3.87 起不再用二值窗口区域裁剪：区域裁剪没有抗锯齿，菜单/弹层圆角
    会出现阶梯锯齿。QMenu 由 Qt 原生风格绘制，WA_TranslucentBackground 下
    QSS 实底圆角能正常画出平滑的透明边缘；底色仍取实色 panel_solid。
    """

    RAD = 12        # 与 QSS 里 QMenu#roundMenu 的 border-radius 保持一致
    # 子菜单指示箭头：原生实心三角又大又重，这里由 paintEvent 自绘细 V 形。
    # QSS 里 QMenu#roundMenu::right-arrow 会先隐藏原生箭头，以下常量同时供
    # 自检断言尺寸（宽度、高度都比默认三角明显收窄）。
    ARROW_W = 4.2             # 箭头左右跨度
    ARROW_H = 7.2             # 箭头上下跨度
    ARROW_RIGHT_INSET = 12.0  # 箭头中心到菜单右边缘的距离
    ARROW_STROKE = 1.6
    # 勾选标记：QSS 隐藏原生粗黑勾并保留 16px 勾选列，这里画一枚小号细勾。
    CHECK_W = 9.6
    CHECK_H = 7.4
    CHECK_CENTER_OFFSET = 18.5  # 勾的中心相对条目左边距
    CHECK_STROKE = 1.8

    def __init__(self, title: str = "", parent=None):
        super().__init__(title, parent)
        self.setObjectName("roundMenu")
        # QMenu 默认带系统阴影/原生边框；透明顶层下那圈矩形描边会在浅背景上
        # 变成黑边。Frameless + NoDropShadow 后只保留 QSS 自己画的圆角细边。
        self.setWindowFlags(self.windowFlags()
                            | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.NoDropShadowWindowHint)
        # QMenu 是 Qt 原生风格绘制的：透明顶层 + QSS 实底圆角走 painter
        # 抗锯齿，而不是二值窗口区域裁剪；菜单四角连续、无锯齿，底色仍是
        # 实色 panel_solid，不会透出桌面。
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def addMenu(self, *args):
        # 子菜单一律用 RoundMenu；addMenu(QMenu) 在 PySide6 返回的是
        # 包装用的 QAction，必须把菜单对象本身还回去。
        if len(args) == 1 and isinstance(args[0], str):
            sub = RoundMenu(args[0], self)
            super().addMenu(sub)
            return sub
        if len(args) == 1 and isinstance(args[0], QMenu):
            super().addMenu(args[0])
            return args[0]
        return super().addMenu(*args)

    def paintEvent(self, event):
        super().paintEvent(event)
        # 自绘两处细节：
        # 1) 可勾选条目的勾选状态：原生黑勾太粗重，QSS 隐藏后改画强调色细勾；
        # 2) 有子菜单的条目右侧小箭头：细描边 V 形，替代原生粗大实心三角。
        # 两者都跟随主题；当前高亮项颜色加深，方便键盘操作时看清焦点。
        active = self.activeAction()
        normal = motion.role_color("text3")
        focused = motion.role_color("text")
        accent = motion.role_color("accent")
        accent_focus = motion.role_color("accent2")
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for act in self.actions():
            if act.isSeparator() or not act.isVisible():
                continue
            rect = self.actionGeometry(act)
            if rect.isEmpty():
                continue
            if act.isCheckable() and act.isChecked():
                color = QColor(accent_focus if act is active else accent)
                if not act.isEnabled():
                    color = QColor(normal)
                    color.setAlpha(130)
                # 用与 icons.check 一致的三点折线，细描边 + 圆头
                cx = rect.left() + self.CHECK_CENTER_OFFSET
                cy = rect.center().y() + 0.5
                hw, hh = self.CHECK_W / 2.0, self.CHECK_H / 2.0
                cp = QPainterPath()
                cp.moveTo(cx - hw + 0.5, cy + 0.2)
                cp.lineTo(cx - hw * 0.18, cy + hh)
                cp.lineTo(cx + hw, cy - hh + 0.3)
                pen = QPen(color, self.CHECK_STROKE)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                p.drawPath(cp)
                continue
            menu = act.menu()
            if menu is None:
                continue
            pen = QPen(focused if act is active else normal, self.ARROW_STROKE)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            cx = self.width() - self.ARROW_RIGHT_INSET
            cy = rect.center().y() + 0.5
            path = QPainterPath()
            path.moveTo(cx - self.ARROW_W / 2.0, cy - self.ARROW_H / 2.0)
            path.lineTo(cx + self.ARROW_W / 2.0, cy)
            path.lineTo(cx - self.ARROW_W / 2.0, cy + self.ARROW_H / 2.0)
            p.drawPath(path)
        p.end()

class Tick(QCheckBox):
    """自绘完成复选框：勾选后是强调色底 + 白色对勾。

    原 QSS 的 `::indicator:checked` 是纯色方块（image: none），没有对勾，
    和界面里「✓ = 完成」的视觉语言对不上。这里自绘出白勾，尺寸与 QSS 原样
    一致（16px 指示框、4px 圆角、文字间距 8px）。设置页的胶囊开关
    （QCheckBox#switch）不走本类绘制，仍由 QSS 负责。
    """

    IND = 16          # 与 QSS indicator 同尺寸
    SPACING = 8       # 与 QSS spacing 同间距

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.toggled.connect(lambda *_: self.update())

    def paintEvent(self, event):
        if self.objectName() == "switch":
            super().paintEvent(event)
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(0.75, (self.height() - self.IND) / 2.0,
                     self.IND - 1.5, self.IND - 1.5)
        disabled = not self.isEnabled()
        if self.isChecked():
            fill = motion.role_color("accent")
            if disabled:
                fill.setAlpha(110)
            p.setPen(QPen(fill, 1.5))
            p.setBrush(fill)
            p.drawRoundedRect(box, 4, 4)
            # 白色对勾：与 icons.py 的 check 图标同一笔画，24 格缩到指示框
            s = (self.IND - 1.5) / 24.0
            check = QPainterPath()
            check.moveTo(box.x() + 8.4 * s, box.y() + 13.2 * s)
            check.lineTo(box.x() + 11.0 * s, box.y() + 15.6 * s)
            check.lineTo(box.x() + 15.8 * s, box.y() + 10.2 * s)
            pen = QPen(QColor(255, 255, 255, 170) if disabled
                       else QColor("#ffffff"), 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(check)
        else:
            bg = motion.role_color("check_bg")
            border = motion.role_color("accent") if self.underMouse() \
                else motion.role_color("text2")
            if disabled:
                bg.setAlpha(90)
                border.setAlpha(90)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(box, 4, 4)
            p.setPen(QPen(border, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(box, 4, 4)
        text = self.text()
        if text:
            p.setFont(self.font())
            color = motion.role_color("text")
            if disabled:
                color.setAlpha(120)
            p.setPen(color)
            avail = max(0.0, self.width() - self.IND - self.SPACING)
            el = p.fontMetrics().elidedText(
                text, Qt.TextElideMode.ElideRight, int(avail))
            p.drawText(
                QRectF(self.IND + self.SPACING, 0, avail, self.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, el)
        p.end()


class ToggleSwitch(QCheckBox):
    """大众款圆球开关：轨道胶囊 + 白色圆球，开=强调色底球在右，关=灰底球在左，
    点击圆球左右滑动（170ms 缓动）。是 QCheckBox 子类：setChecked/toggled 照旧，
    空格键可切换；关闭 QSS 指示器，全部自绘（同 Tick 的路线）。"""

    W, H = 44, 24          # 轨道尺寸（放在 44×26 的设置行控件位里刚好）
    KNOB = 18              # 圆球直径

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pos = 1.0 if self.isChecked() else 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setDuration(170)
        self._anim.valueChanged.connect(self._on_pos)
        self.toggled.connect(self._slide)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, False)

    def sizeHint(self) -> QSize:
        return QSize(self.W, self.H)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def _on_pos(self, v):
        self._pos = float(v)
        self.update()

    def _slide(self, on: bool):
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def setChecked(self, on: bool):  # noqa: N802 (Qt 命名)
        super().setChecked(bool(on))
        # 程序性设置（初始化/回滚）不等动画循环，直接落位
        if self._anim.state() != QVariantAnimation.State.Running:
            self._pos = 1.0 if self.isChecked() else 0.0
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        enabled = self.isEnabled()
        dim = 1.0 if enabled else 0.38   # 禁用=整体半透明（保留各部件原 alpha）

        def al(col: QColor) -> QColor:
            col.setAlpha(int(col.alpha() * dim))
            return col

        track = QRectF(0.75, 0.75, self.W - 1.5, self.H - 1.5)
        on = self.isChecked()
        if on:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(al(motion.role_color("accent")))
            p.drawRoundedRect(track, (self.H - 1.5) / 2, (self.H - 1.5) / 2)
        else:
            pen = QPen(al(motion.role_color("text3")), 1.5)
            if self.underMouse():
                pen.setColor(al(motion.role_color("accent2")))
            p.setPen(pen)
            p.setBrush(al(motion.role_color("btn_bg")))
            p.drawRoundedRect(track, (self.H - 1.5) / 2, (self.H - 1.5) / 2)
        # 圆球：白底 + 一点投影，位置随 _pos 滑动
        margin = 3.0
        x = margin + (self.W - 2 * margin - self.KNOB) * self._pos
        knob = QRectF(x, (self.H - self.KNOB) / 2, self.KNOB, self.KNOB)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(al(QColor(15, 23, 42, 40)))
        p.drawEllipse(knob.translated(0, 1))
        p.setBrush(al(QColor("#ffffff")))
        p.drawEllipse(knob)
        p.end()


class _SectionArrow(QWidget):
    """分组标题左侧的小箭头：展开/折叠时旋转过渡（Argus 式动效）。"""

    def __init__(self, expanded: bool = True, parent=None):
        super().__init__(parent)
        self.setFixedSize(14, 20)
        self._angle = 0.0 if expanded else -90.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(170)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_angle)

    def _on_angle(self, v):
        self._angle = float(v)
        self.update()

    def animate_to(self, expanded: bool):
        self._anim.stop()
        self._anim.setStartValue(self._angle)
        self._anim.setEndValue(0.0 if expanded else -90.0)
        self._anim.start()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(motion.role_color("text3")))
        pen.setWidthF(1.7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.translate(self.width() / 2.0, self.height() / 2.0 + 1.0)
        p.rotate(self._angle)
        path = QPainterPath()
        path.moveTo(-3.4, -1.7)
        path.lineTo(0.0, 1.7)
        path.lineTo(3.4, -1.7)
        p.drawPath(path)
        p.end()


class SectionTitle(QWidget):
    """分组标题：箭头 + 标题文字 + 圆形 count 徽章，可点击折叠/展开。

    对齐：固定行高 30，箭头/文字/徽章盒子统一 AlignVCenter 垂直居中，
    保证各组「今日 / 计划 / 逾期 / 完成」渲染基线一致（均为两字标题）。
    """

    toggled = Signal(bool)  # 展开(True) / 折叠(False)

    def __init__(self, text: str, count: int = 0, accent: str = "blue",
                 expanded: bool = True, parent=None):
        super().__init__(parent)
        self._expanded = expanded
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(30)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 2)
        lay.setSpacing(6)

        vc = Qt.AlignmentFlag.AlignVCenter

        self.arrow = _SectionArrow(expanded)
        lay.addWidget(self.arrow, 0, vc)

        self.label = QLabel(text)
        self.label.setObjectName("sectionTitle")
        self.label.setProperty("accent", accent)
        self.label.setFixedHeight(20)
        self.label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self.label, 0, vc)

        self.badge = QLabel(str(count))
        self.badge.setObjectName("countBadge")
        self.badge.setProperty("accent", accent)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # 单位数 16px 圆，两位数横向扩为胶囊（min-width 撑开）
        self.badge.setFixedSize(max(16, self.badge.sizeHint().width() + 6), 16)
        lay.addWidget(self.badge, 0, vc)

        lay.addStretch(1)

        # 悬停时标题行淡色底（与任务行同一套缓动）
        self._hover = motion.install_hover_row(self, 7.0)
        self._hover.changed.connect(lambda _v: self.update())

    def paintEvent(self, event):
        super().paintEvent(event)
        t = self._hover.value if hasattr(self, "_hover") else 0.0
        if t <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        base = QColor(motion.COLORS["text"])
        base.setAlphaF(0.045 * t)
        p.setBrush(base)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0, 1.5, 0, -1.5), 7, 7)
        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.set_expanded(not self._expanded)
            event.accept()

    def set_expanded(self, expanded: bool):
        self._expanded = expanded
        self.arrow.animate_to(expanded)
        self.toggled.emit(expanded)

    def is_expanded(self) -> bool:
        return self._expanded


class TaskRow(QFrame):
    """单个任务行。点击切换完成状态，双击/按钮打开详情，右键快捷编辑。"""

    checked = Signal(int, bool)     # task_id, done
    open_requested = Signal(int)    # task_id
    context_requested = Signal(int, object)   # task_id, 全局坐标 QPoint

    def __init__(self, task: dict, parent=None):
        super().__init__(parent)
        self.task_id = task["id"]
        self._task = task
        self.setObjectName("taskRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(10)

        self.check = Tick()
        self.check.setChecked(task["status"] == 1)
        self.check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check.toggled.connect(self._on_toggle)
        lay.addWidget(self.check, 0, Qt.AlignmentFlag.AlignTop)

        # 中间：标题 + meta 标签
        mid = QVBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(3)

        self._name = HighlightLabel(task["title"])
        self._name.setObjectName("taskName")
        mid.addWidget(self._name)
        self._apply_title(task)

        # 搜索命中备注时在标题下方直接显示带高亮的摘录，不需要进详情才看见。
        # 非搜索场景整块隐藏，不改变主页/历史列表的原有布局。
        self._search_box = QFrame()
        self._search_box.setObjectName("searchSnippet")
        self._search_box.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        sbl = QHBoxLayout(self._search_box)
        sbl.setContentsMargins(8, 4, 8, 4)
        sbl.setSpacing(5)
        self._search_tag = QLabel("备注")
        self._search_tag.setObjectName("searchSnippetTag")
        self._snippet_text = HighlightLabel()
        self._snippet_text.setObjectName("searchSnippetText")
        sbl.addWidget(self._search_tag, 0, Qt.AlignmentFlag.AlignTop)
        sbl.addWidget(self._snippet_text, 1)
        self._search_box.hide()
        mid.addWidget(self._search_box)

        self._meta = QHBoxLayout()
        self._meta.setContentsMargins(0, 0, 0, 0)
        self._meta.setSpacing(5)
        mid.addLayout(self._meta)

        # 时间详情行：创建/完成时间各自包成小胶囊
        self._sub = QWidget()
        self._sub.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._sub_box = QHBoxLayout(self._sub)
        self._sub_box.setContentsMargins(0, 0, 0, 0)
        self._sub_box.setSpacing(5)
        mid.addWidget(self._sub)

        lay.addLayout(mid, 1)

        # 右侧：时间 + 附件图标
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(3)
        self.time_label = QLabel()
        self.time_label.setObjectName("taskTime")
        right.addWidget(self.time_label, 0, Qt.AlignmentFlag.AlignRight)
        self._attach_box = QHBoxLayout()
        self._attach_box.setContentsMargins(0, 0, 0, 0)
        self._attach_box.setSpacing(1)
        right.addLayout(self._attach_box)
        lay.addLayout(right)
        lay.setAlignment(right, Qt.AlignmentFlag.AlignTop)

        # 三段时间的构建签名缓存：30 秒心跳只在文案真的变了才重建控件
        self._meta_sig = None
        self._sub_sig = None
        self._time_sig = None
        self._build_meta(task)
        self._build_sub(task)
        self._build_time(task)
        self._build_attach_icons(task)
        self._apply_search(task)
        # 行级 done 属性：QSS 据此渲染整行淡化（绿背景 + 左侧绿条）
        self.setProperty("done", task["status"] == 1)
        # 悬停缓动：底色与左侧强调条按进度淡入，避免瞬间跳色
        self._hover = motion.install_hover_row(self)
        self._hover.changed.connect(lambda _v: self.update())

    def paintEvent(self, event):
        """QSS 画完底子后，再叠一层随悬停进度淡入的高亮与左侧色条。"""
        super().paintEvent(event)
        t = self._hover.value if hasattr(self, "_hover") else 0.0
        if t <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        done = bool(self.property("done"))
        base = QColor(34, 197, 94) if done else QColor(motion.COLORS["text"])
        base.setAlphaF((0.10 if done else 0.055) * t)
        p.setBrush(base)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5),
                          11, 11)
        if not done:
            accent = QColor(motion.COLORS["accent"])
            accent.setAlphaF(0.85 * t)
            h = max(6.0, self.height() - 16.0) * (0.55 + 0.45 * t)
            y = (self.height() - h) / 2.0
            p.setBrush(accent)
            p.drawRoundedRect(QRectF(3.5, y, 3.0, h), 1.5, 1.5)
        p.end()

    def _apply_title(self, t: dict):
        """标题与完成态（行复用后标题可能被改，必须在 refresh 里同步）。"""
        self._name.setText(t["title"])
        done = t["status"] == 1
        self._name.setProperty("done", done)
        self._name.style().unpolish(self._name)
        self._name.style().polish(self._name)

    def _apply_search(self, t: dict):
        """把搜索命中区间映射到标题与备注摘录；普通列表不显示摘录。"""
        meta = t.get("_search") or {}
        self._name.set_highlights(meta.get("title_ranges") or ())
        snippet = meta.get("note_snippet") or meta.get("attachment_snippet")
        if not snippet or not snippet.get("text"):
            self._search_box.hide()
            return
        label = snippet.get("label") or "备注"
        self._search_tag.setText(label)
        self._snippet_text.setText(snippet.get("text") or "")
        self._snippet_text.set_highlights(snippet.get("ranges") or ())
        if label == "备注":
            self._snippet_text.setToolTip(t.get("note") or snippet["text"])
        else:
            self._snippet_text.setToolTip(snippet["text"])
        self._search_box.show()

    def _build_meta(self, t: dict):
        chips: list[tuple[str, str]] = []
        if t.get("recurring"):
            names = {"daily": "每日", "weekly": "每周", "monthly": "每月"}
            chips.append((names.get(t["recurring"], "循环"), "cat"))
        if t["status"] == 1:
            chips.append(("已完成", "done"))
        elif t["overdue"]:
            chips.append(("逾期", "overdue"))
        elif t["due_date"] == _today():
            chips.append(("今天", "today"))
        elif t["due_date"] and t["due_date"] > _today():
            # 计划待办：主页「计划」分组里按计划日标注
            chips.append((f"计划 {t['due_date'][5:].replace('-', '/')}", "soon"))
        elif t["due_date"] and t["due_date"] <= _soon_date():
            chips.append(("即将到期", "soon"))

        sig = tuple(chips)
        if sig == self._meta_sig:
            return
        self._meta_sig = sig
        # 清空旧标签
        while self._meta.count():
            item = self._meta.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        for text, kind in chips:
            lbl = Chip(text, kind)
            self._meta.addWidget(lbl)
        self._meta.addStretch(1)

    def _build_sub(self, t: dict):
        """时间详情行：创建/完成时间各包一枚小胶囊；逾期行补计划日胶囊。"""
        parts: list[tuple[str, str]] = []
        if t.get("created_label"):
            parts.append((f"创建 {t['created_label']}", "time"))
        if t.get("start_date"):
            start_txt = t.get("start_label") or t["start_date"]
            if not t.get("start_label") and t.get("start_time"):
                start_txt += f" {t['start_time']}"
            parts.append((f"开始 {start_txt}", "time"))
        if t["status"] == 1:
            if t.get("completed_label"):
                parts.append(("完成 " + t["completed_label"], "time"))
        elif t["overdue"] and t["due_date"]:
            parts.append((f"计划 {t['due_date']}", "time"))
        sig = tuple(parts)
        if sig == self._sub_sig:
            return
        self._sub_sig = sig
        while self._sub_box.count():
            item = self._sub_box.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        for text, kind in parts:
            self._sub_box.addWidget(Chip(text, kind))
        self._sub_box.addStretch(1)

    def sub_texts(self) -> list[str]:
        """当前时间详情胶囊的文字列表（测试/自检用）。"""
        return [self._sub_box.itemAt(i).widget().text()
                for i in range(self._sub_box.count())
                if isinstance(self._sub_box.itemAt(i).widget(), Chip)]

    def _due_dt(self, t: dict):
        """计划完成时刻；无计划日返回 None（口径与数据层一致：缺时间按 23:59:59）。"""
        import datetime as dt
        if not t.get("due_date"):
            return None
        try:
            d = dt.date.fromisoformat(t["due_date"])
            tm_s = t.get("due_time")
            tm = dt.time.fromisoformat(tm_s) if tm_s else dt.time(23, 59, 59)
            return dt.datetime.combine(d, tm)
        except ValueError:
            return None

    def _start_dt(self, t: dict):
        """计划开始时刻；无计划开始日返回 None（缺时间按当天 00:00 起算）。"""
        import datetime as dt
        if not t.get("start_date"):
            return None
        try:
            d = dt.date.fromisoformat(t["start_date"])
            tm_s = t.get("start_time")
            tm = dt.time.fromisoformat(tm_s) if tm_s else dt.time(0, 0, 0)
            return dt.datetime.combine(d, tm)
        except ValueError:
            return None

    def _time_info(self, t: dict) -> tuple[str, bool, bool, bool]:
        """右侧胶囊：(文字, 完成态, 逾期态, 临期态)，时长一律自适应两级。"""
        import datetime as dt
        now = dt.datetime.now()
        if t["status"] == 1:
            try:
                a = dt.datetime.strptime(t["created_at"], "%Y-%m-%d %H:%M:%S")
                b = dt.datetime.strptime(
                    t["completed_at"], "%Y-%m-%d %H:%M:%S")
                return (f"用时 {two_unit_span(a, b)}", True, False, False)
            except Exception:
                return ("已完成", True, False, False)
        due = self._due_dt(t)
        start = self._start_dt(t)
        if t["overdue"]:
            anchor = due
            if anchor is None:
                # 无计划日：从创建次日 0 点起算（与数据层逾期时长同口径）
                try:
                    created = dt.datetime.strptime(
                        t["created_at"], "%Y-%m-%d %H:%M:%S")
                    anchor = (created + dt.timedelta(days=1)).replace(
                        hour=0, minute=0, second=0, microsecond=0)
                except Exception:
                    anchor = None
            if anchor is None:
                return ("逾期", False, True, False)
            return (f"逾期 {two_unit_span(anchor, now)}", False, True, False)
        # 有开始时间且还没到：先告诉用户“距开始还有多久”，而不是一上来
        # 就报结束倒计时。30 秒心跳会重新计算，跨过开始时刻自动切到下一阶段。
        if start is not None and start > now:
            left = (start - now).total_seconds()
            return (f"距开始 {two_unit_span(now, start)}",
                    False, False, left < 86400)
        if due is not None:
            if due <= now:
                # 计划日就是今天、时刻已过：分组还没判逾期，先把倒计时转成逾期口吻
                return (f"逾期 {two_unit_span(due, now)}", False, True, False)
            left = (due - now).total_seconds()
            # 已设置并到达开始时刻：进入 [开始, 结束] 区间，改报距结束；
            # 只有结束时间的老任务仍沿用原来的「剩 …」文案。
            label = "距结束" if start is not None else "剩"
            return (f"{label} {two_unit_span(now, due)}",
                    False, False, left < 86400)
        return ("", False, False, False)

    def _build_time(self, t: dict):
        info = self._time_info(t)
        if info == self._time_sig:
            return
        self._time_sig = info
        text, done, over, soon = info
        self.time_label.setText(text)
        self.time_label.setVisible(bool(text))
        self.time_label.setProperty("overdue", over)
        self.time_label.setProperty("done", done)
        self.time_label.setProperty("soon", soon)
        tips = []
        if t.get("start_date"):
            tips.append(
                f"计划开始 {t['start_date']} {t.get('start_time') or '00:00'}")
        if t.get("due_date"):
            tips.append(
                f"计划完成 {t['due_date']} {t.get('due_time') or '23:59'}")
        self.time_label.setToolTip("\n".join(tips))
        self.time_label.style().unpolish(self.time_label)
        self.time_label.style().polish(self.time_label)

    def tick_times(self):
        """30 秒心跳：倒计时/逾期时长变了才重画右侧胶囊。"""
        self._build_time(self._task)

    def _build_attach_icons(self, t: dict):
        """右侧附件图标：类型图标 + 绿点(存在)/红点(失效)。"""
        while self._attach_box.count():
            item = self._attach_box.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        atts = t.get("attachments", []) or []
        if not atts:
            return
        self._attach_box.addStretch(0)
        for a in atts:
            tip = a["name"] + ("（已失效）" if not a["exists"] else "")
            kind_icon = {"image": "image", "file": "file",
                         "folder": "folder"}.get(a["kind"], "file")
            color = icons.role_color("text2") if a["exists"] else "#ef4444"
            ic = QLabel()
            ic.setPixmap(icons.pixmap(kind_icon, 13, color))
            ic.setToolTip(tip)
            self._attach_box.addWidget(ic)
            dot = QLabel("●")
            dot.setToolTip(tip)
            dot.setStyleSheet(
                f"color:{'#22c55e' if a['exists'] else '#ef4444'};font-size:7px;")
            self._attach_box.addWidget(dot)

    def _on_toggle(self, checked: bool):
        self._task["status"] = 1 if checked else 0
        self.checked.emit(self.task_id, checked)

    def mouseDoubleClickEvent(self, event):
        self.open_requested.emit(self.task_id)
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event):
        # 右键：主窗据此弹快捷菜单（计划/提醒/循环），不在行内做决定
        try:
            pos = event.globalPosition().toPoint()
        except AttributeError:      # 老式 Qt：globalPos()
            pos = event.globalPos()
        self.context_requested.emit(self.task_id, pos)
        event.accept()

    def refresh(self, task: dict):
        self._task = task
        self._apply_title(task)
        self._apply_search(task)
        self.check.blockSignals(True)
        self.check.setChecked(task["status"] == 1)
        self.check.blockSignals(False)
        self._build_meta(task)
        self._build_sub(task)
        self._build_time(task)
        self._build_attach_icons(task)
        # 完成态变化时同步行属性（QSS 整行淡化需要重新 polish）
        done = task["status"] == 1
        if self.property("done") != done:
            self.setProperty("done", done)
            self.style().unpolish(self)
            self.style().polish(self)


def _today() -> str:
    import datetime as dt
    return dt.date.today().isoformat()


def _soon_date() -> str:
    import datetime as dt
    return (dt.date.today() + dt.timedelta(days=2)).isoformat()


class EmptyHint(QLabel):
    def __init__(self, text: str = "暂无任务", parent=None):
        super().__init__(text, parent)
        self.setObjectName("hint")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(48)


class _NoWheelMixin:
    """禁用悬停滚轮改值：忽略滚轮事件，交由父级（滚动区）滚动表单。"""

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()


class _HoverCalendar(QCalendarWidget):
    """计划日日历：鼠标所在日期显示浅色圆角标记 + 手型光标。

    QSS 的 :hover 对日历单元格不生效，所以用 paintCell 在 Qt 给出的
    真实单元格矩形内自行绘制，不需要任何坐标换算（换算容易差出表头高度）。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hover_date: QDate | None = None
        self._hover_color = QColor(59, 130, 246, 46)
        self.setMouseTracking(True)
        self._view = None
        for child in self.findChildren(QWidget):
            if child.metaObject().className().endswith("QCalendarView"):
                self._view = child
                break
        if self._view is not None:
            self._view.setMouseTracking(True)
            self._view.viewport().setMouseTracking(True)
            self._view.setCursor(Qt.CursorShape.PointingHandCursor)
            self._view.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
            self._view.installEventFilter(self)

    def set_hover_color(self, color: QColor):
        self._hover_color = QColor(color)
        self.updateCells()

    # ---- 悬停跟踪 ----
    def _set_hover(self, date: QDate | None):
        if date is None or not date.isValid() or date.month() != self.monthShown():
            date = None
        if date != self._hover_date:
            prev, self._hover_date = self._hover_date, date
            for d in (prev, date):
                if d is not None:
                    self.updateCell(d)

    def _track(self, global_pos):
        if self._view is None:
            return
        local = self._view.viewport().mapFromGlobal(global_pos)
        vp = self._view.viewport().rect()
        if not vp.contains(local):
            self._set_hover(None)
            return
        row = self._view.rowAt(local.y())
        col = self._view.columnAt(local.x())
        if row < 1 or col < 0:      # 第 0 行是星期表头
            self._set_hover(None)
            return
        sel = self.selectedDate()
        first = QDate(sel.year(), sel.month(), 1)
        lead = (first.dayOfWeek() + 6) % 7
        self._set_hover(first.addDays((row - 1) * 7 + col - lead))

    def eventFilter(self, obj, event):
        if self._view is not None and obj is self._view:
            et = event.type()
            if et == QEvent.Type.MouseMove:
                self._track(event.globalPosition().toPoint())
            elif et == QEvent.Type.Leave:
                self._set_hover(None)
        return super().eventFilter(obj, event)

    def mouseMoveEvent(self, event):
        self._track(event.globalPosition().toPoint())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._set_hover(None)
        super().leaveEvent(event)

    # ---- 绘制 ----
    def paintCell(self, painter, rect, date):
        # 先让 Qt 画完默认单元格（背景 + 数字），再叠一层半透明色；
        # 反过来的话默认背景会把标记完全盖住。
        super().paintCell(painter, rect, date)
        if self._hover_date is not None and date == self._hover_date:
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(self._hover_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect.adjusted(2, 1, -2, -1), 6, 6)
            painter.restore()


class _CalendarPopup(QFrame):
    """迷你日历弹窗（QCalendarWidget + 今天），跟随全局主题 QSS。

    1.3.87：透明顶层 + `paint_round_card()` 自绘 12px 抗锯齿实底圆角。
    此前用二值窗口 mask 裁角会出现阶梯锯齿；现在四角由 QPainter 抗锯齿
    过渡到透明，卡片底色和预合成描边仍与主题 QSS 同源。
    """

    picked = Signal(QDate)
    RAD = 12

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setObjectName("calendarPopup")
        # 透明顶层 + 自绘抗锯齿圆角（paintEvent），不再用二值 mask 裁角。
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        self.cal = _HoverCalendar(self)
        self.cal.setObjectName("miniCalendar")
        self.cal.setGridVisible(False)
        self.cal.setVerticalHeaderFormat(
            QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        self.cal.setHorizontalHeaderFormat(
            QCalendarWidget.HorizontalHeaderFormat.SingleLetterDayNames)
        self.cal.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
        try:
            self.cal.setLocale(QLocale(QLocale.Language.Chinese,
                                       QLocale.Country.China))
        except Exception:
            pass
        self.cal.setMinimumSize(292, 246)
        self.cal.setSizePolicy(self.cal.sizePolicy().horizontalPolicy(),
                               self.cal.sizePolicy().verticalPolicy())
        self.cal.clicked.connect(self._on_clicked)
        lay.addWidget(self.cal)

        # QSS 主题下默认的翻页图标是黑图，深色主题里几乎不可见；
        # 去掉图标改用文字箭头，颜色交给 QSS 的 color 属性。
        for name, arrow in (("qt_calendar_prevmonth", "‹"),
                            ("qt_calendar_nextmonth", "›")):
            btn = self.cal.findChild(QToolButton, name)
            if btn is not None:
                btn.setIcon(QIcon())
                btn.setText(arrow)
                btn.setAutoRaise(True)

        foot = QHBoxLayout()
        foot.setContentsMargins(2, 0, 2, 0)
        foot.addStretch(1)
        self.btn_today = QPushButton("回到今天")
        self.btn_today.setObjectName("ghost")
        self.btn_today.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_today.clicked.connect(self._pick_today)
        foot.addWidget(self.btn_today)
        lay.addLayout(foot)

    def prepare(self, current: QDate, min_date: QDate, max_date: QDate):
        """每次弹出前同步当前值、可选范围，并按内容重算尺寸。"""
        lo = min_date if min_date.isValid() else QDate(1900, 1, 1)
        hi = max_date if max_date.isValid() else QDate(2100, 12, 31)
        self.cal.setDateRange(lo, hi)
        if current.isValid():
            self.cal.setSelectedDate(current)
            self.cal.setCurrentPage(current.year(), current.month())
        self.btn_today.setEnabled(lo <= QDate.currentDate() <= hi)
        self.adjustSize()

    def _pick_today(self):
        d = QDate.currentDate()
        self.cal.setSelectedDate(d)
        self.picked.emit(d)
        self.close()

    def _on_clicked(self, d: QDate):
        if d.isValid():
            self.picked.emit(d)
        self.close()

    def showEvent(self, event):
        # 弹层永远实底：套用主窗存下的「背景不缩放」QSS（1.3.70），
        # 否则继承了主窗缩放色，会透出底下的任务列表文字
        import theme
        if theme.POPUP_QSS and self.styleSheet() != theme.POPUP_QSS:
            self.setStyleSheet(theme.POPUP_QSS)
        super().showEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        import theme
        paint_round_card(self, self.RAD, *theme.popup_round_colors())


def move_popup_near(popup: QWidget, anchor: QPoint, prefer_above: bool = False):
    """把弹层放到锚点附近并钳在屏幕可用区内；下方放不下时自动翻到上方。"""
    screen = QApplication.screenAt(anchor) or QApplication.primaryScreen()
    if screen is None:
        popup.move(anchor)
        return
    avail = screen.availableGeometry()
    w, h = popup.width(), popup.height()
    x = min(max(anchor.x(), avail.left()),
            max(avail.left(), avail.right() - w + 1))
    y = anchor.y() - h if prefer_above else anchor.y()
    if not prefer_above and y + h - 1 > avail.bottom():
        y = anchor.y() - h
    y = min(max(y, avail.top()), max(avail.top(), avail.bottom() - h + 1))
    popup.move(x, y)


class TimeSlotPopup(QFrame):
    """半小时间隔的时间选择弹层：48 个时段，6 列 × 8 行，外观同迷你日历。

    右键计划选完日期后自动弹出；详情页选日期后也弹出同一组件，但详情页的
    QTimeEdit 仍然保留，可以继续直接输入精确到分钟的时间。
    """

    picked = Signal(QTime)
    RAD = 12
    STEP_MINUTES = 30

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setObjectName("timePopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(4)

        self.title = QLabel("选择时间")
        self.title.setObjectName("timePopupTitle")
        lay.addWidget(self.title)
        self.hint = QLabel("每 30 分钟一档")
        self.hint.setObjectName("timePopupHint")
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)
        lay.addSpacing(4)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(4)
        self._buttons: list[tuple[QTime, QPushButton]] = []
        for i in range(24 * 60 // self.STEP_MINUTES):
            minutes = i * self.STEP_MINUTES
            slot = QTime(minutes // 60, minutes % 60)
            btn = QPushButton(slot.toString("HH:mm"))
            btn.setObjectName("timeSlotBtn")
            btn.setCheckable(True)
            # 不交给 AutoExclusive：QAbstractButton 的自动互斥组不允许把
            # 已选中的档位清空，精确分钟（如 14:37）再次打开时会残留旧高亮。
            # prepare 里自己保证同时只选中当前这一个半点档。
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"选择 {slot.toString('HH:mm')}")
            btn.clicked.connect(lambda _=False, t=slot: self._choose(t))
            grid.addWidget(btn, i // 6, i % 6)
            self._buttons.append((slot, btn))
        lay.addLayout(grid)
        self._date = QDate()

    def prepare(self, date: QDate | None, current: QTime | None,
                earliest: QTime | None = None, latest: QTime | None = None,
                note: str = ""):
        """同步日期标题、当前值高亮、可用时段（最早/最晚含端点）。"""
        self._date = QDate(date) if date is not None else QDate()
        if self._date.isValid():
            loc = QLocale(QLocale.Language.Chinese, QLocale.Country.China)
            week = loc.dayName(self._date.dayOfWeek(),
                               QLocale.FormatType.ShortFormat)
            self.title.setText(
                f"{self._date.month()}月{self._date.day()}日 {week} · 选择时间")
        else:
            self.title.setText("选择时间")

        cur = QTime(current) if current is not None else QTime()
        is_half = cur.isValid() and cur.minute() in (0, 30) and cur.second() == 0
        enabled_count = 0
        for slot, btn in self._buttons:
            ok = ((earliest is None or slot >= earliest)
                  and (latest is None or slot <= latest))
            btn.setEnabled(ok)
            btn.setChecked(bool(ok and is_half and slot == cur))
            if ok:
                enabled_count += 1

        tip = note.strip() or "每 30 分钟一档"
        if earliest is not None or latest is not None:
            lo = earliest.toString("HH:mm") if earliest is not None else "00:00"
            hi = latest.toString("HH:mm") if latest is not None else "23:30"
            tip += f" · 可选 {lo}–{hi}"
        if enabled_count == 0:
            tip = "这个日期没有可用的时段，请关闭后改选其它日期"
        self.hint.setText(tip)
        self.adjustSize()

    def _choose(self, t: QTime):
        self.picked.emit(t)
        self.close()

    def showEvent(self, event):
        import theme
        if theme.POPUP_QSS and self.styleSheet() != theme.POPUP_QSS:
            self.setStyleSheet(theme.POPUP_QSS)
        super().showEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        import theme
        paint_round_card(self, self.RAD, *theme.popup_round_colors())


class NoWheelDateEdit(_NoWheelMixin, QDateEdit):
    """日期输入框：点击即弹出主题化小日历。

    Qt 原生 calendarPopup 的下拉箭头被 QSS 覆盖后不可见，点击文本框只会
    进入键盘编辑，用户看不到日历入口；这里改为自绘入口按钮 + 自定义弹窗，
    并在整块控件上拦截点击，保证"点哪里都能出日历"。
    """

    datePicked = Signal(QDate)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCalendarPopup(False)  # 统一走自绘小日历
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setMinimumHeight(32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._press_inside = False

        self._popup = _CalendarPopup(self)
        self._popup.picked.connect(self._apply_picked)

        self._cal_btn = QToolButton(self)
        self._cal_btn.setObjectName("calTrigger")
        self._cal_btn.setIcon(icons.icon_for("text2", "calendar", 16))
        self._cal_btn.setIconSize(QSize(16, 16))
        self._cal_btn.setToolTip("打开日历选择日期（F4 / Alt+↓）")
        self._cal_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cal_btn.setFixedSize(24, 24)
        self._cal_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._cal_btn.clicked.connect(self.open_calendar)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._cal_btn.move(self.width() - 28, (self.height() - 24) // 2)

    def mousePressEvent(self, event):
        self._press_inside = event.button() == Qt.MouseButton.LeftButton
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        inside = self._press_inside
        self._press_inside = False
        super().mouseReleaseEvent(event)
        if inside and event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self.open_calendar()

    def keyPressEvent(self, event):
        alt_down = (event.key() == Qt.Key.Key_Down
                    and bool(event.modifiers() & Qt.KeyboardModifier.AltModifier))
        if event.key() == Qt.Key.Key_F4 or alt_down:
            self.open_calendar()
            return
        super().keyPressEvent(event)

    def open_calendar(self):
        if not self.isEnabled():
            return
        self._popup.prepare(self.date(), self.minimumDate(), self.maximumDate())
        size = self._popup.size()
        anchor = self.mapToGlobal(QPoint(0, self.height() + 4))
        screen = QApplication.screenAt(anchor) or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        x = min(max(anchor.x(), avail.left()), avail.right() - size.width() + 1)
        y = anchor.y()
        if y + size.height() > avail.bottom():
            # 下方放不下则翻到控件上方
            y = self.mapToGlobal(QPoint(0, 0)).y() - size.height() - 4
        self._popup.move(x, y)
        self._popup.show()
        self._popup.raise_()
        self._popup.cal.setFocus()

    def _apply_picked(self, d: QDate):
        if d.isValid() and d != self.date():
            self.setDate(d)
            self.dateChanged.emit(d)
        if d.isValid():
            # 只有用户从日历里点选才发：程序加载任务时 setDate 不会弹时间窗。
            self.datePicked.emit(d)


class NoWheelTimeEdit(_NoWheelMixin, QTimeEdit):
    """时间输入框：仍可直接输入/步进到精确分钟，也可弹出半小时间隔选择器。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        # 原生 QTimeEdit 的上下箭头会以方形子控件画在圆角框右侧，把整块
        # 8px 圆角边框顶出直角。这里关掉原生按钮，改用贴合圆角框内部的
        # 自绘小箭头，输入精确分钟/键盘上下键与 stepBy 行为不变。
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self._time_popup: TimeSlotPopup | None = None
        self._up_btn = self._make_step_button("▴", "增加时间", 1)
        self._down_btn = self._make_step_button("▾", "减少时间", -1)

    def _make_step_button(self, text: str, tip: str, delta: int):
        btn = QToolButton(self)
        btn.setObjectName("timeStepBtn")
        btn.setText(text)
        btn.setToolTip(tip)
        btn.setAutoRaise(True)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedSize(22, 15)
        btn.clicked.connect(lambda: self.stepBy(delta))
        return btn

    def resizeEvent(self, event):
        super().resizeEvent(event)
        up = getattr(self, "_up_btn", None)
        down = getattr(self, "_down_btn", None)
        if up is None or down is None:
            return
        gap = 0
        total = max(20, self.height() - 8)
        h = max(10, (total - gap) // 2)
        x = self.width() - up.width() - 5
        y = (self.height() - (h * 2 + gap)) // 2
        up.move(x, y)
        down.move(x, y + h + gap)

    def open_time_popup(self, date: QDate | None = None,
                        earliest: QTime | None = None,
                        latest: QTime | None = None,
                        note: str = "") -> TimeSlotPopup | None:
        if not self.isEnabled():
            return None
        if self._time_popup is None:
            self._time_popup = TimeSlotPopup(self)
            self._time_popup.picked.connect(self._apply_time_picked)
        popup = self._time_popup
        popup.prepare(date if date is not None else self.date(), self.time(),
                      earliest, latest, note)
        move_popup_near(popup, self.mapToGlobal(QPoint(0, self.height() + 4)))
        popup.show()
        popup.raise_()
        return popup

    def _apply_time_picked(self, t: QTime):
        if t.isValid() and t != self.time():
            self.setTime(t)


class NoWheelComboBox(_NoWheelMixin, QComboBox):
    """禁滚轮下拉框：右侧自绘细箭头。

    QSS 里 ::`down-arrow` 想用 border 画三角在 Qt 中不生效（会显示成一条横杠），
    原生箭头又被主题样式覆盖得几乎不可见，所以这里直接画一个细 V 形箭头。
    """

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = self.palette().color(QPalette.ColorRole.WindowText)
        pen = QPen(color)
        pen.setWidthF(1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        cx = self.width() - 14.0
        cy = self.height() / 2.0
        w, h = 4.0, 2.4
        path = QPainterPath()
        path.moveTo(cx - w, cy - h)
        path.lineTo(cx, cy + h)
        path.lineTo(cx + w, cy - h)
        p.drawPath(path)
        p.end()


class NoWheelSlider(_NoWheelMixin, QSlider):
    pass


_NOTE_BODY_RE = re.compile(r"<body[^>]*>(.*?)</body>", re.IGNORECASE | re.DOTALL)


def note_html_payload(editor: QTextEdit) -> str:
    """取备注的富文本片段（不含 Qt 的 html/head/body 与默认字体样式）。

    只保存 body 内部，加载时用当前主题的控件字体，不会把旧主题的
    font-family/font-size 写死；纯文本为空时返回空串，清空备注就清 HTML。
    """
    if not editor.toPlainText().strip():
        return ""
    html = editor.toHtml()
    m = _NOTE_BODY_RE.search(html)
    return m.group(1) if m else html


def set_note_content(editor: QTextEdit, plain: str, rich: str = ""):
    """载入备注：有富文本片段用 setHtml，否则退回旧的纯文本 note。"""
    if rich:
        editor.setHtml(rich)
    else:
        editor.setPlainText(plain or "")


class NoteFormatBar(QWidget):
    """备注的轻量格式条：加粗 / 斜体 / 下划线 / 字体颜色 / 文字底色 / 清除。

    所有按钮都 NoFocus：点击时不会抢走 QTextEdit 的选区，菜单选择也直接
    作用在保留的选区上。只加粗等格式调用 mergeCurrentCharFormat；恢复默认
    颜色/底色按文本片段清除，避免 Qt merge 不清除旧属性的问题。
    """

    _FG_LIGHT = [("默认（跟随主题）", ""), ("红色", "#dc2626"),
                 ("橙色", "#d97706"), ("绿色", "#15803d"),
                 ("蓝色", "#2563eb"), ("紫色", "#7c3aed"),
                 ("灰色", "#64748b")]
    _FG_DARK = [("默认（跟随主题）", ""), ("红色", "#f87171"),
                ("橙色", "#fbbf24"), ("绿色", "#4ade80"),
                ("蓝色", "#60a5fa"), ("紫色", "#c084fc"),
                ("灰色", "#94a3b8")]
    _BG_LIGHT = [("无底色", ""), ("黄色", "#fef08a"), ("绿色", "#bbf7d0"),
                 ("蓝色", "#bfdbfe"), ("粉色", "#fbcfe8"),
                 ("紫色", "#e9d5ff"), ("橙色", "#fed7aa")]
    _BG_DARK = [("无底色", ""), ("黄色", "#713f12"), ("绿色", "#14532d"),
                ("蓝色", "#1e3a8a"), ("粉色", "#831843"),
                ("紫色", "#581c87"), ("橙色", "#7c2d12")]

    def __init__(self, editor: QTextEdit, dark: bool = False, parent=None):
        super().__init__(parent)
        self.editor = editor
        self._dark = bool(dark)
        self._syncing = False
        self.setObjectName("noteFormatBar")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)

        self.btn_bold = self._button("B", "加粗")
        self.btn_bold.setCheckable(True)
        self.btn_bold.setProperty("fmtRole", "bold")
        f = self.btn_bold.font()
        f.setBold(True)
        self.btn_bold.setFont(f)
        self.btn_italic = self._button("I", "斜体")
        self.btn_italic.setCheckable(True)
        self.btn_italic.setProperty("fmtRole", "italic")
        f = self.btn_italic.font()
        f.setItalic(True)
        self.btn_italic.setFont(f)
        self.btn_underline = self._button("U", "下划线")
        self.btn_underline.setCheckable(True)
        self.btn_underline.setProperty("fmtRole", "underline")
        f = self.btn_underline.font()
        f.setUnderline(True)
        self.btn_underline.setFont(f)
        lay.addWidget(self.btn_bold)
        lay.addWidget(self.btn_italic)
        lay.addWidget(self.btn_underline)

        self.btn_color = self._button("颜色 ▾", "字体颜色")
        self.btn_bg = self._button("底色 ▾", "文字底色 / 高亮")
        self.btn_color.setMenu(self._build_menu(
            self._FG_DARK if self._dark else self._FG_LIGHT,
            self._apply_color, "noteColorMenu"))
        self.btn_bg.setMenu(self._build_menu(
            self._BG_DARK if self._dark else self._BG_LIGHT,
            self._apply_background, "noteColorMenu"))
        lay.addWidget(self.btn_color)
        lay.addWidget(self.btn_bg)
        self.btn_clear = self._button("清除", "清除选中文字的格式")
        lay.addWidget(self.btn_clear)

        self.btn_bold.clicked.connect(
            lambda checked: self._toggle("bold", checked))
        self.btn_italic.clicked.connect(
            lambda checked: self._toggle("italic", checked))
        self.btn_underline.clicked.connect(
            lambda checked: self._toggle("underline", checked))
        self.btn_clear.clicked.connect(lambda: self._clear_format())
        editor.currentCharFormatChanged.connect(self._sync_state)
        editor.cursorPositionChanged.connect(self._sync_state)
        self.sync_state()

    def _button(self, text: str, tip: str) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName("noteFmtBtn")
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tip)
        btn.setFixedHeight(24)
        btn.setMinimumWidth(26)
        return btn

    def _swatch_icon(self, color: str) -> QIcon:
        pm = QPixmap(14, 14)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if color:
            p.setPen(QPen(QColor(0, 0, 0, 50), 1))
            p.setBrush(QColor(color))
            p.drawRoundedRect(1.0, 1.0, 12.0, 12.0, 3.0, 3.0)
        else:
            p.setPen(QPen(QColor("#94a3b8"), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(1.5, 1.5, 11.0, 11.0, 3.0, 3.0)
            p.drawLine(3, 11, 11, 3)
        p.end()
        return QIcon(pm)

    def _build_menu(self, choices, callback, name: str) -> QMenu:
        menu = QMenu(self)
        menu.setObjectName(name)
        for label, color in choices:
            act = menu.addAction(self._swatch_icon(color), label)
            act.triggered.connect(
                lambda _checked=False, c=color: callback(c))
        return menu

    def _toggle(self, kind: str, on: bool):
        fmt = QTextCharFormat()
        if kind == "bold":
            fmt.setFontWeight(QFont.Weight.Bold if on else QFont.Weight.Normal)
        elif kind == "italic":
            fmt.setFontItalic(on)
        else:
            fmt.setFontUnderline(on)
        self.editor.mergeCurrentCharFormat(fmt)
        self.editor.setFocus()
        self.sync_state()

    def _change_selection(self, *, foreground: bool, color: str) -> bool:
        """改选区中的一项颜色属性；没有选区时改当前输入格式。"""
        cur = self.editor.textCursor()
        if not cur.hasSelection():
            fmt = self.editor.currentCharFormat()
            if foreground:
                if color:
                    fmt.setForeground(QColor(color))
                else:
                    fmt.clearForeground()
            else:
                if color:
                    fmt.setBackground(QColor(color))
                else:
                    fmt.clearBackground()
            self.editor.setCurrentCharFormat(fmt)
            return True
        start, end = sorted((cur.selectionStart(), cur.selectionEnd()))
        doc = self.editor.document()
        spans: list[tuple[int, int, QTextCharFormat]] = []
        block = doc.findBlock(start)
        while block.isValid() and block.position() < end:
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.isValid():
                    a = frag.position()
                    b = a + frag.length()
                    if b > start and a < end:
                        spans.append((max(start, a), min(end, b),
                                      QTextCharFormat(frag.charFormat())))
                it += 1
            block = block.next()
        for a, b, fmt in reversed(spans):
            if foreground:
                if color:
                    fmt.setForeground(QColor(color))
                else:
                    fmt.clearForeground()
            else:
                if color:
                    fmt.setBackground(QColor(color))
                else:
                    fmt.clearBackground()
            c = QTextCursor(doc)
            c.setPosition(a)
            c.setPosition(b, QTextCursor.MoveMode.KeepAnchor)
            c.setCharFormat(fmt)
        sel = QTextCursor(doc)
        sel.setPosition(start)
        sel.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        self.editor.setTextCursor(sel)
        return True

    def _apply_color(self, color: str):
        self._change_selection(foreground=True, color=color)
        self.editor.setFocus()
        self.sync_state()

    def _apply_background(self, color: str):
        self._change_selection(foreground=False, color=color)
        self.editor.setFocus()
        self.sync_state()

    def _clear_format(self):
        cur = self.editor.textCursor()
        if cur.hasSelection():
            cur.setCharFormat(QTextCharFormat())
            self.editor.setTextCursor(cur)
        else:
            self.editor.setCurrentCharFormat(QTextCharFormat())
        self.editor.setFocus()
        self.sync_state()

    def _sync_state(self, *_args):
        if self._syncing:
            return
        self._syncing = True
        try:
            fmt = self.editor.currentCharFormat()
            self.btn_bold.blockSignals(True)
            self.btn_italic.blockSignals(True)
            self.btn_underline.blockSignals(True)
            self.btn_bold.setChecked(fmt.fontWeight() >= QFont.Weight.Bold)
            self.btn_italic.setChecked(fmt.fontItalic())
            self.btn_underline.setChecked(fmt.fontUnderline())
            self.btn_bold.blockSignals(False)
            self.btn_italic.blockSignals(False)
            self.btn_underline.blockSignals(False)
        finally:
            self._syncing = False

    def sync_state(self):
        self._sync_state()
