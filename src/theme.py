"""TodoDesk 主题与样式系统。

还原设计稿的深色磨砂玻璃（Glassmorphism）风格，同时提供浅色主题。
PySide6 的 QSS 不支持 backdrop-filter，因此用半透明背景 + 渐变模拟磨砂质感。
"""

from __future__ import annotations

import re

# 强调色（accent 主色, accent2 亮色）
ACCENTS = {
    "蓝色": ("#3b82f6", "#60a5fa"),
    "绿色": ("#22c55e", "#86efac"),
    "紫色": ("#8b5cf6", "#c4b5fd"),
    "橙色": ("#f59e0b", "#fcd34d"),
}

# 背景颜色预设：同一个名字在浅色/深色主题下各有一套底色，保证文字可读。
# 「默认」走原始主题色板，其余预设只改写背景相关 token，不动文字/状态色。
DEFAULT_BG = "默认"
BACKGROUNDS = {
    "默认": {"light": None, "dark": None},
    "暖色": {"light": "#f2e7d5", "dark": "#211b14"},
    "蓝色": {"light": "#dde9fb", "dark": "#101d2d"},
    "绿色": {"light": "#dcefe2", "dark": "#112119"},
    "粉色": {"light": "#f6e1ea", "dark": "#261923"},
    "灰色": {"light": "#e0e4ea", "dark": "#121418"},
}


# 新装/没存过主题时默认用浅色（阅读更轻松，也更像系统里的其它应用）
DEFAULT_THEME = "light"


def _hex_to_rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _mix_hex(a: str, b: str, weight: float) -> str:
    """把颜色 a 向 b 混合 weight（0=a，1=b），返回 #rrggbb。"""
    ar, ag, ab = _hex_to_rgb(a)
    br, bg, bb = _hex_to_rgb(b)
    rgb = (
        int(round(ar * (1 - weight) + br * weight)),
        int(round(ag * (1 - weight) + bg * weight)),
        int(round(ab * (1 - weight) + bb * weight)),
    )
    return "#%02x%02x%02x" % rgb


def _rgba(color: str, alpha: float) -> str:
    r, g, b = _hex_to_rgb(color)
    return f"rgba({r},{g},{b},{alpha:.2f})"


def _apply_background(c: dict, base: str, theme_name: str) -> None:
    """用选定底色派生 bg/bg2/card/panel，文字与状态色保持主题原值。"""
    c["bg"] = base
    if theme_name == "light":
        c["bg2"] = _mix_hex(base, "#000000", 0.06)
        c["card"] = _rgba(_mix_hex(base, "#ffffff", 0.18), 0.82)
        c["panel"] = _rgba(_mix_hex(base, "#ffffff", 0.45), 0.92)
        c["input_bg"] = _mix_hex(base, "#ffffff", 0.82)
    else:
        c["bg2"] = _mix_hex(base, "#ffffff", 0.04)
        c["card"] = _rgba(_mix_hex(base, "#ffffff", 0.12), 0.62)
        c["panel"] = _rgba(_mix_hex(base, "#ffffff", 0.18), 0.86)


def resolve_palette(theme_name: str = DEFAULT_THEME,
                    accent_name: str = "蓝色",
                    bg_name: str = DEFAULT_BG) -> dict:
    """主题 + 强调色 + 背景预设解析成完整色板，主窗/历史自绘共用。"""
    c = dict(DARK if theme_name == "dark" else LIGHT)
    accent, accent2 = ACCENTS.get(accent_name, ACCENTS["蓝色"])
    c["accent"] = accent
    c["accent2"] = accent2
    r, g, b = _hex_to_rgb(accent)
    c["chip"] = f"rgba({r},{g},{b},0.15)"
    base = (BACKGROUNDS.get(bg_name) or BACKGROUNDS[DEFAULT_BG])[theme_name]
    if base:
        _apply_background(c, base, theme_name)
    return c

# 设计稿色板
DARK = {
    "bg": "#0b0d12",
    "bg2": "#11141d",
    "card": "rgba(24,28,40,0.55)",
    "panel": "rgba(35,39,54,0.82)",
    "border": "rgba(255,255,255,0.09)",
    "panel_border": "rgba(255,255,255,0.08)",
    "text": "#f0f2f7",
    "text2": "#9aa1b8",
    "text3": "#6b7286",
    "accent": "#3b82f6",
    "accent2": "#60a5fa",
    "success": "#22c55e",
    "success2": "#86efac",
    "warning": "#f59e0b",
    "warning2": "#fcd34d",
    "danger": "#ef4444",
    "danger2": "#fca5a5",
    "purple": "#8b5cf6",
    "purple2": "#c4b5fd",
    "pink": "#ec4899",
    "hover": "rgba(255,255,255,0.05)",
    "hover2": "rgba(255,255,255,0.18)",
    "input_bg": "rgba(255,255,255,0.08)",
    "btn_bg": "rgba(255,255,255,0.10)",
    "placeholder": "#a8b0bf",
    "chip": "rgba(59,130,246,0.15)",
    "strong_border": "rgba(255,255,255,0.22)",
    "check_bg": "rgba(255,255,255,0.10)",
    "grid_line": "rgba(255,255,255,0.045)",
    "today_col_bg": "rgba(255,255,255,0.03)",
    "today_cell_bg": "rgba(255,255,255,0.08)",
    "today_cell_border": "rgba(255,255,255,0.10)",
    "today_week_color": "#93c5fd",
}

LIGHT = {
    "bg": "#eef1f7",
    "bg2": "#e5eaf4",
    "card": "rgba(255,255,255,0.72)",
    "panel": "rgba(255,255,255,0.92)",
    "border": "rgba(15,23,42,0.10)",
    "panel_border": "rgba(15,23,42,0.12)",
    "text": "#0f172a",
    "text2": "#475569",
    "text3": "#64748b",
    "accent": "#3b82f6",
    "accent2": "#2563eb",
    "success": "#16a34a",
    "success2": "#15803d",
    "warning": "#d97706",
    "warning2": "#b45309",
    "danger": "#dc2626",
    "danger2": "#b91c1c",
    "purple": "#7c3aed",
    "purple2": "#6d28d9",
    "pink": "#db2777",
    "hover": "rgba(15,23,42,0.05)",
    "hover2": "rgba(15,23,42,0.12)",
    "input_bg": "#ffffff",
    "btn_bg": "rgba(15,23,42,0.06)",
    "placeholder": "#64748b",
    "chip": "rgba(59,130,246,0.14)",
    "strong_border": "rgba(15,23,42,0.20)",
    "check_bg": "#ffffff",
    "grid_line": "rgba(15,23,42,0.07)",
    "today_col_bg": "rgba(15,23,42,0.035)",
    "today_cell_bg": "rgba(15,23,42,0.05)",
    "today_cell_border": "rgba(15,23,42,0.12)",
    "today_week_color": "#2563eb",
}


# ---- 背景透明（手动透明度）：只缩放背景色的 alpha，文字色原样保留 ----
_BG_ALPHA_KEYS = ("bg", "bg2", "card", "panel", "input_bg", "btn_bg",
                  "hover", "hover2", "chip", "check_bg")
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{6})$")
_RGBA_RE = re.compile(
    r"^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*"
    r"(?:,\s*([\d.]+)\s*)?\)$")


def _scale_alpha(color: str, factor: float) -> str:
    """把一种背景色的不透明度乘 factor（factor=1 时原样返回）。"""
    s = str(color or "").strip()
    if factor >= 0.999:
        return s
    m = _HEX_RE.match(s)
    if m:
        h = m.group(1)
        r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        a = 1.0
    else:
        m = _RGBA_RE.match(s)
        if not m:
            return s
        r, g, b = (int(float(m.group(i))) for i in (1, 2, 3))
        a = 1.0 if m.group(4) is None else float(m.group(4))
    a = max(0.0, min(1.0, a * factor))
    return f"rgba({r},{g},{b},{a:.3f})"


def _parse_color(color: str):
    """把 '#rrggbb' / 'rgba(...)' 解析成 (r, g, b, alpha)；无效返回 None。"""
    s = str(color or "").strip()
    m = _HEX_RE.match(s)
    if m:
        h = m.group(1)
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 1.0)
    m = _RGBA_RE.match(s)
    if not m:
        return None
    return (int(float(m.group(1))), int(float(m.group(2))),
            int(float(m.group(3))),
            1.0 if m.group(4) is None else float(m.group(4)))


def _solid_card_over_bg(c: dict) -> str:
    """把根卡片色预合成到窗口底色上，得到 100% 不透明的等价色。

    LIGHT / DARK 的 card 自带 0.72 / 0.55 的 alpha（旧版磨砂效果）。这会让
    「背景透明 0%」时根卡片仍然半透明，尤其是只有一层根卡片的详情弹窗，
    背后主窗的任务文字会穿出来。0% 口径是「完全不透明」，因此以 card 覆盖
    bg 的预合成色作为 100% 端；透明度 >0 时再把这个实色的 alpha 降到 10%。
    """
    top = _parse_color(c.get("card", ""))
    base = _parse_color(c.get("bg", ""))
    if top is None:
        return str(c.get("card", ""))
    if top[3] >= 0.999:
        return str(c.get("card", ""))
    if base is None:
        base = (255, 255, 255, 1.0)
    a = top[3]
    # 根窗口底色在默认/自定义背景下都是不透明 hex，这里按实色底合成即可。
    r = round(top[0] * a + base[0] * (1.0 - a))
    g = round(top[1] * a + base[1] * (1.0 - a))
    b = round(top[2] * a + base[2] * (1.0 - a))
    return f"#{r:02x}{g:02x}{b:02x}"


def with_bg_alpha(c: dict, pct: int) -> dict:
    """返回色板副本：背景类颜色按 pct% 缩放 alpha，文字/描边不透明。

    产品语义：日常「背景透明」只让卡片/输入框等底色变透，字必须保持清晰；
    无操作自动淡出是整窗 windowOpacity，两回事，不共用这条路径。
    """
    factor = max(0.0, min(1.0, pct / 100.0))
    out = dict(c)
    # 先把根卡片还原成实色：0% = 真正不透明。随后仍统一按 factor 缩放
    # 背景类 token（含 card），透明端继续保留「至少一成底」的可点区域。
    out["card"] = _solid_card_over_bg(c)
    if factor >= 0.999:
        return out
    for k in _BG_ALPHA_KEYS:
        if k in out:
            out[k] = _scale_alpha(out[k], factor)
    return out


_QSS_CACHE: dict[tuple, str] = {}

# 弹层专用 QSS（1.3.70）：主窗每次重建 QSS 时顺手存一份「背景不缩放」的原色版。
# 透明度弹窗、迷你日历、周/月选择器这些悬在别处内容上方的小面板必须实底，
# 跟着主窗的背景透明度走会透出底下的文字（showEvent 时套用）。
POPUP_QSS: str = ""
# 与 POPUP_QSS 同一份未缩放色板：圆角弹层自绘抗锯齿卡片时取 bg2/描边色。
POPUP_PALETTE: dict = {}


def _parse_rgba_spec(spec: str):
    m = re.match(
        r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)"
        r"\s*(?:,\s*([\d.]+)\s*)?\)", str(spec or "").strip())
    if m:
        return (int(float(m.group(1))), int(float(m.group(2))),
                int(float(m.group(3))),
                1.0 if m.group(4) is None else float(m.group(4)))
    from PySide6.QtGui import QColor
    q = QColor(str(spec or "").strip())
    if q.isValid():
        return (q.red(), q.green(), q.blue(), q.alphaF())
    return None


def _solid_on_spec(base_spec, overlay_spec, fallback) -> str:
    """把半透明描边预合成到实底色上；圆角自绘与 QSS 预合成保持同一口径。"""
    from PySide6.QtGui import QColor
    b = _parse_rgba_spec(base_spec) or (15, 23, 42, 1.0)
    o = _parse_rgba_spec(overlay_spec)
    if o is None:
        o = _parse_rgba_spec(fallback) or (35, 39, 54, 0.82)
    w = max(0.0, min(1.0, o[3]))
    return QColor(round(b[0] + (o[0] - b[0]) * w),
                  round(b[1] + (o[1] - b[1]) * w),
                  round(b[2] + (o[2] - b[2]) * w)).name()


def popup_round_colors(c: dict | None = None) -> tuple[str, str]:
    """圆角弹层自绘用的（实底填充色, 预合成实色描边）。"""
    c = c or POPUP_PALETTE or resolve_palette()
    bg = str(c.get("bg2") or "#e5eaf4")
    return bg, _solid_on_spec(bg, c.get("panel_border", ""), "#3a3f52")


def build_qss(c: dict, font_px: int = 14) -> str:
    """根据色板生成完整 QSS。

    font_px 为基准字号（px）。窗口变窄或用户选择「小」字号时整体等比收缩，
    其余字号都由基准推导，保证一套版式一起缩放，不会出现个别字溢出。
    """
    fp = max(11, min(20, int(font_px)))
    key = (fp, tuple(sorted((str(k), str(v)) for k, v in c.items())))
    cached = _QSS_CACHE.get(key)
    if cached is not None:
        return cached
    f_micro = max(8, fp - 5)
    f_mini = max(9, fp - 4)
    f_tiny = max(9, fp - 3)
    f_small = max(10, fp - 2)
    f_body = max(11, fp - 1)
    f_lead = fp + 1
    # 菜单实底等价色：把带 alpha 的 panel/border 预合成到主题底色上，
    # 保证 QMenu#roundMenu 的每个像素都不透明（见 RoundMenu 的说明）。
    import re as _re

    def _parse_rgba(spec: str):
        """解析 '#hex' 或 'rgba(r,g,b,a)'；QColor 不吃小数 alpha 的 rgba() 串。"""
        m = _re.match(
            r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)"
            r"\s*(?:,\s*([\d.]+)\s*)?\)", str(spec or "").strip())
        if m:
            return (int(float(m.group(1))), int(float(m.group(2))),
                    int(float(m.group(3))),
                    1.0 if m.group(4) is None else float(m.group(4)))
        from PySide6.QtGui import QColor as _QC
        q = _QC(str(spec or "").strip())
        if q.isValid():
            return (q.red(), q.green(), q.blue(), q.alphaF())
        return None

    def _solid_on(base_spec, overlay_spec, fallback) -> str:
        from PySide6.QtGui import QColor as _QC
        b = _parse_rgba(base_spec) or (15, 23, 42, 1.0)
        o = _parse_rgba(overlay_spec)
        if o is None:
            o = _parse_rgba(fallback) or (35, 39, 54, 0.82)
        w = max(0.0, min(1.0, o[3]))
        return _QC(round(b[0] + (o[0] - b[0]) * w),
                   round(b[1] + (o[1] - b[1]) * w),
                   round(b[2] + (o[2] - b[2]) * w)).name()

    panel_solid = _solid_on(c.get("bg", ""), c.get("panel", ""),
                            "#232736")
    border_solid = _solid_on(panel_solid, c.get("panel_border", ""),
                             "#3a3f52")
    # 日历/周月选择器/透明度弹窗都是 bg2 实底卡片；描边同样预合成实色，
    # 防止半透明边框和窗口透明路径叠出深色边线。
    bg2_border_solid = _solid_on(c.get("bg2", ""), c.get("panel_border", ""),
                                 "#3a3f52")
    qss = f"""
    * {{
        font-family: "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif;
        font-size: {fp}px;
        outline: none;
    }}

    QMainWindow, QDialog {{
        background: {c['bg']};
    }}

    /* ---- 主容器（磨砂卡片，20px 圆角） ---- */
    #root {{
        background: {c['card']};
        border: 1px solid {c['border']};
        border-radius: 20px;
    }}
    /* 钉桌面的周视图：更紧凑的桌面小组件卡片，圆角略收、边框更轻。 */
    QFrame#root[desktopWidget="true"] {{
        background: {c['card']};
        border: 1px solid {c['panel_border']};
        border-radius: 16px;
    }}

    QFrame#headerSep {{
        background: {c['panel_border']};
        border: none;
    }}

    #titleBar {{
        background: transparent;
        border: none;
    }}
    #titleBar QLabel {{
        color: {c['text']};
        font-size: {f_body}px;
        font-weight: 700;
    }}
    #titleBar QLabel#sub {{
        color: {c['text3']};
        font-size: {f_mini}px;
        font-weight: 400;
    }}

    QPushButton {{
        background: {c['btn_bg']};
        color: {c['text']};
        border: 1px solid {c['panel_border']};
        border-radius: 8px;
        padding: 6px 14px;
        font-weight: 600;
    }}
    QPushButton:hover {{
        background: {c['hover2']};
    }}
    QPushButton#primary {{
        background: {c['accent']};
        color: #ffffff;
    }}
    QPushButton#primary:hover {{
        background: {c['accent2']};
    }}
    QPushButton#ghost {{
        background: transparent;
        color: {c['text2']};
        padding: 4px 8px;
    }}
    QPushButton#ghost:hover {{
        background: {c['hover']};
        color: {c['text']};
    }}
    QPushButton#footerBtn {{
        background: transparent;
        color: {c['text2']};
        border: none;
        padding: 5px 10px;
        border-radius: 6px;
        font-weight: 600;
        font-size: {f_small}px;
    }}
    QPushButton#footerBtn:hover {{
        background: {c['hover']};
        color: {c['text']};
    }}
    QPushButton#footerBtn:checked {{
        background: {c['chip']};
        color: {c['accent2']};
    }}
    QPushButton#viewBtn {{
        background: transparent;
        color: {c['text2']};
        border: 1px solid transparent;
        padding: 4px 12px;
        border-radius: 6px;
        font-weight: 600;
        font-size: {f_small}px;
    }}
    QPushButton#viewBtn:hover {{
        background: {c['hover']};
        color: {c['text']};
    }}
    QPushButton#viewBtn:checked {{
        background: {c['accent']};
        color: #ffffff;
    }}
    QPushButton#navTab {{
        background: transparent;
        border: none;
        color: {c['text3']};
        padding: 4px 12px;
        border-radius: 7px;
        font-weight: 600;
        font-size: {f_small}px;
    }}
    QPushButton#navTab:hover {{
        color: {c['text']};
    }}
    QPushButton#navTab:checked {{
        color: {c['accent2']};
        background: transparent;
    }}
    QPushButton#iconBtn {{
        background: transparent;
        color: {c['text3']};
        padding: 3px 8px;
        font-size: {f_small}px;
        font-weight: 600;
        border-radius: 6px;
    }}
    QPushButton#iconBtn:hover {{
        background: {c['hover']};
        color: {c['text']};
    }}
    QPushButton#iconBtn:checked {{
        background: {c['chip']};
        color: {c['accent2']};
    }}

    /* 标题栏「设置/搜索」工具按钮：与今日/历史页签同款——无边框、透明底，
       悬停才出灰底。iconBtn 未写 border 时 Qt 会画原生边框，显得两套风格。 */
    QPushButton#navTool {{
        background: transparent;
        border: none;
        color: {c['text3']};
        padding: 3px 8px;
        font-size: {f_small}px;
        font-weight: 600;
        border-radius: 6px;
    }}
    QPushButton#navTool:hover {{
        background: {c['hover']};
        color: {c['text']};
    }}

    QWidget#fieldEditor {{
        background: {c['hover']};
        border: 1px solid {c['panel_border']};
        border-radius: 10px;
    }}

    /* ---- 标签页（detail-tab 风格） ---- */
    QTabWidget::pane {{
        border: none;
        background: transparent;
    }}
    QTabBar::tab {{
        background: transparent;
        color: {c['text3']};
        padding: 5px 12px;
        border-bottom: 2px solid transparent;
        font-weight: 600;
        font-size: {f_small}px;
    }}
    QTabBar::tab:selected {{
        color: {c['text']};
        border-bottom: 2px solid {c['accent']};
    }}
    QTabBar::tab:hover {{
        color: {c['text']};
    }}

    /* ---- 列表 ---- */
    QListWidget, QListView {{
        background: transparent;
        border: none;
        color: {c['text']};
    }}
    QListWidget::item, QListView::item {{
        border-radius: 8px;
        padding: 4px 2px;
    }}
    QListWidget::item:hover, QListView::item:hover {{
        background: {c['hover']};
    }}
    QListWidget::item:selected, QListView::item:selected {{
        background: {c['hover2']};
        color: {c['text']};
    }}

    /* ---- 滚动区：viewport 与内部容器透明，消除白底 ---- */
    QScrollArea {{
        background: transparent;
        border: none;
    }}
    QScrollArea > QWidget > QWidget {{
        background: transparent;
    }}

    /* ---- 滚动条 ---- */
    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {c['border']};
        border-radius: 4px;
        min-height: 24px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {c['text3']};
    }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 8px;
        margin: 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {c['border']};
        border-radius: 4px;
        min-width: 24px;
    }}
    QScrollBar::handle:horizontal:hover {{ background: {c['text3']}; }}

    /* ---- 输入控件 ---- */
    QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QDateEdit, QTimeEdit {{
        background: {c['input_bg']};
        border: 1px solid {c['strong_border']};
        border-radius: 8px;
        padding: 7px 10px;
        color: {c['text']};
        selection-background-color: {c['accent']};
    }}
    /* 占位符颜色改用 QPalette.PlaceholderText 设置：
       qproperty-placeholderTextColor 不是 QLineEdit 的属性，QSS 会持续刷警告 */
    QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus,
    QComboBox:focus, QDateEdit:focus, QTimeEdit:focus {{
        border: 2px solid {c['accent']};
        padding: 6px 9px;
    }}
    QComboBox::drop-down {{
        border-left: 1px solid {c['strong_border']};
        width: 24px;
        subcontrol-origin: padding;
        subcontrol-position: center right;
    }}
    /* 箭头由 NoWheelComboBox.paintEvent 自绘（QSS border 三角在 Qt 里不生效） */
    QComboBox::down-arrow {{ image: none; width: 0; height: 0; }}
    QComboBox QAbstractItemView {{
        background: {c['panel']};
        border: 1px solid {c['panel_border']};
        color: {c['text']};
        selection-background-color: {c['accent']};
    }}
    QDateEdit::drop-down, QTimeEdit::drop-down {{ border: none; width: 20px; }}
    /* 日期框：右侧预留日历入口按钮的位置，文字不与其重叠 */
    QDateEdit {{ padding-right: 30px; }}
    QDateEdit:focus {{ padding-right: 29px; }}
    /* 时间框：关掉原生方形上下按钮，预留右侧自绘小箭头的位置 */
    QTimeEdit {{ padding-right: 30px; }}
    QTimeEdit:focus {{ padding-right: 29px; }}
    QTimeEdit::up-button, QTimeEdit::down-button {{ width: 0px; height: 0px; border: none; }}
    QToolButton#timeStepBtn {{
        background: transparent;
        border: none;
        border-radius: 4px;
        color: {c['text2']};
        padding: 0px;
        font-size: 10px;
    }}
    QToolButton#timeStepBtn:hover {{
        background: {c['hover']};
        color: {c['text']};
    }}
    QToolButton#timeStepBtn:disabled {{ color: {c['text3']}; }}
    QToolButton#calTrigger {{
        background: transparent;
        border: none;
        border-radius: 5px;
        padding: 0px;
        font-size: {f_lead}px;
    }}
    QToolButton#calTrigger:hover {{ background: {c['hover']}; }}
    QToolButton#calTrigger:pressed {{ background: {c['hover2']}; }}

    /* ---- 搜索框 ---- */
    QWidget#searchBox {{
        background: {c['input_bg']};
        border: 1px solid {c['strong_border']};
        border-radius: 8px;
    }}
    QLineEdit#searchInput {{
        background: transparent;
        border: none;
        padding: 0;
        color: {c['text']};
    }}

    /* ---- 复选框 ---- */
    QCheckBox {{
        color: {c['text']};
        spacing: 8px;
    }}
    QCheckBox::indicator {{
        width: 16px; height: 16px;
        border: 1.5px solid {c['text2']};
        border-radius: 4px;
        background: {c['check_bg']};
    }}
    QCheckBox::indicator:hover {{
        border-color: {c['accent']};
    }}
    QCheckBox::indicator:checked {{
        background: {c['accent']};
        border-color: {c['accent']};
        image: none;
    }}

    /* ---- 分组标题（大一号文字 + 圆形 count 徽章） ---- */
    QLabel#sectionArrow {{
        color: {c['text3']};
        font-size: {f_small}px;
        background: transparent;
    }}
    QLabel#sectionTitle {{
        color: {c['text']};
        font-size: {fp}px;
        font-weight: 700;
        background: transparent;
    }}
    QLabel#sectionTitle[accent="red"] {{
        color: {c['danger']};
    }}
    QLabel#sectionTitle[accent="amber"] {{
        color: #f59e0b;
    }}
    QLabel#countBadge {{
        background: {c['accent']};
        color: #ffffff;
        border-radius: 8px;
        font-size: {f_mini}px;
        font-weight: 700;
    }}
    QLabel#countBadge[accent="red"] {{
        background: {c['danger']};
        color: #ffffff;
    }}
    QLabel#countBadge[accent="amber"] {{
        background: #f59e0b;
        color: #ffffff;
    }}
    QLabel#countBadge[accent="gray"] {{
        background: #6b7286;
        color: #ffffff;
    }}
    QWidget#settingsSplit,
    QWidget#settingsContent {{ background: transparent; }}
    QWidget#settingsNavList {{
        background: {c['panel']};
        border: 1px solid {c['panel_border']};
        border-radius: 14px;
    }}
    QWidget#searchEmpty {{ background: transparent; }}
    QLabel#searchEmptyTitle {{
        color: {c['text']};
        font-size: {f_body}px;
        font-weight: 600;
    }}
    QLabel#searchEmptySub {{
        color: {c['text3']};
        font-size: {f_small}px;
    }}
    QLabel#searchSummary {{
        color: {c['text3']};
        font-size: {f_tiny}px;
        padding: 0 4px;
    }}
    QPushButton#searchChip {{
        background: {c['input_bg']};
        border: 1px solid {c['panel_border']};
        border-radius: 11px;
        color: {c['text2']};
        font-size: {f_small}px;
        padding: 4px 12px;
    }}
    QPushButton#searchChip:hover {{
        border-color: {c['accent']};
        color: {c['accent']};
    }}
    QWidget#emptyHero {{
        background: {c['panel']};
        border: 1px solid {c['panel_border']};
        border-radius: 14px;
    }}
    QLabel#emptyHeroTitle {{
        color: {c['text']};
        font-size: {f_lead}px;
        font-weight: 700;
    }}
    QLabel#emptyHeroSub {{
        color: {c['text3']};
        font-size: {f_small}px;
    }}
    QLabel#hint {{
        color: {c['text2']};
        font-size: {f_small}px;
    }}
    QLineEdit#pathView {{
        background: transparent;
        border: none;
        padding: 0;
        color: {c['text2']};
        font-size: {f_small}px;
    }}
    QLabel#hkState {{
        color: {c['text3']};
        font-size: {f_small}px;
    }}
    QLabel#hkState[state="ok"] {{ color: {c['success']}; }}
    QLabel#hkState[state="bad"] {{ color: {c['danger']}; }}

    /* ---- 任务行：每行一张圆角卡片（四周都有 1px 描边，完成行左边换绿条） ---- */
    QFrame#taskRow {{
        background: {c['card']};
        border: 1px solid {c['panel_border']};
        border-radius: 12px;
    }}
    /* 行悬停底色改由 TaskRow.paintEvent 缓动绘制（见 motion.py），这里保持透明 */
    QFrame#taskRow:hover {{
        background: transparent;
    }}
    QLabel#taskName {{
        color: {c['text']};
        font-size: {f_body}px;
        font-weight: 600;
    }}
    QLabel#detailTitle {{
        color: {c['text']};
        font-size: {f_lead}px;
        font-weight: 700;
    }}
    /* 详情页顶部窗口栏的小把手（按住空白带也能拖，不非得对准它） */
    QLabel#dragPill {{
        background: {c['text3']};
        border-radius: 3px;
    }}
    /* 详情顶部标题：平时像标题文字，悬停/聚焦才显出输入框边界 */
    QLineEdit#detailTitleEdit {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 6px;
        padding: 2px 4px;
        color: {c['text']};
        font-size: {f_lead}px;
        font-weight: 700;
    }}
    QLineEdit#detailTitleEdit:hover {{
        background: {c['hover']};
        border: 1px solid {c['panel_border']};
        padding: 2px 4px;
    }}
    QLineEdit#detailTitleEdit:focus {{
        background: {c['input_bg']};
        border: 2px solid {c['accent']};
        padding: 1px 3px;
    }}
    QLabel#timelineItem {{
        color: {c['text2']};
        font-size: {f_tiny}px;
        background: {c['hover']};
        border-radius: 6px;
        padding: 4px 8px;
    }}
    QLabel#taskName[done="true"] {{
        color: {c['text3']};
    }}
    /* 搜索命中的备注摘录：在结果行里直接可见，命中字再由 HighlightLabel 高亮 */
    QFrame#searchSnippet {{
        background: {c['hover']};
        border: 1px solid transparent;
        border-radius: 6px;
    }}
    QLabel#searchSnippetTag {{
        color: {c['accent2']};
        font-size: {f_tiny}px;
        font-weight: 700;
    }}
    QLabel#searchSnippetText {{
        color: {c['text2']};
        font-size: {f_tiny}px;
    }}

    /* 完成的任务行：整行淡化（微绿背景 + 左侧绿条 + 灰字），不再用删除线 */
    QFrame#taskRow[done="true"] {{
        background: rgba(34, 197, 94, 0.07);
        border-left: 3px solid #22c55e;
    }}
    QFrame#taskRow[done="true"]:hover {{
        background: rgba(34, 197, 94, 0.07);
    }}
    QLabel#taskName[done="true"] {{
        color: {c['text3']};
        font-weight: 400;
    }}
        QLabel#taskMeta {{
        color: {c['text3']};
        font-size: {f_tiny}px;
    }}
    QLabel#taskTime {{
        color: {c['text2']};
        font-size: {f_tiny}px;
        background: {c['hover']};
        border: 1px solid {c['panel_border']};
        border-radius: 9px;
        padding: 1px 8px;
    }}
    QLabel#taskTime[overdue="true"] {{
        color: {c['danger2']};
        font-weight: 600;
        background: rgba(239,68,68,0.14);
        border: 1px solid rgba(239,68,68,0.25);
    }}
    QLabel#taskTime[soon="true"] {{
        color: {c['warning2']};
        background: rgba(245,158,11,0.14);
        border: 1px solid rgba(245,158,11,0.25);
    }}
    QLabel#taskTime[done="true"] {{
        color: {c['success2']};
        background: rgba(34,197,94,0.12);
        border: 1px solid rgba(34,197,94,0.22);
    }}
    QLabel#chip {{
        border-radius: 3px;
        padding: 1px 5px;
        font-size: {f_micro}px;
        font-weight: 500;
    }}
    QLabel#chip[chipKind="today"] {{ background: rgba(59,130,246,0.15); color: {c['accent2']}; }}
    QLabel#chip[chipKind="soon"] {{ background: rgba(245,158,11,0.15); color: {c['warning2']}; }}
    QLabel#chip[chipKind="overdue"] {{ background: rgba(239,68,68,0.15); color: {c['danger2']}; }}
    QLabel#chip[chipKind="done"] {{ background: rgba(34,197,94,0.15); color: {c['success2']}; }}
    QLabel#chip[chipKind="cat"] {{ background: rgba(139,92,246,0.15); color: {c['purple2']}; }}
    /* 时间胶囊：创建/完成/计划日期这类次要信息，圆润一点像小贴纸 */
    QLabel#chip[chipKind="time"] {{
        background: {c['hover']};
        color: {c['text3']};
        border-radius: 8px;
        padding: 1px 7px;
    }}

    /* ---- 日历 ---- */
    QLabel#dayLabel {{
        color: {c['text2']};
        font-size: {f_small}px;
        font-weight: 600;
        padding: 4px 2px;
    }}
    QLabel#dayLabel[weekend="true"] {{
        color: {c['danger2']};
    }}
    QLabel#dayLabel[today="true"] {{
        color: #ffffff;
        background: {c['accent']};
        border-radius: 6px;
    }}
    QFrame#calCell {{
        background: {c['hover']};
        border-radius: 8px;
        border: 1px solid {c['border']};
    }}
    QFrame#calCell[today="true"] {{
        background: rgba(59,130,246,0.10);
        border: 1px solid {c['accent']};
    }}
    QLabel#calNum {{
        font-size: {f_small}px;
        font-weight: 600;
    }}
    QLabel#calNum[today="true"] {{ color: {c['accent2']}; }}

    /* 月视图单元格 */
    QWidget#monthCell {{
        background: transparent;
        border: none;
    }}
    QWidget#monthBoard {{ background: transparent; }}
    QFrame#monthAgenda {{
        background: {c['panel']};
        border: 1px solid {c['panel_border']};
        border-radius: 14px;
    }}
    QLabel#monthAgendaTitle {{
        color: {c['text']};
        font-size: {f_body}px;
        font-weight: 700;
    }}
    QLabel#agendaSummary {{
        color: {c['text2']};
        font-size: {f_mini}px;
    }}
    QLabel#agendaMeta {{
        color: {c['text3']};
        font-size: {f_micro}px;
        padding: 0 8px 3px 8px;
    }}
    QFrame#agendaTask {{
        background: transparent;
        border: none;
        border-radius: 9px;
    }}
    QFrame#agendaTask:hover {{
        background: {c['hover']};
    }}
    QLabel#agendaItemLabel {{
        color: {c['text']};
        background: transparent;
        font-size: {f_small}px;
        font-weight: 600;
    }}
    QLabel#agendaItemLabel[kind="done"] {{ color: {c['success2']}; }}
    QLabel#agendaItemLabel[kind="overdue"] {{ color: {c['danger2']}; }}

    /* 逾期跨天条（设计稿 .span-bar.doing） */
    QWidget#spanBar {{
        background: #fdba74;
        border-radius: 3px;
    }}
    QLabel#spanBarLbl {{
        color: rgba(0,0,0,0.7);
        font-size: {f_tiny}px;
        font-weight: 600;
    }}
    QLabel#spanBarMark {{
        color: rgba(0,0,0,0.55);
        font-size: {f_mini}px;
        background: rgba(0,0,0,0.08);
        border-radius: 3px;
        padding: 0 3px;
    }}

    /* ---- 周视图头部：月份徽章 + 周信息胶囊 ---- */
    QLabel#weekBadge {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #3b82f6, stop:1 #2563eb);
        color: #ffffff;
        border-radius: 8px;
        font-size: {f_body}px;
        font-weight: 700;
        padding: 5px 9px;
    }}
    QLabel#weekPill, QPushButton#weekPill {{
        color: {c['text2']};
        background: {c['hover']};
        border: 1px solid {c['panel_border']};
        border-radius: 12px;
        padding: 3px 12px;
        font-size: {f_small}px;
        font-weight: 600;
    }}
    QPushButton#weekPill:hover {{
        background: {c['panel_border']};
    }}
    QPushButton#weekPill:pressed {{
        background: {c['hover']};
    }}
    QLabel#widgetGrip {{
        color: {c['text3']};
        font-size: {f_body}px;
        font-weight: 600;
        padding: 0 1px;
    }}
    QLabel#weekBadge[widget="true"] {{
        border-radius: 9px;
        padding: 4px 8px;
        font-size: {f_small}px;
    }}
    QPushButton#weekPill[widget="true"] {{
        color: {c['text']};
        background: transparent;
        border: 1px solid transparent;
        border-radius: 8px;
        padding: 3px 6px;
        font-size: {f_body}px;
        font-weight: 700;
    }}
    QPushButton#weekPill[widget="true"]:hover {{
        background: {c['hover']};
    }}
    QPushButton#weekPill[widget="true"]:pressed {{
        background: {c['hover2']};
    }}

    /* ---- 周视图日期表头单元格 ---- */
    QFrame#dateCell {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 8px;
    }}
    QFrame#dateCell:hover {{
        background: {c['hover']};
    }}
    QFrame#dateCell[today="true"] {{
        background: {c['today_cell_bg']};
        border: 1px solid {c['today_cell_border']};
    }}
    QLabel#dateNum {{
        color: {c['text2']};
        font-size: {fp}px;
        font-weight: 600;
        background: transparent;
    }}
    QLabel#dateNum[weekend="true"] {{
        color: {c['text3']};
    }}
    QLabel#dateNum[today="true"] {{
        color: {c['text']};
    }}
    QLabel#dateWeek {{
        color: {c['text3']};
        font-size: {f_mini}px;
        background: transparent;
    }}
    QLabel#dateWeek[today="true"] {{
        color: {c['today_week_color']};
    }}

    /* ---- 弹窗卡片 ---- */
    QFrame#panel {{
        background: {c['panel']};
        border: 1px solid {c['panel_border']};
        border-radius: 14px;
    }}
    /* 拖拽上传区域 */
    QFrame#dropZone {{
        background: {c['input_bg']};
        border: 2px dashed {c['panel_border']};
        border-radius: 10px;
    }}
    QFrame#dropZone:hover {{
        border-color: {c['accent2']};
        background: {c['hover']};
    }}
    QLabel#panelTitle {{
        color: {c['text']};
        font-size: {f_body}px;
        font-weight: 700;
    }}

    QLabel#formLabel {{
        color: {c['text']};
        font-size: {f_body}px;
        font-weight: 600;
        letter-spacing: 0.2px;
        padding-top: 2px;
    }}
    QLabel#formHint {{
        color: {c['text3']};
        font-size: {f_tiny}px;
    }}
    /* 备注格式条：轻量快捷选择（粗体/斜体/下划线/字色/底色/清除） */
    QWidget#noteFormatBar {{ background: transparent; }}
    QPushButton#noteFmtBtn {{
        background: transparent;
        color: {c['text2']};
        border: 1px solid transparent;
        border-radius: 6px;
        padding: 1px 7px;
        font-size: {f_mini}px;
        font-weight: 600;
    }}
    QPushButton#noteFmtBtn[fmtRole="bold"] {{ font-weight: 800; }}
    QPushButton#noteFmtBtn[fmtRole="italic"] {{ font-style: italic; }}
    QPushButton#noteFmtBtn:hover {{
        background: {c['hover']};
        color: {c['text']};
    }}
    QPushButton#noteFmtBtn:checked {{
        background: {c['chip']};
        color: {c['accent2']};
        border: 1px solid {c['panel_border']};
    }}
    QPushButton#noteFmtBtn::menu-indicator {{
        width: 0px;
    }}
    /* 详情页时间字段的即时预警（晚于现在 / 完成早于创建），不用等保存弹窗 */
    QLabel#timeWarn {{
        color: {c['danger2']};
        font-size: {f_tiny}px;
    }}

    /* ---- 提示条 ---- */
    QFrame#overdueBanner {{
        background: rgba(239,68,68,0.12);
        border: 1px solid rgba(239,68,68,0.22);
        border-radius: 8px;
    }}
    QLabel#overdueBannerLbl {{
        color: {c['danger2']};
        font-size: {f_small}px;
        font-weight: 600;
    }}

    /* ---- 工具提示 ---- */
    QToolTip {{
        background: {c['panel']};
        color: {c['text']};
        border: 1px solid {c['panel_border']};
        border-radius: 6px;
        padding: 5px 9px;
    }}

    /* ---- 菜单 ---- */
    QMenu {{
        background: {c['panel']};
        color: {c['text']};
        border: 1px solid {c['panel_border']};
        border-radius: 10px;
        padding: 6px;
    }}
    QMenu::item {{
        padding: 7px 22px 7px 12px;
        border-radius: 6px;
    }}
    QMenu::item:selected {{
        background: {c['hover2']};
    }}
    QMenu::separator {{
        height: 1px;
        background: {c['panel_border']};
        margin: 5px 8px;
    }}
    /* 圆润菜单（widgets.RoundMenu）：窗口必须整体不透明——圆角由系统区域
       裁剪完成，任何半透明像素都会把窗口拖回逐像素 alpha 合成，屏幕上截图
       又会黑块复发。所以这里给实底色（panel 预合成掉 alpha 的等价色）。 */
    QMenu#roundMenu {{
        background: {panel_solid};
        color: {c['text']};
        border: 1px solid {border_solid};
        border-radius: 12px;
        padding: 6px;
    }}
    /* 子菜单箭头由 RoundMenu.paintEvent 自绘成小号细 V 形；
       原生实心三角既大又重，必须在 QSS 里彻底关掉。 */
    QMenu#roundMenu::right-arrow {{
        image: none;
        width: 0px;
        height: 0px;
    }}
    /* 可勾选条目的原生粗黑勾由 RoundMenu.paintEvent 自绘小号强调色细勾替代；
       这里只关掉原生绘制，但保留 16px 勾选列，让文字与顶层图标列对齐。 */
    QMenu#roundMenu::indicator {{
        image: none;
        width: 16px;
        height: 16px;
    }}

    /* ---- 开关：widgets.ToggleSwitch 自绘（圆球滑动），QSS 只留老胶囊兜底 ---- */
    QCheckBox#switch {{
        spacing: 0px;
        background: transparent;
        margin: 0px;
        padding: 0px;
    }}
    QCheckBox#switch::indicator {{
        width: 40px; height: 22px;
        border-radius: 11px;
        border: 1.5px solid {c['text3']};
        background: {c['btn_bg']};
    }}
    QCheckBox#switch::indicator:hover {{
        border-color: {c['accent2']};
    }}
    QCheckBox#switch::indicator:checked {{
        background: {c['accent']};
        border-color: {c['accent']};
    }}

    /* ---- 滑块（透明度等） ---- */
    QSlider::groove:horizontal {{
        height: 6px;
        background: {c['btn_bg']};
        border: 1px solid {c['panel_border']};
        border-radius: 3px;
    }}
    QSlider::sub-page:horizontal {{
        background: {c['accent']};
        border-radius: 3px;
    }}
    QSlider::handle:horizontal {{
        width: 16px; height: 16px;
        margin: -6px 0;
        background: {c['text']};
        border: 2px solid {c['accent']};
        border-radius: 8px;
    }}
    QSlider::handle:horizontal:hover {{
        background: {c['accent2']};
    }}

    /* ---- 设置中心 ---- */
    QPushButton#settingsTab {{
        background: transparent;
        color: {c['text2']};
        padding: 4px 12px;
        border-radius: 4px;
        font-size: {f_tiny}px;
    }}
    QPushButton#settingsTab:checked {{
        background: {c['accent']};
        color: #ffffff;
    }}
    QPushButton#settingsMenuItem {{
        background: transparent;
        color: {c['text2']};
        border: none;
        border-left: 2px solid transparent;
        border-radius: 6px;
        padding: 6px 9px;
        font-size: {f_small}px;
        text-align: left;
    }}
    QPushButton#settingsMenuItem:hover {{
        background: {c['hover2']};
        color: {c['text']};
    }}
    QPushButton#settingsMenuItem:checked {{
        background: {c['hover2']};
        border-left: 2px solid {c['accent']};
        color: {c['text']};
        font-weight: 600;
    }}
    QFrame#settingsGroup {{
        background: {c['panel']};
        border: 1px solid {c['panel_border']};
        border-radius: 14px;
    }}
    QLabel#settingsGroupTitle {{
        color: {c['text2']};
        font-size: {f_small}px;
        font-weight: 700;
        padding: 1px 2px 2px 2px;
    }}
    QWidget#settingRow {{
        border-bottom: 1px solid {c['border']};
    }}
    QWidget#settingRow[tail="true"] {{
        border-bottom: none;
    }}
    QLabel#settingLabel {{
        color: {c['text']};
        font-size: {f_body}px;
        font-weight: 500;
    }}

    /* ---- 迷你日历弹窗（点击日期框弹出） ---- */
    QFrame#calendarPopup {{
        background: {c['bg2']};
        border: 1px solid {bg2_border_solid};
        border-radius: 12px;
    }}
    /* ---- 半小时间隔时间选择弹层（计划选完日期后自动弹出） ---- */
    QFrame#timePopup {{
        background: {c['bg2']};
        border: 1px solid {bg2_border_solid};
        border-radius: 12px;
    }}
    QLabel#timePopupTitle {{
        color: {c['text']};
        font-size: {f_body}px;
        font-weight: 700;
        padding: 1px 2px;
    }}
    QLabel#timePopupHint {{
        color: {c['text3']};
        font-size: {f_tiny}px;
        padding: 0 2px;
    }}
    QPushButton#timeSlotBtn {{
        background: transparent;
        color: {c['text2']};
        border: 1px solid transparent;
        border-radius: 7px;
        padding: 4px 2px;
        min-width: 50px;
        min-height: 20px;
        font-size: {f_small}px;
        font-weight: 600;
    }}
    QPushButton#timeSlotBtn:hover {{
        background: {c['hover']};
        color: {c['text']};
    }}
    QPushButton#timeSlotBtn:checked {{
        background: {c['accent']};
        color: #ffffff;
        border: 1px solid {c['accent']};
    }}
    QPushButton#timeSlotBtn:disabled {{
        color: {c['text3']};
        background: transparent;
        border: 1px solid transparent;
    }}
    QFrame#weekPickerPopup {{
        background: {c['bg2']};
        border: 1px solid {bg2_border_solid};
        border-radius: 12px;
    }}
    QLabel#weekPickerTitle {{
        color: {c['text2']};
        font-size: {f_small}px;
        font-weight: 600;
        padding: 1px 4px;
    }}
    QPushButton#weekPickItem {{
        text-align: left;
        padding: 6px 9px;
        border: 1px solid transparent;
        border-radius: 7px;
        background: transparent;
        color: {c['text']};
        font-size: {f_small}px;
    }}
    QPushButton#weekPickItem:hover {{
        background: {c['hover']};
    }}
    QPushButton#weekPickItem[current="true"] {{
        background: rgba(59, 130, 246, 0.16);
        border: 1px solid rgba(59, 130, 246, 0.45);
        font-weight: 600;
    }}
    QPushButton#monthPickerBtn {{
        background: transparent;
        border: none;
        color: {c['text']};
        font-size: {f_body}px;
        font-weight: 600;
        padding: 2px 6px;
        text-align: left;
    }}
    QPushButton#monthPickerBtn:hover {{
        background: {c['hover']};
        border-radius: 5px;
    }}
    QFrame#monthPickerPopup {{
        background: {c['bg2']};
        border: 1px solid {bg2_border_solid};
        border-radius: 12px;
    }}
    QLabel#monthPickerTitle {{
        color: {c['text2']};
        font-size: {f_small}px;
        font-weight: 600;
        padding: 1px 4px;
    }}
    QPushButton#monthPickItem {{
        text-align: left;
        padding: 6px 9px;
        border: 1px solid transparent;
        border-radius: 7px;
        background: transparent;
        color: {c['text']};
        font-size: {f_small}px;
    }}
    QPushButton#monthPickItem:hover {{
        background: {c['hover']};
    }}
    QPushButton#monthPickItem[current="true"] {{
        background: rgba(59, 130, 246, 0.16);
        border: 1px solid rgba(59, 130, 246, 0.45);
        font-weight: 600;
    }}
    /* ---- 页脚透明度弹窗 ---- */
    QFrame#opacityPopup {{
        background: {c['bg2']};
        border: 1px solid {bg2_border_solid};
        border-radius: 12px;
    }}
    QLabel#popupTitle {{
        color: {c['text']};
        font-size: {f_small}px;
        font-weight: 600;
    }}
    QLabel#popupValue {{
        color: {c['accent2']};
        font-size: {f_small}px;
        font-weight: 700;
    }}
    /* 百分比数值双击后就地输入（淡出程度 / 背景透明度） */
    QLineEdit#percentEditor {{
        background: {c['input_bg']};
        color: {c['text']};
        border: 1.5px solid {c['accent']};
        border-radius: 5px;
        padding: 0px 5px;
        font-size: {f_small}px;
        font-weight: 700;
        selection-background-color: {c['accent']};
    }}
    QLineEdit#percentEditor:focus {{
        border: 1.5px solid {c['accent']};
        padding: 0px 5px;
    }}
    QLabel#popupHint {{
        color: {c['text3']};
        font-size: {f_tiny}px;
    }}
    QPushButton#opacityPreset {{
        background: {c['btn_bg']};
        color: {c['text2']};
        border: 1px solid {c['panel_border']};
        border-radius: 6px;
        padding: 3px 4px;
        font-size: {f_tiny}px;
        font-weight: 600;
    }}
    QPushButton#opacityPreset:hover {{
        background: {c['hover2']};
        color: {c['text']};
    }}
    QCalendarWidget {{
        background-color: {c['bg2']};
        color: {c['text']};
    }}
    QCalendarWidget QWidget {{
        background: transparent;
        color: {c['text']};
    }}
    /* 日历的表格视口默认按调色板 Base（白色）刷底，必须显式覆盖 */
    QCalendarWidget QWidget#qt_calendar_calendarview {{
        background-color: {c['bg2']};
        alternate-background-color: {c['bg2']};
    }}
    QCalendarWidget QWidget#qt_calendar_navigationbar {{
        background: transparent;
        border: none;
    }}
    QCalendarWidget QToolButton {{
        background: transparent;
        color: {c['text']};
        border: none;
        border-radius: 6px;
        padding: 3px 8px;
        font-size: {f_body}px;
        font-weight: 600;
    }}
    QCalendarWidget QToolButton:hover {{ background: {c['hover']}; }}
    QCalendarWidget QToolButton::menu-indicator {{ image: none; }}
    QCalendarWidget QMenu {{
        background: {c['panel']};
        color: {c['text']};
        border: 1px solid {c['panel_border']};
    }}
    QCalendarWidget QSpinBox {{
        background: {c['input_bg']};
        color: {c['text']};
        border: 1px solid {c['strong_border']};
        border-radius: 4px;
        padding: 1px 4px;
    }}
    QCalendarWidget QAbstractItemView:enabled {{
        background: transparent;
        color: {c['text']};
        selection-background-color: {c['accent']};
        selection-color: #ffffff;
        outline: 0;
        font-size: {f_small}px;
    }}
    QCalendarWidget QAbstractItemView:disabled {{ color: {c['text3']}; }}
    QCalendarWidget QHeaderView::section {{
        background: transparent;
        color: {c['text2']};
        border: none;
        font-size: {f_tiny}px;
    }}
    """
    if len(_QSS_CACHE) >= 8:
        _QSS_CACHE.pop(next(iter(_QSS_CACHE)))
    _QSS_CACHE[key] = qss
    return qss
