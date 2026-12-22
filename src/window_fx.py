"""窗口唤起辅助：光标落点、恢复最小化与 Win32 前台激活。

Qt 的 ``raise_()`` / ``activateWindow()`` 只发出「请激活」的请求；Windows
的前台锁会直接忽略后台进程的请求，于是全局快捷键明明触发了，窗口却仍躲在
其它程序后面。这里把两件事分开做：

* 落点：用 Qt 的逻辑坐标，把窗口左上角放到光标附近，并夹在光标所在屏幕的
   可用区域（自动避开任务栏）里，多显示器 / 高 DPI 都沿用 Qt 的坐标。
* 激活：在真实 Windows 平台用 Win32 组合路径（恢复、临时置顶、AttachThreadInput、
  SetForegroundWindow）确认前台句柄；非 Windows / offscreen 测试只走 Qt 路径。
"""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget


def placement_near_cursor(size: QSize, cursor: QPoint, available: QRect,
                          offset: int = 12) -> QPoint:
    """返回光标附近、完整落在 ``available`` 内的窗口左上角。

    光标在窗口左上角右下方留一点边距；靠近屏幕右边 / 底边时窗口向回推，
    被回推后光标会落在窗口内，不会出现“呼出后窗口跑出屏幕”的情况。
    """
    w = max(0, int(size.width()))
    h = max(0, int(size.height()))
    x = int(cursor.x()) + int(offset)
    y = int(cursor.y()) + int(offset)
    max_x = available.right() - w + 1
    max_y = available.bottom() - h + 1
    # 窗口比可用区域还大时至少保证左上角不跑到屏幕外。
    if max_x < available.left():
        max_x = available.left()
    if max_y < available.top():
        max_y = available.top()
    x = max(available.left(), min(x, max_x))
    y = max(available.top(), min(y, max_y))
    return QPoint(x, y)


def place_window_near_cursor(window: QWidget, offset: int = 12) -> bool:
    """把顶层窗口移到当前鼠标附近（Qt 逻辑像素，自动夹到当前屏幕）。"""
    screen = (QApplication.screenAt(QCursor.pos())
              or window.screen()
              or QApplication.primaryScreen())
    if screen is None:
        return False
    point = placement_near_cursor(window.size(), QCursor.pos(),
                                  screen.availableGeometry(), offset)
    window.move(point)
    return True


def _win32_force_foreground(hwnd: int, temporarily_topmost: bool = True,
                            restore_topmost: bool = True) -> bool:
    """Windows 真窗口前置激活。返回调用后前台句柄是否已指向该窗口。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes.wintypes as wt

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u = user32
        u.IsWindow.argtypes = [wt.HWND]
        u.IsWindow.restype = wt.BOOL
        u.IsIconic.argtypes = [wt.HWND]
        u.IsIconic.restype = wt.BOOL
        u.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
        u.ShowWindow.restype = wt.BOOL
        u.SetForegroundWindow.argtypes = [wt.HWND]
        u.SetForegroundWindow.restype = wt.BOOL
        u.BringWindowToTop.argtypes = [wt.HWND]
        u.BringWindowToTop.restype = wt.BOOL
        u.SetFocus.argtypes = [wt.HWND]
        u.SetFocus.restype = wt.HWND
        u.SetActiveWindow.argtypes = [wt.HWND]
        u.SetActiveWindow.restype = wt.HWND
        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = wt.HWND
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u.GetWindowThreadProcessId.restype = wt.DWORD
        u.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
        u.AttachThreadInput.restype = wt.BOOL
        u.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
        u.GetWindowLongW.restype = ctypes.c_long
        u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        u.SetWindowPos.restype = wt.BOOL
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wt.DWORD

        hwnd = int(hwnd)
        if not hwnd or not u.IsWindow(hwnd):
            return False
        if u.GetForegroundWindow() == hwnd:
            return True

        GWL_EXSTYLE = -20
        WS_EX_TOPMOST = 0x00000008
        SW_SHOW = 5
        SW_RESTORE = 9
        HWND_TOPMOST = wt.HWND(-1)
        HWND_NOTOPMOST = wt.HWND(-2)
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010

        was_topmost = bool(u.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST)
        changed_topmost = bool(temporarily_topmost and not was_topmost)
        cur_tid = kernel32.GetCurrentThreadId()
        foreground = u.GetForegroundWindow()
        fg_tid = (u.GetWindowThreadProcessId(foreground, None)
                  if foreground else 0)
        target_tid = u.GetWindowThreadProcessId(hwnd, None)
        attached: list[int] = []
        for tid in dict.fromkeys(t for t in (fg_tid, target_tid)
                                 if t and t != cur_tid):
            if u.AttachThreadInput(cur_tid, tid, True):
                attached.append(tid)
        try:
            u.ShowWindow(hwnd, SW_RESTORE if u.IsIconic(hwnd) else SW_SHOW)
            if changed_topmost:
                # 先临时抬到最上层，避免被“前台锁”或其它普通窗口压住；
                # finally 里恢复非置顶，不改变用户设置的窗口层级。
                u.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                               SWP_NOMOVE | SWP_NOSIZE)
            u.BringWindowToTop(hwnd)
            u.SetForegroundWindow(hwnd)
            u.SetActiveWindow(hwnd)
            u.SetFocus(hwnd)
        finally:
            for tid in reversed(attached):
                u.AttachThreadInput(cur_tid, tid, False)
            if changed_topmost and restore_topmost:
                u.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0,
                               SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        return u.GetForegroundWindow() == hwnd
    except Exception:
        return False


def force_foreground(hwnd: int, temporarily_topmost: bool = True,
                     restore_topmost: bool = True) -> bool:
    """把指定原生窗口带到最前并取得焦点；非 Windows 返回 False。"""
    return _win32_force_foreground(hwnd, temporarily_topmost=temporarily_topmost,
                                   restore_topmost=restore_topmost)


def clear_topmost(hwnd: int) -> bool:
    """只撤掉原生 WS_EX_TOPMOST 位，不移动、不改焦点、不依赖 Qt 标志。

    用于快捷键临时把桌面小组件浮到最前后，在它失焦时还原桌面层身份；
    通常在 ``_sink_to_bottom`` 前调用。
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes.wintypes as wt
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        u.SetWindowPos.restype = wt.BOOL
        return bool(u.SetWindowPos(
            int(hwnd), wt.HWND(-2), 0, 0, 0, 0,
            0x0001 | 0x0002 | 0x0010))   # NOSIZE | NOMOVE | NOACTIVATE
    except Exception:
        return False


def _has_native_windows() -> bool:
    try:
        return sys.platform == "win32" and QGuiApplication.platformName() == "windows"
    except Exception:
        return False


def summon_window(window: QWidget, *, at_cursor: bool = False,
                  offset: int = 12, hold_topmost: bool = False) -> bool:
    """显示、取消最小化、按需移到光标附近，并真正激活到最前。

    返回是否已激活（真 Windows 上以 GetForegroundWindow 的结果为准）。托盘、
    全局快捷键、设置切换视图都复用这一条路径，避免各自只调 ``raise_``。
    ``hold_topmost=True`` 时保留为了激活而临时加上的置顶位，由调用方在
    失焦后负责撤掉（桌面小组件被快捷键召唤时用它压过同为置顶的主窗）。
    """
    try:
        if window.isMinimized():
            window.setWindowState(window.windowState()
                                  & ~Qt.WindowState.WindowMinimized)
    except Exception:
        pass
    window.show()
    if at_cursor:
        place_window_near_cursor(window, offset=offset)
    # 换到另一块分辨率不同的屏幕时，先让窗口按新屏幕钳制，再保持光标落点。
    fit = getattr(window, "_fit_to_screen", None)
    if callable(fit):
        try:
            fit()
        except Exception:
            pass
    if at_cursor:
        place_window_near_cursor(window, offset=offset)
    window.raise_()
    window.activateWindow()
    if _has_native_windows():
        try:
            return bool(force_foreground(int(window.winId()),
                                         restore_topmost=not hold_topmost))
        except Exception:
            return False
    try:
        return bool(window.isActiveWindow())
    except Exception:
        return False
