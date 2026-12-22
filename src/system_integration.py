"""TodoDesk 系统集成：托盘图标、全局快捷键、原生通知。"""

from __future__ import annotations

import ctypes
import datetime as dt
import os
import threading

from PySide6.QtCore import Qt, QObject, QTimer, Signal
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor, QFont
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel,
                               QPushButton, QSystemTrayIcon, QVBoxLayout)

import icons


def _hklog(msg: str):
    """热键调试日志：仅 TODODESK_DEBUG=1 时写入，正式版不产生日志文件。"""
    if os.environ.get("TODODESK_DEBUG") != "1":
        return
    try:
        base = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"),
                            "TodoDesk")
        os.makedirs(base, exist_ok=True)
        p = os.path.join(base, "hotkey_debug.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"[{dt.datetime.now().strftime('%H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def create_shortcut(kind: str) -> str:
    """创建桌面/开始菜单快捷方式（绿色版等效安装包能力）。

    kind: "desktop" | "startmenu"。frozen 模式直接指向 exe；
    开发态指向 pythonw + main.py。返回 .lnk 路径，失败抛异常。
    """
    import subprocess
    import sys

    if getattr(sys, "frozen", False):
        target, args = sys.executable, ""
        workdir = os.path.dirname(sys.executable)
    else:
        target = sys.executable.replace("python.exe", "pythonw.exe")
        if not os.path.exists(target):
            target = sys.executable
        args = os.path.abspath(sys.argv[0])
        workdir = os.path.dirname(args) or os.getcwd()

    if kind == "desktop":
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "[Environment]::GetFolderPath('Desktop')"],
            capture_output=True, text=True)
        base = r.stdout.strip()
    else:
        base = os.path.join(
            os.environ.get("APPDATA", ""),
            r"Microsoft\Windows\Start Menu\Programs")
    if not base:
        raise RuntimeError("无法定位快捷方式目录")
    os.makedirs(base, exist_ok=True)
    lnk = os.path.join(base, "TodoDesk.lnk")

    ps = (
        f"$s=(New-Object -ComObject WScript.Shell)"
        f".CreateShortcut('{lnk}');"
        f"$s.TargetPath='{target}';"
        f"$s.Arguments='{args}';"
        f"$s.WorkingDirectory='{workdir}';"
        f"$s.Description='今日待办';"
        f"$s.Save()")
    r = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(lnk):
        raise RuntimeError((r.stderr or "").strip() or "快捷方式创建失败")
    return lnk


def run_elevated(extra_args: str) -> tuple[bool, str]:
    """用 UAC 以管理员身份再跑一次本程序（只做自启登记/注销这类小动作）。

    被别的程序以低完整性拉起时，进程写不了 HKCU 的 Run 键和启动文件夹；
    提权后的实例是正常完整性，能写。返回 (是否已发起, 说明)。
    """
    import sys

    exe = sys.executable
    if getattr(sys, "frozen", False):
        params = extra_args
    else:  # 开发态：python.exe + main.py 路径
        params = f'"{os.path.abspath(sys.argv[0])}" {extra_args}'
    rc = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", exe, params, os.path.dirname(exe) or None, 1)
    if rc <= 32:
        return False, f"系统拒绝了提权请求（代码 {rc}）"
    return True, "已请求管理员权限"


def make_app_icon() -> QIcon:
    """应用图标：与 exe / 安装包 / 托盘共用一套矢量图标。"""
    return icons.app_icon()


def activate_existing_window(title: str = "TodoDesk") -> bool:
    """把已在运行的主窗口唤到前台（第二个实例启动时调用）。

    不能只按标题精确匹配：标题已改为「今日待办 1.3.28」，仍在运行的旧实例
    可能叫「今日待办」或「TodoDesk」。这里改为枚举本进程外的候选窗口，
    按"标题包含关键词"匹配，并支持窗口已隐藏到托盘时先恢复显示。
    """
    try:
        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum(hwnd, _lparam):
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            name = buf.value
            if any(k in name for k in ("今日待办", "TodoDesk")):
                found.append(hwnd)
            return True

        user32.EnumWindows(_enum, 0)
        if not found:
            return False
        for hwnd in found:
            # 处理三类状态：隐藏到托盘(SW_HIDE)、最小化、被别处遮挡。
            # 某些状态下只发一次 ShowWindow 不生效，这里组合使用并强制重画。
            user32.ShowWindow(hwnd, 5)          # SW_SHOW
            user32.ShowWindow(hwnd, 9)          # SW_RESTORE
            user32.ShowWindow(hwnd, 1)          # SW_SHOWNORMAL
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)
            user32.SetForegroundWindow(hwnd)
            user32.RedrawWindow(hwnd, None, None, 0x0001 | 0x0100)
        return True
    except Exception:
        return False


def running_instance_exes(keywords=("今日待办", "TodoDesk")):
    """枚举已在运行的同类实例 → [(pid, exe 完整路径)]（按 pid 去重）。

    用于单实例接管：旧版本（不同 exe 路径）还缩在托盘时，新版本不该只是把
    旧窗口唤出来，而应让旧进程退出、由新版本接管数据库。
    """
    result = {}
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum(hwnd, _lparam):
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if not any(k in buf.value for k in keywords):
                return True
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value or pid.value in result:
                return True
            h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
            if not h:
                return True
            try:
                size = ctypes.c_ulong(1024)
                path_buf = ctypes.create_unicode_buffer(1024)
                if kernel32.QueryFullProcessImageNameW(h, 0, path_buf, ctypes.byref(size)):
                    result[pid.value] = path_buf.value
            finally:
                kernel32.CloseHandle(h)
            return True

        user32.EnumWindows(_enum, 0)
    except Exception:
        pass
    return list(result.items())


def terminate_instance(pid: int) -> bool:
    """强行结束指定进程（旧版本实例接管用）。成功返回 True。"""
    try:
        kernel32 = ctypes.windll.kernel32
        PROCESS_TERMINATE = 0x0001
        h = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
        if not h:
            return False
        try:
            return bool(kernel32.TerminateProcess(h, 1))
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        return False


class ReminderWorker(QObject):
    """提醒检查：定时扫描到期任务（模块 13）。"""

    reminder_due = Signal(dict)

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check)
        self.timer.start(30_000)  # 每 30 秒检查一次

    # 重要事项间隔提醒：间隔分钟（0=关闭），到点未完成的任务每隔 N 分钟再提醒
    INTERVAL_KEY = "important_repeat_interval"
    INTERVAL_DEFAULT = 10

    def check(self):
        """提醒去重落库：重启后不会把已经提醒过的再弹一遍。

        另含「重要事项间隔提醒」：任务设置了 remind_at 且到点后仍未完成，
        每隔 N 分钟（important_repeat_interval，0=关闭）再次弹窗，
        直到任务被标记完成或延后。
        """
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for t in self.store.pending():
            ra = t.get("remind_at", "")
            if not ra or ra > now:
                continue
            if self.store.reminder_already_fired(t["id"], ra):
                # 已提醒过：检查是否需要按间隔重复提醒
                self._check_interval_repeat(t, ra, now)
                continue
            self.store.mark_reminder_fired(t["id"], ra)
            self.reminder_due.emit(t)

    def _check_interval_repeat(self, task: dict, remind_at: str, now: str):
        """间隔重复提醒：到点未完成的任务按设定间隔再次提醒。"""
        interval = int(self.store.get_setting(
            self.INTERVAL_KEY, str(self.INTERVAL_DEFAULT)) or 0)
        if interval <= 0:
            return
        try:
            base = dt.datetime.strptime(remind_at, "%Y-%m-%d %H:%M:%S")
            now_dt = dt.datetime.strptime(now, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return
        elapsed_min = (now_dt - base).total_seconds() / 60
        # 距上次提醒已超过设定间隔 → 再次提醒，并把"最后提醒时间"记到现在
        if elapsed_min >= interval:
            self.store.mark_reminder_fired(task["id"], now)
            self.reminder_due.emit(task)


class Notifier(QObject):
    """通知：优先托盘气泡（模块 13）。"""

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self._tray = None

    def bind_tray(self, tray: QSystemTrayIcon):
        self._tray = tray

    def show(self, task: dict):
        """到点提醒：声音（可关）+ 弹窗（带完成/延后按钮）。"""
        if self.store.get_setting("notifications", "1") != "1":
            return
        if self.store.get_setting("reminder_sound", "1") == "1":
            play_remind_sound()
        dlg = ReminderDialog(task, self.store)
        self._reminder_dialogs = getattr(self, "_reminder_dialogs", [])
        self._reminder_dialogs.append(dlg)
        # accept() 只隐藏不销毁：不补这一刀，每次到点提醒都攒下一个弹窗
        dlg.finished.connect(dlg.deleteLater)
        dlg.destroyed.connect(
            lambda: self._reminder_dialogs.remove(dlg)
            if dlg in getattr(self, "_reminder_dialogs", []) else None)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        # 仍有气泡兜底（弹窗被关掉后托盘也看得到）
        if self._tray:
            self._tray.showMessage(
                "任务提醒", task["title"],
                QSystemTrayIcon.MessageIcon.Information, 5000,
            )


class ReminderDialog(QDialog):
    """到点提醒弹窗：显示任务 + 三个快捷按钮（完成 / 延后 / 稍后提醒）。"""

    snoozed = Signal(dict)   # {"task": task, "minutes": int}

    def __init__(self, task: dict, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.task = task
        self.setWindowTitle("任务提醒")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(False)
        self.setMinimumWidth(360)
        # 本窗口没有父窗口，主窗口挂在自身上的 QSS 不会传到这里：不自己挂一份
        # 的话 #root 根本没有底色，无边框+透明属性叠加下卡片等于「全透」，
        # 文字和背后窗口糊成一团（1.3.67 报告的可见性问题）。取当前主题/字号挂窗口级 QSS。
        from theme import resolve_palette, build_qss, DEFAULT_THEME
        try:
            st = store.get_settings() if store else {}
        except Exception:
            st = {}
        c = resolve_palette(st.get("theme", DEFAULT_THEME),
                            st.get("accent", "蓝色"),
                            st.get("bg_style", "默认"))
        font_px = {"小": 13, "中": 14, "大": 16}.get(
            st.get("font_size", "中"), 14)
        self.setStyleSheet(build_qss(c, font_px))

        card = QFrame()
        card.setObjectName("root")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.addWidget(card)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(8)
        badge = QLabel()
        badge.setPixmap(icons.app_pixmap(20))
        head.addWidget(badge)
        cap = QLabel("任务提醒")
        cap.setObjectName("appTitle")
        cap.setStyleSheet("font-weight:700;")
        head.addWidget(cap)
        head.addStretch(1)
        tnow = dt.datetime.now().strftime("%H:%M")
        tlabel = QLabel(tnow)
        tlabel.setObjectName("hint")
        head.addWidget(tlabel)
        lay.addLayout(head)

        self.title_lbl = QLabel(task["title"])
        self.title_lbl.setObjectName("sectionTitle")
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.title_lbl)

        note = (task.get("note") or "").strip()
        if note:
            n = QLabel(note)
            n.setObjectName("hint")
            n.setWordWrap(True)
            n.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(n)

        start = task.get("start_date") or ""
        if start:
            s = QLabel(f"计划开始：{start}" + (f" {task['start_time']}" if task.get("start_time") else ""))
            s.setObjectName("hint")
            lay.addWidget(s)

        due = task.get("due_date") or ""
        if due:
            d = QLabel(f"计划完成：{due}" + (f" {task['due_time']}" if task.get("due_time") else ""))
            d.setObjectName("hint")
            lay.addWidget(d)

        lay.addSpacing(4)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        btn_done = QPushButton("完成")
        btn_done.setObjectName("primary")
        btn_done.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_done.clicked.connect(self._mark_done)
        btn_row.addWidget(btn_done)

        btn_snooze10 = QPushButton("延后 10 分钟")
        btn_snooze10.setObjectName("footerBtn")
        btn_snooze10.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_snooze10.clicked.connect(lambda: self._snooze(10))
        btn_row.addWidget(btn_snooze10)

        btn_snooze60 = QPushButton("延后 1 小时")
        btn_snooze60.setObjectName("footerBtn")
        btn_snooze60.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_snooze60.clicked.connect(lambda: self._snooze(60))
        btn_row.addWidget(btn_snooze60)
        lay.addLayout(btn_row)

        row2 = QHBoxLayout()
        btn_snooze_tomorrow = QPushButton("延后到明天此刻")
        btn_snooze_tomorrow.setObjectName("footerBtn")
        btn_snooze_tomorrow.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_snooze_tomorrow.clicked.connect(lambda: self._snooze(60 * 24))
        row2.addWidget(btn_snooze_tomorrow)
        row2.addStretch(1)

        btn_open = QPushButton("打开详情")
        btn_open.setObjectName("footerBtn")
        btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_open.clicked.connect(self._open_detail)
        row2.addWidget(btn_open)
        lay.addLayout(row2)

    def _mark_done(self):
        self.store.mark_done(self.task["id"])
        self.accept()

    def _snooze(self, minutes: int):
        """延后提醒：更新 remind_at 并清掉已触发记录。"""
        import datetime as _dt
        new_time = (_dt.datetime.now() + _dt.timedelta(minutes=minutes)
                    ).strftime("%Y-%m-%d %H:%M:%S")
        self.store.update_task(self.task["id"], remind_at=new_time)
        self.store.clear_reminders(self.task["id"])
        self.snoozed.emit({"task": self.task, "minutes": minutes})
        self.accept()

    def _open_detail(self):
        from dialogs import TaskDetailDialog
        dlg = TaskDetailDialog(self.store, self.task["id"], self)
        dlg.updated.connect(lambda t: self.accept())
        dlg.show()


def play_remind_sound():
    """播放提示音（Windows 系统提示音，无额外依赖；失败静默）。"""
    try:
        import winsound
        winsound.PlaySound("SystemExclamation",
                           winsound.SND_ALIAS | winsound.SND_ASYNC)
    except Exception:
        pass


# --------------------------------------------------------------------------
# 全局快捷键（模块 16）—— Win32 RegisterHotKey + 跨线程信号
# --------------------------------------------------------------------------

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

# 旧版默认值：都是 Word/Excel 的单修饰键，全局注册后会抢走应用内快捷键
LEGACY_HOTKEYS = {
    "new": "Ctrl+N",
    "search": "Ctrl+F",
    "show": "Ctrl+D",
    "week": "Ctrl+W",
    "month": "Ctrl+M",
}

# 默认全局热键（动作名 → 组合键串；可在设置页自定义）
# 加 Alt 避免和 Word/Excel 的 Ctrl+N/F/D/W/M 冲突
DEFAULT_HOTKEYS = {
    "new": "Ctrl+Alt+N",
    "search": "Ctrl+Alt+F",
    "show": "Ctrl+Alt+D",
    "week": "Ctrl+Alt+W",
    "month": "Ctrl+Alt+M",
}

HOTKEY_SCHEME_KEY = "hotkey_scheme"


def migrate_default_hotkeys(store):
    """只迁移仍是旧默认值的项，用户自定义过的热键保持不变。"""
    try:
        if store.get_setting(HOTKEY_SCHEME_KEY, "") == "2":
            return
        for action, old in LEGACY_HOTKEYS.items():
            if store.get_setting(f"hotkey_{action}", old) == old:
                store.set_setting(f"hotkey_{action}", DEFAULT_HOTKEYS[action])
        store.set_setting(HOTKEY_SCHEME_KEY, "2")
    except Exception:
        pass

_MOD_NAMES = {"Ctrl": MOD_CONTROL, "Alt": MOD_ALT, "Shift": MOD_SHIFT, "Win": MOD_WIN}


def parse_hotkey(text: str):
    """解析 'Ctrl+Alt+P' 风格热键串 → (modifiers, vk)；不支持返回 None。

    修饰键支持 Ctrl/Alt/Shift/Win；主键支持 A-Z、0-9、F1-F12。
    """
    if not text:
        return None
    mods = MOD_NOREPEAT
    key = None
    for part in (s.strip() for s in text.split("+")):
        if not part:
            continue
        if part in _MOD_NAMES:
            mods |= _MOD_NAMES[part]
        elif key is None:
            key = part
        else:
            return None
    if key is None:
        return None
    k = key.upper()
    if len(k) == 1 and ("A" <= k <= "Z" or "0" <= k <= "9"):
        return mods, ord(k)
    if 2 <= len(k) <= 3 and k[0] == "F" and k[1:].isdigit():
        n = int(k[1:])
        if 1 <= n <= 12:
            return mods, 0x70 + n - 1
    return None


def probe_hotkey(text: str) -> tuple[bool, str]:
    """试注册一次再注销，判断组合键是否已被其它程序占用。

    返回 (是否可用, 提示)。必须在没有持有该热键的线程调用；当前应用
    自己的绑定应先 stop()，否则会被误判为占用。
    """
    parsed = parse_hotkey(text)
    if parsed is None:
        return False, "格式不支持"
    mods, vk = parsed
    user32 = ctypes.windll.user32
    test_id = 0x7FFE
    ok = bool(user32.RegisterHotKey(None, test_id, mods, vk))
    if ok:
        user32.UnregisterHotKey(None, test_id)
        return True, "可用"
    return False, "被其它程序占用"

try:
    import ctypes.wintypes as _wt
    _MSG = _wt.MSG
except Exception:  # pragma: no cover
    class _MSG(ctypes.Structure):
        _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint),
                    ("wParam", ctypes.c_void_p), ("lParam", ctypes.c_void_p),
                    ("time", ctypes.c_uint), ("pt", ctypes.c_long * 2)]


class HotkeyManager(QObject):
    """注册可自定义的全局快捷键（动作名 → 'Ctrl+X'），信号派发到主线程。"""

    hotkey_pressed = Signal(str)   # 动作名，如 "new"
    hotkey_result = Signal(dict)   # {动作名: 注册成功?}

    def __init__(self, bindings: dict | None = None, parent=None):
        super().__init__(parent)
        self.bindings = dict(bindings or DEFAULT_HOTKEYS)
        self._ids: dict[int, str] = {}
        self._running = False
        self._thread = None

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def rebind(self, bindings: dict):
        """热更新绑定：注销旧键后按新映射重新注册（无需重启程序）。"""
        self.stop()
        self.bindings = dict(bindings)
        self.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=1)
            self._thread = None

    def _run(self):
        user32 = ctypes.windll.user32
        idx = 1
        result: dict[str, bool] = {}
        for action, text in self.bindings.items():
            parsed = parse_hotkey(text)
            if parsed is None:
                if text:
                    _hklog(f"[{action}] 无法解析热键 '{text}'，已跳过")
                    result[action] = False
                continue
            mods, vk = parsed
            ok = bool(user32.RegisterHotKey(None, idx, mods, vk))
            if ok:
                self._ids[idx] = action
                _hklog(f"[{action}] {text} 注册成功 (id={idx}, vk=0x{vk:X})")
            else:
                err = ctypes.get_last_error()
                _hklog(f"[{action}] {text} 注册失败 (vk=0x{vk:X}, last_error={err})")
            result[action] = ok
            idx += 1
        _hklog(f"共注册 {len(self._ids)}/{len(self.bindings)} 个热键，等待按键...")
        try:
            self.hotkey_result.emit(result)  # 信号跨线程安全
        except Exception:
            pass

        msg = _MSG()
        try:
            while self._running:
                if user32.PeekMessageW(ctypes.byref(msg), None, 0x0312, 0x0312, 1):
                    action = self._ids.get(msg.wParam)
                    if action:
                        _hklog(f">>> 捕获 {self.bindings.get(action)} -> {action} (wParam={msg.wParam})")
                        self.hotkey_pressed.emit(action)  # 信号跨线程安全
                else:
                    ctypes.windll.kernel32.Sleep(40)
        finally:
            for i in self._ids:
                user32.UnregisterHotKey(None, i)
            self._ids.clear()
            _hklog("已注销所有热键")
