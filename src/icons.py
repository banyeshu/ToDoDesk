"""矢量图标系统：用 QPainter 现画线性图标，替代 emoji。

- 应用图标：蓝色渐变圆角方块 + 白色对勾（16px 也能认出）
- 界面图标：统一 24x24 网格、1.8px 圆头描边，按主题文字色着色
- 图标随主题切换：MainWindow.apply_theme 调用 set_theme_colors 后重新取图
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QIcon, QImage, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap)

# 主题色（由 apply_theme 更新），默认按深色主题给一组
_TEXT = "#f0f2f7"
_TEXT2 = "#9aa1b8"
_ACCENT = "#3b82f6"
_CACHE: dict[tuple, QIcon] = {}
_PIX_CACHE: dict[tuple, QPixmap] = {}

SIZES = (16, 20, 24, 32, 48, 64, 128, 256)


def set_theme_colors(text: str, text2: str, accent: str):
    """主题切换时更新图标基色并清空缓存。"""
    global _TEXT, _TEXT2, _ACCENT
    _TEXT, _TEXT2, _ACCENT = text, text2, accent
    _CACHE.clear()
    _PIX_CACHE.clear()


def resource_path(name: str) -> str:
    """图标资源定位：兼容 PyInstaller 打包（_MEIPASS）与源码运行。

    源码运行时图标放在仓库 assets/ 下，打包后由 spec 放到 _MEIPASS 根目录。
    """
    base = getattr(sys, "_MEIPASS", None)
    if base:
        p = Path(base) / name
        if p.exists():
            return str(p)
    here = Path(__file__).resolve().parent
    for cand in (here / name, here.parent / "assets" / name):
        if cand.exists():
            return str(cand)
    return str(here / name)


# ---------------------------------------------------------------- 应用图标
def _draw_jin_strokes(p: QPainter, s: float):
    """矢量笔画写艺术化的「今」字（不依赖系统字体，任何机器一致）。

    「今」共四笔：上方人字（撇、捺）、中间一横、下方横折。
    笔画用圆头描边并带轻微粗细呼吸，取行楷的舒展笔意：撇捺外张收笔、
    横画略上扬，整体留白充足，文艺简约。
    """
    ink = QColor("#2b2f36")
    pen = QPen(ink)
    pen.setWidthF(s * 0.056)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    # 撇：自顶端向左下外张，收笔微提
    pie = QPainterPath()
    pie.moveTo(s * 0.500, s * 0.238)
    pie.cubicTo(s * 0.432, s * 0.286, s * 0.352, s * 0.340,
                s * 0.256, s * 0.392)
    p.drawPath(pie)

    # 捺：自顶端向右下外张，笔势略缓、末端平收
    na = QPainterPath()
    na.moveTo(s * 0.500, s * 0.244)
    na.cubicTo(s * 0.572, s * 0.294, s * 0.652, s * 0.346,
               s * 0.744, s * 0.396)
    p.drawPath(na)

    # 一：略上扬的长横
    heng = QPainterPath()
    heng.moveTo(s * 0.288, s * 0.546)
    heng.cubicTo(s * 0.420, s * 0.524, s * 0.580, s * 0.524,
                 s * 0.712, s * 0.544)
    p.drawPath(heng)

    # 横折：短横右行后折笔向下
    zhe = QPainterPath()
    zhe.moveTo(s * 0.352, s * 0.672)
    zhe.cubicTo(s * 0.452, s * 0.652, s * 0.552, s * 0.652,
                s * 0.612, s * 0.666)
    zhe.cubicTo(s * 0.638, s * 0.672, s * 0.646, s * 0.690,
                s * 0.644, s * 0.716)
    zhe.lineTo(s * 0.640, s * 0.780)
    p.drawPath(zhe)


def app_pixmap(size: int = 256) -> QPixmap:
    """应用图标：pinpix 风格——白底圆角卡片 + 艺术化的「今」字。

    设计要点：纯净白卡、极细描边、纸感微阴影；主体是一个手写笔意的
    「今」字，其中一点用主题蓝点睛，整体文艺简约、缩小到 16px 仍可辨识。
    """
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    s = float(size)

    # 卡片投影（很淡，营造纸片悬浮感）
    shadow = QRectF(s * 0.055, s * 0.075, s * 0.90, s * 0.90)
    sp = QPainterPath()
    sp.addRoundedRect(shadow, s * 0.235, s * 0.235)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(15, 23, 42, 22))
    p.drawPath(sp)

    # 白色圆角卡片
    card = QRectF(s * 0.045, s * 0.045, s * 0.90, s * 0.90)
    cp = QPainterPath()
    cp.addRoundedRect(card, s * 0.235, s * 0.235)
    grad = QLinearGradient(0, s * 0.045, 0, s * 0.955)
    grad.setColorAt(0.0, QColor("#ffffff"))
    grad.setColorAt(1.0, QColor("#f2f5fa"))
    p.fillPath(cp, grad)

    # 极细描边
    pen = QPen(QColor(15, 23, 42, 24))
    pen.setWidthF(max(1.0, s * 0.005))
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(cp)

    # 主体「今」字
    _draw_jin_strokes(p, s)

    p.end()
    return pm


def app_icon() -> QIcon:
    """优先用多尺寸 ico（exe/托盘/任务栏更清晰），缺失时现画。"""
    ico = resource_path("icon.ico")
    if Path(ico).exists():
        icon = QIcon(ico)
        if not icon.isNull():
            return icon
    icon = QIcon()
    for s in SIZES:
        icon.addPixmap(app_pixmap(s))
    return icon


def save_ico(path: str, sizes=SIZES):
    """把多尺寸 PNG 打包成 Windows ICO（无需额外依赖）。"""
    blobs = []
    for s in sizes:
        pm = app_pixmap(s)
        buf = QBuffer()
        buf.open(QBuffer.OpenModeFlag.WriteOnly)
        pm.save(buf, "PNG")
        blobs.append((s, bytes(buf.data())))
    header = struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    entries, data = b"", b""
    for s, blob in blobs:
        dim = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32,
                               len(blob), offset + len(data))
        data += blob
    Path(path).write_bytes(header + entries + data)


# ---------------------------------------------------------------- 线性图标
def _draw(name: str, p: QPainter, color: str):
    pen = QPen(QColor(color))
    pen.setWidthF(1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if name == "plus":
        p.drawLine(QPointF(12, 5.5), QPointF(12, 18.5))
        p.drawLine(QPointF(5.5, 12), QPointF(18.5, 12))
    elif name == "minus":
        p.drawLine(QPointF(5.5, 12), QPointF(18.5, 12))
    elif name == "close":
        p.drawLine(QPointF(6.5, 6.5), QPointF(17.5, 17.5))
        p.drawLine(QPointF(17.5, 6.5), QPointF(6.5, 17.5))
    elif name == "moon":
        path = QPainterPath()
        path.moveTo(15.6, 4.2)
        path.cubicTo(10.2, 5.2, 7.4, 12.4, 11.2, 17.0)
        path.cubicTo(13.2, 19.5, 16.6, 20.0, 19.2, 18.4)
        path.cubicTo(14.0, 17.9, 11.6, 12.1, 15.6, 4.2)
        p.drawPath(path)
    elif name == "sun":
        p.drawEllipse(QPointF(12, 12), 4.2, 4.2)
        for dx, dy in ((0, -8.4), (0, 8.4), (-8.4, 0), (8.4, 0),
                       (-5.9, -5.9), (5.9, -5.9), (-5.9, 5.9), (5.9, 5.9)):
            p.drawLine(QPointF(12 + dx * 0.78, 12 + dy * 0.78),
                       QPointF(12 + dx, 12 + dy))
    elif name == "calendar":
        p.drawRoundedRect(QRectF(3.8, 5.4, 16.4, 14.4), 3, 3)
        p.drawLine(QPointF(3.8, 9.8), QPointF(20.2, 9.8))
        p.drawLine(QPointF(8.2, 3.4), QPointF(8.2, 6.6))
        p.drawLine(QPointF(15.8, 3.4), QPointF(15.8, 6.6))
        p.setBrush(QColor(color))
        for cx in (8.4, 12.0, 15.6):
            p.drawEllipse(QPointF(cx, 14.4), 1.0, 1.0)
    elif name == "calendar_start":
        # 计划开始：日历轮廓 + 居中「播放」小三角，与完成日历的圆点区分
        p.drawRoundedRect(QRectF(3.8, 5.4, 16.4, 14.4), 3, 3)
        p.drawLine(QPointF(3.8, 9.8), QPointF(20.2, 9.8))
        p.drawLine(QPointF(8.2, 3.4), QPointF(8.2, 6.6))
        p.drawLine(QPointF(15.8, 3.4), QPointF(15.8, 6.6))
        play = QPainterPath()
        play.moveTo(10.4, 12.4)
        play.lineTo(15.2, 15.0)
        play.lineTo(10.4, 17.6)
        play.closeSubpath()
        p.setBrush(QColor(color))
        p.drawPath(play)
        p.setBrush(Qt.BrushStyle.NoBrush)
    elif name == "clock":
        p.drawEllipse(QPointF(12, 12), 8.2, 8.2)
        p.drawLine(QPointF(12, 7.6), QPointF(12, 12.3))
        p.drawLine(QPointF(12, 12.3), QPointF(15.4, 14.2))
    elif name == "bell":
        path = QPainterPath()
        path.moveTo(6.2, 16.4)
        path.lineTo(6.2, 11.6)
        path.cubicTo(6.2, 7.4, 8.8, 4.8, 12.0, 4.8)
        path.cubicTo(15.2, 4.8, 17.8, 7.4, 17.8, 11.6)
        path.lineTo(17.8, 16.4)
        path.lineTo(19.2, 17.8)
        path.lineTo(4.8, 17.8)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(10.2, 20.0), QPointF(13.8, 20.0))
    elif name == "repeat":
        path = QPainterPath()
        path.moveTo(7.0, 8.2)
        path.lineTo(17.0, 8.2)
        path.cubicTo(18.4, 8.2, 19.2, 9.0, 19.2, 10.4)
        path.lineTo(19.2, 12.2)
        p.drawPath(path)
        p.drawLine(QPointF(9.6, 5.6), QPointF(7.0, 8.2))
        p.drawLine(QPointF(9.6, 10.8), QPointF(7.0, 8.2))
        path2 = QPainterPath()
        path2.moveTo(17.0, 15.8)
        path2.lineTo(7.0, 15.8)
        path2.cubicTo(5.6, 15.8, 4.8, 15.0, 4.8, 13.6)
        path2.lineTo(4.8, 11.8)
        p.drawPath(path2)
        p.drawLine(QPointF(14.4, 13.2), QPointF(17.0, 15.8))
        p.drawLine(QPointF(14.4, 18.4), QPointF(17.0, 15.8))
    elif name == "star":
        path = QPainterPath()
        pts = []
        import math
        for i in range(10):
            r = 8.4 if i % 2 == 0 else 3.6
            a = -math.pi / 2 + i * math.pi / 5
            pts.append(QPointF(12 + r * math.cos(a), 12 + r * math.sin(a)))
        path.moveTo(pts[0])
        for pt in pts[1:]:
            path.lineTo(pt)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "pin":
        path = QPainterPath()
        path.moveTo(9.2, 4.6)
        path.lineTo(14.8, 4.6)
        path.lineTo(13.8, 10.2)
        path.lineTo(16.4, 13.4)
        path.lineTo(7.6, 13.4)
        path.lineTo(10.2, 10.2)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(12, 13.4), QPointF(12, 19.6))
    elif name == "search":
        p.drawEllipse(QPointF(10.8, 10.8), 6.0, 6.0)
        p.drawLine(QPointF(15.4, 15.4), QPointF(19.4, 19.4))
    elif name == "settings":
        for y, knob in ((7.0, 9.2), (12.0, 15.0), (17.0, 8.0)):
            p.drawLine(QPointF(4.2, y), QPointF(19.8, y))
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(knob, y), 1.9, 1.9)
            p.setBrush(Qt.BrushStyle.NoBrush)
    elif name == "refresh":
        # 环形箭头：缺口在右上，箭头指向顺时针方向
        p.drawArc(QRectF(4.4, 4.8, 15.2, 15.2), 35 * 16, 285 * 16)
        p.drawLine(QPointF(17.6, 3.8), QPointF(20.0, 7.6))
        p.drawLine(QPointF(20.0, 7.6), QPointF(15.8, 7.8))
    elif name == "eye":
        # 眼睛：上下两段弧 + 瞳孔（自选透明度入口）
        path = QPainterPath()
        path.moveTo(3.6, 12.0)
        path.cubicTo(7.2, 6.4, 16.8, 6.4, 20.4, 12.0)
        path.cubicTo(16.8, 17.6, 7.2, 17.6, 3.6, 12.0)
        p.drawPath(path)
        p.drawEllipse(QPointF(12.0, 12.0), 2.8, 2.8)
    elif name == "today":
        p.drawRoundedRect(QRectF(4.4, 5.2, 15.2, 15.0), 3.2, 3.2)
        p.drawLine(QPointF(8.0, 3.6), QPointF(8.0, 7.0))
        p.drawLine(QPointF(16.0, 3.6), QPointF(16.0, 7.0))
        check = QPainterPath()
        check.moveTo(8.4, 13.2)
        check.lineTo(11.0, 15.6)
        check.lineTo(15.8, 10.2)
        p.drawPath(check)
    elif name == "history":
        p.drawEllipse(QPointF(12.2, 12.2), 7.6, 7.6)
        p.drawLine(QPointF(12.2, 8.0), QPointF(12.2, 12.4))
        p.drawLine(QPointF(12.2, 12.4), QPointF(15.4, 14.0))
        p.drawLine(QPointF(2.6, 12.0), QPointF(6.4, 12.0))
        p.drawLine(QPointF(2.6, 12.0), QPointF(4.6, 9.2))
    elif name == "folder":
        path = QPainterPath()
        path.moveTo(3.8, 7.4)
        path.cubicTo(3.8, 6.4, 4.4, 5.8, 5.4, 5.8)
        path.lineTo(9.4, 5.8)
        path.lineTo(11.2, 8.2)
        path.lineTo(18.6, 8.2)
        path.cubicTo(19.6, 8.2, 20.2, 8.8, 20.2, 9.8)
        path.lineTo(20.2, 16.6)
        path.cubicTo(20.2, 17.6, 19.6, 18.2, 18.6, 18.2)
        path.lineTo(5.4, 18.2)
        path.cubicTo(4.4, 18.2, 3.8, 17.6, 3.8, 16.6)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "file":
        path = QPainterPath()
        path.moveTo(6.2, 3.8)
        path.lineTo(13.4, 3.8)
        path.lineTo(18.0, 8.4)
        path.lineTo(18.0, 20.2)
        path.lineTo(6.2, 20.2)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(13.4, 3.8), QPointF(13.4, 8.4))
        p.drawLine(QPointF(13.4, 8.4), QPointF(18.0, 8.4))
    elif name == "image":
        p.drawRoundedRect(QRectF(3.8, 5.2, 16.4, 13.6), 2.8, 2.8)
        p.drawEllipse(QPointF(8.6, 9.6), 1.6, 1.6)
        path = QPainterPath()
        path.moveTo(4.6, 17.4)
        path.lineTo(9.8, 12.2)
        path.lineTo(13.0, 15.2)
        path.lineTo(15.6, 12.6)
        path.lineTo(19.4, 16.4)
        p.drawPath(path)
    elif name == "attach":
        path = QPainterPath()
        path.moveTo(16.6, 8.0)
        path.lineTo(9.4, 15.2)
        path.cubicTo(8.0, 16.6, 8.0, 18.4, 9.4, 19.4)
        path.cubicTo(10.6, 20.4, 12.4, 20.2, 13.6, 19.0)
        path.lineTo(19.0, 13.6)
        path.cubicTo(20.8, 11.8, 20.6, 9.0, 18.8, 7.4)
        path.cubicTo(17.0, 5.8, 14.4, 5.8, 12.6, 7.6)
        path.lineTo(6.0, 14.2)
        p.drawPath(path)
    elif name == "check":
        path = QPainterPath()
        path.moveTo(5.4, 12.6)
        path.lineTo(10.0, 17.0)
        path.lineTo(18.8, 6.8)
        p.drawPath(path)
    elif name == "warning":
        path = QPainterPath()
        path.moveTo(12, 4.0)
        path.lineTo(21.0, 19.6)
        path.lineTo(3.0, 19.6)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(12, 9.0), QPointF(12, 14.4))
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(12, 17.0), 0.9, 0.9)
        p.setBrush(Qt.BrushStyle.NoBrush)
    elif name == "trash":
        p.drawLine(QPointF(4.4, 7.0), QPointF(19.6, 7.0))
        p.drawLine(QPointF(9.2, 7.0), QPointF(9.2, 4.6))
        p.drawLine(QPointF(9.2, 4.6), QPointF(14.8, 4.6))
        p.drawLine(QPointF(14.8, 4.6), QPointF(14.8, 7.0))
        p.drawRoundedRect(QRectF(6.2, 7.0, 11.6, 12.4), 2.4, 2.4)
        p.drawLine(QPointF(10.0, 10.4), QPointF(10.0, 16.2))
        p.drawLine(QPointF(14.0, 10.4), QPointF(14.0, 16.2))
    elif name == "edit":
        path = QPainterPath()
        path.moveTo(4.4, 19.6)
        path.lineTo(5.4, 14.6)
        path.lineTo(16.6, 3.4)
        path.lineTo(20.6, 7.4)
        path.lineTo(9.4, 18.6)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(14.6, 5.4), QPointF(18.6, 9.4))
    elif name == "arrow_left":
        p.drawLine(QPointF(19.2, 12.0), QPointF(5.4, 12.0))
        p.drawLine(QPointF(5.4, 12.0), QPointF(11.0, 6.4))
        p.drawLine(QPointF(5.4, 12.0), QPointF(11.0, 17.6))
    elif name == "note":
        p.drawRoundedRect(QRectF(4.6, 4.0, 14.8, 16.0), 2.6, 2.6)
        for y in (9.0, 12.4, 15.8):
            p.drawLine(QPointF(8.2, y), QPointF(15.8, y))
    elif name == "spark":
        for a, b in ((12, 3.4), (12, 20.6), (3.4, 12), (20.6, 12)):
            p.drawLine(QPointF(a, b), QPointF(a if a == 12 else 12 + (a - 12) * 0.42,
                                               b if b == 12 else 12 + (b - 12) * 0.42))
    elif name == "dot":
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(12, 12), 3.4, 3.4)
    else:  # 兜底：圆点，避免绘制异常
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(12, 12), 3.0, 3.0)


def _color_of(kind: str) -> str:
    return {"text": _TEXT, "text2": _TEXT2, "accent": _ACCENT}.get(kind, kind)


def pixmap(name: str, size: int = 18, color: str | None = None) -> QPixmap:
    """生成指定尺寸的图标位图（自动按 devicePixelRatio 放大保持清晰）。"""
    from PySide6.QtGui import QGuiApplication

    dpr = 1.0
    app = QGuiApplication.instance()
    if app is not None:
        dpr = app.primaryScreen().devicePixelRatio() if app.primaryScreen() else 1.0
    c = color or _TEXT2
    key = (name, size, c, round(dpr, 2))
    if key in _PIX_CACHE:
        return _PIX_CACHE[key]
    px = max(8, int(round(size * dpr)))
    image = QImage(px, px, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.scale(px / 24.0, px / 24.0)
    _draw(name, p, c)
    p.end()
    pm = QPixmap.fromImage(image)
    pm.setDevicePixelRatio(dpr)
    _PIX_CACHE[key] = pm
    return pm


def icon(name: str, size: int = 18, color: str | None = None) -> QIcon:
    key = (name, size, color or "")
    if key not in _CACHE:
        _CACHE[key] = QIcon(pixmap(name, size, color))
    return _CACHE[key]


def icon_for(role: str, name: str, size: int = 18) -> QIcon:
    """按主题角色取图标：text / text2 / accent。"""
    return icon(name, size, _color_of(role))


def role_color(role: str) -> str:
    """取主题角色的具体颜色值（给需要直接画 pixmap 的地方用）。"""
    return _color_of(role)
