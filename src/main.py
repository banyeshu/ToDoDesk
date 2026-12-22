"""TodoDesk 桌面便签式待办应用 —— 入口。

技术栈：PySide6（Qt6）+ SQLite。
启动后常驻系统托盘，支持全局快捷键、任务提醒、深浅主题。
"""

from __future__ import annotations

import ctypes
import datetime as dt
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from db import Store
from main_window import MainWindow
from version import __version__
from system_integration import (DEFAULT_HOTKEYS, HotkeyManager, Notifier,
                               ReminderWorker, activate_existing_window,
                               make_app_icon)

import os

MUTEX_NAME = "Global\\TodoDesk_PySide6_SingleInstance"
# 第二个实例唤起已有窗口用的广播消息（隐藏到托盘时也能唤出）
WAKE_MSG = ctypes.windll.user32.RegisterWindowMessageW("TodoDeskWakeUpWindow")


def handle_hotkey_action(win, action: str) -> bool:
    """把全局快捷键动作路由到目标窗口/页面，返回是否识别该动作。

    每次按键都以目标为准：呼出首页先切回「今日」，搜索先切到搜索页，
    周/月先切到历史窗口对应页。不能只 raise 当前已经可见的窗口——那样在
    搜索页按呼出首页、或历史窗盖住主窗时，用户会看到“没反应”。
    """
    if action == "new":
        win.show_window(at_cursor=True)
        win.add_task()
    elif action == "search":
        win.switch_view("search", at_cursor=True)
    elif action == "show":
        # 「呼出首页」必须回到今日页：如果之前在搜索/设置，主窗虽然已在
        # 最前，但画面没变，看起来就像快捷键没响应。
        win.switch_view("today", at_cursor=True)
    elif action in ("week", "month"):
        win.open_history(action, at_cursor=True)
    else:
        return False
    return True


def _writable_dir(path: str) -> bool:
    """探测目录是否可写（打包后 APPDATA 也可能被安全软件拦截）。"""
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".write_probe")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("1")
        os.remove(probe)
        return True
    except Exception:
        return False


def _boot_log(msg: str):
    """调试日志：仅当设置环境变量 TODODESK_DEBUG=1 时才写，正式版不留日志文件。"""
    import os
    if os.environ.get("TODODESK_DEBUG") != "1":
        return
    try:
        candidates = [os.path.join(os.environ.get("LOCALAPPDATA") or "", "TodoDesk"),
                      os.path.join(os.environ.get("APPDATA") or "", "TodoDesk"),
                      os.path.join(os.path.dirname(sys.executable), "data")]
        base = next((c for c in candidates if c and _writable_dir(c)), "")
        if not base:
            return
        p = os.path.join(base, "boot_debug.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"[{dt.datetime.now().strftime('%H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def _acquire_single_instance():
    """单实例：返回 (是否首个实例, 互斥句柄)。已存在实例时把它的窗口唤到前台。"""
    try:
        handle = ctypes.windll.kernel32.CreateMutexW(None, 0, MUTEX_NAME)
        err = ctypes.windll.kernel32.GetLastError()
        _boot_log(f"CreateMutex GetLastError={err}")
        # 183=ERROR_ALREADY_EXISTS；5=ERROR_ACCESS_DENIED。
        # 后者的典型场景：一方以管理员身份运行、另一方是普通用户，互斥体打不开。
        # 若把它当成"首个实例"，用户就会双击出第二个窗口（看起来像窗口残留 /
        # 关不掉的幽灵窗口），所以这里一并按"已有实例"处理。
        if err in (183, 5):
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
            # 情况一：已有实例是别的版本（绿色版每版一个目录）。
            # 若只是把旧窗口唤出来，用户双击新版本却看到旧界面，
            # 看起来就像"关不掉的残留窗口"。这里让旧进程退出后由本版本接管。
            try:
                from system_integration import (running_instance_exes,
                                                terminate_instance)
                mine = os.path.normcase(os.path.abspath(sys.executable))
                others = [(pid, exe) for pid, exe in running_instance_exes()
                          if os.path.normcase(os.path.abspath(exe)) != mine]
                _boot_log(f"已有实例（其他版本）：{others}")
                if others:
                    for pid, _exe in others:
                        terminate_instance(pid)
                    # 等互斥体释放（最多 3 秒），拿到句柄即继续启动
                    import time as _time
                    for _ in range(15):
                        _time.sleep(0.2)
                        h2 = ctypes.windll.kernel32.CreateMutexW(None, 0, MUTEX_NAME)
                        if ctypes.windll.kernel32.GetLastError() != 183:
                            _boot_log("旧版本已退出，由本版本接管")
                            return True, h2
                        if h2:
                            ctypes.windll.kernel32.CloseHandle(h2)
                    _boot_log("旧版本未在 3 秒内退出，改走唤起逻辑")
            except Exception as e:
                _boot_log(f"接管旧版本失败: {e!r}")
            # 情况二：同一版本的重复启动 → 唤出已有窗口后退出。
            # 先广播自定义消息（老实例若有监听则直接唤出），
            # 再枚举窗口强制恢复：目标可能已隐藏到托盘、标题含版本号，
            # 单靠标题精确匹配会失败（这正是"关不掉的残留窗口"的成因）。
            try:
                ctypes.windll.user32.PostMessageW(0xFFFF, WAKE_MSG, 0, 0)
            except Exception:
                pass
            activated = activate_existing_window("今日待办")
            _boot_log(f"已有实例，唤起窗口={activated}")
            return False, None
        return True, handle
    except Exception as e:
        _boot_log(f"_acquire_single_instance exception: {e!r}")
        return True, None


def _release_single_instance(handle):
    try:
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass


def _selftest_dirs() -> list:
    """自检可写的目录：优先 %TEMP%，受限实例下退到 exe 旁的 data 目录。"""
    from pathlib import Path
    dirs = []
    try:
        import tempfile
        dirs.append(Path(tempfile.gettempdir()))
    except Exception:
        pass  # %TEMP% 不可写（受限/低完整性实例）：跳过，别在这儿崩
    base = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parent.parent)
    dirs.append(base / "data")
    dirs.append(base)
    return dirs


def _selftest_paths():
    """挑一个真能写的目录放自检日志与临时库。"""
    dirs = _selftest_dirs()
    root = dirs[-1]
    for d in dirs:
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe = d / ".tododesk_selftest_probe"
            probe.write_text("x", encoding="utf-8")
            probe.unlink()
            root = d
            break
        except Exception:
            continue
    return root / "tododesk-selftest.log", root / "tododesk-selftest.db"


def _write_selftest_log(text: str) -> None:
    """写自检结果；写到哪都失败也不抛（自检失败本身要能返回退出码）。"""
    for d in _selftest_dirs():
        try:
            d.mkdir(parents=True, exist_ok=True)
            (d / "tododesk-selftest.log").write_text(text, encoding="utf-8")
            return
        except Exception:
            continue

def _selftest() -> int:
    """--selftest：打包后自检（不显示窗口），成功返回 0，失败返回 1。

    用于验证 exe 里 Python/PySide6/业务模块是否齐全；结果写入临时日志。
    1.3.78 起还会以「钉在桌面」状态真实打开/激活一次历史窗并跑几轮事件循环，
    覆盖此前 _ctypes 访问冲突的崩溃路径（只测主窗会漏掉）。
    """
    from pathlib import Path

    from db import Store
    from main_window import MainWindow

    log_path, db_path = _selftest_paths()
    try:
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(db_path) + suffix)
            if p.exists():
                p.unlink()
        store = Store(str(db_path))
        self_tid = store.add_task("selftest", due_date=dt.date.today().isoformat(),
                                  note="fuzzy-search-probe 备注搜索")
        # 搜索模块必须真的打进 exe（纯 Python 模块若漏打包，启动时才会炸）；
        # 同时验证既命中备注又返回可高亮区间。
        hits = store.search_tasks("备注搜索")
        if not any(t.get("id") == self_tid and t.get("_search", {}).get("note_snippet")
                   for t in hits):
            raise RuntimeError("搜索模块自检失败：未命中备注或缺少高亮摘录")
        win = MainWindow(store, store.get_settings())
        win.resize(380, 620)
        win.refresh_all()
        QApplication.instance().processEvents()
        # 崩溃回归：历史窗处于「钉在桌面」时点开必须能正常显示并跑事件循环。
        # 旧版在 nativeEvent 回调里用 ctypes 读写窗口位置消息，打包版一打开
        # 就会在 _ctypes.pyd 里访问冲突（0xc0000005）。这里用真实窗口 + 真实
        # Pin 状态走一遍 show/激活/沉底，不能只用不显示的主窗代替。
        store.set_setting("history_pin_desktop", "1")
        win.open_history("week")
        from PySide6.QtCore import QEventLoop
        loop = QEventLoop()
        QTimer.singleShot(350, loop.quit)
        loop.exec()
        hw = getattr(win, "_history_win", None)
        if hw is None or not hw.isVisible():
            raise RuntimeError("历史窗口未能在自检中打开")
        hw.close()
        QApplication.instance().processEvents()
        win.shutdown()
        store.close()
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(db_path) + suffix)
            if p.exists():
                p.unlink()
        _write_selftest_log(f"OK {__version__}")
        return 0
    except Exception:
        import traceback
        _write_selftest_log(traceback.format_exc())
        return 1


def _dump_data_dir(out: str) -> int:
    """--data-dir-out <文件>：把最终数据目录写到文件，供排查/打包验证使用。"""
    from pathlib import Path

    import db

    db._migrate_legacy_data()
    store = db.Store()  # 真正建库，顺便验证目录可写
    path = store.path
    store.close()
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(path, encoding="utf-8")
    return 0


def _fix_autostart(argv) -> int:
    """提权小工具：只做一次自启登记/注销，弹结果框后退出（不碰数据库主窗口）。

    低完整性/受限进程（例如从预览面板、沙箱里拉起）写不了开机启动项，设置页
    可请求管理员权限再跑这里绕开限制——所以这里不开 Store、不建主窗口。
    """
    import autostart

    enable = "--fix-autostart-off" not in argv
    try:
        ok, detail = autostart.apply(enable)
    except Exception as exc:  # 兜底：提权进程也不该因为异常静默失败
        ok, detail = False, repr(exc)
    try:
        import db
        log_dir = os.path.dirname(os.path.abspath(str(db.db_path())))
    except Exception:
        log_dir = ""
    autostart.log_state(f"提权{'登记' if enable else '注销'}：{ok} / {detail}", log_dir)
    if ok:
        msg = ("开机自启已登记，下次登录 Windows 会自动启动。\n\n"
               "「今日待办」运行中的话，设置页的「开机自启」开关会自动同步为开。"
               if enable else "已取消开机自启。")
        flag = 0x40
    else:
        msg = "没能修改开机自启：\n" + detail
        flag = 0x10
    ctypes.windll.user32.MessageBoxW(None, msg, "今日待办", flag)
    return 0 if ok else 1


def main():
    _boot_log("==== main() 开始 ====")
    if "--fix-autostart" in sys.argv or "--fix-autostart-off" in sys.argv:
        sys.exit(_fix_autostart(sys.argv))
    if "--data-dir-out" in sys.argv:
        i = sys.argv.index("--data-dir-out")
        if i + 1 < len(sys.argv):
            sys.exit(_dump_data_dir(sys.argv[i + 1]))
    app = QApplication(sys.argv)
    app.setApplicationName("今日待办")
    app.setQuitOnLastWindowClosed(False)  # 关闭窗口不退出，常驻托盘
    app.setWindowIcon(make_app_icon())
    if "--selftest" in sys.argv:          # 打包后自检，不显示窗口
        sys.exit(_selftest())

    # 单实例检测须在 QApplication 之后：QMessageBox 依赖 app 实例，
    # 提前弹窗会触发 Qt qFatal 直接崩溃
    first_instance, mutex_handle = _acquire_single_instance()
    if not first_instance:
        _boot_log("已有实例在运行，已尝试唤到前台，退出")
        # 必须硬退出：此时 QApplication 已创建，直接 return 会留下一个
        # 没有窗口、没有托盘的半初始化进程，正是"关不掉的残留"来源之一。
        try:
            app.quit()
        except Exception:
            pass
        os._exit(0)
    _boot_log("单实例检测通过")

    try:
        store = Store()
    except Exception as exc:  # 数据库路径不可写等：给可操作的提示而不是 traceback
        _boot_log(f"Store 初始化失败: {exc!r}")
        QMessageBox.critical(
            None, "TodoDesk 无法启动",
            "数据库无法打开，程序已停止。\n\n"
            f"{exc}\n\n"
            "排查建议：\n"
            "1) 检查程序目录 data\\ 是否可写（或设置 TODODESK_DATA_DIR）；\n"
            "2) 若装在受保护目录，请改用绿色版或安装版默认位置；\n"
            "3) 可设置环境变量 TODODESK_DATA_DIR 指向一个可写目录后重试。")
        return
    try:
        from system_integration import migrate_default_hotkeys
        migrate_default_hotkeys(store)
    except Exception:
        pass
    settings = store.get_settings()
    _boot_log("Store 初始化完成")

    # 主窗口自己恢复上次的位置/大小（首次启动按屏幕居中），这里不再写死尺寸
    win = MainWindow(store, settings)
    win.refresh_all()
    _boot_log("MainWindow 初始化完成")

    # 托盘
    tray = QSystemTrayIcon(make_app_icon(), app)
    tray.setToolTip("今日待办")
    tray.setContextMenu(win.tray_menu)
    tray.activated.connect(lambda reason: win.show_window() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
    tray.show()
    win.tray = tray  # 供其他模块引用
    _boot_log("托盘初始化完成")

    # 通知
    notifier = Notifier(store, app)
    notifier.bind_tray(tray)

    # 提醒
    reminder = ReminderWorker(store, app)
    reminder.reminder_due.connect(notifier.show)

    # 全局快捷键（组合键可在设置页自定义，存 settings 表 hotkey_动作名）
    def _load_hotkeys() -> dict:
        return {a: store.get_setting(f"hotkey_{a}", t)
                for a, t in DEFAULT_HOTKEYS.items()}

    def _on_hotkey(action: str):
        _boot_log(f">>> 收到热键 {action}")
        # 快捷键是“我现在要用它”：所有窗口都跟随鼠标呼出并抢到前台。
        # 可点击的界面入口（托盘、页签）不移动窗口，保持用户摆好的位置。
        if handle_hotkey_action(win, action):
            _boot_log(f"    已执行 {action} 对应动作")

    hotkeys = HotkeyManager(_load_hotkeys(), app)
    hotkeys.hotkey_pressed.connect(_on_hotkey)
    hotkeys.hotkey_result.connect(win.on_hotkey_result)
    hotkeys.start()
    win.hotkey_manager = hotkeys  # 设置页改键后热更新入口
    _boot_log("HotkeyManager 已 start")

    # 钉在桌面的周视图是常驻桌面小组件：上次钉着的话，启动后自动回到桌面。
    # 延后一点让托盘/热键先就绪，且用不抢焦点的方式显示，模拟登录自启也不糊脸。
    QTimer.singleShot(300, win.restore_pinned_history)

    # 启动安全网：主库明显小于 WAL 时说明大量数据只在旁路文件里
    try:
        db_file = Path(store.path)
        wal_file = Path(str(store.path) + "-wal")
        if wal_file.exists() and db_file.exists():
            if wal_file.stat().st_size > db_file.stat().st_size:
                _boot_log(f"WAL 偏大：wal={wal_file.stat().st_size} "
                          f"db={db_file.stat().st_size}，立即 checkpoint")
                store.checkpoint()
        store.snapshot_backup()
    except Exception:
        _boot_log("启动安全网失败：" + traceback.format_exc())

    # 退出：每一步都单独兜底。任何一步抛异常或卡住，都不能让窗口赖着不走。
    _quit_state = {"done": False}

    def _quit():
        if _quit_state["done"]:
            return
        _quit_state["done"] = True
        _boot_log("开始退出流程")
        try:
            win.hide()          # 先让窗口消失，用户立刻看到反应
        except Exception:
            pass
        # 看门狗：清理步骤里若有阻塞（例如 WAL checkpoint 等锁），2.5 秒后
        # 也强制结束进程；数据已提交在 WAL 里，下次启动会回放，不会丢。
        try:
            import threading
            threading.Timer(2.5, lambda: os._exit(0)).start()
        except Exception:
            pass
        for name, fn in (("hotkeys.stop", hotkeys.stop),
                         ("win.shutdown", win.shutdown),
                         ("tray.hide", tray.hide),
                         ("store.close", store.close),
                         ("release_mutex",
                          lambda: _release_single_instance(mutex_handle))):
            try:
                fn()
                _boot_log("退出步骤 OK: " + name)
            except Exception:
                _boot_log("退出步骤失败 " + name + "：" + traceback.format_exc())
        try:
            app.quit()
        except Exception:
            pass
        _boot_log("退出流程完成，硬退出")
        os._exit(0)          # 不依赖事件循环返回，杜绝"半关闭"残留进程

    win.request_quit.connect(lambda: _quit())

    # 显示主窗口。「登录时启动」那次（--auto-start）只进托盘，不要糊脸：
    # 用户刚开机，程序自己开个窗口出来很像弹窗广告。
    if "--auto-start" in sys.argv or "--minimized" in sys.argv:
        win.hide()
        _boot_log("开机自启启动：静默进托盘")
    else:
        win.show()
        _boot_log("win.show() 已调用，进入 app.exec()")
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
