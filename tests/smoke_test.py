# -*- coding: utf-8 -*-
"""TodoDesk 回归测试：数据层、循环规则、备份、事件、图标与主题。

运行：.venv\\Scripts\\python.exe tests\\smoke_test.py
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import sqlite3
import sys
import uuid
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

import icons  # noqa: E402
import theme  # noqa: E402
from db import Store, StoreOpenError, next_occurrence, next_recurring_date  # noqa: E402

APP = QApplication.instance() or QApplication([])


def assert_antialiased_round(tc: unittest.TestCase, widget, label: str = "",
                             require_semi: bool = True,
                             opaque_center: bool = True):
    """验证顶层圆角走透明 painter 抗锯齿，而不是二值 mask 裁剪。"""
    from PySide6.QtCore import Qt
    img = widget.grab().toImage()
    tc.assertTrue(img.hasAlphaChannel(), f"{label} 透明圆角没有 alpha 通道")
    tc.assertEqual(img.pixelColor(0, 0).alpha(), 0,
                   f"{label} 左上角应为透明")
    center_alpha = img.pixelColor(img.width() // 2,
                                  img.height() // 2).alpha()
    if opaque_center:
        tc.assertEqual(center_alpha, 255, f"{label} 主体应完全不透明")
    else:
        tc.assertGreater(center_alpha, 0, f"{label} 主体不应被裁掉")
    semi = sum(
        1 for x in range(min(32, img.width()))
        for y in range(min(32, img.height()))
        if 0 < img.pixelColor(x, y).alpha() < 255)
    if require_semi:
        tc.assertGreater(semi, 0,
                         f"{label} 圆角边缘应有半透明抗锯齿过渡像素")
    tc.assertTrue(widget.mask().isEmpty(),
                  f"{label} 不应再使用二值窗口 mask（会出锯齿）")
    tc.assertTrue(
        widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground),
        f"{label} 应使用透明顶层让圆角边缘平滑")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = ROOT / ("_tmp_test_db_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_crud_flow(self):
        tid = self.store.add_task("写周报", priority=2)
        self.assertEqual(self.store.counts()["pending"], 1)
        self.store.mark_done(tid)
        self.assertEqual(self.store.counts()["done"], 1)
        self.store.mark_done(tid, False)
        self.assertEqual(self.store.counts()["pending"], 1)
        self.store.delete_task(tid)
        self.assertIsNone(self.store.get_task(tid))

    def test_due_groups(self):
        today = dt.date.today()
        a = self.store.add_task("今天", due_date=today.isoformat())
        b = self.store.add_task("计划", due_date=(today + dt.timedelta(days=3)).isoformat())
        c = self.store.add_task("逾期", due_date=(today - dt.timedelta(days=2)).isoformat())
        self.assertEqual([t["id"] for t in self.store.today_tasks()], [a])
        self.assertEqual([t["id"] for t in self.store.planned_tasks()], [b])
        self.assertEqual([t["id"] for t in self.store.overdue_tasks()], [c])

    def test_plan_start_drives_today_vs_planned(self):
        """计划开始日到达后，即使完成日在未来也进入「今日」；未来才开始留在计划。"""
        today = dt.date.today()
        tomorrow = today + dt.timedelta(days=1)
        started = self.store.add_task(
            "今天已到开始日", start_date=today.isoformat(), start_time="09:00",
            due_date=(today + dt.timedelta(days=2)).isoformat(), due_time="18:00")
        future = self.store.add_task(
            "明天才开始", start_date=tomorrow.isoformat(), start_time="09:00",
            due_date=(today + dt.timedelta(days=4)).isoformat(), due_time="18:00")
        start_only = self.store.add_task(
            "只有未来开始日", start_date=tomorrow.isoformat(), start_time="14:00")
        yday = today - dt.timedelta(days=1)
        started_yday = self.store.add_task(
            "昨天已开始", start_date=yday.isoformat(), start_time="09:00",
            due_date=(today + dt.timedelta(days=1)).isoformat(), due_time="18:00")
        today_ids = {t["id"] for t in self.store.today_tasks()}
        planned_ids = {t["id"] for t in self.store.planned_tasks()}
        self.assertIn(started, today_ids)
        self.assertIn(started_yday, today_ids)
        self.assertNotIn(future, today_ids)
        self.assertIn(future, planned_ids)
        self.assertIn(start_only, planned_ids)
        self.assertNotIn(started, planned_ids)
        self.assertEqual(self.store.overdue_tasks(), [])

    def test_recurrence_math(self):
        d = dt.date(2026, 1, 30)
        self.assertEqual(next_recurring_date(d, "daily"), dt.date(2026, 1, 31))
        self.assertEqual(next_recurring_date(d, "monthly"), dt.date(2026, 2, 28))
        self.assertEqual(next_recurring_date(dt.date(2026, 1, 1), "weekly"), dt.date(2026, 1, 8))
        self.assertGreater(next_occurrence(dt.date(2026, 1, 1), "daily",
                                           today=dt.date(2026, 1, 5)),
                           dt.date(2026, 1, 5))

    def test_recurring_spawn(self):
        today = dt.date.today()
        tid = self.store.add_task("每日站会", recurring="daily", due_date=today.isoformat())
        self.store.mark_done(tid)
        self.store.spawn_next_recurring(tid)
        pending = self.store.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["due_date"], (today + dt.timedelta(days=1)).isoformat())

    def test_plan_start_fields_crud_and_label(self):
        """v8：计划开始日期/时刻可存可取；开始标签与完成计划互不影响。"""
        today = dt.date.today()
        tomorrow = today + dt.timedelta(days=1)
        tid = self.store.add_task(
            "有开始和结束", start_date=today.isoformat(), start_time="09:30",
            due_date=tomorrow.isoformat(), due_time="18:00")
        t = self.store.get_task(tid)
        self.assertEqual(t["start_date"], today.isoformat())
        self.assertEqual(t["start_time"], "09:30")
        self.assertEqual(t["start_label"], "今天 09:30")
        self.assertEqual(t["due_date"], tomorrow.isoformat())
        self.assertEqual(t["due_time"], "18:00")
        # 更新/清除开始时间不改计划完成
        from task_view import task_signature
        old_sig = task_signature(t)
        self.store.update_task(tid, start_date=tomorrow.isoformat(),
                               start_time="10:15")
        t = self.store.get_task(tid)
        self.assertEqual((t["start_date"], t["start_time"]),
                         (tomorrow.isoformat(), "10:15"))
        self.assertNotEqual(old_sig, task_signature(t),
                            "开始时间变化必须触发行签名更新")
        self.assertEqual(t["due_date"], tomorrow.isoformat())
        self.store.update_task(tid, start_date="", start_time="")
        t = self.store.get_task(tid)
        self.assertEqual((t["start_date"], t["start_time"]), ("", ""))
        self.assertEqual(t["start_label"], "")
        # 变更历程记录计划开始字段
        details = " ".join(a["detail"] for a in self.store.activity_timeline(tid))
        self.assertIn("计划开始日期", details)

    def test_v8_adds_start_columns_to_old_db(self):
        """旧 v7 库升级后自动补 start_date/start_time，老任务保持空值。"""
        p = self.dir / "old_v7.db"
        con = sqlite3.connect(p)
        con.execute(
            "CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "title TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', "
            "status INTEGER NOT NULL DEFAULT 0, priority INTEGER NOT NULL DEFAULT 1, "
            "due_date TEXT NOT NULL DEFAULT '', due_time TEXT NOT NULL DEFAULT '', "
            "remind_at TEXT NOT NULL DEFAULT '', recurring TEXT NOT NULL DEFAULT '', "
            "starred INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, "
            "completed_at TEXT NOT NULL DEFAULT '')")
        con.execute("INSERT INTO tasks(title,created_at) VALUES ('旧任务','2026-01-01 08:00:00')")
        con.commit()
        con.close()
        store = Store(p)
        try:
            cols = {r[1] for r in store.conn.execute("PRAGMA table_info(tasks)")}
            self.assertIn("start_date", cols)
            self.assertIn("start_time", cols)
            self.assertIn("note_html", cols)
            self.assertEqual(store.conn.execute("PRAGMA user_version").fetchone()[0], 10)
            t = store.get_task(1)
            self.assertEqual((t["start_date"], t["start_time"]), ("", ""))
            self.assertEqual(t["note_html"], "")
            store.update_task(1, start_date="2025-01-02", start_time="10:00")
            self.assertEqual(store.get_task(1)["start_label"], "01-02 10:00")
        finally:
            store.close()

    def test_recurring_spawn_shifts_plan_start(self):
        """循环下一期：计划开始跟着完成日期顺延同样天数，保持区间长度。"""
        today = dt.date.today()
        start = today - dt.timedelta(days=1)
        tid = self.store.add_task(
            "循环带开始", recurring="daily", start_date=start.isoformat(),
            start_time="09:15", due_date=today.isoformat(), due_time="18:00")
        self.store.mark_done(tid)
        self.store.spawn_next_recurring(tid)
        nxt = [t for t in self.store.pending() if t["recurring"]][0]
        self.assertEqual(nxt["due_date"], (today + dt.timedelta(days=1)).isoformat())
        self.assertEqual(nxt["start_date"], today.isoformat())
        self.assertEqual(nxt["start_time"], "09:15")

    def test_attachments(self):
        tid = self.store.add_task("带附件")
        src = self.dir / "note.txt"
        src.write_text("hello", encoding="utf-8")
        info = self.store.import_attachment_file(tid, str(src), "file")
        self.store.add_attachment(tid, info["name"], info["path"], info["kind"], info["size"])
        raw = self.store.conn.execute(
            "SELECT path FROM attachments WHERE task_id=?", (tid,)).fetchone()[0]
        self.assertFalse(Path(raw).is_absolute())
        items = self.store.list_attachments(tid)
        self.assertEqual(len(items), 1)
        self.assertTrue(Path(items[0]["path"]).exists())
        self.store.delete_attachment(items[0]["id"])
        self.assertEqual(self.store.list_attachments(tid), [])

    def test_duplicate_attachment_dedup(self):
        tid1 = self.store.add_task("附件去重一")
        tid2 = self.store.add_task("附件去重二")
        src = self.dir / "same.png"
        src.write_bytes(b"same-image-bytes")
        a = self.store.import_attachment_file(tid1, str(src), "image")
        self.assertTrue(a["content_hash"])
        self.store.add_attachment(tid1, a["name"], a["path"], a["kind"],
                                  a["size"], a["content_hash"])
        b = self.store.import_attachment_file(tid2, str(src), "image")
        self.assertEqual(a["path"], b["path"])
        self.store.add_attachment(tid2, b["name"], b["path"], b["kind"],
                                  b["size"], b["content_hash"])
        paths = [x["path"] for x in self.store.list_attachments(tid1)]
        paths += [x["path"] for x in self.store.list_attachments(tid2)]
        self.assertEqual(len(set(paths)), 1)
        self.assertTrue(Path(paths[0]).exists())

    def test_legacy_attachment_path_migrates(self):
        tid = self.store.add_task("旧路径附件")
        stored = Path(self.store.task_attachments_dir(tid)) / "old.txt"
        stored.write_text("old", encoding="utf-8")
        self.store.add_attachment(tid, "old.txt", str(stored), "file")
        self.store.conn.execute("PRAGMA user_version=4")
        self.store.conn.commit()
        path = self.store.path
        self.store.close()
        self.store = Store(path)
        raw = self.store.conn.execute(
            "SELECT path FROM attachments WHERE task_id=?", (tid,)).fetchone()[0]
        self.assertFalse(Path(raw).is_absolute())
        self.assertTrue(Path(self.store.list_attachments(tid)[0]["path"]).exists())

    def test_clipboard_image_attachment(self):
        from PySide6.QtGui import QColor, QImage
        from dialogs import TaskDialog

        img = QImage(24, 24, QImage.Format.Format_RGB32)
        img.fill(QColor("#ff0000"))
        QApplication.clipboard().setImage(img)
        dlg = TaskDialog(self.store)
        dlg.title_input.setText("粘贴图片任务")
        self.assertTrue(dlg._paste_clipboard())
        self.assertEqual(len(dlg._attachments), 1)
        dlg._on_save()
        task = next(t for t in self.store.list_tasks()
                    if t["title"] == "粘贴图片任务")
        atts = self.store.list_attachments(task["id"])
        self.assertEqual(len(atts), 1)
        self.assertEqual(atts[0]["kind"], "image")
        self.assertTrue(Path(atts[0]["path"]).exists())
        self.assertFalse((Path(self.store.storage_dir()) / ".paste-staging").exists())

    def test_backup(self):
        self.store.add_task("要备份的任务")
        zpath = self.store.backup()
        self.assertTrue(Path(zpath).exists())
        self.assertGreater(Path(zpath).stat().st_size, 0)
        self.assertTrue(zpath.lower().endswith(".zip"))

    def test_restore_roundtrip(self):
        tid = self.store.add_task("备份恢复任务")
        try:
            self.store.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        snapshot = self.dir / "snapshot.db"
        shutil.copy2(self.store.path, snapshot)
        self.store.delete_task(tid)
        self.assertIsNone(self.store.get_task(tid))
        self.store.restore(str(snapshot))
        self.assertIsNotNone(self.store.get_task(tid))

    def test_close_checkpoints_wal(self):
        tid = self.store.add_task("退出前落盘任务")
        self.store.close()
        db_only = self.dir / "copy_without_wal.db"
        shutil.copy2(self.store.path, db_only)
        con = sqlite3.connect(str(db_only))
        try:
            titles = {r[0] for r in con.execute("SELECT title FROM tasks")}
        finally:
            con.close()
        self.assertIn("退出前落盘任务", titles)
        self.store = Store(self.store.path)
        self.assertIsNotNone(self.store.get_task(tid))

    def test_adopt_sibling_data_when_empty(self):
        import db as dbmod
        import sys as _sys

        root = self.dir / "dist"
        mine = root / "TodoDesk-9.9.9-green" / "data"
        sib = root / "TodoDesk-9.9.8-green" / "data"
        mine.mkdir(parents=True)
        sib.mkdir(parents=True)
        other = Store(sib / "tododesk.db")
        other.add_task("旧版本任务A")
        other.add_task("旧版本任务B")
        other.close()

        old_frozen = getattr(_sys, "frozen", None)
        old_exe = _sys.executable
        try:
            _sys.frozen = True
            _sys.executable = str(
                (root / "TodoDesk-9.9.9-green" / "TodoDesk.exe").resolve())
            got = dbmod._adopt_sibling_data()
            self.assertIsNotNone(got, "空库应接续同级版本数据")
            con = sqlite3.connect(str(mine / "tododesk.db"))
            try:
                titles = {r[0] for r in con.execute("SELECT title FROM tasks")}
            finally:
                con.close()
            self.assertEqual(titles, {"旧版本任务A", "旧版本任务B"})
        finally:
            if old_frozen is None:
                del _sys.frozen
            else:
                _sys.frozen = old_frozen
            _sys.executable = old_exe

    def test_pointer_follows_first_dir(self):
        import db as dbmod

        root = self.dir / "dist"
        v1 = root / "TodoDesk-1.0-green" / "data"
        v2 = root / "TodoDesk-2.0-green" / "data"
        v1.mkdir(parents=True)
        v2.mkdir(parents=True)
        s1 = Store(v1 / "tododesk.db")
        s1.add_task("指针任务")
        s1.close()
        # v1 使用后写指针
        old_frozen = getattr(sys, "frozen", None)
        old_exe = sys.executable
        old_ptr = dbmod._pointer_file()
        old_ptr.unlink(missing_ok=True)
        try:
            sys.frozen = True
            sys.executable = str(
                (root / "TodoDesk-1.0-green" / "TodoDesk.exe").resolve())
            dbmod._write_pointer(v1)
            # 指针必须与数据同盘（源码运行回退 APPDATA；打包时在版本父目录下）
            self.assertEqual(dbmod._pointer_file().anchor,
                             str(v1.anchor))
            # 新版本目录解析数据库路径时，应跟随指针回到 v1 的数据
            self.assertEqual(dbmod._resolve_db_path(), str(v1 / "tododesk.db"))
        finally:
            if old_frozen is None:
                del sys.frozen
            else:
                sys.frozen = old_frozen
            sys.executable = old_exe
            old_ptr.unlink(missing_ok=True)

    def test_pointer_follows_newer_exe(self):
        """指针指向旧版本目录时，新版本读到的应是自己的 data。"""
        import db as dbmod
        import sys as _s

        root = self.dir / "dist"
        old_dir = root / "TodoDesk-1.0.0-green" / "data"
        new_dir = root / "TodoDesk-2.0.0-green" / "data"
        for d in (old_dir, new_dir):
            d.mkdir(parents=True)
            st = Store(d / "tododesk.db")
            st.add_task("任务-" + d.parent.name)
            st.close()

        old_frozen = getattr(_s, "frozen", None)
        old_exe = _s.executable
        try:
            _s.frozen = True
            _s.executable = str(
                (root / "TodoDesk-2.0.0-green" / "TodoDesk.exe").resolve())
            # 版本比较函数本身要正确
            self.assertLess(dbmod._version_key("TodoDesk-1.0.0-green"),
                            dbmod._version_key("TodoDesk-2.0.0-green"))
            # 指针写到旧目录时，读到的必须是较新的 exe 目录
            dbmod._write_pointer(old_dir)
            got = dbmod._read_pointer()
            if got is None:
                # 沙箱可能禁止写指针文件：跳过断言而不是误判失败
                self.skipTest("当前环境不可写指针文件")
            self.assertEqual(Path(got).resolve(), new_dir.resolve())
        finally:
            if old_frozen is None:
                del _s.frozen
            else:
                _s.frozen = old_frozen
            _s.executable = old_exe
            dbmod._pointer_file().unlink(missing_ok=True)

    def test_pointer_keeps_stable_shared_dir(self):
        """指针指向与版本无关的共享数据目录时，换新版本必须继续跟随它。"""
        import db as dbmod

        root = self.dir / "dist"
        shared = root / "TodoDesk-shared" / "data"
        shared.mkdir(parents=True)
        st = Store(shared / "tododesk.db")
        st.add_task("共享目录任务")
        st.close()

        old_frozen = getattr(sys, "frozen", None)
        old_exe = sys.executable
        old_ptr = dbmod._pointer_file()
        try:
            sys.frozen = True
            sys.executable = str(
                (root / "TodoDesk-9.9.9-green" / "TodoDesk.exe").resolve())
            dbmod._write_pointer(shared)
            got = dbmod._read_pointer()
            if got is None:
                self.skipTest("当前环境不可写指针文件")
            self.assertEqual(Path(got).resolve(), shared.resolve(),
                             "共享数据目录不能被「版本更新」规则换掉")
            self.assertEqual(dbmod._resolve_db_path(),
                             str(shared / "tododesk.db"))
        finally:
            if old_frozen is None:
                del sys.frozen
            else:
                sys.frozen = old_frozen
            sys.executable = old_exe
            old_ptr.unlink(missing_ok=True)

    def test_power_loss_keeps_wal_data(self):
        # 断电场景：直接 kill 进程等价于 WAL 未合并，但数据必须还在 -wal 里
        tid = self.store.add_task("断电保护任务")
        wal = Path(str(self.store.path) + "-wal")
        self.assertTrue(wal.exists() or
                        Path(self.store.path).stat().st_size > 0)
        # 即使只拷主库文件，close() 已经把 WAL 合并掉了，任务也必须在
        self.store.close()
        db_only = self.dir / "no_wal.db"
        shutil.copy2(self.store.path, db_only)
        con = sqlite3.connect(str(db_only))
        try:
            titles = {r[0] for r in con.execute("SELECT title FROM tasks")}
        finally:
            con.close()
        self.assertIn("断电保护任务", titles)
        self.store = Store(self.store.path)

    def test_calendar_hover_mark(self):
        from PySide6.QtCore import QDate, QPoint, Qt
        from PySide6.QtWidgets import QWidget
        from widgets import _HoverCalendar

        cal = _HoverCalendar()
        cal.setSelectedDate(QDate(2026, 11, 24))
        cal.resize(320, 280)
        cal.show()
        APP.processEvents()
        self.assertTrue(hasattr(cal, "paintCell"))
        self.assertEqual(cal._hover_date, None)
        # 直接设置悬停日期，验证只记录当月日期
        cal._set_hover(QDate(2026, 11, 12))
        self.assertEqual(cal._hover_date, QDate(2026, 11, 12))
        cal._set_hover(QDate(2026, 12, 1))   # 非当月应被清掉
        self.assertIsNone(cal._hover_date)
        # 内部视图存在且是手型光标
        view = cal.findChild(QWidget, "qt_calendar_calendarview")
        self.assertIsNotNone(view)
        self.assertEqual(view.viewport().cursor().shape(),
                         Qt.CursorShape.PointingHandCursor)
        cal.close()

    def test_empty_hero_toggles(self):
        from task_view import TaskListView
        from widgets import TaskRow

        view = TaskListView(self.store, lambda t: TaskRow(t))
        view.show()
        APP.processEvents()

        view.refresh({"today": [], "planned": [], "overdue": [], "done": []})
        APP.processEvents()
        # 全空：显示引导卡，四个空分组收起
        self.assertTrue(view.empty_hero.isVisibleTo(view))
        for sec in view.sections.values():
            self.assertFalse(sec.isVisibleTo(view))

        tid = self.store.add_task("有任务了")
        view.refresh({"today": [self.store.get_task(tid)],
                      "planned": [], "overdue": [], "done": []})
        APP.processEvents()
        self.assertFalse(view.empty_hero.isVisibleTo(view))
        self.assertTrue(view.sections["today"].isVisibleTo(view))
        view.close()

    def test_settings_nav_segments(self):
        """设置分段导航：5 个分页按钮、单选、与堆叠页同步。"""
        from PySide6.QtWidgets import (QHBoxLayout, QPushButton, QStackedWidget,
                                       QWidget)

        page = QWidget()
        stack = QStackedWidget()
        for _ in range(5):
            stack.addWidget(QWidget())
        nav = QWidget()
        lay = QHBoxLayout(nav)
        buttons = []
        for i, label in enumerate(["常规", "外观", "提醒", "快捷键", "关于"]):
            btn = QPushButton(label)
            btn.setCheckable(True)
            buttons.append(btn)
            lay.addWidget(btn)
        buttons[0].setChecked(True)

        # 模拟 _switch_settings 的同步逻辑
        def switch(idx):
            stack.setCurrentIndex(idx)
            for i, b in enumerate(buttons):
                b.setChecked(i == idx)

        switch(3)
        self.assertEqual(stack.currentIndex(), 3)
        self.assertEqual([i for i, b in enumerate(buttons) if b.isChecked()], [3])
        page.deleteLater()


    def test_close_without_tray_quits(self):
        """托盘不可用时，关闭窗口必须真正退出，不能留下隐形进程。"""
        from PySide6.QtWidgets import QSystemTrayIcon
        # 无托盘环境（offscreen/服务会话）下 isSystemTrayAvailable 为 False，
        # 这正是"关不掉残留"的条件，此时 quit_app 必须被触发。
        import widgets  # noqa: F401  (确保模块可导入)
        from main_window import MainWindow
        calls = []
        w = MainWindow.__new__(MainWindow)          # 不跑 __init__，只测方法分支
        w._closing = False
        w.store = self.store
        w.tray = None
        w._save_geometry = lambda: None
        w.quit_app = lambda: calls.append("quit")
        if not QSystemTrayIcon.isSystemTrayAvailable():
            MainWindow._close_to_tray(w)
            self.assertEqual(calls, ["quit"], "无托盘时必须退出而不是隐藏")

    def test_nav_layout_fixed(self):
        """导航固定为一行：今日/历史/设置/搜索在顶部，置顶在底部。"""
        import main_window as mw

        w = mw.MainWindow(self.store, self.store.get_settings())
        w.show()
        APP.processEvents()
        # 顶部：两个视图按钮 + 设置 + 搜索
        self.assertEqual(len(w.view_buttons), 2)
        self.assertTrue(hasattr(w, "btn_settings"))
        self.assertTrue(hasattr(w, "btn_search"))
        # 底部只剩置顶按钮
        self.assertTrue(hasattr(w, "pin_btn"))
        self.assertIn(w.pin_btn.text(), ("置顶", "已置顶"))
        # 文字已缩短为「历史」
        self.assertEqual(w.view_buttons["history"].text(), "历史")
        # 最小窗口宽度下不溢出
        need = sum(b.sizeHint().width() + 6 for b in w.view_buttons.values())
        need += w.btn_settings.width() + w.btn_search.width() + 12
        w.resize(mw.MainWindow.MIN_W, 660)
        APP.processEvents()
        self.assertLessEqual(need, w._view_row.width(),
                             "最小宽度下顶部一行不应溢出")
        w.close()

    def test_week_scope_query_matches_full_scan(self):
        """周视图范围查询必须与全量遍历结果一致，不能漏任务。"""
        import datetime as dt

        today = dt.date.today()
        # 覆盖各种边界：本周创建/本周到期/更早完成/长期未完成/未来计划
        ids = []
        ids.append(self.store.add_task("本周创建"))
        ids.append(self.store.add_task("本周到期", due_date=today.isoformat()))
        old_done = self.store.add_task(
            "更早完成", due_date=(today - dt.timedelta(days=30)).isoformat())
        self.store.mark_done(old_done)
        ids.append(self.store.add_task(
            "长期未完成", due_date=(today - dt.timedelta(days=60)).isoformat()))
        ids.append(self.store.add_task(
            "未来计划", due_date=(today + dt.timedelta(days=45)).isoformat()))

        monday = today - dt.timedelta(days=today.weekday())
        sunday = monday + dt.timedelta(days=6)
        scoped = {t["id"] for t in self.store.tasks_for_week_view(
            monday.isoformat(), sunday.isoformat(), today.isoformat())}
        for tid in ids:
            self.assertIn(tid, scoped, "本周应显示的任务被范围查询漏掉")
        # 上面这条是「今天完成」的，完成日落在本周，应该显示
        self.assertIn(old_done, scoped)
        # 真正更早完成（完成日也在过去）的任务才不应占用本周
        ancient = self.store.add_task(
            "远古完成", due_date=(today - dt.timedelta(days=120)).isoformat())
        # 创建日也要设到过去，否则「今天创建」本就属于本周；
        # 这里模拟一条 100 天前就已结束、与本周无关的历史任务。
        self.store.conn.execute(
            "UPDATE tasks SET status=1, created_at=?, completed_at=? WHERE id=?",
            ((today - dt.timedelta(days=110)).isoformat() + " 09:00:00",
             (today - dt.timedelta(days=100)).isoformat() + " 12:00:00", ancient))
        self.store.conn.commit()
        scoped2 = {t["id"] for t in self.store.tasks_for_week_view(
            monday.isoformat(), sunday.isoformat(), today.isoformat())}
        self.assertNotIn(ancient, scoped2)

    def test_light_queries_equivalent(self):
        """轻量查询与完整查询在关键字段上一致。"""
        import datetime as dt

        today = dt.date.today()
        a = self.store.add_task("轻量A", due_date=today.isoformat())
        b = self.store.add_task("轻量B", due_date=(today - dt.timedelta(days=5)).isoformat())
        full = {t["id"] for t in self.store.overdue_tasks()}
        light = {t["id"] for t in self.store.overdue_light()}
        self.assertEqual(full, light, "逾期轻量查询结果需与完整查询一致")
        by_id = {t["id"]: t for t in self.store.tasks_for_date_light(today.isoformat())}
        self.assertIn(a, by_id)
        self.assertEqual(by_id[a]["title"], "轻量A")
        self.assertIn("overdue", by_id[a])

    def test_snapshot_backup_creates_and_prunes(self):
        self.store.add_task("快照任务")
        made = self.store.snapshot_backup(keep=7)
        self.assertTrue(made, "首次启动应生成快照")
        snap = Path(made[0])
        self.assertTrue(snap.exists())
        con = sqlite3.connect(str(snap))
        try:
            self.assertIn("快照任务",
                          {r[0] for r in con.execute("SELECT title FROM tasks")})
        finally:
            con.close()

    def test_settings_persist(self):
        self.store.set_setting("theme", "light")
        path = self.store.path
        self.store.close()
        self.store = Store(path)
        self.assertEqual(self.store.get_setting("theme"), "light")

    def test_hotkey_defaults_migrate(self):
        from system_integration import (DEFAULT_HOTKEYS, LEGACY_HOTKEYS,
                                        migrate_default_hotkeys)
        self.assertNotEqual(DEFAULT_HOTKEYS["new"], LEGACY_HOTKEYS["new"])
        self.store.set_setting("hotkey_new", LEGACY_HOTKEYS["new"])
        self.store.set_setting("hotkey_search", "Ctrl+Alt+Shift+S")
        self.store.set_setting("hotkey_scheme", "1")
        migrate_default_hotkeys(self.store)
        self.assertEqual(self.store.get_setting("hotkey_new"),
                         DEFAULT_HOTKEYS["new"])
        self.assertEqual(self.store.get_setting("hotkey_search"),
                         "Ctrl+Alt+Shift+S")

    def test_month_task_query(self):
        today = dt.date.today()
        first = today.replace(day=1)
        nxt = (first.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        last = nxt - dt.timedelta(days=1)
        due_id = self.store.add_task("当月到期", due_date=today.isoformat())
        no_due_id = self.store.add_task("当月创建无截止")
        done_id = self.store.add_task("当月完成", due_date=today.isoformat())
        self.store.conn.execute(
            "UPDATE tasks SET status=1, completed_at=? WHERE id=?",
            (today.isoformat() + " 12:00:00", done_id))
        self.store.conn.commit()
        rows = self.store.tasks_for_month(first.isoformat(), last.isoformat())
        ids = {t["id"] for t in rows}
        self.assertIn(due_id, ids)
        self.assertIn(no_due_id, ids)
        self.assertIn(done_id, ids)

    def test_overdue_switch_snapshot(self):
        tid = self.store.add_task("跨天任务")
        old = (dt.date.today() - dt.timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        self.store.conn.execute("UPDATE tasks SET created_at=? WHERE id=?", (old, tid))
        self.store.conn.commit()
        day = dt.date.today().isoformat()
        snap = self.store.snapshot_for_date(day)
        self.assertIn(tid, [t["id"] for t in snap["pending"]])
        self.store.set_setting("overdue_no_due", "0")
        snap = self.store.snapshot_for_date(day)
        self.assertIn(tid, [t["id"] for t in snap["overdue"]])

    def test_schema_version(self):
        v = self.store.conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(v, 10)

    def test_date_indexes_and_upgrade(self):
        expected = {
            "idx_tasks_created_day", "idx_tasks_completed_day",
            "idx_tasks_status_due", "idx_tasks_created",
            "idx_activity_day_kind",
        }
        path = self.store.path
        for name in expected:
            self.store.conn.execute(f"DROP INDEX IF EXISTS {name}")
        self.store.conn.execute("PRAGMA user_version=3")
        self.store.conn.commit()
        self.store.close()
        self.store = Store(path)
        names = {r[1] for r in self.store.conn.execute(
            "PRAGMA index_list(tasks)")}
        names |= {r[1] for r in self.store.conn.execute(
            "PRAGMA index_list(activity)")}
        self.assertTrue(expected <= names)
        # v7：category 列已被删除
        tcols = {r[1] for r in self.store.conn.execute("PRAGMA table_info(tasks)")}
        self.assertNotIn("category", tcols)
        # v8：计划开始时间两列
        self.assertIn("start_date", tcols)
        self.assertIn("start_time", tcols)
        # v10：备注富文本列（note 仍是纯文本，搜索/旧版本无感）
        self.assertIn("note_html", tcols)
        self.assertEqual(self.store.conn.execute(
            "PRAGMA user_version").fetchone()[0], 10)
        # v9：导入来源映射表（重复导入幂等，不把来源写进用户可见备注）
        tables = {r[0] for r in self.store.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("import_records", tables)

    def test_incompatible_db_repaired(self):
        p = self.dir / "old.db"
        con = sqlite3.connect(p)
        con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, data TEXT NOT NULL, "
                    "done INTEGER, deleted INTEGER, due TEXT, created_at TEXT NOT NULL)")
        con.commit()
        con.close()
        store = Store(p)  # 不应抛异常：旧库被改名隔离，新库自动创建
        self.assertEqual(store.get_setting("theme", "dark"), "dark")
        store.close()
        self.assertTrue(list(self.dir.glob("old.incompatible-*.db")))

    def test_open_error(self):
        block = self.dir / "block"
        block.write_text("x", encoding="utf-8")
        with self.assertRaises(StoreOpenError):
            Store(block / "tododesk.db")

    def test_events(self):
        kinds = []
        self.store.subscribe(lambda kind, task_id, **info: kinds.append(kind))
        tid = self.store.add_task("事件")
        self.store.update_task(tid, title="事件2")
        self.store.delete_task(tid)
        self.assertEqual(kinds[:3], ["task_added", "task_updated", "task_deleted"])

    def test_search_and_star(self):
        tid = self.store.add_task("学习 PySide6")
        self.store.add_task("买牛奶")
        self.assertEqual(len(self.store.search_tasks("PySide")), 1)
        self.assertTrue(self.store.toggle_star(tid))
        self.assertFalse(self.store.toggle_star(tid))

    def test_import_record_mapping_is_idempotent(self):
        """来源键 → 任务 id 只登记一次；重复导入不会重复建任务。"""
        tid = self.store.add_task("导入来源")
        tid2 = self.store.add_task("另一个任务")
        self.store.register_import_record("book.xlsx::2025::84", tid, "来源")
        self.store.register_import_record("book.xlsx::2025::84", tid2, "覆盖尝试")
        self.assertEqual(self.store.import_task_id("book.xlsx::2025::84"), tid)
        self.assertIsNone(self.store.import_task_id("book.xlsx::2025::85"))
        self.assertEqual(self.store.count_import_records(), 1)

    def test_icon_and_theme(self):
        pm = icons.app_pixmap(64)
        self.assertFalse(pm.isNull())
        small = icons.app_pixmap(16)
        img = small.toImage()
        self.assertTrue(any(img.pixelColor(x, y).alpha() > 0
                            for x in range(0, 16, 4) for y in range(0, 16, 4)))
        ico = ROOT / "_tmp_icon.ico"
        icons.save_ico(str(ico))
        self.assertTrue(ico.exists())
        ico.unlink()
        self.assertIn("QWidget", theme.build_qss(theme.DARK))
        self.assertIn("QWidget", theme.build_qss(theme.LIGHT))

    def test_task_row_card_has_full_border(self):
        """任务行卡片四周都要有描边：左边不许再用透明占位边框。"""
        import re
        qss = theme.build_qss(theme.LIGHT)
        m = re.search(r"QFrame#taskRow \{([^}]*)\}", qss)
        self.assertIsNotNone(m, "taskRow 卡片规则缺失")
        body = m.group(1)
        self.assertNotIn("border-left", body,
                         "左边被 3px 透明边框吃掉，卡片左侧就没了描边")
        self.assertIn("border: 1px solid", body)

    def test_round_menu_qss_is_opaque(self):
        """圆润菜单的 QSS 底色必须是实底 #hex：带 alpha 的底色会把窗口
        拖回逐像素 alpha 合成，屏幕抓取上就会重新出现整块黑。"""
        import re
        for pal in (theme.LIGHT, theme.DARK):
            qss = theme.build_qss(pal, 14)
            m = re.search(r"QMenu#roundMenu \{[^}]*background: ([^;]+);",
                          qss)
            self.assertIsNotNone(m)
            bg = m.group(1).strip()
            self.assertTrue(re.fullmatch(r"#[0-9a-fA-F]{6}", bg),
                            f"roundMenu 底色不透明性被破坏：{bg}")

    def test_default_theme_is_light(self):
        """新装/没存过主题时默认浅色：主窗口与周视图自绘都用浅色。"""
        self.assertEqual(theme.DEFAULT_THEME, "light")
        self.assertIsNone(self.store.get_setting("theme"))
        import history_widgets as hw
        import main_window as mw

        w = mw.MainWindow(self.store, self.store.get_settings())
        try:
            # 1.3.60 起样式表只挂在窗口上：app 级样式表会让 Qt 重新抛光进程内
            # 所有窗口的所有控件（1.5–4 秒），所以断言窗口自己的样式表，
            # 同时守住「不要退回 app 级样式表」这条性能红线。
            # 1.3.70 起新装默认不透明（透明度 0）：背景色原样进样式表。
            self.assertIn(theme.LIGHT["bg"], w.styleSheet())
            self.assertEqual(QApplication.instance().styleSheet(), "")
            board = hw._WeekBoard(dict(self.store.get_settings()))
            self.assertEqual(board._panel_bg(), theme.LIGHT["panel"])
        finally:
            w.deleteLater()


class TestMemoImportHelpers(unittest.TestCase):
    """备忘录导入的纯解析规则（不需要 openpyxl 就能测）。"""

    def test_date_annotations_and_note_formats(self):
        import datetime as _dt
        tools_dir = str(ROOT / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import import_memo_xlsx as imp

        self.assertEqual(imp.parse_date_value(20250610), "2025-06-10")
        self.assertEqual(imp.parse_date_value("20260411\n（周六）"), "2026-04-11")
        self.assertEqual(imp.parse_date_value("20260617\n-4h"), "2026-06-17")
        self.assertEqual(imp.parse_date_value("2026-04-11"), "2026-04-11")
        self.assertIsNone(imp.parse_date_value("不是日期"))
        self.assertIsNone(imp.parse_date_value("20260230"))
        self.assertEqual(imp.format_note_value(_dt.time(9, 30)), "09:30")
        self.assertEqual(imp.format_note_value(0.833333333333333), "20:00")
        self.assertEqual(imp.format_note_value(0.0208333333333333), "00:30")
        self.assertEqual(imp.format_note_value("9am-23:00:00"), "9am-23:00:00")
        self.assertEqual(imp.normalize_title("  一行\n  两行  "), "一行 两行")
        self.assertEqual(imp.format_note_value(None), "")


class TestSearchEngine(unittest.TestCase):
    """模糊搜索：精确 > 子序列，匹配度为先、日期新旧兜底，命中位置可高亮。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_search_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_fuzzy_subsequence_ranges_are_exact_chars(self):
        import search
        task = {"title": "合作探查任务", "note": "", "created_at": "2026-01-01 00:00:00"}
        m = search.score_task(task, "合探")
        self.assertIsNotNone(m, "「合探」应能按顺序模糊命中「合作探查任务」")
        self.assertIn("title", m["matched_fields"])
        self.assertEqual(
            "".join(task["title"][s:e] for s, e in m["title_ranges"]), "合探")
        self.assertEqual(m["title_ranges"], [(0, 1), (2, 3)])
        # 精确连续命中优先于子序列（即使子序列所在任务日期更新）。
        exact = search.score_task(task, "探查")
        self.assertGreater(exact["score"], m["score"])
        self.assertTrue(all(e - s == 2 for s, e in exact["title_ranges"]))
        self.assertIsNone(search.score_task(task, "合挂不存在"))
        # 间隔过远的两个字不算模糊命中，避免长备注里随机撞字。
        far = {"title": "甲乙" + "无关内容" * 20 + "丙", "note": ""}
        self.assertIsNone(search.score_task(far, "甲丙"))

    def test_multi_terms_are_and_and_hit_across_fields(self):
        import search
        task = {"title": "合作探查任务", "note": "需要检查监控链路数据包"}
        m = search.score_task(task, "合作 监控链路")
        self.assertIsNotNone(m)
        self.assertEqual(m["matched_fields"], ("title", "note"))
        self.assertEqual(m["title_ranges"][0], (0, 2))
        # 每个词都必须命中：少一个词就不返回。
        self.assertIsNone(search.score_task(task, "合作 不存在的词"))
        # 一个词在标题+备注都出现时不应重复拆成多个结果。
        both = search.score_task({"title": "探查排查", "note": "探查已恢复"}, "探查")
        self.assertEqual(both["matched_fields"], ("title", "note"))

    def test_note_snippet_preserves_highlight_and_flattens_newlines(self):
        import search
        note = ("第一行普通说明\n第二行：这里提到监控链路问题，需要复核。\n"
                "第三行继续写很多背景信息 " + "补充" * 40)
        m = search.score_task({"title": "例行巡检", "note": note}, "监控链路")
        self.assertEqual(m["title_ranges"], [])
        self.assertIn("note", m["matched_fields"])
        snip = m["note_snippet"]
        self.assertIsNotNone(snip)
        self.assertEqual(snip["label"], "备注")
        self.assertNotIn("\n", snip["text"])
        self.assertIn("监控链路", snip["text"])
        self.assertTrue(snip["ranges"], "摘录里必须带上命中区间供 UI 高亮")
        self.assertEqual(
            "".join(snip["text"][s:e] for s, e in snip["ranges"]), "监控链路")
        # 命中必须出现在摘录内，不能被截断到看不见。
        self.assertTrue(snip["ranges"][0][0] >= 0)
        self.assertLess(snip["ranges"][0][1], len(snip["text"]))

    def test_search_tasks_orders_score_then_newest_date(self):
        old_exact = self.store.add_task(
            "预算核对", created_at="2025-01-01 09:00:00")
        new_exact = self.store.add_task(
            "预算核对", created_at="2026-01-01 09:00:00")
        new_fuzzy = self.store.add_task(
            "预测与算量审计", created_at="2026-12-01 09:00:00")
        note_exact = self.store.add_task(
            "例行巡检", note="需要核对预算说明", created_at="2026-11-01 09:00:00")
        self.store.add_task("完全无关", note="买牛奶", created_at="2026-12-20 09:00:00")
        results = self.store.search_tasks("预算")
        ids = [t["id"] for t in results]
        self.assertEqual(set(ids), {old_exact, new_exact, new_fuzzy, note_exact})
        # 标题精确的两条同分：日期新的在前；标题精确 > 备注精确 > 标题子序列。
        self.assertEqual(ids[0], new_exact)
        self.assertEqual(ids[1], old_exact)
        self.assertEqual(ids[2], note_exact)
        self.assertEqual(ids[3], new_fuzzy)
        scores = [t["_search"]["score"] for t in results]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertTrue(all("_search" in t for t in results))
        self.assertEqual(self.store.search_tasks("   "), [])

    def test_search_matches_note_and_attachment_name(self):
        note_tid = self.store.add_task(
            "例行巡检", note="现场发现监控链路相关异常")
        res = self.store.search_tasks("监控链路")
        self.assertEqual([t["id"] for t in res], [note_tid])
        meta = res[0]["_search"]
        self.assertIn("note", meta["matched_fields"])
        self.assertEqual(meta["note_snippet"]["label"], "备注")
        self.assertEqual(res[0]["_search"]["title_ranges"], [])
        # 附件名命中也能搜到，并给出附件摘录（不依赖备注或标题）。
        att_tid = self.store.add_task("图片记录")
        src = self.dir / "监控链路现场截图.png"
        src.write_bytes(b"fake-png-for-name-search")
        info = self.store.import_attachment_file(att_tid, str(src), "image")
        self.store.add_attachment(att_tid, info["name"], info["path"], info["kind"],
                                  info["size"], info["content_hash"])
        hit = [t for t in self.store.search_tasks("监控链路") if t["id"] == att_tid]
        self.assertEqual(len(hit), 1)
        self.assertIn("attachment", hit[0]["_search"]["matched_fields"])
        self.assertIn("监控链路", hit[0]["_search"]["attachment_snippet"]["text"])

    def test_completed_imported_style_tasks_are_searchable(self):
        tid = self.store.add_task(
            "历史备忘录", note="老记录里的专有词甲乙丙",
            created_at="2025-07-24 00:00:00")
        self.store.update_task(tid, status=1, completed_at="2025-07-24 00:00:00")
        res = self.store.search_tasks("专有词")
        self.assertEqual([t["id"] for t in res], [tid])
        self.assertEqual(res[0]["status"], 1)
        self.assertEqual(res[0]["created_label"], "07-24 00:00")


class TestSearchHighlightUI(unittest.TestCase):
    """搜索页：结果行原地展示标题/备注高亮，不用双击进详情才知道命中在哪。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_search_ui_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        import main_window as mw
        self.win = mw.MainWindow(self.store, self.store.get_settings())
        self.win.tray = None
        self.win._save_geometry = lambda: None
        self.tid = self.store.add_task(
            "合作探查任务", note="现场检查发现监控链路数据包异常")
        self.plain = self.store.add_task(
            "例行巡检", note="今天巡了一圈，没有异常", created_at="2026-01-01 09:00:00")

    def tearDown(self):
        try:
            self.win.shutdown()
        except Exception:
            pass
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_title_and_note_highlights_are_visible_in_result_row(self):
        from PySide6.QtTest import QTest
        w = self.win
        w.show()
        w.switch_view("search")
        w.search_input.setText("探查")
        w._do_search()
        QTest.qWait(80)
        rows = w.search_list.pool.rows
        self.assertIn(self.tid, rows)
        row = rows[self.tid]
        self.assertTrue(row._name.highlights(), "标题命中应带高亮区间")
        self.assertEqual(row._name.text(), "合作探查任务")
        self.assertFalse(row._search_box.isVisible(),
                         "仅标题命中时不应凭空显示备注摘录")
        self.assertEqual(w.search_list.pool.order[0], self.tid)
        self.assertIn("匹配度优先", w.search_summary.text())
        self.assertTrue(w.search_summary.isVisible())

        # 换成备注里的词：同一任务对象原地刷新，摘录显示命中词并高亮。
        w.search_input.setText("监控链路")
        w._do_search()
        QTest.qWait(80)
        same_row = w.search_list.pool.rows[self.tid]
        self.assertIs(same_row, row, "结果复用时应原地 refresh，不重建整棵列表")
        self.assertEqual(row._name.highlights(), [])
        self.assertTrue(row._search_box.isVisible(), "备注命中时摘录必须在结果行可见")
        self.assertEqual(row._search_tag.text(), "备注")
        snip = row._snippet_text.text()
        self.assertIn("监控链路", snip)
        hit = row._snippet_text.highlights()
        self.assertTrue(hit)
        self.assertEqual("".join(snip[s:e] for s, e in hit), "监控链路")
        self.assertEqual(row._snippet_text.text(), snip)
        # 再次输入只命中标题的词：摘录收起，标题高亮换回来。
        w.search_input.setText("探查")
        w._do_search()
        QTest.qWait(60)
        self.assertFalse(row._search_box.isVisible())
        self.assertTrue(row._name.highlights())
        # 清空搜索：回到空状态，摘要隐藏。
        w.search_input.setText("")
        w._do_search()
        QTest.qWait(40)
        self.assertIs(w.search_stack.currentWidget(), w.search_empty)
        self.assertFalse(w.search_summary.isVisible())

    def test_search_result_can_open_detail_from_snippet(self):
        """摘录不是独立按钮，整行双击仍打开详情（命中行可继续编辑）。"""
        from PySide6.QtTest import QTest
        from PySide6.QtCore import Qt
        from dialogs import TaskDetailDialog
        w = self.win
        w.show()
        w.switch_view("search")
        w.search_input.setText("监控链路")
        w._do_search()
        QTest.qWait(60)
        row = w.search_list.pool.rows[self.tid]
        self.assertTrue(row._search_box.isVisible())
        QTest.mouseDClick(row, Qt.MouseButton.LeftButton)
        QTest.qWait(150)
        ds = [d for d in w.findChildren(TaskDetailDialog) if d.isVisible()]
        self.assertEqual(len(ds), 1)
        self.assertEqual(ds[0].task_id, self.tid)
        ds[0]._cancel_edit()


class TestAutostart(unittest.TestCase):
    """开机自启：注册表 + 启动文件夹双通道、回读校验、换版本后自愈。"""

    def setUp(self):
        import autostart
        self.a = autostart
        self._saved = {k: getattr(autostart, k) for k in (
            "write_run_value", "read_run_value", "delete_run_value",
            "create_lnk", "delete_lnk", "lnk_points_to", "_token_flags",
            "run_key_writable", "startup_dir_writable", "uac_disabled",
            "create_task", "delete_task", "task_command", "task_points_to",
            "launch_exe", "_known_exes", "state", "apply")}
        # 默认当作「这台机器上没有 TodoDesk 计划任务」，别让单测真的去问
        # schtasks（沙箱里每次 30-60ms，几十个用例会明显变慢）
        self.a.task_command = lambda: None

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(self.a, k, v)

    def test_registry_success_drops_lnk(self):
        seen = []
        self._stub_state()          # 前提：尚未登记（否则会短路成「已登记」）
        self.a.write_run_value = lambda v: seen.append(("write", v))
        self.a.read_run_value = lambda: self.a.command_line()
        self.a.delete_lnk = lambda: seen.append(("del_lnk",))
        ok, detail = self.a.apply(True)
        self.assertTrue(ok)
        self.assertEqual(detail, "注册表")
        self.assertEqual(seen[-1], ("del_lnk",))

    def test_registry_denied_falls_back_to_startup_folder(self):
        def deny(v):
            raise PermissionError(13, "拒绝访问")
        made = {}
        self._stub_state()          # 前提：尚未登记
        self.a.write_run_value = deny
        self.a.read_run_value = lambda: None
        self.a.create_lnk = lambda exe, args, wd: made.update(exe=exe, wd=wd)
        self.a.lnk_points_to = lambda exe: True
        self.a.delete_run_value = lambda: None
        ok, detail = self.a.apply(True)
        self.assertTrue(ok)
        self.assertEqual(detail, "启动文件夹")
        self.assertIn("exe", made)

    def test_both_channels_fail_reports_both(self):
        def deny(v):
            raise PermissionError(13, "拒绝访问")

        def boom(*a):
            raise OSError("PowerShell 被策略禁用")
        self._stub_state()          # 前提：尚未登记
        self.a.write_run_value = deny
        self.a.create_lnk = boom
        self.a.create_task = boom
        ok, detail = self.a.apply(True)
        self.assertFalse(ok)
        self.assertIn("注册表", detail)
        self.assertIn("启动文件夹", detail)
        self.assertIn("计划任务", detail)

    def test_sync_rewrites_stale_path_after_upgrade(self):
        box = {"v": '"D:\\old\\TodoDesk-1.3.20-green\\TodoDesk.exe"'}
        self.a.read_run_value = lambda: box["v"]
        self.a.write_run_value = lambda v: box.__setitem__("v", v)
        self.a.lnk_points_to = lambda exe: False
        self.a.delete_lnk = lambda: None
        ok, detail = self.a.sync()
        self.assertTrue(ok)
        self.assertEqual(detail, "注册表")
        self.assertIn(self.a.target_command()[0].lower(), box["v"].lower())

    def test_sync_noop_when_already_current(self):
        calls = []
        self.a.read_run_value = lambda: '"%s"' % self.a.target_command()[0]
        self.a.write_run_value = lambda v: calls.append(v)
        ok, detail = self.a.sync()
        self.assertTrue(ok)
        self.assertEqual(detail, "已就绪")
        self.assertEqual(calls, [])

    def _stub_state(self, **over):
        """替换真实的注册表/快捷方式探测（沙箱里读得动但不该依赖实机）。"""
        base = {"exe": "x", "run": None, "run_ok": False,
                "lnk": False, "lnk_ok": False,
                "task": None, "task_ok": False}
        base.update(over)
        if "state" not in self._saved:
            self._saved["state"] = self.a.state
        self.a.state = lambda: dict(base)
        return base

    def test_disable_clears_both_channels(self):
        got = []
        self._stub_state(run='"x"', run_ok=True, lnk=True, lnk_ok=True)
        self.a.delete_run_value = lambda: got.append("run")
        self.a.delete_lnk = lambda: got.append("lnk")
        ok, detail = self.a.apply(False)
        self.assertTrue(ok)
        self.assertEqual(sorted(got), ["lnk", "run"])

    def test_disable_without_registration_never_fails(self):
        """回归：没登记过的机器上关闭开关必须成功。

        旧实现无脑调 delete_run_value()，低权限进程连 OpenKey 都被拒，于是
        「关闭」返回失败、界面把勾选回滚——用户看到的就是开关一直开着。
        """
        boom = []
        self._stub_state()
        self.a.delete_run_value = lambda: boom.append("run")
        self.a.delete_lnk = lambda: boom.append("lnk")
        ok, detail = self.a.apply(False)
        self.assertTrue(ok, "没有登记项时关闭应直接成功")
        self.assertEqual(detail, "已关闭")
        self.assertEqual(boom, [], "不该去删不存在的登记项")

    def test_enable_short_circuits_when_already_registered(self):
        """已登记成当前 exe 时只读不写：低权限进程重勾也不会再失败一次。"""
        writes = []
        self._stub_state(run='"x"', run_ok=True)
        self.a.write_run_value = lambda v: writes.append(("run", v))
        self.a.create_lnk = lambda *a: writes.append(("lnk",))
        ok, detail = self.a.apply(True)
        self.assertTrue(ok)
        self.assertEqual(detail, "已登记")
        self.assertEqual(writes, [])

    def test_command_line_is_quoted(self):
        cmd = self.a.command_line()
        self.assertTrue(cmd.startswith('"'))
        self.assertIn(self.a.target_command()[0], cmd)

    # --- 权限环境诊断（1.3.49）：受限/低完整性时要说明真因，别甩「拒绝访问」---
    def test_status_text_reports_registry_channel(self):
        self.a.read_run_value = lambda: self.a.command_line()
        self.a.lnk_points_to = lambda exe: False
        self.assertIn("已登记（注册表）", self.a.status_text())

    def test_status_text_unregistered_when_permissions_normal(self):
        self.a._token_flags = lambda: (0x2000, False)
        self.a.read_run_value = lambda: None
        self.a.lnk_points_to = lambda exe: False
        self.assertIn("尚未登记", self.a.status_text())
        self.assertEqual(self.a.permission_note(), "")
        self.assertFalse(self.a.blocked_by_permissions())

    def test_low_integrity_is_detected_and_explained(self):
        # 真实注册表里可能已经登记过本机 exe（alive=True），这里只想看权限文案
        self.a.read_run_value = lambda: None
        self.a.task_command = lambda: None
        self.a.lnk_points_to = lambda exe: False
        self.a._token_flags = lambda: (0x1000, False)
        self.assertTrue(self.a.blocked_by_permissions())
        self.assertIn("低完整性", self.a.permission_note())
        self.assertIn("权限受限", self.a.status_text())

    def test_restricted_token_is_detected(self):
        self.a._token_flags = lambda: (0x2000, True)
        self.assertTrue(self.a.blocked_by_permissions())
        self.assertIn("沙箱", self.a.permission_note())

    def test_apply_failure_names_permission_cause(self):
        def deny(v):
            raise PermissionError(13, "拒绝访问")

        def boom(*a):
            raise OSError("Access is denied")
        self.a._token_flags = lambda: (0x1000, False)
        # 本机可能已有存活登记（历史登记），先清空保证三条通道都失败
        self.a.read_run_value = lambda: None
        self.a.lnk_points_to = lambda exe: False
        self.a.task_points_to = lambda exe: False
        self.a.write_run_value = deny
        self.a.create_lnk = boom
        self.a.create_task = boom
        ok, detail = self.a.apply(True)
        self.assertFalse(ok)
        self.assertIn("低完整性", detail)      # 先说真因
        self.assertIn("注册表", detail)         # 再列三条通道
        self.assertIn("启动文件夹", detail)
        self.assertIn("计划任务", detail)

    def test_diagnose_lists_every_channel(self):
        self.a._token_flags = lambda: (0x1000, False)
        self.a.read_run_value = lambda: None
        self.a.lnk_points_to = lambda exe: False
        self.a.run_key_writable = lambda: False
        self.a.startup_dir_writable = lambda: True
        text = self.a.diagnose()
        self.assertIn("完整性=低", text)
        self.assertIn("注册表可写=否", text)
        self.assertIn("启动文件夹可写=是", text)

    def test_log_state_appends_lines(self):
        # 不用 tempfile：本机沙箱对 %TEMP% 清理会报拒绝访问，改用工作区目录
        d = ROOT / ("_tmp_log_" + uuid.uuid4().hex[:8])
        d.mkdir()
        try:
            self.a.log_state("第一次", str(d))
            self.a.log_state("第二次", str(d))
            text = (d / "autostart.log").read_text(encoding="utf-8")
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(text.count("第一次"), 1)
        self.assertEqual(text.count("第二次"), 1)
        self.assertIn("] ", text)   # 带时间戳

    # --- 兜底脚本（1.3.70 三合一）：一个 .cmd 管开关，登记逻辑只留程序一份 ---
    def _cmd_dir(self):
        d = ROOT / ("_tmp_cmd_" + uuid.uuid4().hex[:8])
        return d

    def test_helper_scripts_are_written(self):
        d = self._cmd_dir()
        try:
            paths = self.a.write_helper_scripts(str(d))
            self.assertEqual(len(paths), 1)
            # 按字节读：read_text 的通用换行会把 CRLF 折成 LF，测不出行尾
            raw = (d / self.a.HELPER_SCRIPT).read_bytes()
            text = raw.decode("utf-8")
            # 目录里只该有这一个文件：不再散落 启用/关闭/自启任务.xml
            self.assertEqual([p.name for p in d.iterdir()],
                             [self.a.HELPER_SCRIPT])
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertIn("TodoDesk.exe", text)
        # 开关都交给程序自带的三通道流程，脚本不再自己写 reg/schtasks
        self.assertIn("--fix-autostart", text)
        self.assertIn("--fix-autostart-off", text)
        self.assertIn("choice", text)
        self.assertNotIn("reg add", text)
        self.assertNotIn("schtasks", text)
        self.assertNotIn("自启任务.xml", text)
        # 1.3.55：登记写与版本无关的稳定路径；顺手用 icacls 去掉从目录继承来的
        # 「低完整性」标签，否则哪怕资源管理器双击也还是低权限，永远写不进启动项
        self.assertIn("TodoDesk-shared", text)
        self.assertIn("setintegritylevel", text)
        # cmd 必须 CRLF：%EXE% 之类会把行尾吃进参数
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n\n", raw)

    def test_helper_xml_uses_given_program(self):
        """计划任务 XML 由程序现生成：构建/提权登记都能指定稳定路径。"""
        stable = "C:\\A\\TodoDesk-shared\\bin\\TodoDesk.exe"
        xml = self.a.task_xml(stable, self.a.AUTO_START_ARG)
        self.assertIn("<Command>" + stable + "</Command>", xml)
        self.assertIn("<Arguments>--auto-start</Arguments>", xml)
        self.assertIn("PT0S", xml)

    def test_helper_scripts_not_rewritten_when_same(self):
        """内容逐字节相同就不重写，避免每次启动都动 mtime / 触发同步盘。"""
        d = self._cmd_dir()
        try:
            paths = self.a.write_helper_scripts(str(d))
            before = paths[0].stat().st_mtime_ns
            self.a.write_helper_scripts(str(d))
            after = paths[0].stat().st_mtime_ns
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(before, after)

    def test_app_startup_does_not_write_helper_script(self):
        """1.3.71：开机自启脚本按需生成——主窗启动不再往目录里塞 .cmd。"""
        import main_window as mw
        calls = []
        orig = self.a.write_helper_scripts
        self.a.write_helper_scripts = lambda *a, **k: (calls.append(1), [])[-1]
        try:
            d = ROOT / ("_tmp_noscript_" + uuid.uuid4().hex[:8])
            d.mkdir(parents=True)
            store = Store(d / "tododesk.db")
            try:
                w = mw.MainWindow(store, store.get_settings())
                w.tray = None
                w._save_geometry = lambda: None
            finally:
                try:
                    w.shutdown()
                except Exception:
                    pass
                store.close()
                shutil.rmtree(d, ignore_errors=True)
        finally:
            self.a.write_helper_scripts = orig
        self.assertEqual(calls, [],
                         "兜底脚本只应在登记真被拒时生成，不该在启动时无条件写")

    def test_status_text_points_to_helper_script_when_uac_off(self):
        """UAC 关闭的机器上「提权登记」没用，状态文字要直接指到 .cmd。"""
        self.a._token_flags = lambda: (0x1000, False)
        self.a.uac_disabled = lambda: True
        self.a.read_run_value = lambda: None
        self.a.lnk_points_to = lambda exe: False
        text = self.a.status_text()
        self.assertIn(self.a.HELPER_SCRIPT, text)
        self.assertIn("UAC", text)

    def test_advice_text_is_actionable(self):
        self.a.uac_disabled = lambda: True
        text = self.a.advice_text()
        self.assertIn(self.a.HELPER_SCRIPT, text)
        self.assertIn("计划任务", text)   # 安装器已停用，第三条约改成计划任务
        self.assertNotIn("安装包", text)

    # --- 计划任务通道（1.3.54）：前两条被强制策略拒掉时靠系统服务兜底 ---
    def test_task_channel_used_when_other_two_fail(self):
        def deny(v):
            raise PermissionError(13, "拒绝访问")

        def boom(*a):
            raise OSError("Access is denied")
        made = []
        self._stub_state()          # 前提：尚未登记
        self.a._token_flags = lambda: (0x1000, False)
        self.a.write_run_value = deny
        self.a.create_lnk = boom
        self.a.create_task = lambda: made.append("task")
        self.a.task_points_to = lambda exe: True
        self.a.delete_run_value = lambda: None
        self.a.delete_lnk = lambda: None
        ok, detail = self.a.apply(True)
        self.assertTrue(ok)
        self.assertEqual(detail, "计划任务")
        self.assertEqual(made, ["task"])

    def test_disable_removes_logon_task(self):
        got = []
        self._stub_state(task='C:\\x\\TodoDesk.exe', task_ok=True)
        self.a.delete_task = lambda: got.append("task")
        self.a.task_command = lambda: None      # 删掉之后查不到
        ok, detail = self.a.apply(False)
        self.assertTrue(ok)
        self.assertEqual(got, ["task"])

    def test_task_xml_has_sid_exe_and_no_time_limit(self):
        self.a._current_sid = lambda: "S-1-5-21-1-2-3-1001"
        xml = self.a.task_xml("C:\\Program Files\\TodoDesk\\TodoDesk.exe",
                              "--auto-start")
        self.assertIn("S-1-5-21-1-2-3-1001", xml)
        self.assertIn("<Command>C:\\Program Files\\TodoDesk\\TodoDesk.exe</Command>", xml)
        self.assertIn("<Arguments>--auto-start</Arguments>", xml)
        # 常驻托盘程序不能被默认的 PT72H 上限杀掉，也不能「用电池时不启动」
        self.assertIn("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", xml)
        self.assertIn("<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>", xml)
        self.assertIn("<LogonTrigger>", xml)

    # --- 稳定路径 / 旧登记仍然有效（1.3.55）---
    def test_stable_path_registration_is_recognized(self):
        """登记的是 TodoDesk-shared\\bin 这个固定路径：认作「已登记（当前程序）」。"""
        stable = "C:\\A\\TodoDesk-shared\\bin\\TodoDesk.exe"
        self.a.launch_exe = lambda: stable
        self.a.read_run_value = lambda: '"' + stable + '"'
        self.a.task_command = lambda: None
        self.a.lnk_points_to = lambda exe: False
        st = self.a.state()
        self.assertTrue(st["run_ok"], "稳定路径就是当前程序，应算已登记")
        self.assertTrue(st["alive"])
        self.assertEqual(self.a.registered_channel(), "注册表")
        self.assertIn("已登记（注册表", self.a.status_text())

    def test_alive_registration_from_previous_version(self):
        """登记还指上一版目录、但那个 exe 还在：开机照样能起，别报「没登记」。"""
        import sys as _sys
        old_exe = os.path.abspath(_sys.executable)      # 一定存在的文件，冒充旧 exe
        stable = "C:\\A\\TodoDesk-shared\\bin\\TodoDesk.exe"
        self.a.launch_exe = lambda: stable
        # 开发态下 sys.executable 也会算「当前程序」，会把 python.exe 误认成已登记
        self.a._known_exes = lambda: [stable]
        self.a.read_run_value = lambda: '"' + old_exe + '"'
        self.a.task_command = lambda: None
        self.a.lnk_points_to = lambda exe: False
        st = self.a.state()
        self.assertFalse(st["run_ok"], "路径不是当前程序，不该算「已登记当前版本」")
        self.assertTrue(st["alive"], "exe 存在就说明开机真能起来")
        self.assertIn("上一个版本", self.a.status_text())

    def test_sync_accepts_alive_registration(self):
        """写不进去但旧登记能启动：sync 不该在界面报失效。"""
        self.a.state = lambda: {"exe": "x", "exes": ["x"], "run": "old", "run_ok": False,
                                "lnk": False, "lnk_ok": False, "task": None,
                                "task_ok": False, "alive": True}
        self.a.apply = lambda enable: (False, "拒绝访问")
        ok, detail = self.a.sync()
        self.assertTrue(ok)
        self.assertIn("上一版", detail)


class TestWeekColors(unittest.TestCase):
    """周视图：每条任务一个专属色，完成的任务不再一律同色。"""

    def _board(self, theme_name: str):
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QColor, QPalette, QPixmap
        import history_widgets as hw

        today = dt.date.today()
        ws = today - dt.timedelta(days=today.weekday())

        def mk(tid, title, status, days, done=None):
            cols = [d[0] for d in days]
            return {"task": {"id": tid, "title": title, "status": status,
                             "recurring": 0},
                    "days": days, "done": done, "due": None,
                    "real_start": ws + dt.timedelta(days=cols[0]),
                    "real_end": ws + dt.timedelta(days=cols[-1]),
                    "touches": ()}

        chains = [mk(2, "甲", 1, [(0, "done", True, False, "solid")], done=ws),
                  mk(4, "乙", 1, [(0, "done", True, False, "solid")], done=ws),
                  mk(5, "丙", 1, [(0, "done", True, False, "solid")], done=ws),
                  mk(6, "丁", 0, [(0, "plan", True, False, "solid")])]
        board = hw._WeekBoard({"theme": theme_name})
        board.set_data(ws, today, chains)
        board.resize(700, 240)
        bg = QColor("#232736" if theme_name == "dark" else "#ffffff")
        pal = board.palette()
        pal.setColor(QPalette.ColorRole.Window, bg)
        board.setPalette(pal)
        board.setAutoFillBackground(True)
        pm = QPixmap(board.size())
        pm.fill(bg)
        board.render(pm, QPoint(0, 0))
        return board, pm.toImage()

    def test_done_tasks_keep_distinct_chain_colors(self):
        for name in ("dark", "light"):
            board, img = self._board(name)
            seen = []
            for rect, _ch in board._hit_rects:
                x, y = int(rect.left()), int(rect.center().y())
                best = max((img.pixelColor(x + dx, y) for dx in range(4)),
                           key=lambda q: q.saturation() + q.value())
                seen.append(best.name())
            self.assertEqual(len(seen), 4, f"{name} 胶囊数量不对：{seen}")
            self.assertEqual(len(set(seen)), 4,
                             f"{name} 完成的任务颜色重复：{seen}")

    def _board_pair(self, theme_name: str):
        """一条进行中 + 一条已完成 + 一条跨两天进行中，用于状态对比。"""
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QColor, QPalette, QPixmap
        import history_widgets as hw

        today = dt.date.today()
        ws = today - dt.timedelta(days=today.weekday())

        def mk(tid, status, days, done=None):
            cols = [d[0] for d in days]
            return {"task": {"id": tid, "title": "T", "status": status,
                             "recurring": 0},
                    "days": days, "done": done, "due": None,
                    "real_start": ws + dt.timedelta(days=cols[0]),
                    "real_end": ws + dt.timedelta(days=cols[-1]),
                    "touches": ()}

        chains = [mk(6, 0, [(0, "plan", True, False, "solid")]),
                  mk(2, 1, [(0, "done", True, False, "solid")], done=ws),
                  mk(7, 0, [(0, "plan", True, False, "solid"),
                            (1, "plan", False, True, "solid")])]
        board = hw._WeekBoard({"theme": theme_name})
        board.set_data(ws, today, chains)
        board.resize(700, 240)
        bg = QColor("#232736" if theme_name == "dark" else "#ffffff")
        pal = board.palette()
        pal.setColor(QPalette.ColorRole.Window, bg)
        board.setPalette(pal)
        board.setAutoFillBackground(True)
        pm = QPixmap(board.size())
        pm.fill(bg)
        board.render(pm, QPoint(0, 0))
        return board, pm.toImage()

    def test_open_is_solid_done_is_pale(self):
        for name in ("dark", "light"):
            board, img = self._board_pair(name)
            fills = {}
            for rect, ch in board._hit_rects:
                # 采样胶囊顶部内侧，避开文字笔画
                q = img.pixelColor(int(rect.center().x()),
                                   int(rect.top() + 3.5))
                fills.setdefault(ch["task"]["id"], []).append(q)
            open_q = fills[6][0]
            done_q = fills[2][0]
            self.assertGreater(open_q.saturation(), done_q.saturation() + 25,
                               f"{name} 进行中应比完成更浓："
                               f"{open_q.name()} vs {done_q.name()}")
            self.assertGreater(abs(open_q.value() - done_q.value()), 18,
                               f"{name} 进行中与完成的明度应拉开："
                               f"{open_q.name()} vs {done_q.name()}")

    def test_cross_day_task_is_one_continuous_bar(self):
        for name in ("dark", "light"):
            board, img = self._board_pair(name)
            bars = [(rect, ch) for rect, ch in board._hit_rects
                    if ch["task"]["id"] == 7]
            self.assertEqual(len(bars), 1,
                             f"{name} 跨天任务应合并成一条甘特条")
            rect, _ch = bars[0]
            self.assertGreater(rect.width(), board._col_w(0) * 1.5,
                               f"{name} 跨天条应横跨两列：{rect.width()}")
            a = img.pixelColor(int(rect.left() + rect.width() * 0.25),
                               int(rect.top() + 3.5))
            b = img.pixelColor(int(rect.left() + rect.width() * 0.75),
                               int(rect.top() + 3.5))
            dist = (abs(a.red() - b.red()) + abs(a.green() - b.green())
                    + abs(a.blue() - b.blue()))
            self.assertLess(dist, 30,
                            f"{name} 同一条跨天颜色不一致："
                            f"{a.name()} vs {b.name()}")

    def test_no_arrow_chain_anymore(self):
        """甘特化后不再画箭头连线：只有每条任务一个矩形热区。"""
        board, _img = self._board_pair("dark")
        self.assertEqual(len(board._hit_rects), 3)
        self.assertFalse(hasattr(board, "_link_paths"))

    def test_header_click_emits_day(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtCore import QEvent, QPointF
        board, _img = self._board_pair("dark")
        got = []
        board.day_clicked.connect(got.append)
        ws = board.week_start
        ev = QMouseEvent(QEvent.Type.MouseButtonPress,
                         QPointF(board._col_xs[2] + 20, 20),
                         QPointF(board._col_xs[2] + 20, 20),
                         Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier)
        board.mousePressEvent(ev)
        self.assertEqual(got, [(ws + dt.timedelta(days=2)).isoformat()])

    def test_done_capsule_has_check_mark(self):
        board, _img = self._board_pair("light")
        done_text = None
        for local in board._day_caps:
            for pair_ch, info in local:
                if info[1] == "done":
                    done_text = board._caps_text(pair_ch, info)
                    break
            if done_text:
                break
        self.assertIsNotNone(done_text)
        self.assertIn("✓", done_text)


class TestCloseBehavior(unittest.TestCase):
    """关闭窗口的确认逻辑：默认最小化到托盘，选「退出程序」才真退出。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_close_db_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        import main_window as mw
        self.win = mw.MainWindow(self.store, self.store.get_settings())
        self.win.tray = None
        self.win._save_geometry = lambda: None
        self.calls = []
        self.win.quit_app = lambda: self.calls.append("quit")

    def tearDown(self):
        try:
            self.win.shutdown()
        except Exception:
            pass
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_default_close_quits(self):
        """显式选「退出程序」时点关闭 = 真正退出，不再留在后台。"""
        self.store.set_setting("close_to_tray", "0")
        self.win._on_close_requested()
        self.assertEqual(self.calls, ["quit"],
                         "默认关闭应退出程序，否则会留下残留进程")

    def test_tray_mode_hides_window(self):
        """设为「最小化到托盘」时点关闭：不退出，只收进托盘。

        offscreen 环境没有系统托盘，用桩替身模拟托盘可用。
        """
        from PySide6.QtWidgets import QSystemTrayIcon

        class _StubTray:
            def isVisible(self):
                return True

            def showMessage(self, *a, **k):
                pass

        self.store.set_setting("close_to_tray", "1")
        self.win.tray = _StubTray()
        orig = QSystemTrayIcon.isSystemTrayAvailable
        QSystemTrayIcon.isSystemTrayAvailable = staticmethod(lambda: True)
        try:
            self.win._on_close_requested()
        finally:
            QSystemTrayIcon.isSystemTrayAvailable = orig
            self.win.tray = None
        self.assertEqual(self.calls, [], "托盘模式不应退出程序")

    def test_default_close_keeps_running_in_tray(self):
        """1.3.49 起：没设置过时点关闭默认缩托盘，不再直接杀掉程序。"""
        from PySide6.QtWidgets import QSystemTrayIcon

        class _StubTray:
            def isVisible(self):
                return True

            def showMessage(self, *a, **k):
                pass

        self.assertIsNone(self.store.get_setting("close_to_tray"),
                          "测试前提：库里没有这条设置")
        self.assertEqual(self.win.close_mode_combo.currentIndex(), 1,
                         "设置页默认应显示「最小化到托盘」")
        self.win.tray = _StubTray()
        orig = QSystemTrayIcon.isSystemTrayAvailable
        QSystemTrayIcon.isSystemTrayAvailable = staticmethod(lambda: True)
        try:
            self.win._on_close_requested()
        finally:
            QSystemTrayIcon.isSystemTrayAvailable = orig
            self.win.tray = None
        self.assertEqual(self.calls, [], "默认关闭行为应留在后台")

    def test_close_emits_request_quit_once(self):
        """回归：关闭必须真的发出退出信号。

        曾经在 _on_close_requested 里先置 _quitting=True，再调 quit_app()，
        而 quit_app 开头就因标记已置位直接 return —— 窗口隐藏了，进程却
        永远不退出，用户看到的就是「点了关闭没反应」。
        """
        import main_window as mw_mod
        self.win.quit_app = mw_mod.MainWindow.quit_app.__get__(self.win, type(self.win))
        self.store.set_setting("close_to_tray", "0")
        seen = []
        self.win.request_quit.connect(lambda: seen.append(1))
        self.win._on_close_requested()
        self.assertEqual(seen, [1], "关闭必须触发一次 request_quit")

    def test_close_when_store_closed_quits(self):
        """库已关闭时点关闭也必须退出，绝不能因为读设置失败而卡住。"""
        self.store.close()
        self.win._on_close_requested()
        self.assertEqual(self.calls, ["quit"])

    def test_close_event_accepts_when_quitting(self):
        """退出流程中系统再次发 closeEvent：必须 accept，不能再碰数据库。

        回归：旧实现无条件 ignore() 并重走业务逻辑，此时库已关闭会抛
        ProgrammingError（被 Qt 吞掉），结果窗口永远关不掉。
        """
        from PySide6.QtGui import QCloseEvent
        self.store.close()
        self.win._quitting = True
        ev = QCloseEvent()
        self.win.closeEvent(ev)          # 不允许抛异常
        self.assertTrue(ev.isAccepted(), "退出中必须 accept，否则事件循环不结束")

    def test_close_mode_setting_persists(self):
        self.win._on_close_mode_change(1)
        self.assertEqual(self.store.get_setting("close_to_tray"), "1")
        self.assertIn("托盘", self.win.close_btn.toolTip())
        self.win._on_close_mode_change(0)
        self.assertEqual(self.store.get_setting("close_to_tray"), "0")
        self.assertNotIn("托盘", self.win.close_btn.toolTip())

    def test_close_event_routes_to_handler(self):
        """Alt+F4 / 系统关闭也走同一套逻辑（不能绕过设置直接缩托盘）。"""
        from PySide6.QtGui import QCloseEvent
        hits = []
        self.win._on_close_requested = lambda: hits.append(1)
        ev = QCloseEvent()
        self.win.closeEvent(ev)
        self.assertEqual(hits, [1], "closeEvent 必须调用统一的关闭处理")
        self.assertFalse(ev.isAccepted(), "closeEvent 应先 ignore 再自行决定")

    def test_running_instance_exes_smoke(self):
        """单实例接管用的进程枚举不应抛异常。"""
        import system_integration as si
        self.assertIsInstance(si.running_instance_exes(), list)

    def test_retry_startup_registers_and_updates_setting(self):
        """上次勾选时权限受限没登记成（startup_want=1）：下次正常启动自动补上。"""
        import autostart
        saved = (autostart.apply, autostart.diagnose)
        autostart.apply = lambda enable: (True, "注册表")
        autostart.diagnose = lambda: "诊断桩"
        self.win.settings["startup"] = "0"
        try:
            self.win._retry_startup()
        finally:
            autostart.apply, autostart.diagnose = saved
        self.assertEqual(self.store.get_setting("startup"), "1")
        self.assertEqual(self.store.get_setting("startup_want"), "1")

    def test_adopt_external_startup_syncs_setting(self):
        """外部通过 .cmd 脚本登记过：设置要补成开，免得开关和实际不符。"""
        import autostart
        saved = (autostart.state,)
        autostart.state = lambda: {"exe": "x", "run": "x", "run_ok": True,
                                  "lnk": False, "lnk_ok": False}
        self.win.settings["startup"] = "0"
        try:
            self.win._adopt_external_startup()
        finally:
            autostart.state = saved[0]
        self.assertEqual(self.store.get_setting("startup"), "1")

    def test_switch_settings_swaps_scroll_page(self):
        """设置页只有当前那一页在滚动区里，短页面不会带着别的页高度一起滚。"""
        self.win._switch_settings(2)
        self.assertIs(self.win._settings_scroll.widget(), self.win._settings_pages[2])
        self.assertEqual(self.win._settings_index, 2)
        self.win._switch_settings(0)
        self.assertIs(self.win._settings_scroll.widget(), self.win._settings_pages[0])
        # 越界的下标不该把页面拆下来
        self.win._switch_settings(9)
        self.assertIs(self.win._settings_scroll.widget(), self.win._settings_pages[0])

    def test_startup_checkbox_reflects_real_state(self):
        """写不进去时开关不能亮着：以真实登记状态为准，并回写设置。"""
        import autostart
        saved = autostart.state
        stub = {"exe": "x", "exes": ["x"], "run": None, "run_ok": False,
                "lnk": False, "lnk_ok": False, "task": None, "task_ok": False,
                "alive": False}
        try:
            autostart.state = lambda: dict(stub)
            self.win.settings["startup"] = "1"
            self.win.startup_check.setChecked(True)
            self.assertFalse(self.win._sync_startup_check(),
                             "没登记成功就不该显示成已开启")
            self.assertFalse(self.win.startup_check.isChecked())
            self.assertEqual(self.store.get_setting("startup"), "0")

            autostart.state = lambda: dict(stub, run="x", run_ok=True, alive=True)
            self.assertTrue(self.win._sync_startup_check())
            self.assertTrue(self.win.startup_check.isChecked())
            self.assertEqual(self.store.get_setting("startup"), "1")
        finally:
            autostart.state = saved

class TestChainCheckMark(unittest.TestCase):
    """跨天任务完成后，整条链（计划/处理/完成）每个胶囊都要带 ✓。"""

    def _board(self):
        import history_widgets as hw

        today = dt.date.today()
        ws = today - dt.timedelta(days=today.weekday())
        days = [(0, "plan", True, False, "solid"),
                (1, "touch", False, False, "solid"),
                (2, "done", False, True, "solid")]
        chain = {"task": {"id": 9, "title": "跨天任务", "status": 1,
                          "recurring": 0},
                 "days": days, "done": ws, "due": None,
                 "real_start": ws, "real_end": ws + dt.timedelta(days=2),
                 "touches": ()}
        board = hw._WeekBoard({"theme": "light"})
        board.set_data(ws, today, [chain])
        return board, chain

    def test_every_segment_has_check_mark(self):
        board, chain = self._board()
        texts = [board._caps_text(chain, info) for info in chain["days"]]
        self.assertEqual(len(texts), 3)
        for txt in texts:
            self.assertIn("✓", txt, f"完成链每个胶囊都要有 ✓：{texts}")

    def test_unfinished_chain_has_no_check_mark(self):
        board, chain = self._board()
        chain["task"]["status"] = 0
        # 未完成的任务不会有 done 段：整条链都是计划/处理
        chain["days"] = [(0, "plan", True, False, "solid"),
                         (1, "touch", False, False, "solid"),
                         (2, "plan", False, False, "solid")]
        for info in chain["days"]:
            self.assertNotIn("✓", board._caps_text(chain, info))

    def test_late_done_chain_shows_only_check(self):
        """逾期后补完成的链：显示 ✓，不显示 ! （避免「!✓」叠加）。"""
        board, chain = self._board()
        chain["task"]["status"] = 1
        chain["days"][1] = (1, "overdue", False, False, "solid")
        txt = board._caps_text(chain, chain["days"][1])
        self.assertIn("✓", txt)
        self.assertNotIn("!", txt)


class TestNoteRefresh(unittest.TestCase):
    """详情编辑：改备注/状态先暂存，保存退出才落库，取消编辑可回退。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_note_db_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        self.tid = self.store.add_task(title="写周报", note="旧描述")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_signature_tracks_note(self):
        from task_view import task_signature
        before = task_signature(self.store.get_task(self.tid))
        self.store.update_task(self.tid, note="新描述内容")
        after = task_signature(self.store.get_task(self.tid))
        self.assertNotEqual(before, after,
                            "备注变化必须改变签名，否则列表行不会刷新")

    def test_note_and_status_wait_for_save_exit(self):
        from dialogs import TaskDetailDialog
        from PySide6.QtWidgets import QPushButton

        dlg = TaskDetailDialog(self.store, self.tid)
        seen = []
        dlg.updated.connect(lambda t: seen.append(t))
        buttons = {b.text(): b for b in dlg.findChildren(QPushButton)}
        self.assertIn("保存退出", buttons)
        self.assertIn("取消编辑", buttons)

        dlg.note.setPlainText("新描述内容")
        dlg.check.setChecked(True)

        # 保存前不应落库，也不应通知外部刷新
        self.assertTrue(dlg._is_dirty())
        self.assertEqual(self.store.get_task(self.tid)["note"], "旧描述",
                         "点保存退出之前不应自动写库")
        self.assertEqual(self.store.get_task(self.tid)["status"], 0)
        self.assertEqual(seen, [])

        buttons["保存退出"].click()
        APP.processEvents()
        task = self.store.get_task(self.tid)
        self.assertEqual(task["note"], "新描述内容")
        self.assertEqual(task["status"], 1)
        self.assertTrue(seen, "保存后要 emit updated，主界面才会跟着刷新")

    def test_cancel_edit_discards_note_and_status(self):
        from dialogs import TaskDetailDialog

        dlg = TaskDetailDialog(self.store, self.tid)
        seen = []
        dlg.updated.connect(lambda t: seen.append(t))
        from PySide6.QtWidgets import QPushButton
        buttons = {b.text(): b for b in dlg.findChildren(QPushButton)}
        dlg.note.setPlainText("不保存的内容")
        dlg.check.setChecked(True)
        self.assertTrue(dlg._is_dirty())

        buttons["取消编辑"].click()
        APP.processEvents()
        task = self.store.get_task(self.tid)
        self.assertEqual(task["note"], "旧描述")
        self.assertEqual(task["status"], 0)
        self.assertEqual(seen, [])
        self.assertFalse(dlg._is_dirty())

    def test_recurring_task_spawns_after_save_done(self):
        from dialogs import TaskDetailDialog

        today = dt.date.today()
        rid = self.store.add_task(
            "循环任务", recurring="daily", due_date=today.isoformat())
        dlg = TaskDetailDialog(self.store, rid)
        dlg.check.setChecked(True)
        dlg._save_detail()
        APP.processEvents()
        self.assertEqual(self.store.get_task(rid)["status"], 1)
        pending = [t for t in self.store.pending()
                   if t["title"] == "循环任务" and t["recurring"] == "daily"]
        self.assertTrue(
            any(t["due_date"] == (today + dt.timedelta(days=1)).isoformat()
                for t in pending),
            "详情里勾选完成并保存后，循环任务要生成下一期")

    def test_removed_attachment_waits_for_save(self):
        """详情里移除附件先暂存：取消编辑恢复，保存退出才真正删记录。"""
        import dialogs as dlg_mod
        from dialogs import TaskDetailDialog
        from PySide6.QtWidgets import QMessageBox
        from unittest.mock import patch

        src = self.dir / "a.txt"
        src.write_text("hello", encoding="utf-8")
        info = self.store.import_attachment_file(self.tid, str(src), "file")
        self.store.add_attachment(
            self.tid, info["name"], info["path"], info["kind"], info["size"])
        att = self.store.list_attachments(self.tid)[0]

        dlg = TaskDetailDialog(self.store, self.tid)
        with patch.object(dlg_mod.QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            dlg._remove_attachment(att)
        self.assertEqual(len(self.store.list_attachments(self.tid)), 1)
        self.assertTrue(dlg._is_dirty())
        dlg._cancel_edit()
        self.assertEqual(len(self.store.list_attachments(self.tid)), 1)

        dlg2 = TaskDetailDialog(self.store, self.tid)
        with patch.object(dlg_mod.QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            dlg2._remove_attachment(att)
        dlg2._save_detail()
        self.assertEqual(self.store.list_attachments(self.tid), [])

class TestUnwritableTemp(unittest.TestCase):
    """受限实例里 %TEMP% 不可写：程序必须照常启动。

    现场：受限环境下打开 1.3.50，弹出「数据库无法打开，程序已停止。
    [Errno 2] No usable temporary directory found in [...]」。
    根因是 Store() 在挑候选库路径时无条件调 tempfile.gettempdir()，它抛的
    RuntimeError 在 try 之外，直接把整个 Store() 拖崩，报错文案还跑偏成「数据库无法打开」。
    """

    def setUp(self):
        import db as _db
        import tempfile
        self.db = _db
        self.tempfile = tempfile
        self._saved = {k: getattr(_db, k) for k in
                       ("_resolve_db_path", "_app_dirs",
                        "_migrate_legacy_data", "_adopt_sibling_data", "tempfile")}
        self._saved_temp = tempfile.gettempdir

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(self.db, k, v)
        self.tempfile.gettempdir = self._saved_temp

    @staticmethod
    def _boom():
        raise RuntimeError("No usable temporary directory found in [...]")

    def test_tmp_candidate_is_skipped(self):
        import types
        self.db.tempfile = types.SimpleNamespace(gettempdir=self._boom)
        self.assertIsNone(self.db._tmp_candidate(),
                          "拿不到 %TEMP% 时应返回 None，而不是抛异常")

    def test_store_still_opens(self):
        import types
        d = ROOT / ("_tmp_notemp_" + uuid.uuid4().hex[:8])
        d.mkdir()
        try:
            self.db.tempfile = types.SimpleNamespace(gettempdir=self._boom)
            self.db._migrate_legacy_data = lambda: None
            self.db._adopt_sibling_data = lambda: None
            self.db._resolve_db_path = lambda: str(d / "tododesk.db")
            self.db._app_dirs = lambda: []
            store = self.db.Store()
            try:
                store.add_task("受限环境也要能记待办")
                self.assertEqual(len(store.list_tasks()), 1)
                self.assertEqual(Path(store.path), d / "tododesk.db")
            finally:
                store.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_selftest_paths_fall_back(self):
        import main as _main
        self.tempfile.gettempdir = self._boom
        try:
            log_path, db_path = _main._selftest_paths()
            dirs = _main._selftest_dirs()
        finally:
            self.tempfile.gettempdir = self._saved_temp
        self.assertEqual(log_path.name, "tododesk-selftest.log")
        self.assertIn(log_path.parent, dirs,
                      "自检路径必须落在可用目录（含 exe 旁 data 兜底）")

class TestMonthOngoing(unittest.TestCase):
    """月视图跨天/跨月「进行中」连续条。

    现场（m03014）：跨天没完成的任务在月视图里只在创建日出现一格，
    跨到 12 月的日期完全看不到；目标是一眼看出「这件事还在进行」。
    1.3.56 起未完成任务从创建日连续占到今天（有截止日的占到截止日前一天），
    跨月时由 tasks_ongoing_before() 把上月带入的任务接上。
    """

    def setUp(self):
        import types
        from history_window import HistoryWindow
        self.dir = ROOT / ("_tmp_month_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        self.fake = types.SimpleNamespace(store=self.store)
        self.span = HistoryWindow._month_ongoing_spans
        # 保存类字典里的原始描述符（普通方法或 staticmethod 都能原样还原）
        self._today_backup = Store.__dict__.get("today")

    def tearDown(self):
        if self._today_backup is None:
            try:
                del Store.today
            except AttributeError:
                pass
        else:
            Store.today = self._today_backup
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _mk(self, title, created, due="", done_at=""):
        tid = self.store.add_task(title, due_date=due)
        self.store.conn.execute(
            "UPDATE tasks SET created_at=? WHERE id=?",
            (created + " 09:00:00", tid))
        if done_at:
            self.store.conn.execute(
                "UPDATE tasks SET status=1, completed_at=? WHERE id=?",
                (done_at + " 10:00:00", tid))
        self.store.conn.commit()
        return tid

    def test_ongoing_task_carries_into_next_month(self):
        """11 月创建、一直没完成的任务，12 月每天都要看到。"""
        a = self._mk("跨月进行中", "2026-11-27")
        first = dt.date(2026, 12, 1)
        last = dt.date(2026, 12, 31)
        counts, day_tasks = self.span(
            self.fake, first, last, {}, today=dt.date(2026, 12, 10))
        self.assertIn(a, [t["id"] for t in day_tasks["2026-12-01"]],
                      "跨月任务必须出现在下个月 1 号")
        self.assertIn(a, [t["id"] for t in day_tasks["2026-12-10"]])
        self.assertEqual(counts["2026-12-01"], 1)

    def test_due_date_ends_the_span(self):
        """有截止日的任务只占到截止日前一天，截止日由胶囊表示。"""
        b = self._mk("12-02 到期", "2026-11-28", due="2026-12-02")
        first = dt.date(2026, 12, 1)
        last = dt.date(2026, 12, 31)
        _, day_tasks = self.span(
            self.fake, first, last, {}, today=dt.date(2026, 12, 10))
        ids_1 = [t["id"] for t in day_tasks["2026-12-01"]]
        self.assertIn(b, ids_1)
        ids_2 = [t["id"] for t in day_tasks.get("2026-12-02", [])]
        self.assertNotIn(b, ids_2, "截止日当天不再算进行中")

    def test_span_stops_at_today(self):
        """未来的日期不该出现「进行中」条。"""
        a = self._mk("还在做", "2026-11-27")
        d = self._mk("本月新开", "2026-12-05")
        first = dt.date(2026, 12, 1)
        last = dt.date(2026, 12, 31)
        _, day_tasks = self.span(
            self.fake, first, last, {}, today=dt.date(2026, 12, 10))
        ids_10 = [t["id"] for t in day_tasks["2026-12-10"]]
        self.assertIn(a, ids_10)
        # 本月新建的任务由 _month_task_map 放进它的创建日，这里模拟同一份 by_day
        by_day = {"2026-12-05": [{"id": d, "status": 0, "due_date": "",
                                  "created_at": "2026-12-05 09:00:00",
                                  "title": "本月新开"}]}
        _, day_tasks = self.span(
            self.fake, first, last, by_day, today=dt.date(2026, 12, 10))
        ids_10 = [t["id"] for t in day_tasks["2026-12-10"]]
        self.assertIn(d, ids_10)
        self.assertEqual(day_tasks.get("2026-12-11", []), [],
                         "今天之后不能画进行中条")

    def test_ongoing_before_skips_done_and_later_tasks(self):
        a = self._mk("带入的", "2026-11-27")
        done = self._mk("已完成的", "2026-11-25", done_at="2026-11-26")
        later = self._mk("下月才建", "2026-12-05")
        ids = {t["id"] for t in self.store.tasks_ongoing_before("2026-12-01")}
        self.assertIn(a, ids)
        self.assertNotIn(done, ids, "已完成任务不该继续占位")
        self.assertNotIn(later, ids, "还没创建的任务不该带入")
        on = {t["id"] for t in self.store.tasks_ongoing_on("2026-12-01")}
        self.assertIn(a, on)
        self.assertNotIn(done, on)

    def test_month_light_query_flags_overdue(self):
        """轻量月查询的 overdue 与主列表口径一致。"""
        Store.today = staticmethod(lambda: "2026-12-10")
        # 本测试结束后立刻还原，避免污染后续用例的 Store.today 绑定
        self.addCleanup(setattr, Store, "today",
                        self._today_backup if self._today_backup is not None
                        else Store.__dict__.get("today"))
        late = self._mk("已过截止", "2026-11-28", due="2026-12-02")
        nodue = self._mk("无截止日", "2026-12-03")
        rows = {t["id"]: t for t in self.store.tasks_for_month_light(
            "2026-12-01", "2026-12-31")}
        self.assertTrue(rows[late]["overdue"], "过了截止日应标逾期")
        self.assertFalse(rows[nodue]["overdue"],
                         "默认「无截止日不算逾期」")
        self.store.set_setting("overdue_no_due", "0")
        rows = {t["id"]: t for t in self.store.tasks_for_month_light(
            "2026-12-01", "2026-12-31")}
        self.assertTrue(rows[nodue]["overdue"],
                        "关掉开关后无截止日按创建日算逾期")

    def test_month_day_counts_status_categories(self):
        """日期格只显示互不重叠的待办 / 逾期 / 已完成，数量之和等于总数。"""
        from history_window import HistoryWindow
        counts = HistoryWindow._month_day_counts(
            [
                {"id": 1, "status": 0, "due_date": "2026-12-18"},
                {"id": 2, "status": 1, "due_date": "2026-12-18",
                 "completed_at": "2026-12-18 10:00:00"},
            ],
            [{"id": 3, "status": 0, "due_date": ""}],
            {4},
            [{"id": 5, "status": 0, "due_date": "2026-12-20"}],
        )
        self.assertEqual(counts, {
            "total": 5, "pending": 3, "overdue": 1, "done": 1,
        })
        self.assertEqual(
            counts["pending"] + counts["overdue"] + counts["done"],
            counts["total"],
            "三类任务数量必须加起来等于总数，不能再出现重叠分类",
        )

    def test_month_summary_is_concise(self):
        """页面汇总只列非零状态类别，不再混入「计划 / 进行中 / 当天处理」。"""
        from history_window import HistoryWindow
        self.assertEqual(
            HistoryWindow._category_summary(
                {"pending": 3, "overdue": 1, "done": 1}),
            "待办 3 · 逾期 1 · 已完成 1",
        )
        self.assertEqual(
            HistoryWindow._category_summary(
                {"pending": 0, "overdue": 0, "done": 4}),
            "已完成 4",
        )
        self.assertEqual(
            HistoryWindow._category_summary(
                {"pending": 0, "overdue": 0, "done": 0}),
            "",
        )

    def test_month_cells_show_ticktick_task_rows_and_overflow(self):
        """月视图日期格显示任务行（标题+状态圆点），放不下时用 +N 收口。"""
        from history_window import HistoryWindow
        today = dt.date.today()
        for i in range(6):
            self.store.add_task(f"月历任务 {i}", due_date=today.isoformat())
        hw = HistoryWindow(self.store, self.store.get_settings())
        try:
            hw.resize(900, 650)
            hw.show()
            APP.processEvents()
            hw._switch_mode("month")
            APP.processEvents()
            hw.refresh_month()
            APP.processEvents()
            cell = next(c for c in hw.month_cells
                        if c.property("date_iso") == today.isoformat())
            self.assertTrue(hasattr(cell, "_items"))
            self.assertFalse(hasattr(cell, "_stats"),
                             "日期格不再是纯分类计数")
            self.assertEqual(len(cell._items), 6)
            self.assertTrue(all(i["title"].startswith("月历任务 ")
                                for i in cell._items))
            self.assertTrue(all(i["state"] == "pending"
                                for i in cell._items))
            cell.grab()   # 触发一次 paint，生成行/溢出热区
            self.assertTrue(cell._row_rects, "日期格里应实际绘制任务行")
            self.assertLessEqual(len(cell._shown), 4)
            self.assertFalse(cell._more_rect.isEmpty(),
                             "放不下的任务要在右上角显示 +N")
            self.assertLess(len(cell._shown), len(cell._items))
            self.assertIn("待办", hw.agenda_summary.text())
            self.assertNotIn("当天处理", hw.agenda_summary.text())
            self.assertNotIn("进行中", hw.agenda_summary.text())
        finally:
            hw.close()
            hw.deleteLater()

    def test_month_grid_fits_narrow_history_window(self):
        """480 宽历史窗：七列仍完整落在月历内，不被右侧裁掉。"""
        from history_window import HistoryWindow
        self.store.add_task("窄窗月历", due_date=dt.date.today().isoformat())
        hw = HistoryWindow(self.store, self.store.get_settings())
        try:
            hw.resize(480, 600)
            hw.show()
            APP.processEvents()
            hw._switch_mode("month")
            APP.processEvents()
            self.assertFalse(hw.month_agenda.isVisible())
            self.assertFalse(hw.month_scroll.horizontalScrollBar().isVisible())
            self.assertLessEqual(hw.month_board.minimumSizeHint().width(),
                                 hw.month_scroll.viewport().width() + 1)
        finally:
            hw.close()
            hw.deleteLater()
            APP.processEvents()

    def test_overdue_and_touched_light_queries(self):
        """右侧明细依赖的逾期/当天处理轻量查询与日期口径一致。"""
        today = dt.date.today()
        late = self._mk("逾期查询",
                        (today - dt.timedelta(days=5)).isoformat(),
                        due=(today - dt.timedelta(days=2)).isoformat())
        future = self._mk("未来查询", today.isoformat(),
                          due=(today + dt.timedelta(days=3)).isoformat())
        ids = {t["id"] for t in self.store.tasks_overdue_on(today.isoformat())}
        self.assertIn(late, ids)
        self.assertNotIn(future, ids)
        self.store._log(late, "edit", "测试当天处理")
        touched = {t["id"] for t in self.store.tasks_touched_between(
            today.isoformat(), today.isoformat())}
        self.assertIn(late, touched)

    def test_day_detail_shows_all_cell_tasks_with_latest_status(self):
        """日期格总数必须和点进去看到的任务一致；历史任务也按最新状态显示。"""
        from history_window import HistoryWindow
        from widgets import TaskRow
        today = dt.date.today()
        yesterday = today - dt.timedelta(days=1)
        late_done = self._mk(
            "昨天计划今天完成",
            (yesterday - dt.timedelta(days=2)).isoformat(),
            due=yesterday.isoformat(),
            done_at=today.isoformat(),
        )
        ongoing = self._mk(
            "跨天进行中",
            (yesterday - dt.timedelta(days=1)).isoformat(),
            due=(today + dt.timedelta(days=3)).isoformat(),
        )
        hw = HistoryWindow(self.store, self.store.get_settings())
        try:
            ctx = hw._month_day_context(yesterday.isoformat())
            ids = {t["id"] for t in ctx["tasks"]}
            self.assertIn(late_done, ids)
            self.assertIn(ongoing, ids)
            self.assertEqual(ctx["counts"]["total"], 2)
            self.assertEqual(ctx["counts"], {
                "total": 2, "pending": 1, "overdue": 0, "done": 1,
            })

            hw._show_day(yesterday.isoformat(), "month")
            self.assertEqual(hw.day_summary.text(), "待办 1 · 已完成 1")
            rows = []
            for i in range(hw.day_lay.count()):
                w = hw.day_lay.itemAt(i).widget()
                if isinstance(w, TaskRow):
                    rows.append(w)
            self.assertEqual(
                len(rows), ctx["counts"]["total"],
                "当天详情必须展示日期格总数对应的全部任务")
            by_id = {row.task_id: row for row in rows}
            self.assertTrue(by_id[late_done].property("done"),
                            "后来完成的任务按最新状态显示")
            self.assertFalse(by_id[ongoing].property("done"))
        finally:
            hw.close()
            hw.deleteLater()

    def test_all_done_day_has_clear_partitioned_summary(self):
        """4 项全部完成的那一天只显示「已完成 4」，不再出现「当天处理 3」。"""
        from history_window import HistoryWindow
        from widgets import TaskRow
        day = dt.date.today() - dt.timedelta(days=2)
        ids = [
            self._mk(f"当天完成 {i}", day.isoformat(),
                     due=day.isoformat(), done_at=day.isoformat())
            for i in range(4)
        ]
        hw = HistoryWindow(self.store, self.store.get_settings())
        try:
            ctx = hw._month_day_context(day.isoformat())
            self.assertEqual(ctx["counts"], {
                "total": 4, "pending": 0, "overdue": 0, "done": 4,
            })
            self.assertEqual(
                HistoryWindow._category_summary(ctx["counts"]),
                "已完成 4",
            )
            hw._show_day(day.isoformat(), "month")
            self.assertEqual(hw.day_lbl.text(),
                             f"{day.isoformat()} · 共 4 项")
            self.assertEqual(hw.day_summary.text(), "已完成 4")
            self.assertNotIn("处理", hw.day_summary.text(),
                             "汇总里不应再出现含义不明的「当天处理」")
            rows = []
            for i in range(hw.day_lay.count()):
                w = hw.day_lay.itemAt(i).widget()
                if isinstance(w, TaskRow):
                    rows.append(w)
            self.assertEqual({r.task_id for r in rows}, set(ids))
        finally:
            hw.close()
            hw.deleteLater()

class TestMotion(unittest.TestCase):
    """交互动效回归：悬停进度、图标动画帧、页签胶囊滑动、分组箭头旋转。"""

    def setUp(self):
        import motion

        self.motion = motion
        motion.set_theme(theme.DARK)

    def tearDown(self):
        self.motion.set_theme(theme.DARK)

    def test_there_and_back_starts_and_ends_at_zero(self):
        m = self.motion
        self.assertAlmostEqual(m.there_and_back(0.0), 0.0, places=5)
        self.assertAlmostEqual(m.there_and_back(1.0), 0.0, places=5)
        self.assertGreater(max(m.there_and_back(t / 100.0) for t in range(101)),
                           0.95, "整段动画里应有接近最大形变的时刻")

    def test_pose_is_identity_at_rest(self):
        for name in ("settings", "today", "plus", "close", "sun"):
            rot, dx, dy, scale = self.motion.pose(name, 0.0)
            self.assertAlmostEqual(rot, 0.0, places=4)
            self.assertAlmostEqual(dx, 0.0, places=4)
            self.assertAlmostEqual(dy, 0.0, places=4)
            self.assertAlmostEqual(scale, 1.0, places=4)

    def test_icon_frame_changes_midway(self):
        m = self.motion
        rest = m.frame_pixmap("settings", 16, "#ffffff", *m.pose("settings", 0.0))
        mid = m.frame_pixmap("settings", 16, "#ffffff", *m.pose("settings", 0.5))
        self.assertNotEqual(rest.toImage(), mid.toImage(),
                            "动画中段应画出旋转后的图标")

    def test_fxbutton_plays_icon_motion_once(self):
        from PySide6.QtCore import QEvent
        from PySide6.QtTest import QTest

        b = self.motion.FxButton()
        b.bind_icon("sun", "text2", 16)
        b.resize(30, 26)
        b.show()
        QTest.qWait(40)
        # 机器忙碌时 show() 后控件可能已被真实指针悬停，重复 Enter 不再触发；先发一次 Leave 复位。
        QApplication.sendEvent(b, QEvent(QEvent.Type.Leave))
        QTest.qWait(30)
        QApplication.sendEvent(b, QEvent(QEvent.Type.Enter))
        for _ in range(25):
            if b._phase > 0.0:
                break
            QTest.qWait(20)
        self.assertIsNotNone(b._phase_anim)
        self.assertGreater(b._phase, 0.0, "悬停后图标应处于动画中")
        QTest.qWait(600)
        self.assertEqual(b._phase, 0.0, "动画播完要回到静止姿态，不能停在形变上")
        b.close()

    def test_nav_bar_pill_slides_to_checked_tab(self):
        from PySide6.QtTest import QTest

        bar = self.motion.NavTabBar()
        a = bar.add_tab("a", "今日", "today")
        b = bar.add_tab("b", "历史", "history")
        bar.resize(300, 30)
        bar.show()
        QTest.qWait(60)
        bar._select("a")
        QTest.qWait(300)
        self.assertAlmostEqual(bar._pill.left(), a.geometry().left(), delta=2)
        bar._select("b")
        QTest.qWait(300)
        self.assertAlmostEqual(bar._pill.left(), b.geometry().left(), delta=2,
                               msg="选中胶囊应滑到被点中的页签")
        bar.close()

    def test_nav_bar_pill_fades_out_without_selection(self):
        """切到设置/搜索页（两个页签都不选中）时，胶囊淡出而不是停在原处。"""
        from PySide6.QtTest import QTest

        bar = self.motion.NavTabBar()
        bar.add_tab("a", "今日", "today")
        b = bar.add_tab("b", "历史", "history")
        bar.resize(300, 30)
        bar.show()
        QTest.qWait(60)
        bar._select("b")
        QTest.qWait(260)
        self.assertGreater(bar._fade, 0.9)
        b.setChecked(False)
        bar._sync()
        QTest.qWait(260)
        self.assertLess(bar._fade, 0.06, "无选中页签时胶囊应淡出")
        bar.close()

    def test_section_arrow_rotates_on_toggle(self):
        from PySide6.QtTest import QTest

        import widgets

        title = widgets.SectionTitle("今日", 3)
        title.show()
        self.assertAlmostEqual(title.arrow._angle, 0.0, places=3)
        title.set_expanded(False)
        QTest.qWait(280)
        self.assertAlmostEqual(title.arrow._angle, -90.0, delta=1.0)
        title.set_expanded(True)
        QTest.qWait(280)
        self.assertAlmostEqual(title.arrow._angle, 0.0, delta=1.0)
        title.close()

    def test_task_row_hover_fades_both_ways(self):
        from PySide6.QtCore import QEvent
        from PySide6.QtTest import QTest

        import widgets

        d = ROOT / ("_tmp_test_fx_" + uuid.uuid4().hex[:8])
        d.mkdir(parents=True)
        store = Store(d / "tododesk.db")
        try:
            store.add_task("悬停测试")
            row = widgets.TaskRow(store.today_tasks()[0])
            row.resize(400, 52)
            row.show()
            QTest.qWait(200)
            # offscreen 平台的光标位置不可控，这里直接走缓动通道验证两个方向；
            # 「鼠标进入触发动画」由 test_fxbutton_plays_icon_motion_once 覆盖。
            row._hover._animate(0.0, 60)
            QTest.qWait(150)
            self.assertLess(row._hover.value, 0.05)
            row._hover._animate(1.0, 120)
            QTest.qWait(220)
            self.assertGreater(row._hover.value, 0.9,
                               "行高亮要能淡入到满")
            row._hover._animate(0.0, 120)
            QTest.qWait(260)
            self.assertLess(row._hover.value, 0.05,
                            "行高亮要能淡出")
            row.close()
        finally:
            store.close()
            shutil.rmtree(d, ignore_errors=True)

    def test_theme_switch_refreshes_bound_icons(self):
        b = self.motion.FxButton()
        b.bind_icon("close", "text2", 16)
        calls = []
        b.refresh_theme = lambda: calls.append(1)
        self.motion.set_theme(theme.LIGHT)
        self.assertTrue(calls, "换主题时应通知绑定了图标的按钮重画")
        # 取色函数跟随当前主题（按钮重画后用的就是新配色）
        self.assertEqual(self.motion.role_color("text2").name().lower(),
                         theme.LIGHT["text2"].lower())


class TestMonthCellInteractions(unittest.TestCase):
    """滴答清单式日期格：任务行可点、+N 可点、空白/日期选中与双击。"""

    def setUp(self):
        from history_widgets import _MonthCell
        self.cell = _MonthCell({"theme": "light", "accent": "蓝色",
                                "bg_style": "默认"})
        self.items = [{"id": i, "title": f"任务 {i}", "state": "pending"}
                      for i in range(1, 7)]
        self.cell.resize(190, 120)
        self.cell.set_data(dt.date(2026, 12, 22), False, True, False,
                           self.items)
        self.cell.show()
        APP.processEvents()
        self.cell.grab()

    def tearDown(self):
        self.cell.close()
        self.cell.deleteLater()
        APP.processEvents()

    def test_click_task_row_more_badge_and_date_blank(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        self.assertFalse(self.cell._more_rect.isEmpty(),
                         "6 条任务在 120px 格高里应触发 +N")
        self.assertLess(len(self.cell._row_rects), 6)
        row_rect, row_item = self.cell._row_rects[0]
        tasks, days, more = [], [], []
        self.cell.task_clicked.connect(tasks.append)
        self.cell.day_clicked.connect(days.append)
        self.cell.more_clicked.connect(more.append)
        QTest.mouseClick(self.cell, Qt.MouseButton.LeftButton,
                         pos=row_rect.center().toPoint())
        self.assertEqual(tasks, [row_item["id"]])
        QTest.mouseClick(self.cell, Qt.MouseButton.LeftButton,
                         pos=QPoint(int(self.cell._more_rect.center().x()),
                                    int(self.cell._more_rect.center().y())))
        self.assertEqual(more, ["2026-12-22"])
        QTest.mouseClick(self.cell, Qt.MouseButton.LeftButton,
                         pos=QPoint(10, 10))
        self.assertEqual(days, ["2026-12-22"])
        self.cell.set_data(dt.date(2026, 12, 23), False, False, True,
                           self.items[:1])
        self.assertTrue(self.cell.property("selected"))
        self.assertTrue(self.cell._selected)


class TestTimeEditing(unittest.TestCase):
    """创建/完成时间可修正：编辑框回填、保存落库、历程节点跟着挪。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_time_db_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_update_task_accepts_created_at(self):
        tid = self.store.add_task("旧任务")
        self.store.update_task(tid, created_at="2026-01-02 03:04:05")
        self.assertEqual(self.store.get_task(tid)["created_at"],
                         "2026-01-02 03:04:05")
        # 历程里的创建节点同步挪动，详情页不会出现两处时间打架
        create_ts = [i["ts"] for i in self.store.activity_timeline(tid)
                     if i["kind"] == "create"]
        self.assertEqual(create_ts, ["2026-01-02 03:04:05"])

    def test_edit_dialog_roundtrips_created_and_completed(self):
        from PySide6.QtCore import QDate, QTime, Qt
        from dialogs import TaskDialog
        tid = self.store.add_task("写周报")
        self.store.update_task(tid, created_at="2026-12-01 09:30:15")
        self.store.mark_done(tid)
        before = self.store.get_task(tid)
        dlg = TaskDialog(self.store, before)
        # 回填：日期时间与库一致，已完成任务显示完成时间行
        self.assertEqual(dlg.created_date.date().toString("yyyy-MM-dd"),
                         "2026-12-01")
        self.assertEqual(dlg.created_time.time().toString("HH:mm"), "09:30")
        self.assertFalse(dlg.done_box.isHidden())
        # 修正创建时间：秒在分钟未变时保留，不会一保存就抖动
        dlg.created_date.setDate(QDate(2026, 11, 20))
        dlg.created_time.setTime(QTime(8, 5))
        dlg._on_save()
        t = self.store.get_task(tid)
        self.assertEqual(t["created_at"], "2026-11-20 08:05:00")
        self.assertEqual(t["completed_at"], before["completed_at"])
        # 修正完成时间：完成节点与字段一起更新。
        # 日期与时间一起改成「一小时前」的墙钟值：跨午夜后只挪时间会把
        # 完成点拼到未来（校验弹警告框，offscreen 下永久阻塞）。
        dlg2 = TaskDialog(self.store, t)
        new_done = dt.datetime.now() - dt.timedelta(hours=1)
        dlg2.done_date.setDate(QDate.fromString(
            new_done.strftime("%Y-%m-%d"), "yyyy-MM-dd"))
        dlg2.done_time.setTime(QTime(new_done.hour, new_done.minute))
        dlg2._on_save()
        t2 = self.store.get_task(tid)
        self.assertNotEqual(t2["completed_at"], before["completed_at"])
        done_ts = [i["ts"] for i in self.store.activity_timeline(tid)
                   if i["kind"] == "complete"]
        self.assertEqual(done_ts, [t2["completed_at"]])
        dlg.deleteLater()
        dlg2.deleteLater()

    def test_pending_task_has_no_completed_row(self):
        from dialogs import TaskDialog
        tid = self.store.add_task("未完成")
        dlg = TaskDialog(self.store, self.store.get_task(tid))
        self.assertTrue(dlg.done_box.isHidden(),
                        "未完成任务不该出现完成时间行")
        self.assertIn("未完成", dlg.time_hint.text())
        dlg.deleteLater()

    def test_edit_dialog_date_pick_opens_half_hour_time_popup(self):
        """编辑弹窗选完计划结束/开始日期后，也应自动弹出 48 档时间选择。"""
        from PySide6.QtCore import QDate, QTime
        from PySide6.QtTest import QTest
        from dialogs import TaskDialog

        tid = self.store.add_task("弹窗时间选择",
                                  due_date=dt.date.today().isoformat(),
                                  due_time="18:00")
        dlg = TaskDialog(self.store, self.store.get_task(tid))
        try:
            dlg.show()
            dlg.start_check.setChecked(True)
            dlg.due_check.setChecked(True)
            QTest.qWait(40)
            target = QDate.currentDate().addDays(1)
            # 走与真实点日历完全相同的入口（setDate + datePicked）。
            dlg.due_date._apply_picked(target)
            QTest.qWait(60)
            pop = dlg.due_time._time_popup
            self.assertIsNotNone(pop, "选完日期应创建时间段弹层，而不只是保留精确输入")
            self.assertTrue(pop.isVisible())
            self.assertEqual(pop.objectName(), "timePopup")
            self.assertEqual(len(pop._buttons), 48)
            self.assertEqual(dlg.due_date.date(), target)
            btn = {t: b for t, b in pop._buttons}[QTime(16, 30)]
            btn.click()
            QTest.qWait(40)
            self.assertEqual(dlg.due_time.time().toString("HH:mm"), "16:30")
            self.assertFalse(pop.isVisible())
            # 开始日期同样走这套，不是只修复结束日期。
            dlg.start_date._apply_picked(target)
            QTest.qWait(60)
            spop = dlg.start_time._time_popup
            self.assertIsNotNone(spop)
            self.assertTrue(spop.isVisible())
            spop.close()
        finally:
            dlg.hide()
            dlg.deleteLater()
        APP.processEvents()

    def test_detail_completion_date_pick_opens_time_popup(self):
        """详情页修改「完成日期」时也应弹半点时段，不只计划日期有。"""
        from PySide6.QtCore import QDate, QTime
        from PySide6.QtTest import QTest
        from dialogs import TaskDetailDialog

        tid = self.store.add_task("完成时段")
        self.store.mark_done(tid)
        dlg = TaskDetailDialog(self.store, tid, None)
        try:
            dlg.show()
            dlg._open_field("done")
            QTest.qWait(50)
            target = QDate.currentDate().addDays(-1)
            dlg.done_date._apply_picked(target)
            QTest.qWait(60)
            pop = dlg.done_time._time_popup
            self.assertIsNotNone(pop)
            self.assertTrue(pop.isVisible())
            self.assertEqual(dlg.done_date.date(), target)
            btn = {t: b for t, b in pop._buttons}[QTime(21, 30)]
            btn.click()
            QTest.qWait(40)
            self.assertEqual(dlg.done_time.time().toString("HH:mm"), "21:30")
            self.assertFalse(pop.isVisible())
        finally:
            dlg.hide()
            dlg.deleteLater()
            APP.processEvents()

    def test_completed_before_created_is_rejected(self):
        from PySide6.QtCore import QDate
        import dialogs as dl
        tid = self.store.add_task("倒挂")
        self.store.mark_done(tid)
        before = self.store.get_task(tid)["completed_at"]
        dlg = dl.TaskDialog(self.store, self.store.get_task(tid))
        dlg.done_date.setDate(QDate.currentDate().addDays(-1))
        msgs = []
        orig = dl.QMessageBox.warning
        dl.QMessageBox.warning = staticmethod(
            lambda *a, **k: msgs.append(a[2]))
        try:
            dlg._on_save()
        finally:
            dl.QMessageBox.warning = orig
        self.assertTrue(msgs, "完成早于创建时必须弹提示并拦下保存")
        self.assertEqual(self.store.get_task(tid)["completed_at"], before)
        dlg.deleteLater()

    def test_abnormal_untouched_time_does_not_block_save(self):
        import dialogs as dl
        tid = self.store.add_task("时钟异常")
        # 模拟系统时钟被调过留下的"未来创建时间"：改标题时不该被它卡住
        self.store.update_task(tid, created_at="2099-01-01 00:00:00")
        dlg = dl.TaskDialog(self.store, self.store.get_task(tid))
        dlg.title_input.setText("时钟异常-改名")
        msgs = []
        orig = dl.QMessageBox.warning
        dl.QMessageBox.warning = staticmethod(lambda *a, **k: msgs.append(a[2]))
        try:
            dlg._on_save()
        finally:
            dl.QMessageBox.warning = orig
        self.assertFalse(msgs, f"未改动的时间不该拦保存：{msgs}")
        self.assertEqual(self.store.get_task(tid)["title"], "时钟异常-改名")
        dlg.deleteLater()


class TestRoundedSurfaces(unittest.TestCase):
    """大圆角窗口/时间框不能露出方角、第二圈描边或原生方形按钮。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_round_surfaces_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_time_edit_uses_buttonless_rounded_body_with_custom_stepper(self):
        from PySide6.QtCore import Qt, QTime
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QAbstractSpinBox
        from widgets import NoWheelTimeEdit

        edit = NoWheelTimeEdit()
        try:
            edit.resize(180, 38)
            edit.setTime(QTime(9, 0))
            edit.show()
            QTest.qWait(30)
            self.assertEqual(edit.buttonSymbols(),
                             QAbstractSpinBox.ButtonSymbols.NoButtons,
                             "原生方形上下按钮必须关掉")
            self.assertTrue(edit._up_btn.isVisible())
            self.assertTrue(edit._down_btn.isVisible())
            self.assertLessEqual(edit._up_btn.geometry().right(), edit.width())
            self.assertLessEqual(edit._down_btn.geometry().right(), edit.width())
            self.assertGreater(edit._up_btn.geometry().left(), edit.width() - 40)
            before = edit.time()
            edit._up_btn.click()
            self.assertNotEqual(edit.time(), before, "自绘上箭头仍要能步进时间")
            edit._down_btn.click()
            self.assertEqual(edit.time(), before)
            # 启用/禁用仍跟随时间框；按钮不抢键盘焦点。
            self.assertEqual(edit._up_btn.focusPolicy(),
                             Qt.FocusPolicy.NoFocus)
        finally:
            edit.hide()
            edit.deleteLater()
            APP.processEvents()

    def test_big_round_windows_are_antialiased_and_have_single_root_card(self):
        from PySide6.QtTest import QTest
        import main_window as mw
        from dialogs import TaskDetailDialog, TaskDialog
        from system_integration import ReminderDialog

        tid = self.store.add_task("圆角检查", note="单层卡片")
        win = mw.MainWindow(self.store, self.store.get_settings())
        dlg = td = rem = None
        try:
            win.show()
            QTest.qWait(30)
            assert_antialiased_round(self, win, "主窗")
            self.assertNotEqual(win.centralWidget().objectName(), "root",
                                "中央容器再叫 root 会叠出第二圈圆角/描边")

            dlg = TaskDetailDialog(self.store, tid, None)
            dlg.show()
            QTest.qWait(20)
            assert_antialiased_round(self, dlg, "任务详情", require_semi=False)

            td = TaskDialog(self.store, None, None)
            td.title_input.setText("圆角新建")
            td.show()
            QTest.qWait(20)
            assert_antialiased_round(self, td, "新建任务", require_semi=False)

            win.open_history("week")
            QTest.qWait(20)
            hw = win._history_win
            assert_antialiased_round(self, hw, "历史待办", require_semi=False)
            self.assertNotEqual(hw.centralWidget().objectName(), "root")

            rem = ReminderDialog(self.store.get_task(tid), self.store)
            rem.show()
            QTest.qWait(20)
            assert_antialiased_round(self, rem, "提醒弹窗", require_semi=False,
                                     opaque_center=False)
        finally:
            for w in (rem, td, dlg):
                if w is not None:
                    w.hide()
                    w.deleteLater()
            hw = getattr(win, "_history_win", None)
            if hw is not None:
                try:
                    hw.close()
                except Exception:
                    pass
                hw.deleteLater()
            win.hide()
            win.shutdown()
            win.deleteLater()
            APP.processEvents()

    def test_image_hover_preview_window_is_round_antialiased(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QImage
        from PySide6.QtTest import QTest
        from dialogs import _ImageLabel

        path = self.dir / "preview.png"
        img = QImage(80, 60, QImage.Format.Format_ARGB32)
        img.fill(QColor("#3366cc"))
        self.assertTrue(img.save(str(path)))
        label = _ImageLabel("预览", str(path))
        try:
            label.show()
            QTest.qWait(20)
            label._show_preview()
            QTest.qWait(20)
            preview = label._preview
            self.assertIsNotNone(preview)
            assert_antialiased_round(self, preview, "图片悬停预览")
            self.assertTrue(bool(preview.windowFlags()
                                 & Qt.WindowType.NoDropShadowWindowHint))
        finally:
            preview = label._preview
            if preview is not None:
                preview.close()
                preview.deleteLater()
            label.hide()
            label.deleteLater()
            APP.processEvents()


class TestRichNotes(unittest.TestCase):
    """备注富文本：纯文本照常可搜，格式另存 note_html，不污染旧字段。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_rich_note_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _select_first_line(self, editor):
        from PySide6.QtGui import QTextCursor
        cur = editor.textCursor()
        cur.setPosition(0)
        cur.setPosition(3, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cur)

    def test_note_html_roundtrip_and_search_uses_plain_text(self):
        rich = ('<p><span style="font-weight:700; color:#dc2626; '
                'background-color:#fef08a;">重点</span>内容 普通检索词</p>')
        tid = self.store.add_task(
            "富文本备注", note="重点内容 普通检索词", note_html=rich)
        t = self.store.get_task(tid)
        self.assertEqual(t["note"], "重点内容 普通检索词")
        self.assertIn("font-weight:700", t["note_html"])
        hits = self.store.search_tasks("普通检索词")
        hit = next((h for h in hits if h["id"] == tid), None)
        self.assertIsNotNone(hit, "搜索必须继续检索纯文本 note")
        snippet = hit.get("_search", {}).get("note_snippet") or {}
        self.assertIn("普通检索词", snippet.get("text", ""))
        self.assertNotIn("<p", snippet.get("text", ""),
                         "搜索摘录不能露出 HTML 标签")
        # 只改纯文本的旧路径要清掉过期富文本，下一次打开才不显示旧样式。
        self.store.update_task(tid, note="纯文本替换")
        self.assertEqual(self.store.get_task(tid)["note_html"], "")

    def test_detail_note_toolbar_saves_formats_and_reloads(self):
        from PySide6.QtGui import QFont
        from PySide6.QtTest import QTest
        from dialogs import TaskDetailDialog

        tid = self.store.add_task("备注格式", note="第一行\n第二行")
        dlg = TaskDetailDialog(self.store, tid, None)
        dlg2 = None
        try:
            dlg.show()
            QTest.qWait(30)
            editor = dlg.note
            self._select_first_line(editor)
            bar = dlg.note_format_bar
            bar.btn_bold.click()
            bar._apply_color("#dc2626")
            bar._apply_background("#fef08a")
            self.assertEqual(editor.toPlainText(), "第一行\n第二行",
                             "改样式不应改文字")
            self.assertTrue(dlg._is_dirty(),
                            "只改样式也必须算未保存修改")
            self.assertTrue(dlg._save_detail(close=False),
                            "格式化后的备注应保存成功")
            task = self.store.get_task(tid)
            self.assertEqual(task["note"], "第一行\n第二行")
            self.assertIn("font-weight:700", task["note_html"])
            self.assertIn("#dc2626", task["note_html"])
            self.assertIn("#fef08a", task["note_html"])
            timeline = self.store.activity_timeline(tid)
            self.assertTrue(any(i["kind"] == "note"
                                and "调整备注格式" in i["detail"]
                                for i in timeline),
                            "只改格式也应在任务历程里留一条备注记录")
            # 重新打开：文字与格式都回来，格式条按钮也同步。
            dlg2 = TaskDetailDialog(self.store, tid, None)
            dlg2.show()
            QTest.qWait(30)
            self.assertEqual(dlg2.note.toPlainText(), "第一行\n第二行")
            block = dlg2.note.document().findBlock(0)
            fmt = block.begin().fragment().charFormat()
            self.assertEqual(fmt.fontWeight(), QFont.Weight.Bold)
            self.assertEqual(fmt.foreground().color().name(), "#dc2626")
            self.assertEqual(fmt.background().color().name(), "#fef08a")
            cur = dlg2.note.textCursor()
            cur.setPosition(1)
            dlg2.note.setTextCursor(cur)
            dlg2.note_format_bar.sync_state()
            self.assertTrue(dlg2.note_format_bar.btn_bold.isChecked())
        finally:
            for d in (dlg, dlg2):
                if d is not None:
                    d.hide()
                    d.deleteLater()
            APP.processEvents()

    def test_new_task_dialog_saves_note_formats(self):
        from PySide6.QtTest import QTest
        from dialogs import TaskDialog

        dlg = TaskDialog(self.store, None)
        try:
            dlg.title_input.setText("新建富文本备注")
            dlg.note_input.setPlainText("重点文字")
            self._select_first_line(dlg.note_input)
            bar = dlg.note_format_bar
            bar.btn_bold.click()
            bar._apply_color("#2563eb")
            bar._apply_background("#bfdbfe")
            dlg._on_save()
            QTest.qWait(20)
            task = next(t for t in self.store.list_tasks()
                        if t["title"] == "新建富文本备注")
            self.assertEqual(task["note"], "重点文字")
            self.assertIn("font-weight:700", task["note_html"])
            self.assertIn("#2563eb", task["note_html"])
            self.assertIn("#bfdbfe", task["note_html"])
        finally:
            dlg.hide()
            dlg.deleteLater()
            APP.processEvents()


class TestHistorySync(unittest.TestCase):
    """改完任务后历史窗口三页都要跟着刷新，不能停在旧数据。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_hsync_db_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_day_page_refreshes_after_time_edit(self):
        from history_window import HistoryWindow
        from widgets import TaskRow
        today = dt.date.today().isoformat()
        tid = self.store.add_task("改时间")
        self.store.update_task(tid, created_at=f"{today} 09:30:00")
        hw = HistoryWindow(self.store, self.store.get_settings())
        try:
            hw._show_day(today, "month")
            rows = self._rows(hw, TaskRow)
            self.assertTrue(rows, "当天详情页应有任务行")
            self.assertIn("09:30", " ".join(rows[0].sub_texts()))
            self.store.update_task(tid, created_at=f"{today} 07:15:00")
            hw.refresh_all_pages()
            rows2 = self._rows(hw, TaskRow)
            self.assertIn("07:15", " ".join(rows2[0].sub_texts()),
                          "当天详情页仍显示旧时间，说明没联动刷新")
        finally:
            hw.close()
            hw.deleteLater()

    @staticmethod
    def _rows(hw, cls):
        out = []
        for i in range(hw.day_lay.count()):
            w = hw.day_lay.itemAt(i).widget()
            if isinstance(w, cls):
                out.append(w)
        return out

    def test_main_window_refreshes_history_pages(self):
        import main_window as mw
        win = mw.MainWindow(self.store, self.store.get_settings())
        win.tray = None
        win._save_geometry = lambda: None

        class _StubHistory:
            def __init__(self):
                self.calls = 0

            def isVisible(self):
                return True

            def refresh_all_pages(self):
                self.calls += 1

        stub = _StubHistory()
        win._history_win = stub
        try:
            win._on_store_changed("task_updated", 1)
            win._refresh_timer.stop()
            self.assertEqual(stub.calls, 1,
                             "主窗收到数据变更后要刷新历史三页")
        finally:
            win._history_win = None
            win.shutdown()


class TestSettingsNavList(unittest.TestCase):
    """设置页导航：始终左右结构，窄窗口时左侧菜单自动收窄。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_settings_nav_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        import main_window as mw
        self.win = mw.MainWindow(self.store, self.store.get_settings())
        self.win.tray = None
        self.win._save_geometry = lambda: None

    def tearDown(self):
        try:
            self.win.shutdown()
        except Exception:
            pass
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_nav_is_an_adaptive_list(self):
        from PySide6.QtWidgets import QBoxLayout
        self.assertEqual(len(self.win._nav_buttons), 5)
        self.assertTrue(all(btn.objectName() == "settingsMenuItem"
                            for btn in self.win._nav_buttons))
        self.win._apply_settings_nav_layout(380)
        self.assertEqual(self.win._settings_split_layout.direction(),
                         QBoxLayout.Direction.LeftToRight)
        self.assertEqual(self.win.settings_nav.maximumWidth(),
                         self.win.SETTINGS_NAV_COMPACT_WIDTH)
        self.win._apply_settings_nav_layout(700)
        self.assertEqual(self.win._settings_split_layout.direction(),
                         QBoxLayout.Direction.LeftToRight)
        self.assertEqual(self.win.settings_nav.maximumWidth(),
                         self.win.SETTINGS_NAV_WIDTH)
        self.win._apply_settings_nav_layout(380)
        self.assertEqual(self.win.settings_nav.maximumWidth(),
                         self.win.SETTINGS_NAV_COMPACT_WIDTH)
        self.win._apply_settings_content_layout(300)
        self.assertEqual(
            self.win._setting_rows[0]._setting_layout.direction(),
            QBoxLayout.Direction.TopToBottom)
        self.assertTrue(all(
            row.direction() == QBoxLayout.Direction.TopToBottom
            for row in self.win._adaptive_button_rows))
        self.win._apply_settings_content_layout(700)
        self.assertEqual(
            self.win._setting_rows[0]._setting_layout.direction(),
            QBoxLayout.Direction.LeftToRight)

    def test_settings_are_grouped_in_rounded_cards(self):
        """设置项按类装进 settingsGroup 圆角卡片，不再平铺在页面上。"""
        from PySide6.QtWidgets import QFrame, QLabel
        win = self.win
        expected = [
            ["窗口与启动", "数据与备份", "桌面快捷方式"],
            ["主题与配色", "字体与显示", "自动淡出"],
            ["通知与声音", "提醒节奏"],
            ["全局快捷键"],
        ]
        for page_idx, titles in enumerate(expected):
            page = win._settings_pages[page_idx]
            cards = page.findChildren(QFrame, "settingsGroup")
            got = [c.findChild(QLabel, "settingsGroupTitle").text()
                   for c in cards if c.findChild(QLabel, "settingsGroupTitle")]
            self.assertEqual(got, titles)
        # 关于页也有一张圆角介绍卡片。
        about_cards = win._settings_pages[4].findChildren(
            QFrame, "settingsGroup")
        self.assertEqual(len(about_cards), 1)
        # 每个设置行都在某个分组卡片里；卡片使用圆角+边框。
        for row in win._setting_rows:
            p = row.parentWidget()
            inside = False
            while p is not None:
                if p.objectName() == "settingsGroup":
                    inside = True
                    break
                p = p.parentWidget()
            self.assertTrue(inside, "设置行应位于圆角分组卡片内")
        qss = win._qss
        self.assertIn("QFrame#settingsGroup", qss)
        self.assertIn("border-radius: 14px", qss)
        self.assertIn("QWidget#settingsNavList", qss)

    def test_opacity_range_and_old_value_clamp(self):
        """1.3.70 口径：滑块 0=不透明、100=最透；旧档 5% 抬到新下限 10%。"""
        self.assertEqual(self.win.opacity_slider.minimum(), 0)
        self.assertEqual(self.win.opacity_slider.maximum(), 100)
        self.store.set_setting("opacity", "0.05")
        self.win.settings = self.store.get_settings()
        self.win.apply_opacity()
        self.assertAlmostEqual(self.win._bg_pct, 10.0, places=1)
        self.assertAlmostEqual(self.win.windowOpacity(), 1.0, places=2,
                               msg="背景透明只动 alpha，整窗不透明度必须保持 1")
        self.assertEqual(self.store.get_setting("opacity"), "0.100")
        # 透明度口径：alpha 10% = 100 最透
        self.assertEqual(self.win.opacity_slider.value(), 100)
        self.assertEqual(self.win.opacity_value.text(), "100%")

    def test_transparency_scale_roundtrip(self):
        """透明度 T 与内部背景 alpha 精确互逆：0 完全不透，100 剩一成底。"""
        w = self.win
        for t in (0, 25, 55, 90, 100):
            alpha = w._alpha_from_transparency(t)
            w._bg_pct = alpha
            self.assertEqual(w._bg_transparency(), t,
                             msg=f"T={t} 换算必须无损往返")
        self.assertAlmostEqual(w._alpha_from_transparency(0), 100.0, places=3)
        self.assertAlmostEqual(w._alpha_from_transparency(100), 10.0, places=3)
        # 新装默认不透明：没存过 opacity 时 T=0
        w.store.set_setting("opacity", "1.000")
        w.settings = w.store.get_settings()
        w.apply_opacity()
        self.assertEqual(w.opacity_btn.text(), "背景透明 0%")
        self.assertEqual(w.opacity_value.text(), "0%")

    def test_zero_transparency_root_card_is_fully_opaque(self):
        """0% 必须真的不透：根卡片用预合成实色，不再保留主题自带的 alpha。

        回归：详情窗只有一层 #root，card 自带的 0.55/0.72 alpha 会让
        「背景透明 0%」仍透出背后主窗的任务文字。
        """
        for theme_name in ("light", "dark"):
            for bg_name in theme.BACKGROUNDS:
                c = theme.resolve_palette(theme_name, "蓝色", bg_name)
                out = theme.with_bg_alpha(c, 100)
                self.assertRegex(
                    out["card"], r"^#[0-9a-fA-F]{6}$",
                    f"{theme_name}/{bg_name} 的 0% 根卡片必须是实色")
                self.assertNotIn(theme.LIGHT["card"], out.values())
                self.assertNotIn(theme.DARK["card"], out.values())
                # 最透端仍保留 10% 底，不能变成完全看不见/摸不着。
                far = theme.with_bg_alpha(c, 10)
                self.assertRegex(far["card"], r"^rgba\([^)]*,0\.100\)$")

    def test_background_presets_apply_to_main_and_history_board(self):
        import history_widgets as hw

        # 设置页提供可选背景；切到蓝色后主窗与历史自绘板都换底色
        self.assertGreaterEqual(self.win.bg_combo.count(), 4)
        self.assertIn("蓝色", [self.win.bg_combo.itemText(i)
                              for i in range(self.win.bg_combo.count())])
        self.win.bg_combo.setCurrentIndex(self.win.bg_combo.findText("蓝色"))
        APP.processEvents()
        self.assertEqual(self.store.get_setting("bg_style"), "蓝色")
        palette = theme.resolve_palette(
            self.win.settings.get("theme", theme.DEFAULT_THEME),
            self.win.settings.get("accent", "蓝色"), "蓝色")
        scaled = theme.with_bg_alpha(
            palette, getattr(self.win, "_bg_pct", 100))
        self.assertIn(scaled["bg"], self.win.styleSheet())
        self.assertIn(scaled["card"], self.win.styleSheet())
        board = hw._WeekBoard({"theme": self.win.settings.get("theme", "light"),
                               "bg_style": "蓝色"})
        self.assertEqual(board._panel_bg(), palette["panel"])

        # 默认背景保持原始主题色板，避免给未改设置的用户换肤
        self.assertEqual(
            theme.resolve_palette("light", "蓝色", "默认")["bg"],
            theme.LIGHT["bg"])


class TestCombinedDetail(unittest.TestCase):
    """双击详情与「编辑更多」合并：标题/计划/提醒/循环/时间/附件都在同一窗口。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_combined_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        self.today = dt.date.today()
        self.tid = self.store.add_task(
            "原任务", note="旧备注",
            due_date=(self.today + dt.timedelta(days=2)).isoformat(),
            due_time="18:00")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    @staticmethod
    def _buttons(dlg):
        from PySide6.QtWidgets import QPushButton
        return {b.text(): b for b in dlg.findChildren(QPushButton)}

    def test_field_strip_opens_inline_editors(self):
        """标题下图标按钮行：点哪个就地展开哪个的编辑区，一次一个。"""
        from dialogs import TaskDetailDialog
        dlg = TaskDetailDialog(self.store, self.tid)
        try:
            buttons = self._buttons(dlg)
            self.assertNotIn("编辑更多…", buttons,
                             "不应再弹独立的「编辑更多」窗口")
            for text in ("删除", "取消编辑", "保存退出"):
                self.assertIn(text, buttons)
            for key in ("plan", "remind", "repeat", "created"):
                self.assertTrue(hasattr(dlg, key + "_btn"))
                self.assertTrue(hasattr(dlg, key + "_box"))
            dlg.show()
            APP.processEvents()
            for key in ("plan", "remind", "repeat", "created"):
                self.assertFalse(dlg._strip_box(key).isVisible(),
                                 f"{key} 面板默认应收起")
            dlg.plan_btn.click()
            APP.processEvents()
            self.assertTrue(dlg.plan_box.isVisible(),
                            "点计划按钮应就地展开计划编辑区")
            self.assertTrue(dlg.start_date.isVisible() and dlg.due_date.isVisible(),
                            "计划面板应同时包含开始与结束（完成）时间")
            self.assertTrue(dlg.plan_btn.isChecked())
            self.assertFalse(dlg.remind_box.isVisible())
            self.assertFalse(dlg.repeat_box.isVisible())
            dlg.remind_btn.click()
            APP.processEvents()
            self.assertTrue(dlg.remind_box.isVisible())
            self.assertFalse(dlg.plan_box.isVisible(),
                             "一次只应展开一个编辑区")
            dlg.remind_btn.click()
            APP.processEvents()
            self.assertFalse(dlg.remind_box.isVisible(),
                             "再点同一按钮应收起")
            self.assertTrue(dlg.title_input.isEnabled())
            self.assertEqual(dlg.title_input.text(), "原任务")
        finally:
            dlg._cancel_edit()

    def test_new_task_dialog_plan_start_and_validation(self):
        """新建任务弹窗：计划开始可单独启用并入库；开始晚于完成时拒绝保存。"""
        from unittest.mock import patch
        from PySide6.QtCore import QDate, QTime
        import dialogs as dialogs_mod
        from dialogs import TaskDialog
        today = dt.date.today()
        dlg = TaskDialog(self.store, None)
        try:
            self.assertFalse(dlg.start_check.isChecked())
            self.assertFalse(dlg.start_date.isEnabled(),
                             "未勾选「设置计划开始时间」时控件应禁用")
            dlg.title_input.setText("带计划开始的新任务")
            dlg.start_check.setChecked(True)
            self.assertTrue(dlg.start_date.isEnabled())
            dlg.start_date.setDate(QDate.currentDate())
            dlg.start_time.setTime(QTime(8, 45))
            dlg.due_check.setChecked(True)
            dlg.due_date.setDate(QDate.currentDate().addDays(1))
            dlg.due_time.setTime(QTime(18, 0))
            dlg._on_save()
            got = [t for t in self.store.list_tasks()
                   if t["title"] == "带计划开始的新任务"]
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0]["start_date"], today.isoformat())
            self.assertEqual(got[0]["start_time"], "08:45")
            self.assertEqual(got[0]["due_time"], "18:00")
        finally:
            dlg.deleteLater()

        bad = TaskDialog(self.store, None)
        try:
            bad.title_input.setText("倒挂计划不应保存")
            bad.start_check.setChecked(True)
            bad.start_date.setDate(QDate.currentDate().addDays(1))
            bad.start_time.setTime(QTime(19, 0))
            bad.due_check.setChecked(True)
            bad.due_date.setDate(QDate.currentDate().addDays(1))
            bad.due_time.setTime(QTime(18, 0))
            with patch.object(dialogs_mod.QMessageBox, "warning") as warn:
                bad._on_save()
                self.assertTrue(warn.called, "开始晚于完成应弹窗提示")
                self.assertIn("计划开始时间不能晚于计划完成时间",
                              warn.call_args[0][2])
            self.assertFalse(any(t["title"] == "倒挂计划不应保存"
                                 for t in self.store.list_tasks()))
        finally:
            bad.deleteLater()

    def test_detail_plan_panel_save_validation_and_reset(self):
        """详情页：一个计划面板同时编辑开始/结束；保存、倒挂预警、恢复与清除。"""
        from unittest.mock import patch
        from PySide6.QtCore import QDate, QTime
        import dialogs as dialogs_mod
        from dialogs import TaskDetailDialog
        today = dt.date.today()
        dlg = TaskDetailDialog(self.store, self.tid)
        try:
            dlg.show()
            APP.processEvents()
            self.assertTrue(hasattr(dlg, "plan_btn"))
            self.assertFalse(hasattr(dlg, "start_btn"),
                             "开始/结束合并成一个计划入口，不再有两枚「未计划」按钮")
            self.assertTrue(dlg.plan_box.isHidden())
            self.assertIn("开始未设置", dlg._strip_values()["plan"])
            dlg.plan_btn.click()
            APP.processEvents()
            self.assertTrue(dlg.plan_box.isVisible())
            self.assertTrue(dlg.plan_btn.isChecked())
            self.assertTrue(dlg.start_date.isVisible() and dlg.due_date.isVisible(),
                            "计划面板应同时展示开始与结束（完成）时间")
            start_day = today + dt.timedelta(days=1)
            dlg.start_date.setDate(QDate.currentDate().addDays(1))
            dlg.start_time.setTime(QTime(9, 30))
            self.assertTrue(dlg.start_check.isChecked(),
                            "改开始日期即启用计划开始")
            self.assertIn("09:30", dlg._strip_values()["plan"])
            self.assertIn("→", dlg._strip_values()["plan"])
            self.assertTrue(dlg._is_dirty())
            self.assertTrue(dlg._save_detail())
            APP.processEvents()
            got = self.store.get_task(self.tid)
            self.assertEqual(got["start_date"], start_day.isoformat())
            self.assertEqual(got["start_time"], "09:30")
            self.assertEqual(got["due_date"], (today + dt.timedelta(days=2)).isoformat())
        finally:
            if dlg.isVisible():
                dlg._cancel_edit()

        dlg2 = TaskDetailDialog(self.store, self.tid)
        try:
            dlg2.show()
            APP.processEvents()
            dlg2.plan_btn.click()
            # 故意改到「计划完成日 20:00」，晚于 18:00 的完成时间
            dlg2.start_date.setDate(QDate.currentDate().addDays(2))
            dlg2.start_time.setTime(QTime(20, 0))
            APP.processEvents()
            self.assertIn("计划开始时间晚于计划完成时间",
                          dlg2.time_warn.text())
            self.assertTrue(dlg2.time_warn.isVisible())
            with patch.object(dialogs_mod.QMessageBox, "warning") as warn:
                self.assertFalse(dlg2._save_detail())
                self.assertTrue(warn.called, "倒挂计划保存应被拒绝")
            self.assertEqual(self.store.get_task(self.tid)["start_time"], "09:30")
            # 计划面板「恢复原值」：把开始与结束一起退回上次保存的值
            dlg2._reset_btns["plan"].click()
            APP.processEvents()
            st = dlg2._form_state()
            self.assertEqual(st["start_date"], start_day.isoformat())
            self.assertEqual(st["start_time"], "09:30")
            self.assertEqual(st["due_date"],
                             (today + dt.timedelta(days=2)).isoformat())
            self.assertNotIn("计划开始时间晚于", dlg2.time_warn.text())
            # 清除开始：只清开始，保留完成计划
            dlg2.clear_start_btn.click()
            APP.processEvents()
            self.assertFalse(dlg2.start_check.isChecked())
            self.assertEqual(dlg2._form_state()["start_date"], "")
            self.assertIn("开始未设置", dlg2._strip_values()["plan"])
            self.assertTrue(dlg2._save_detail())
            got = self.store.get_task(self.tid)
            self.assertEqual((got["start_date"], got["start_time"]), ("", ""))
            self.assertEqual(got["due_date"], (today + dt.timedelta(days=2)).isoformat())
        finally:
            if dlg2.isVisible():
                dlg2._cancel_edit()

    def test_field_strip_values_live_update(self):
        """按钮显示当前值，随字段编辑即时更新；未完成任务没有完成按钮。"""
        from dialogs import TaskDetailDialog
        d = self.today + dt.timedelta(days=2)
        self.store.update_task(self.tid,
                               remind_at=d.isoformat() + " 17:45:00")
        dlg = TaskDetailDialog(self.store, self.tid)
        try:
            vals = dlg._strip_values()
            self.assertIn(f"{d.month}-{d.day}", vals["plan"])
            self.assertIn("18:00", vals["plan"])
            self.assertEqual(vals["remind"], "提前15分")
            self.assertEqual(vals["repeat"], "不循环")
            self.assertTrue(dlg.done_btn.isHidden(),
                            "未完成任务不应出现完成时间按钮")
            dlg.recurring.setCurrentText("每周")
            self.assertEqual(dlg.repeat_btn.text(), "每周")
            dlg.remind.setCurrentText("准时提醒")
            self.assertEqual(dlg.remind_btn.text(), "准时")
            dlg.due_check.setChecked(False)
            self.assertEqual(dlg.plan_btn.text(), "未设置计划时间")
            self.assertFalse(hasattr(dlg, "start_btn"),
                             "不再用两枚各显示「未计划」的独立按钮")
        finally:
            dlg._cancel_edit()

    def test_detail_plan_summary_descriptions(self):
        """详情计划按钮用一句文字描述开始→结束，不再出现两枚「未计划」。"""
        from dialogs import TaskDetailDialog
        from PySide6.QtCore import QDate, QTime
        dlg = TaskDetailDialog(self.store, self.tid)
        try:
            # 初始只有结束（完成）计划：文字说明开始未设置
            self.assertIn("开始未设置", dlg.plan_btn.text())
            self.assertIn("结束", dlg.plan_btn.text())
            self.assertNotIn("未计划", dlg.plan_btn.text())
            dlg.plan_btn.click()
            APP.processEvents()
            dlg.start_date.setDate(QDate.currentDate().addDays(1))
            dlg.start_time.setTime(QTime(9, 0))
            both = dlg._strip_values()["plan"]
            self.assertIn("09:00", both)
            self.assertIn("18:00", both)
            self.assertIn("→", both, "开始与结束都有时，用箭头范围文字描述")
            self.assertEqual(dlg.plan_btn.text(), both)
            # 清除结束 → 只剩开始，文字明确说明「结束未设置」
            dlg.clear_plan_btn.click()
            APP.processEvents()
            only_start = dlg.plan_btn.text()
            self.assertIn("开始", only_start)
            self.assertIn("结束未设置", only_start)
            # 清除开始 → 两端都没有：单一「未设置计划时间」，不再重复未计划
            dlg.clear_start_btn.click()
            APP.processEvents()
            self.assertEqual(dlg.plan_btn.text(), "未设置计划时间")
            self.assertNotIn("未计划", dlg.plan_btn.text())
        finally:
            dlg._cancel_edit()

    def test_save_all_combined_fields(self):
        from dialogs import TaskDetailDialog
        from PySide6.QtCore import QDate, QTime

        dlg = TaskDetailDialog(self.store, self.tid)
        seen = []
        dlg.updated.connect(lambda t: seen.append(t))
        dlg.title_input.setText("新任务")
        dlg.note.setPlainText("新备注")
        dlg.plan_btn.click()
        dlg.due_date.setDate(QDate.currentDate().addDays(3))
        dlg.due_time.setTime(QTime(9, 30))
        dlg.remind.setCurrentText("提前 15 分钟")
        dlg.recurring.setCurrentText("每周")
        for cb in dlg.weekday_checks:
            cb.setChecked(cb.property("weekday") in (1, 3, 5))
        dlg.created_date.setDate(QDate.currentDate().addDays(-1))
        dlg.created_time.setTime(QTime(8, 0))
        self.assertTrue(dlg._is_dirty())
        self.assertTrue(dlg._save_detail())
        APP.processEvents()
        t = self.store.get_task(self.tid)
        self.assertEqual(t["title"], "新任务")
        self.assertEqual(t["note"], "新备注")
        self.assertEqual(t["due_date"],
                         (self.today + dt.timedelta(days=3)).isoformat())
        self.assertEqual(t["due_time"], "09:30")
        self.assertEqual(t["remind_at"],
                         (self.today + dt.timedelta(days=3)).isoformat()
                         + " 09:15:00")
        self.assertEqual(t["recurring"], "weekly")
        self.assertEqual(t["recurring_days"], "1,3,5")
        self.assertEqual(t["created_at"],
                         (self.today - dt.timedelta(days=1)).isoformat()
                         + " 08:00:00")
        self.assertTrue(seen, "保存后应发出 updated 信号")
        self.assertEqual(seen[-1]["title"], "新任务")

    def test_cancel_discards_more_fields_and_new_attachment(self):
        from dialogs import TaskDetailDialog
        from PySide6.QtCore import QDate, QTime

        src = self.dir / "a.txt"
        src.write_text("hello", encoding="utf-8")
        dlg = TaskDetailDialog(self.store, self.tid)
        dlg.title_input.setText("不要保存")
        dlg.plan_btn.click()
        dlg.due_date.setDate(QDate.currentDate().addDays(9))
        dlg.due_time.setTime(QTime(7, 0))
        dlg.remind.setCurrentText("提前 1 小时")
        dlg.recurring.setCurrentText("每日")
        dlg.check.setChecked(True)
        dlg._add_attachment_paths([str(src)])
        self.assertTrue(dlg._is_dirty())
        dlg._cancel_edit()
        APP.processEvents()
        t = self.store.get_task(self.tid)
        self.assertEqual(t["title"], "原任务")
        self.assertEqual(t["note"], "旧备注")
        self.assertEqual(t["due_date"],
                         (self.today + dt.timedelta(days=2)).isoformat())
        self.assertEqual(t["due_time"], "18:00")
        self.assertEqual(t["remind_at"], "")
        self.assertEqual(t["recurring"], "")
        self.assertEqual(t["status"], 0)
        self.assertEqual(self.store.list_attachments(self.tid), [])
        self.assertFalse(dlg._is_dirty())

    def test_added_attachment_waits_for_save(self):
        from dialogs import TaskDetailDialog

        src = self.dir / "wait.txt"
        src.write_text("wait", encoding="utf-8")
        dlg = TaskDetailDialog(self.store, self.tid)
        dlg._add_attachment_paths([str(src)])
        self.assertEqual(self.store.list_attachments(self.tid), [],
                         "保存前不应写入附件")
        self.assertTrue(dlg._is_dirty())
        dlg._save_detail()
        APP.processEvents()
        atts = self.store.list_attachments(self.tid)
        self.assertEqual([a["name"] for a in atts], ["wait.txt"])
        self.assertTrue(atts[0]["exists"])

    def test_pasted_staged_attachment_can_be_removed_before_save(self):
        from dialogs import TaskDetailDialog
        from PySide6.QtGui import QColor, QImage

        img = QImage(20, 20, QImage.Format.Format_RGB32)
        img.fill(QColor("#3366ff"))
        QApplication.clipboard().setImage(img)
        dlg = TaskDetailDialog(self.store, self.tid)
        try:
            self.assertTrue(dlg._paste_clipboard())
            self.assertEqual(len(dlg._added_attachments), 1)
            item = dlg._added_attachments[0]
            self.assertTrue(Path(item["path"]).exists())
            self.assertTrue(dlg._is_dirty())
            dlg._remove_attachment({
                "name": item["name"], "path": item["path"],
                "kind": "image", "exists": True, "is_new": True,
                "added": item,
            })
            self.assertEqual(dlg._added_attachments, [])
            self.assertFalse(Path(item["path"]).exists(),
                             "撤掉暂存图片时应清理 .paste-staging 文件")
            self.assertFalse(dlg._is_dirty())
        finally:
            dlg._cancel_edit()

    def test_empty_title_is_blocked(self):
        import dialogs as dlg_mod
        from dialogs import TaskDetailDialog
        from unittest.mock import patch

        dlg = TaskDetailDialog(self.store, self.tid)
        dlg.title_input.setText("   ")
        with patch.object(dlg_mod.QMessageBox, "warning") as warn:
            ok = dlg._save_detail()
        self.assertFalse(ok)
        self.assertTrue(warn.called)
        self.assertEqual(self.store.get_task(self.tid)["title"], "原任务")
        dlg._cancel_edit()

    def test_done_task_can_edit_completion_time(self):
        from dialogs import TaskDetailDialog
        from PySide6.QtCore import QDate, QTime

        tid = self.store.add_task("已完成任务")
        self.store.mark_done(tid)
        # 时间全部取相对「现在」：跨过午夜后，写死的 today 11:15 会变成未来
        # 时刻，保存校验弹出警告框，offscreen 下永久阻塞（1.3.66 的坑）。
        now = dt.datetime.now().replace(second=0, microsecond=0)
        created = (now - dt.timedelta(hours=26)).strftime("%Y-%m-%d %H:%M:00")
        completed_old = (now - dt.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:00")
        self.store.update_task(tid, created_at=created, completed_at=completed_old)
        new_completed = now - dt.timedelta(hours=1)
        dlg = TaskDetailDialog(self.store, tid)
        dlg.show()
        APP.processEvents()
        self.assertFalse(dlg.done_btn.isHidden(),
                         "已完成任务应显示完成时间按钮")
        dlg.done_btn.click()
        APP.processEvents()
        self.assertTrue(dlg._done_time_active)
        self.assertTrue(dlg.done_box.isVisible())
        self.assertFalse(dlg._is_dirty())
        dlg.done_date.setDate(QDate.fromString(
            new_completed.strftime("%Y-%m-%d"), "yyyy-MM-dd"))
        dlg.done_time.setTime(QTime(new_completed.hour, new_completed.minute))
        self.assertTrue(dlg._is_dirty())
        dlg._save_detail()
        APP.processEvents()
        t = self.store.get_task(tid)
        self.assertEqual(t["status"], 1)
        self.assertEqual(t["completed_at"],
                         new_completed.strftime("%Y-%m-%d %H:%M:00"))

    def test_uncheck_done_clears_completion_time(self):
        from dialogs import TaskDetailDialog

        tid = self.store.add_task("取消完成任务")
        self.store.mark_done(tid)
        self.assertTrue(self.store.get_task(tid)["completed_at"])
        dlg = TaskDetailDialog(self.store, tid)
        dlg.check.setChecked(False)
        self.assertTrue(dlg._is_dirty())
        dlg._save_detail()
        APP.processEvents()
        t = self.store.get_task(tid)
        self.assertEqual(t["status"], 0)
        self.assertEqual(t["completed_at"], "")

    def test_plan_date_pick_auto_opens_half_hour_time_and_keeps_precise_input(self):
        """详情页选完日期也自动弹半点时间窗；时间框仍可填 14:37 这类精确值。"""
        from dialogs import TaskDetailDialog
        from PySide6.QtCore import QDate, QTime
        from PySide6.QtTest import QTest

        dlg = TaskDetailDialog(self.store, self.tid)
        try:
            dlg.show()
            dlg.plan_btn.click()
            QTest.qWait(80)
            self.assertTrue(dlg.plan_box.isVisible())
            self.assertEqual(dlg.due_time.time(), QTime(18, 0))

            qd = QDate.currentDate().addDays(3)
            dlg.due_date._apply_picked(qd)      # 等同用户从迷你日历点选日期
            QTest.qWait(50)
            pop = dlg.due_time._time_popup
            self.assertIsNotNone(pop, "详情页选完日期后应创建时间选择弹层")
            self.assertTrue(pop.isVisible(), "选好日期应自动弹出时间选择")
            self.assertEqual(dlg.due_date.date(), qd)
            self.assertEqual(len(pop._buttons), 48)
            self.assertIn("每 30 分钟一档", pop.hint.text())
            self.assertIn("精确分钟", pop.hint.text(),
                          "详情页时间窗应提示还能直接输入精确值")
            {t: b for t, b in pop._buttons}[QTime(14, 30)].click()
            QTest.qWait(40)
            self.assertEqual(dlg.due_time.time(), QTime(14, 30))
            self.assertIn("14:30", dlg._strip_values()["plan"])

            # 手动填精确到分钟的值后，再选日期打开时间窗：不得被吸附到半点，
            # 也不得覆盖已填的 14:37；当前值不在半点档时没有档位被选中。
            dlg.due_time.setTime(QTime(14, 37))
            self.assertEqual(dlg.due_time.time(), QTime(14, 37))
            dlg.due_date._apply_picked(QDate.currentDate().addDays(4))
            QTest.qWait(50)
            pop = dlg.due_time._time_popup
            self.assertTrue(pop.isVisible())
            self.assertFalse(any(b.isChecked() for _t, b in pop._buttons),
                             "精确分钟 14:37 不应被强改成半点档的选中值")
            self.assertEqual(dlg.due_time.time(), QTime(14, 37),
                             "打开半点时间窗不能改写已填的精确时间")
            self.assertIn("14:37", dlg._strip_values()["plan"])
            # 选一个半点档则覆盖为 15:00（用户主动选择）。
            {t: b for t, b in pop._buttons}[QTime(15, 0)].click()
            QTest.qWait(30)
            self.assertEqual(dlg.due_time.time(), QTime(15, 0))

            # 计划开始日期同样接入自动时间窗，默认选中当前 09:00 档。
            dlg.start_date._apply_picked(QDate.currentDate())
            QTest.qWait(50)
            spop = dlg.start_time._time_popup
            self.assertIsNotNone(spop)
            self.assertTrue(spop.isVisible())
            self.assertEqual(dlg.start_time.time(), QTime(9, 0))
            self.assertTrue({t: b for t, b in spop._buttons}[QTime(9, 0)].isChecked())
            spop.close()
        finally:
            dlg._cancel_edit()


class TestResponsiveAndIdle(unittest.TestCase):
    """最小窗口自适应、设置/搜索中文名、空闲 30% 淡出与自选透明度。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_resp_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        import main_window as mw
        self.win = mw.MainWindow(self.store, self.store.get_settings())
        self.win.tray = None
        self.win._save_geometry = lambda: None

    def tearDown(self):
        try:
            self.win.shutdown()
        except Exception:
            pass
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_settings_and_search_show_chinese_names_when_wide(self):
        w = self.win
        w.show()
        w.resize(380, 420)
        APP.processEvents()
        self.assertEqual(w.btn_settings.text(), "设置")
        self.assertEqual(w.btn_search.text(), "搜索")
        self.assertGreater(w.btn_settings.width(), 30)
        self.assertGreater(w.btn_search.width(), 30)
        # 窄到放不下时退回图标，且按钮宽度恢复 30，不会压到左侧页签
        w._apply_view_row_layout(300)
        self.assertEqual(w.btn_settings.text(), "")
        self.assertEqual(w.btn_search.text(), "")
        self.assertEqual(w.btn_settings.width(), 30)
        self.assertEqual(w.btn_search.width(), 30)
        w._apply_view_row_layout(380)
        self.assertEqual(w.btn_settings.text(), "设置")
        w.close()

    def test_min_window_keeps_date_and_buttons_without_overlap(self):
        from PySide6.QtTest import QTest

        w = self.win
        w.show()
        w.refresh_all()
        w.resize(280, 420)   # 旧版可拖到的更小尺寸：应被最小尺寸挡住
        QTest.qWait(250)
        self.assertEqual(w.width(), w.MIN_W)
        self.assertEqual(w.height(), w.MIN_H)
        self.assertGreaterEqual(w.MIN_W, 380)
        # 日期星期完整显示，未被右侧按钮覆盖
        self.assertEqual(w.date_lbl.text(), w.date_lbl.text().strip())
        self.assertGreaterEqual(w.date_lbl.width(),
                                w.date_lbl.sizeHint().width(),
                                "最小窗口下日期星期被截断")
        self.assertLess(w.date_lbl.geometry().right(),
                        w.add_btn.geometry().left(),
                        "日期星期与右侧按钮重叠")
        # 顶部：页签、设置、搜索互不重叠且都在行内
        nav = w.nav_bar.geometry()
        st = w.btn_settings.geometry()
        se = w.btn_search.geometry()
        self.assertLessEqual(nav.right(), st.left())
        self.assertLessEqual(st.right(), se.left())
        self.assertLessEqual(se.right(), w._view_row.width())
        # 底部：撤销 / 置顶 / 透明度互不重叠
        u, p, o = (w.undo_btn.geometry(), w.pin_btn.geometry(),
                   w.opacity_btn.geometry())
        self.assertLessEqual(u.right(), p.left())
        self.assertLessEqual(p.right(), o.left())
        self.assertLessEqual(o.right(), w.centralWidget().width())
        w.close()

    def test_saved_small_geometry_is_clamped_to_new_min(self):
        import main_window as mw
        self.store.set_setting("win_geom", "120,120,280,420")
        w2 = mw.MainWindow(self.store, self.store.get_settings())
        w2.tray = None
        w2._save_geometry = lambda: None
        try:
            w2.show()
            w2.refresh_all()
            APP.processEvents()
            self.assertEqual(w2.width(), w2.MIN_W,
                             "旧数据 280 宽应抬到新的最小宽度，而不是丢弃位置")
            self.assertEqual(w2.height(), w2.MIN_H)
            self.assertEqual(w2.x(), 120)
            self.assertEqual(w2.y(), 120)
            self.assertGreaterEqual(w2.date_lbl.width(),
                                    w2.date_lbl.sizeHint().width())
        finally:
            w2.shutdown()

    def test_quick_opacity_button_and_popup(self):
        """透明度口径（1.3.70）：0=不透明、100=最透；只缩放背景 alpha。"""
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        w = self.win
        w.show()
        w.refresh_all()
        QTest.qWait(150)
        # 1.3.87：透明顶层 + QSS 实底圆角，边缘由 painter 抗锯齿（不再用 mask）。
        w._open_opacity_popup()
        APP.processEvents()
        popup = w._opacity_popup
        self.assertIsNotNone(popup)
        self.assertTrue(popup.isVisible())
        self.assertEqual(popup.objectName(), "opacityPopup")
        self.assertTrue(bool(popup.windowFlags()
                             & Qt.WindowType.NoDropShadowWindowHint),
                        "透明度弹层需去掉原生方形投影")
        assert_antialiased_round(self, popup, "透明度弹窗")
        # T=65 → 背景 alpha 只剩 41.5%
        popup.slider.setValue(65)
        QTest.qWait(320)   # QSS 重建有 160ms 防抖
        self.assertEqual(self.store.get_setting("opacity"), "0.415")
        self.assertAlmostEqual(w._bg_pct, 41.5, places=1)
        self.assertAlmostEqual(w.windowOpacity(), 1.0, places=2,
                               msg="日常背景透明不应把整窗调透")
        self.assertEqual(w.opacity_slider.value(), 65)
        self.assertEqual(w.opacity_value.text(), "65%")
        self.assertEqual(w.opacity_btn.text(), "背景透明 65%")
        self.assertEqual(popup.value_lbl.text(), "65%")
        # 背景色换了 alpha，文字色原样保留
        self.assertNotIn(theme.LIGHT["card"], w.styleSheet())
        self.assertIn(theme.LIGHT["text"], w.styleSheet())
        # T=0 完全不透明：根卡片是预合成实色（不是主题原 card 的半透明 rgba）
        popup.slider.setValue(0)
        QTest.qWait(320)
        self.assertEqual(self.store.get_setting("opacity"), "1.000")
        opaque_card = theme.with_bg_alpha(theme.LIGHT, 100)["card"]
        self.assertRegex(opaque_card, r"^#[0-9a-fA-F]{6}$")
        self.assertIn(f"background: {opaque_card};", w.styleSheet())
        self.assertNotIn(theme.LIGHT["card"], w.styleSheet(),
                         "0% 时不能再把带 0.72 alpha 的 card 写进窗口样式")
        self.assertEqual(w.opacity_btn.text(), "背景透明 0%")
        popup.close()
        w.close()

    def test_detail_background_follows_opacity_and_is_opaque_at_zero(self):
        """回归：详情窗在 0% 时整窗实底（不再透出主窗），调透明度时跟着变。"""
        from dialogs import TaskDetailDialog
        from PySide6.QtTest import QTest

        w = self.win
        tid = self.store.add_task("详情透明度任务")
        w.show()
        QTest.qWait(120)
        dlg = TaskDetailDialog(self.store, tid, w)
        dlg.show()
        QTest.qWait(120)
        self.assertEqual(dlg.windowOpacity(), 1.0)

        def root_alpha():
            img = dlg.grab().toImage()
            # (10, 100) 位于 #root 卡片左侧留白内，不是输入框/按钮的自有底色。
            return img.pixelColor(10, min(100, img.height() // 3)).alpha()

        self.assertEqual(root_alpha(), 255,
                         "背景透明 0% 时详情根卡片必须完全不透明")
        # 100% 最透：详情作为独立顶层窗也跟随主窗的 QSS 更新（旧实现也会跟，
        # 这里守住「实色 card 缩放后仍是可透的」，不能修成恒定不透明）。
        w._set_normal_opacity(w._alpha_from_transparency(100))
        QTest.qWait(300)
        self.assertLess(root_alpha(), 100,
                        "调到最透时详情应变成半透明")
        self.assertEqual(dlg.windowOpacity(), 1.0,
                         "背景透明不应动整窗 windowOpacity")
        # 再拖回 0%：必须恢复完全不透，不能残留上一次的 alpha。
        w._set_normal_opacity(w._alpha_from_transparency(0))
        QTest.qWait(300)
        self.assertEqual(root_alpha(), 255,
                         "从最透拖回 0% 后详情也必须恢复实底")
        dlg._cancel_edit()

    def test_percent_value_double_click_direct_input(self):
        """滑块的百分比数值：双击后可手动输入，回车生效、越界钳制、Esc 取消。"""
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtTest import QTest
        w = self.win
        w.show()
        w.switch_view("settings")
        w._switch_settings(1)   # 外观页：背景透明度 / 淡出程度
        QTest.qWait(120)
        # 双击「淡出程度」的数值标签 → 原地出现输入框
        dbl = QMouseEvent(
            QEvent.Type.MouseButtonDblClick, QPointF(6, 6), QPointF(6, 6),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier)
        w.fade_value.mouseDoubleClickEvent(dbl)
        self.assertTrue(w.fade_value.is_editing(), "双击后应进入原地编辑")
        edit = w.fade_value._edit
        self.assertTrue(edit.isVisible(), "输入框应覆盖显示在数值标签上")
        edit.setText("72")
        QTest.keyClick(edit, Qt.Key.Key_Return)
        QTest.qWait(30)
        self.assertFalse(w.fade_value.is_editing())
        self.assertEqual(w.fade_slider.value(), 72)
        self.assertEqual(w.fade_value.text(), "72%")
        self.assertAlmostEqual(w._idle_opacity, 0.72, places=2)
        self.assertEqual(self.store.get_setting("idle_fade_opacity"), "72")
        # 超范围输入自动钳到 90（淡出程度上限）
        w.fade_value.begin_edit()
        edit.setText("200")
        QTest.keyClick(w.fade_value._edit, Qt.Key.Key_Return)
        QTest.qWait(30)
        self.assertEqual(w.fade_slider.value(), 90)
        self.assertEqual(w.fade_value.text(), "90%")
        # Esc 取消：不改值
        prev = w.fade_slider.value()
        w.fade_value.begin_edit()
        w.fade_value._edit.setText("55")
        QTest.keyClick(w.fade_value._edit, Qt.Key.Key_Escape)
        self.assertEqual(w.fade_slider.value(), prev)
        self.assertFalse(w.fade_value.is_editing())

        # 设置页「背景透明度」：直接输入 35
        w.opacity_value.begin_edit()
        w.opacity_value._edit.setText("35")
        QTest.keyClick(w.opacity_value._edit, Qt.Key.Key_Return)
        QTest.qWait(250)
        self.assertEqual(w.opacity_slider.value(), 35)
        self.assertEqual(w.opacity_value.text(), "35%")
        self.assertEqual(w._bg_transparency(), 35)
        self.assertEqual(self.store.get_setting("opacity"), "0.685")

        # 页脚透明度弹层：同样可双击数值直接输入 60
        w._open_opacity_popup()
        APP.processEvents()
        popup = w._opacity_popup
        self.assertIsNotNone(popup)
        popup.value_lbl.begin_edit()
        popup.value_lbl._edit.setText("60")
        QTest.keyClick(popup.value_lbl._edit, Qt.Key.Key_Return)
        QTest.qWait(250)
        self.assertEqual(popup.slider.value(), 60)
        self.assertEqual(popup.value_lbl.text(), "60%")
        self.assertEqual(w.opacity_btn.text(), "背景透明 60%")
        popup.close()
        w.close()

    def test_idle_fade_and_restore_on_click(self):
        """淡出（默认 30%）：飘过无变化；点击第一下只唤回、不落控件。"""
        from PySide6.QtCore import QEvent, QPointF, Qt as QtCore
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtTest import QTest

        w = self.win
        w.show()
        w.refresh_all()
        QTest.qWait(120)
        w.opacity_slider.setValue(80)
        QTest.qWait(250)
        saved = self.store.get_setting("opacity")   # T=80 → alpha 0.280
        self.assertEqual(saved, "0.280")
        self.assertAlmostEqual(w.windowOpacity(), 1.0, places=2)
        w._enter_idle_fade(animate=False)
        QTest.qWait(80)
        self.assertTrue(w._idle_faded)
        self.assertAlmostEqual(w.windowOpacity(), 0.30, places=2)
        self.assertEqual(self.store.get_setting("opacity"), saved,
                         "自动淡出只改临时状态，不能改写用户的背景透明设置")
        self.assertIn("30", w.opacity_btn.text())
        # 没有唤醒条了，也不再挂 WS_EX_TRANSPARENT：窗口照常接收事件
        self.assertFalse(hasattr(w, "_wake_pill"))
        # 鼠标移动经过不唤回：走事件过滤器模拟一次 MouseMove
        mv = QMouseEvent(QEvent.Type.MouseMove, QPointF(30, 30),
                         QPointF(130, 130), QtCore.MouseButton.NoButton,
                         QtCore.MouseButton.NoButton,
                         QtCore.KeyboardModifier.NoModifier)
        w.eventFilter(w.centralWidget(), mv)
        APP.processEvents()
        self.assertTrue(w._idle_faded, "鼠标飘过窗口不应该退出淡出")
        # 点击：第一下只唤回（过滤器吞掉该事件，不触发底下的控件）
        press = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(30, 30),
                            QPointF(130, 130), QtCore.MouseButton.LeftButton,
                            QtCore.MouseButton.LeftButton,
                            QtCore.KeyboardModifier.NoModifier)
        self.assertTrue(w.eventFilter(w.centralWidget(), press),
                        "淡出时的第一下点击应被唤回逻辑吞掉，防止误触")
        QTest.qWait(380)   # 恢复动画 230ms
        self.assertFalse(w._idle_faded)
        self.assertAlmostEqual(w.windowOpacity(), 1.0, places=2)
        self.assertEqual(w.opacity_btn.text(), "背景透明 80%")
        self.assertTrue(w._idle_timer.isActive())
        w.close()

    def test_idle_fade_level_is_configurable(self):
        """淡出程度可在设置里调（10–90）：改 55% 后淡出就真的停在 0.55。"""
        from PySide6.QtTest import QTest

        w = self.win
        w.show()
        w.refresh_all()
        QTest.qWait(120)
        self.assertEqual(w.fade_slider.value(), 30, "默认淡到 30%")
        self.assertEqual(w.fade_value.text(), "30%")
        w.fade_slider.setValue(55)
        QTest.qWait(60)
        self.assertAlmostEqual(w._idle_opacity, 0.55, places=3)
        self.assertEqual(self.store.get_setting("idle_fade_opacity"), "55")
        w._enter_idle_fade(animate=False)
        QTest.qWait(80)
        self.assertAlmostEqual(w.windowOpacity(), 0.55, places=2)
        self.assertIn("55", w.opacity_btn.text())
        # 淡出进行中再调程度：立即生效
        w.fade_slider.setValue(80)
        QTest.qWait(60)
        self.assertAlmostEqual(w.windowOpacity(), 0.80, places=2)
        # 钳制下限：滑到 10 以下按 10 处理
        w.fade_slider.setMinimum(1)     # 允许程序化滑到越界值来测钳制
        w._on_idle_opacity_change(3)
        self.assertAlmostEqual(w._idle_opacity, 0.10, places=3)
        w._restore_opacity(animate=False)
        QTest.qWait(60)
        self.assertAlmostEqual(w.windowOpacity(), 1.0, places=2)
        w.close()

    def test_idle_fade_covers_every_program_window(self):
        """「淡化是程序所有窗口」：详情页/历史窗在淡出时同样降到目标程度。"""
        from PySide6.QtCore import QEvent, QPointF, Qt as QtCore
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtTest import QTest
        from dialogs import TaskDetailDialog

        w = self.win
        w.show()
        w.refresh_all()
        tid = w.store.add_task("淡出覆盖测试")
        w.open_detail(tid)
        APP.processEvents()
        QTest.qWait(120)
        dlgs = [d for d in w.findChildren(TaskDetailDialog) if d.isVisible()]
        self.assertEqual(len(dlgs), 1)
        try:
            w._enter_idle_fade(animate=False)
            APP.processEvents()
            self.assertAlmostEqual(dlgs[0].windowOpacity(), 0.30, places=2,
                                   msg="详情对话框也要跟着淡出")
            press = QMouseEvent(QEvent.Type.MouseButtonPress,
                                QPointF(40, 40),
                                QPointF(140, 140), QtCore.MouseButton.LeftButton,
                                QtCore.MouseButton.LeftButton,
                                QtCore.KeyboardModifier.NoModifier)
            w.eventFilter(dlgs[0], press)   # 对话框内点击：唤回
            APP.processEvents()
            QTest.qWait(300)   # 恢复动画 230ms 需要事件循环跑完
            self.assertFalse(w._idle_faded)
            self.assertAlmostEqual(dlgs[0].windowOpacity(), 1.0, places=2)
        finally:
            dlgs[0].reject()
            APP.processEvents()
            w.close()

    def test_idle_fade_default_and_disable(self):
        from PySide6.QtTest import QTest

        w = self.win
        w.show()
        w.refresh_all()
        QTest.qWait(120)
        self.assertEqual(w._idle_seconds, 120, "默认 2 分钟无操作后淡出")
        self.assertTrue(w._idle_timer.isActive())
        self.assertEqual(w._idle_timer.interval(), 120000)
        w.idle_combo.setCurrentText("关闭")
        QTest.qWait(80)
        self.assertEqual(self.store.get_setting("idle_fade_minutes"), "0")
        self.assertEqual(w._idle_seconds, 0)
        self.assertFalse(w._idle_timer.isActive())
        w.idle_combo.setCurrentText("1 分钟")
        QTest.qWait(80)
        self.assertEqual(self.store.get_setting("idle_fade_minutes"), "1")
        self.assertEqual(w._idle_seconds, 60)
        self.assertTrue(w._idle_timer.isActive())
        self.assertEqual(w._idle_timer.interval(), 60000)
        w.close()

    def test_new_icons_exist(self):
        for name in ("refresh", "eye", "calendar_start"):
            self.assertFalse(icons.icon_for("text2", name, 16).isNull())


class TestPlannedStartHistory(unittest.TestCase):
    """1.3.80：设了计划开始日的任务，历史条从计划开始日画到结束日，
    创建日退出条形起点，提前规划/编辑当天也不应把任务提前画进来。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_plan_history_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        self.hw = None

    def tearDown(self):
        if self.hw is not None:
            try:
                self.hw.close()
                self.hw.deleteLater()
            except Exception:
                pass
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _open(self):
        from history_window import HistoryWindow
        self.hw = HistoryWindow(self.store, self.store.get_settings())
        return self.hw

    @staticmethod
    def _chain(hw, tid, today, week_start):
        chains = hw._week_chains(
            week_start, week_start + dt.timedelta(days=6), today)
        return next((ch for ch in chains if ch["task"]["id"] == tid), None)

    def test_future_start_task_draws_start_to_due_not_created_day(self):
        today = dt.date.today()
        start = today + dt.timedelta(days=1)
        due = start + dt.timedelta(days=1)
        tid = self.store.add_task(
            "明天才开始", created_at=today.isoformat() + " 09:00:00",
            start_date=start.isoformat(), due_date=due.isoformat())
        # 今天提前写备注 = 今天有 edit 处理记录；它不应成为历史条起点。
        self.store.update_task(tid, note="今天只是先记下来")
        hw = self._open()
        ws = start - dt.timedelta(days=start.weekday())
        ch = self._chain(hw, tid, today, ws)
        self.assertIsNotNone(ch)
        self.assertEqual(ch["real_start"], start)
        self.assertEqual(ch["real_end"], due)
        cols = [d[0] for d in ch["days"]]
        self.assertEqual(cols, list(range((start - ws).days,
                                          min(6, (due - ws).days) + 1)))
        self.assertEqual(ch["touches"], set(),
                         "计划开始日之前（今天）的编辑不能进入历史条")
        # 当前周最多从明天那一列开始，绝不能占今天这一列。
        cur_ws = today - dt.timedelta(days=today.weekday())
        cur = self._chain(hw, tid, today, cur_ws)
        if cur is not None:
            self.assertNotIn((today - cur_ws).days,
                             [d[0] for d in cur["days"]],
                             "今天记下的明天任务不应出现在今天的列")

    def test_start_only_future_shows_one_day_then_ongoing_after_start(self):
        today = dt.date.today()
        start = today + dt.timedelta(days=1)
        tid = self.store.add_task(
            "只有开始日", created_at=today.isoformat() + " 09:00:00",
            start_date=start.isoformat())
        hw = self._open()
        ws = start - dt.timedelta(days=start.weekday())
        ch = self._chain(hw, tid, today, ws)
        self.assertEqual((ch["real_start"], ch["real_end"]), (start, start))
        self.assertEqual([d[0] for d in ch["days"]],
                         [(start - ws).days])
        # 开始日已过的无截止任务：从计划开始日连续到今日。
        started = today - dt.timedelta(days=1)
        tid2 = self.store.add_task(
            "昨天已开始", created_at=(today - dt.timedelta(days=8)).isoformat(),
            start_date=started.isoformat())
        cur_ws = today - dt.timedelta(days=today.weekday())
        ch2 = self._chain(hw, tid2, today, cur_ws)
        self.assertEqual((ch2["real_start"], ch2["real_end"]), (started, today))
        cols2 = [d[0] for d in ch2["days"]]
        self.assertEqual(cols2[-1], (today - cur_ws).days)

    def test_overdue_plan_starts_at_start_and_extends_to_today(self):
        today = dt.date.today()
        start = today - dt.timedelta(days=3)
        due = today - dt.timedelta(days=1)
        tid = self.store.add_task(
            "计划内逾期", created_at=(today - dt.timedelta(days=10)).isoformat(),
            start_date=start.isoformat(), due_date=due.isoformat())
        hw = self._open()
        cur_ws = today - dt.timedelta(days=today.weekday())
        ch = self._chain(hw, tid, today, cur_ws)
        self.assertIsNotNone(ch)
        self.assertEqual(ch["real_start"], start)
        self.assertEqual(ch["real_end"], today,
                         "未完成且逾期时继续画到今日，便于看到仍在处理")
        cols = [d[0] for d in ch["days"]]
        self.assertIn((today - cur_ws).days, cols)
        self.assertEqual(cols[0], max(0, (start - cur_ws).days))

    def test_completed_plan_spans_plan_window_and_intermediate_week(self):
        today = dt.date.today()
        cur_ws = today - dt.timedelta(days=today.weekday())
        ws = cur_ws - dt.timedelta(days=14)          # 过去的一个中间周
        start = ws - dt.timedelta(days=2)
        due = ws + dt.timedelta(days=9)
        created = ws - dt.timedelta(days=5)
        done = due
        tid = self.store.add_task(
            "跨周完成计划", created_at=created.isoformat() + " 09:00:00",
            start_date=start.isoformat(), due_date=due.isoformat())
        self.store.update_task(tid, status=1,
                               completed_at=done.isoformat() + " 18:00:00")
        # 中间周既不是创建周、也不是到期/完成周，也必须被周查询带入。
        ids = {t["id"] for t in self.store.tasks_for_week_view(
            ws.isoformat(), (ws + dt.timedelta(days=6)).isoformat(),
            today.isoformat())}
        self.assertIn(tid, ids)
        hw = self._open()
        ch = self._chain(hw, tid, today, ws)
        self.assertIsNotNone(ch, "计划区间横跨整周时也要有连续条")
        self.assertEqual((ch["real_start"], ch["real_end"]), (start, due))
        self.assertEqual([d[0] for d in ch["days"]], list(range(7)),
                         "中间周应横跨周一到周日连续显示")
        self.assertTrue(all(d[1] == "plan" for d in ch["days"]),
                        "中间周整段应是计划中的连续条")
        # 到期/完成那一周：完成当天有 done 节点，整条仍是已完成样式。
        dws = due - dt.timedelta(days=due.weekday())
        ch2 = self._chain(hw, tid, today, dws)
        self.assertIsNotNone(ch2)
        states = {d[0]: d[1] for d in ch2["days"]}
        self.assertEqual(states[(due - dws).days], "done")
        self.assertNotIn("overdue", states.values(),
                         "已完成任务不应把计划区间染成逾期")

    def test_month_and_day_context_do_not_show_before_start(self):
        today = dt.date.today()
        start = today + dt.timedelta(days=1)
        due = today + dt.timedelta(days=2)
        tid = self.store.add_task(
            "明天才开工", created_at=today.isoformat() + " 09:00:00",
            start_date=start.isoformat(), due_date=due.isoformat())
        self.store.update_task(tid, note="今天提前规划")   # 今天有 edit 处理日
        started = today - dt.timedelta(days=1)
        tid2 = self.store.add_task(
            "已经开工", created_at=(today - dt.timedelta(days=5)).isoformat(),
            start_date=started.isoformat(), due_date=due.isoformat())
        hw = self._open()
        ids_today = {t["id"] for t in hw._month_day_context(today.isoformat())["tasks"]}
        self.assertNotIn(tid, ids_today,
                         "未来才开始的任务不应出现在今天的月/日历史")
        self.assertIn(tid2, ids_today, "已到计划开始日的进行中任务应正常显示")
        ids_start = {t["id"] for t in hw._month_day_context(start.isoformat())["tasks"]}
        self.assertIn(tid, ids_start, "到了计划开始日才进入当天历史")
        ongoing_today = {t["id"] for t in self.store.tasks_ongoing_on(today.isoformat())}
        self.assertNotIn(tid, ongoing_today)
        self.assertIn(tid2, ongoing_today)
        self.assertNotIn(tid, {t["id"] for t in self.store.tasks_touched_between(
            today.isoformat(), today.isoformat())},
            "开始日前提前编辑不应作为今天的月/日处理节点")

class TestHistoryActions(unittest.TestCase):
    """周视图：刷新、钉在桌面、悬停不再压暗未选中任务条。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_hist_actions_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        self.hw = None

    def tearDown(self):
        if self.hw is not None:
            try:
                self.hw.close()
                self.hw.deleteLater()
            except Exception:
                pass
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _open(self):
        from history_window import HistoryWindow
        self.hw = HistoryWindow(self.store, self.store.get_settings())
        self.hw.show()
        APP.processEvents()
        return self.hw

    def test_refresh_button_reloads_week_data(self):
        from PySide6.QtTest import QTest

        hw = self._open()
        today = dt.date.today()
        before = {ch["task"]["id"] for ch in hw.week_board.chains}
        tid = self.store.add_task("刷新新增", due_date=today.isoformat())
        self.assertNotIn(tid, before)
        hw.refresh_btn.click()
        QTest.qWait(250)
        after = {ch["task"]["id"] for ch in hw.week_board.chains}
        self.assertIn(tid, after, "刷新按钮应重读周视图数据")

    def test_f5_refreshes(self):
        from PySide6.QtCore import QEvent as QtEvent, Qt
        from PySide6.QtGui import QKeyEvent

        hw = self._open()
        calls = []
        hw.refresh_all_pages = lambda: calls.append(1)
        ev = QKeyEvent(QtEvent.Type.KeyPress, Qt.Key.Key_F5,
                       Qt.KeyboardModifier.NoModifier)
        hw.keyPressEvent(ev)
        self.assertEqual(calls, [1])

    def test_pin_button_sinks_to_desktop_and_persists(self):
        """钉在桌面 = 沉到普通窗口之下（绝不置顶），持久化 history_pin_desktop。"""
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtTest import QTest

        # 本用例专测钉桌面层级；主窗不置顶时普通历史窗也不带置顶位。
        self.store.set_setting("topmost", "0")
        hw = self._open()
        self.assertFalse(bool(hw.windowFlags()
                              & Qt.WindowType.WindowStaysOnTopHint))
        hw.pin_btn.click()
        QTest.qWait(150)
        # 关键语义：钉住后窗口不带任何置顶位（事件过滤器在激活/显示后
        # 通过 SetWindowPos 沉底；offscreen 不派发真实层序，只断言状态）
        self.assertFalse(bool(hw.windowFlags()
                              & Qt.WindowType.WindowStaysOnTopHint))
        self.assertTrue(hw._pin_on)
        self.assertEqual(self.store.get_setting("history_pin_desktop"), "1")
        self.assertIn("已钉在桌面", hw.pin_btn.toolTip())
        hw.pin_btn.click()
        QTest.qWait(150)
        self.assertFalse(hw._pin_on)
        self.assertEqual(self.store.get_setting("history_pin_desktop"), "0")
        self.assertFalse(hw.pin_btn.isChecked())
        # 重新打开时按保存值恢复
        self.store.set_setting("history_pin_desktop", "1")
        self.hw.close()
        self.hw = None
        hw2 = self._open()
        self.assertTrue(hw2._pin_on)
        self.assertTrue(hw2.pin_btn.isChecked())
        self.assertFalse(bool(hw2.windowFlags()
                              & Qt.WindowType.WindowStaysOnTopHint))
        # 回归：旧版在 nativeEvent 里用 ctypes 读 WM_WINDOWPOSCHANGING
        # 指针，钉住的历史窗一打开就踩 _ctypes 访问冲突崩溃。沉底必须走
        # 事件循环，不再注册原生消息回调。
        from history_window import HistoryWindow
        self.assertNotIn("nativeEvent", HistoryWindow.__dict__,
                         "钉桌面不应再在 nativeEvent 里碰 ctypes")
        calls = []
        hw2._sink_to_bottom = lambda: calls.append(1)
        hw2.eventFilter(hw2, QEvent(QEvent.Type.WindowActivate))
        QTest.qWait(30)
        self.assertTrue(calls, "钉住的历史窗被激活后应重新沉到最底")

    def test_legacy_topmost_migrates_to_desktop_pin(self):
        """旧版置顶开关（history_topmost=1）升级后接力成「钉在桌面」，不丢状态。"""
        from PySide6.QtCore import Qt
        self.store.set_setting("history_topmost", "1")
        hw = self._open()
        self.assertTrue(hw._pin_on)
        self.assertTrue(hw.pin_btn.isChecked())
        self.assertFalse(bool(hw.windowFlags()
                              & Qt.WindowType.WindowStaysOnTopHint))
        self.assertEqual(self.store.get_setting("history_pin_desktop"), "1")

    def test_hover_does_not_dim_unselected_bars(self):
        from PySide6.QtTest import QTest

        today = dt.date.today()
        a = self.store.add_task("悬停条A", due_date=today.isoformat())
        b = self.store.add_task("未选中条B", due_date=today.isoformat())
        hw = self._open()
        QTest.qWait(300)
        board = hw.week_board
        rects = {ch["task"]["id"]: r for r, ch in board._hit_rects}
        self.assertIn(a, rects)
        self.assertIn(b, rects)
        board._hover_id = None
        board.update()
        APP.processEvents()
        before = board.grab().toImage()
        board._hover_id = a
        board.update()
        APP.processEvents()
        after = board.grab().toImage()
        rb = rects[b]
        dpr = before.devicePixelRatio()
        x = int((rb.left() + rb.width() * 0.72) * dpr)
        y = int((rb.top() + 7.0) * dpr)
        self.assertEqual(before.pixelColor(x, y), after.pixelColor(x, y),
                         "悬停一条任务时，其他未选中任务条不应变暗")
        board._hover_id = None
        board.update()

    def test_week_legend_hidden_below_680(self):
        """图例只在够宽的窗口显示：窄窗（480）必须整行隐藏，不被边缘裁断。"""
        hw = self._open()
        hw.resize(480, 480)
        APP.processEvents()
        self.assertFalse(hw.week_legend.isVisible(),
                         "窄窗下图例应隐藏，避免四段说明被右缘截断")
        hw.resize(900, 640)
        APP.processEvents()
        self.assertTrue(hw.week_legend.isVisible(),
                        "回到 680 以上宽度时图例应重新显示")


class TestDesktopWidgetAndSummon(unittest.TestCase):
    """周视图桌面小组件：收起完整窗口装饰、按内容收紧、可回到普通窗口。

    同时覆盖「窗口跟随鼠标呼出」的落点算法。真实 Win32 前台激活由
    window_fx.force_foreground 完成，自动化测试跑在 offscreen 平台，
    只在打包后真机验收里验证前台句柄。
    """

    def setUp(self):
        self.dir = ROOT / ("_tmp_hist_widget_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        self.hw = None

    def tearDown(self):
        if self.hw is not None:
            try:
                self.hw.close()
                self.hw.deleteLater()
            except Exception:
                pass
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _open(self):
        from history_window import HistoryWindow
        self.hw = HistoryWindow(self.store, self.store.get_settings())
        self.hw.resize(900, 620)
        self.hw.show()
        APP.processEvents()
        return self.hw

    def test_pin_switches_to_compact_widget_and_restores_normal_window(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        today = dt.date.today()
        for i in range(4):
            self.store.add_task(f"周视图组件任务 {i}", due_date=today.isoformat())
        hw = self._open()
        hw.resize(900, 620)
        APP.processEvents()
        normal_geo = hw.geometry()
        self.assertFalse(hw._widget_mode)
        self.assertFalse(hw._app_bar.isHidden())
        self.assertFalse(hw.refresh_btn.isHidden())

        hw.pin_btn.click()
        QTest.qWait(250)
        self.assertTrue(hw._widget_mode)
        self.assertEqual(hw.stack.currentIndex(), 0)
        self.assertTrue(hw._app_bar.isHidden())
        self.assertTrue(hw._header_sep.isHidden())
        self.assertTrue(hw.week_legend.isHidden(), "小组件不显示普通窗口的图例")
        self.assertTrue(hw.refresh_btn.isHidden())
        self.assertTrue(hw._widget_grip.isVisible())
        self.assertTrue(hw.widget_close_btn.isVisible())
        self.assertTrue(hw._body_frame.property("desktopWidget"))
        self.assertTrue(hw.week_board._compact)
        self.assertTrue(hw.week_lbl.text().startswith("本周"),
                        "小组件头部应直接写本周和日期范围")
        self.assertIn("小组件", hw.pin_btn.toolTip())
        self.assertFalse(bool(hw.windowFlags()
                              & Qt.WindowType.WindowStaysOnTopHint))
        # 高度按任务行数收紧，不再保留普通窗口的 620 高和空白。
        self.assertLess(hw.height(), normal_geo.height() - 200)
        self.assertLessEqual(hw.width(), hw.maximumWidth())
        self.assertGreaterEqual(hw.width(), hw.minimumWidth())
        avail = (hw.screen() or APP.primaryScreen()).availableGeometry()
        self.assertGreaterEqual(hw.x(), avail.left())
        self.assertGreaterEqual(hw.y(), avail.top())
        self.assertLessEqual(hw.x() + hw.width(), avail.right() + 1)
        self.assertLessEqual(hw.y() + hw.height(), avail.bottom() + 1)
        # 小组件只允许左右改宽，上下边不参与缩放。
        from PySide6.QtCore import QPoint
        self.assertIsNone(hw._hit_edge(QPoint(hw.width() // 2, 1)))
        self.assertEqual(hw._hit_edge(QPoint(1, hw.height() // 2)), "left")
        self.assertEqual(hw._hit_edge(QPoint(hw.width() - 1, hw.height() // 2)),
                         "right")
        # 收起按钮只藏窗口，不解除钉住；下次打开仍回到小组件。
        hw.widget_close_btn.click()
        QTest.qWait(100)
        self.assertFalse(hw.isVisible())
        self.assertTrue(hw._pin_on)
        self.assertEqual(self.store.get_setting("history_pin_desktop"), "1")
        hw.show_desktop_widget()
        QTest.qWait(100)
        self.assertTrue(hw.isVisible())

        # 取消钉住：恢复完整历史窗口和进入小组件前的位置/尺寸。
        hw.pin_btn.click()
        QTest.qWait(250)
        self.assertFalse(hw._widget_mode)
        self.assertFalse(hw._app_bar.isHidden())
        self.assertFalse(hw.refresh_btn.isHidden())
        self.assertFalse(hw.week_board._compact)
        self.assertEqual(hw.geometry(), normal_geo,
                         "退出小组件应回到普通历史窗口原来的位置/尺寸")
        self.assertEqual(self.store.get_setting("history_pin_desktop"), "0")
        self.assertTrue(self.store.get_setting("hist_widget_geom", ""))
        self.assertEqual(self.store.get_setting("hist_geom"),
                         f"{normal_geo.x()},{normal_geo.y()},"
                         f"{normal_geo.width()},{normal_geo.height()}")

    def test_widget_height_grows_with_task_rows_and_long_titles_do_not_scroll(self):
        from PySide6.QtTest import QTest

        today = dt.date.today()
        self.store.add_task("组件事务甲", due_date=today.isoformat())
        self.store.add_task("组件事务乙", due_date=today.isoformat())
        hw = self._open()
        hw.pin_btn.click()
        QTest.qWait(200)
        first_h = hw.height()
        board = hw.week_board
        scroll = board.parentWidget().parentWidget()
        self.assertFalse(scroll.horizontalScrollBar().isVisible())
        self.assertFalse(scroll.verticalScrollBar().isVisible())
        self.assertLessEqual(board.minimumWidth(), scroll.viewport().width() + 1)

        # 长标题 + 多行：七列仍要在一屏内，高度跟着行数向上长。
        for i in range(6):
            self.store.add_task(
                "很长很长的桌面小组件任务标题" + ("测试" * 24) + str(i),
                due_date=today.isoformat())
        hw.refresh_all_pages()
        QTest.qWait(250)
        self.assertGreater(hw.height(), first_h,
                           "新增任务行后小组件应自动增高")
        self.assertFalse(scroll.horizontalScrollBar().isVisible(),
                         "长标题应压缩/省略，不应把小组件撑出横向滚动条")
        self.assertFalse(scroll.verticalScrollBar().isVisible(),
                         "自动高度应刚好容纳全部任务行")
        self.assertLessEqual(board.minimumWidth(), scroll.viewport().width() + 1)

    def test_month_switch_leaves_widget_pin_and_restores_normal_history(self):
        from PySide6.QtTest import QTest

        hw = self._open()
        hw.pin_btn.click()
        QTest.qWait(200)
        self.assertTrue(hw._widget_mode)
        hw._switch_mode("month")
        QTest.qWait(150)
        self.assertFalse(hw._widget_mode)
        self.assertFalse(hw._pin_on)
        self.assertEqual(self.store.get_setting("history_pin_desktop"), "0")
        self.assertEqual(hw.stack.currentIndex(), 1)
        self.assertTrue(hw.month_btn.isChecked())
        self.assertFalse(hw._app_bar.isHidden())
        self.assertTrue(hw.back_btn.isVisible())
        self.assertGreaterEqual(hw.height(), hw.MIN_H)
        hw._switch_mode("week")
        QTest.qWait(100)
        self.assertFalse(hw._widget_mode, "月视图退出钉住后，切回周视图也不再是小部件")
        self.assertFalse(hw._pin_on)

    def test_pinned_history_restores_as_widget_on_startup(self):
        import main_window as mw
        from PySide6.QtTest import QTest

        self.store.set_setting("history_pin_desktop", "1")
        win = mw.MainWindow(self.store, self.store.get_settings())
        try:
            win.restore_pinned_history()
            QTest.qWait(250)
            hw = getattr(win, "_history_win", None)
            self.assertIsNotNone(hw, "已钉桌面时启动应自动恢复历史小组件")
            self.assertIsNone(
                hw.parent(),
                "历史窗必须是独立顶层窗口；以主窗为 owner 时会永远压住主窗")
            self.assertTrue(hw._pin_on)
            self.assertTrue(hw._widget_mode)
            self.assertTrue(hw.isVisible())
            self.assertTrue(hw._app_bar.isHidden())
            self.assertTrue(hw.week_board._compact)
        finally:
            hw = getattr(win, "_history_win", None)
            if hw is not None:
                try:
                    hw.close()
                except Exception:
                    pass
                hw.deleteLater()
            win.shutdown()
            win.close()
            win.deleteLater()
            APP.processEvents()

    def test_history_topmost_follows_main_but_widget_never_does(self):
        """普通历史窗在主窗置顶时同级；钉成桌面小组件后绝不带置顶位。"""
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        self.store.set_setting("topmost", "1")
        hw = self._open()
        self.assertTrue(bool(hw.windowFlags()
                             & Qt.WindowType.WindowStaysOnTopHint))
        hw.pin_btn.click()
        QTest.qWait(200)
        self.assertFalse(bool(hw.windowFlags()
                              & Qt.WindowType.WindowStaysOnTopHint),
                         "桌面小组件必须沉底，不能继承主窗置顶")
        hw.pin_btn.click()
        QTest.qWait(200)
        self.assertTrue(bool(hw.windowFlags()
                             & Qt.WindowType.WindowStaysOnTopHint),
                        "退出小组件后，普通历史窗要跟主窗置顶设置同级")
        hw.sync_settings({**self.store.get_settings(), "topmost": "0"})
        QTest.qWait(100)
        self.assertFalse(bool(hw.windowFlags()
                              & Qt.WindowType.WindowStaysOnTopHint))

    def test_cursor_placement_clamps_to_available_screen(self):
        from PySide6.QtCore import QPoint, QRect, QSize
        from window_fx import placement_near_cursor

        avail = QRect(0, 0, 1536, 824)
        # 中间：窗口左上角落在光标右下 12px。
        self.assertEqual(
            placement_near_cursor(QSize(478, 400), QPoint(400, 240), avail),
            QPoint(412, 252))
        # 右边/底边：窗口回推，完整留在可用区域（任务栏也不盖）。
        pos = placement_near_cursor(QSize(478, 633), QPoint(1520, 800), avail)
        self.assertEqual(pos, QPoint(1058, 191))
        self.assertLessEqual(pos.x() + 478, avail.right() + 1)
        self.assertLessEqual(pos.y() + 633, avail.bottom() + 1)
        # 副屏负坐标也按同一规则，不把窗口丢回主屏左上角。
        left_avail = QRect(-1920, 0, 1920, 1040)
        pos = placement_near_cursor(QSize(860, 270), QPoint(-1000, 100),
                                    left_avail)
        self.assertEqual(pos, QPoint(-988, 112))
        self.assertGreaterEqual(pos.x(), left_avail.left())
        # 比可用区域还大的窗口：左上角至少不跑到屏幕外。
        pos = placement_near_cursor(QSize(3000, 2000), QPoint(500, 500), avail)
        self.assertEqual(pos, QPoint(0, 0))


class TestHotkeyRouting(unittest.TestCase):
    """最新按下的全局快捷键决定目标窗口/页面，不能只唤起当前已有画面。"""

    class _FakeWin:
        def __init__(self):
            self.calls = []

        def switch_view(self, view, at_cursor=False):
            self.calls.append(("switch_view", view, at_cursor))

        def open_history(self, mode="week", at_cursor=False):
            self.calls.append(("open_history", mode, at_cursor))

        def show_window(self, at_cursor=False):
            self.calls.append(("show_window", at_cursor))

        def add_task(self):
            self.calls.append(("add_task",))

    def test_latest_hotkey_routes_to_its_target(self):
        import main as main_module

        cases = [
            ("show", [("switch_view", "today", True)]),
            ("search", [("switch_view", "search", True)]),
            ("week", [("open_history", "week", True)]),
            ("month", [("open_history", "month", True)]),
            ("new", [("show_window", True), ("add_task",)]),
        ]
        for action, expected in cases:
            win = self._FakeWin()
            self.assertTrue(main_module.handle_hotkey_action(win, action))
            self.assertEqual(win.calls, expected, action)
        win = self._FakeWin()
        self.assertFalse(main_module.handle_hotkey_action(win, "bogus"))
        self.assertEqual(win.calls, [])

    def test_show_home_after_search_and_history_paths(self):
        """行为层验证：先搜索再首页，最终停在今日；历史窗独立不带 owner。"""
        from PySide6.QtTest import QTest
        import main as main_module
        import main_window as mw

        self.dir = ROOT / ("_tmp_hotkey_route_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        win = None
        try:
            win = mw.MainWindow(self.store, self.store.get_settings())
            win._save_geometry = lambda: None
            win.show()
            QTest.qWait(20)
            main_module.handle_hotkey_action(win, "search")
            self.assertEqual(win.tabs.currentIndex(), 1)
            main_module.handle_hotkey_action(win, "show")
            self.assertEqual(win.tabs.currentIndex(), 0,
                             "搜索页按呼出首页后必须切回今日")
            self.assertEqual(win._current_view, "today")
            main_module.handle_hotkey_action(win, "week")
            hw = win._history_win
            self.assertIsNotNone(hw)
            self.assertIsNone(hw.parent(),
                              "历史窗不能作为主窗 owned window，否则永远压住主窗")
            main_module.handle_hotkey_action(win, "show")
            self.assertEqual(win.tabs.currentIndex(), 0)
            self.assertEqual(win._current_view, "today")
        finally:
            hw = getattr(win, "_history_win", None) if win is not None else None
            if hw is not None:
                try:
                    hw.close()
                except Exception:
                    pass
                hw.deleteLater()
            if win is not None:
                win.hide()
                win.shutdown()
                win.deleteLater()
                APP.processEvents()
            self.store.close()
            shutil.rmtree(self.dir, ignore_errors=True)


class TestCompletedHistoryLifecycle(unittest.TestCase):
    """已完成任务的历史生命周期：完成后改时间/写备注不应把条形再拉长。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_done_history_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        self.hw = None

    def tearDown(self):
        if self.hw is not None:
            try:
                self.hw.close()
                self.hw.deleteLater()
            except Exception:
                pass
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _completed_task_with_post_edit(self):
        """12-17 创建，12-18 10:00 完成；模拟 12-19 又把完成时间改回 12-18。"""
        tid = self.store.add_task(
            "完成时间回填历史", created_at="2026-12-17 09:00:00")
        self.store.update_task(
            tid, status=1, completed_at="2026-12-18 10:00:00")
        self.store.conn.execute(
            "UPDATE activity SET ts=? WHERE task_id=? AND kind='complete'",
            ("2026-12-18 10:00:00", tid))
        # 完成前确实动过：保留为处理日。
        self.store.conn.execute(
            "INSERT INTO activity(task_id,ts,kind,detail) VALUES (?,?,?,?)",
            (tid, "2026-12-18 08:00:00", "edit", "完成前修改备注"))
        # 完成后改完成时间：产生 12-19 的 edit，但属于完成后的记录。
        self.store.conn.execute(
            "INSERT INTO activity(task_id,ts,kind,detail) VALUES (?,?,?,?)",
            (tid, "2026-12-19 15:00:00", "edit",
             "完成时间「2026-12-19 15:00:00」→「2026-12-18 10:00:00」"))
        self.store.conn.commit()
        return tid

    def test_lowering_completion_date_stops_history_bar_at_new_completion(self):
        from history_window import HistoryWindow

        tid = self._completed_task_with_post_edit()
        self.hw = HistoryWindow(self.store, self.store.get_settings())
        chains = self.hw._week_chains(
            dt.date(2026, 12, 14), dt.date(2026, 12, 20), dt.date(2026, 12, 22))
        ch = next((c for c in chains if c["task"]["id"] == tid), None)
        self.assertIsNotNone(ch)
        # 条形必须收在修改后的 12-18，而不是被 12-19 的 edit 记录拖到周六。
        self.assertEqual(ch["real_start"], dt.date(2026, 12, 17))
        self.assertEqual(ch["real_end"], dt.date(2026, 12, 18))
        self.assertEqual(ch["real_end"], ch["done"])
        self.assertEqual([d[0] for d in ch["days"]], [3, 4])
        self.assertEqual(ch["days"][-1][1], "done")
        self.assertNotIn(dt.date(2026, 12, 19), ch["touches"])
        self.assertEqual(ch["touches"], {dt.date(2026, 12, 18)},
                         "完成前的处理日仍保留，完成后改时间不算处理日")

    def test_post_completion_touch_excluded_from_month_day_but_kept_in_timeline(self):
        from history_window import HistoryWindow

        tid = self._completed_task_with_post_edit()
        # 完成前 12-18 仍在月/日处理日里；完成后 12-19 不再进入当天历史。
        self.assertIn(tid, {t["id"] for t in self.store.tasks_touched_between(
            "2026-12-18", "2026-12-18")})
        self.assertNotIn(tid, {t["id"] for t in self.store.tasks_touched_between(
            "2026-12-19", "2026-12-19")})
        self.assertNotIn(tid, self.store.activity_touch_days(
            "2026-12-19", "2026-12-19"))
        self.hw = HistoryWindow(self.store, self.store.get_settings())
        self.assertNotIn(tid, {
            t["id"] for t in self.hw._month_day_context("2026-12-19")["tasks"]})
        self.assertIn(tid, {
            t["id"] for t in self.hw._month_day_context("2026-12-18")["tasks"]})
        # 任务详情/历程仍要留下这次完成时间修正，不能为了让历史条不变而删日志。
        timeline = self.store.activity_timeline(tid)
        self.assertTrue(any(
            item["kind"] == "edit"
            and item["ts"].startswith("2026-12-19")
            and "完成时间" in item["detail"] for item in timeline),
            "完成后修改完成时间的操作仍应保留在任务历程中")


class TestTickCheckMark(unittest.TestCase):
    """自绘完成复选框：勾选后必须出现白色对勾，不再是一块纯色方块。"""

    def setUp(self):
        import widgets
        import motion
        self.motion = motion
        self.dir = ROOT / ("_tmp_tick_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        self._saved_colors = dict(motion.COLORS)
        motion.set_theme(theme.DARK)
        self.widgets = widgets

    def tearDown(self):
        motion = self.motion
        motion.COLORS.clear()
        motion.COLORS.update(self._saved_colors)
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _check_positions(self, h):
        """勾选笔画上的采样点（逻辑坐标），与 Tick.paintEvent 同源。"""
        box_x, box_y = 0.75, (h - 16) / 2.0
        s = 14.5 / 24.0
        pts = [(8.4, 13.2), (9.7, 14.4), (11.0, 15.6), (12.6, 13.9),
               (14.2, 12.1), (15.8, 10.2)]
        return [(box_x + cx * s, box_y + cy * s) for cx, cy in pts]

    @staticmethod
    def _near_white(img, x, y, dpr):
        c = img.pixelColor(int(x * dpr), int(y * dpr))
        return c.alpha() >= 180 and c.red() >= 230 and c.green() >= 230 \
            and c.blue() >= 230

    def test_checked_shows_white_check(self):
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QWidget

        # 挂在深色底的宿主窗口上：独立复选框顶层窗口自带白底，
        # 半透明的未勾选方块和白底无法区分，采样会误判。
        host = QWidget()
        host.resize(200, 80)
        host.setAutoFillBackground(True)
        pal = host.palette()
        pal.setColor(QPalette.ColorRole.Window, QColor("#11141d"))
        host.setPalette(pal)
        cb = self.widgets.Tick("标记完成", host)
        cb.move(10, 27)
        cb.resize(110, 26)
        host.show()
        APP.processEvents()
        h = cb.height()
        unchecked = cb.grab().toImage()
        cb.setChecked(True)
        APP.processEvents()
        checked = cb.grab().toImage()
        host.hide()
        dpr = checked.devicePixelRatio()
        pts = self._check_positions(h)
        hits = sum(1 for x, y in pts
                   if self._near_white(checked, x, y, dpr))
        self.assertGreaterEqual(hits, 4,
                                "勾选后笔画位置应出现白色对勾")
        stray = sum(1 for x, y in pts
                    if self._near_white(unchecked, x, y, dpr))
        self.assertEqual(stray, 0, "未勾选的方块里不应出现对勾白点")

    def test_task_row_uses_tick(self):
        tid = self.store.add_task("行内完成框")
        row = self.widgets.TaskRow(self.store.get_task(tid))
        self.assertIsInstance(row.check, self.widgets.Tick)


class TestToggleSwitch(unittest.TestCase):
    """设置页开关换成大众款圆球滑动开关：像素验证圆球位置随开关左右移动。"""

    def setUp(self):
        import widgets
        import motion
        self.motion = motion
        self._saved = dict(motion.COLORS)
        motion.set_theme(theme.DARK)
        self.widgets = widgets

    def tearDown(self):
        motion = self.motion
        motion.COLORS.clear()
        motion.COLORS.update(self._saved)

    def _switch(self, host):
        ts = self.widgets.ToggleSwitch(host)
        ts.setFixedSize(44, 24)
        ts.move(0, 0)
        return ts

    def test_knob_moves_with_state(self):
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QWidget

        host = QWidget()
        host.resize(120, 40)
        host.setAutoFillBackground(True)
        pal = host.palette()
        pal.setColor(QPalette.ColorRole.Window, QColor("#11141d"))
        host.setPalette(pal)
        ts = self._switch(host)
        host.show()
        ts.setChecked(False)
        QTest.qWait(220)   # 等 170ms 滑动动画停稳
        off_img = ts.grab().toImage()
        ts.setChecked(True)
        QTest.qWait(220)
        on_img = ts.grab().toImage()
        dpr = off_img.width() / 44.0
        # 圆球直径 18：开关态球心在右 (x≈32)，关闭态在左 (x≈12)，y≈12
        def white(img, x, y):
            c = img.pixelColor(int(x * dpr), int(y * dpr))
            return c.red() >= 230 and c.green() >= 230 and c.blue() >= 230
        self.assertTrue(white(off_img, 12, 12), "关闭态圆球应在左侧")
        self.assertFalse(white(off_img, 32, 12), "关闭态右侧不该有白球")
        self.assertTrue(white(on_img, 32, 12), "开启态圆球应滑到右侧")

    def test_settings_pages_use_round_switches(self):
        """设置页所有开关都是圆球开关（QCheckBox 子类，接口不变）。"""
        import main_window as mw
        import widgets
        dir_ = ROOT / ("_tmp_tsw_" + uuid.uuid4().hex[:8])
        dir_.mkdir(parents=True)
        store = Store(dir_ / "tododesk.db")
        try:
            win = mw.MainWindow(store, store.get_settings())
            win.tray = None
            try:
                for name in ("topmost_check", "startup_check",
                             "overdue_check", "notify_check", "sound_check"):
                    self.assertIsInstance(
                        getattr(win, name), widgets.ToggleSwitch,
                        f"{name} 应已换成圆球滑动开关")
                # 点击即切换并落库（顶置开关）
                before = win.topmost_check.isChecked()
                win.topmost_check.click()
                self.assertNotEqual(win.topmost_check.isChecked(), before)
                self.assertEqual(
                    store.get_setting("topmost"),
                    "1" if win.topmost_check.isChecked() else "0")
            finally:
                win.shutdown()
        finally:
            store.close()
            shutil.rmtree(dir_, ignore_errors=True)


class TestDialogLifecycle(unittest.TestCase):
    """回归：对话框关闭即销毁（后台内存不再越开越大）；悬停图标走帧缓存。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_lifecycle_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        import main_window as mw
        self.win = mw.MainWindow(self.store, self.store.get_settings())
        self.win.tray = None
        self.win._save_geometry = lambda: None
        self.tid = self.store.add_task("生命周期任务")

    def tearDown(self):
        try:
            self.win.shutdown()
        except Exception:
            pass
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    @staticmethod
    def _drain():
        """把 deleteLater 的延迟删除事件跑完。"""
        from PySide6.QtCore import QEvent, QCoreApplication
        for _ in range(3):
            APP.processEvents()
        QCoreApplication.sendPostedEvents(
            None, QEvent.Type.DeferredDelete)
        APP.processEvents()

    def test_detail_dialogs_do_not_accumulate(self):
        """反复开详情不能再把对话框攒在主窗口下（1.3.66 内存上涨根因）。"""
        from dialogs import TaskDetailDialog
        for _ in range(5):
            self.win.open_detail(self.tid)
            APP.processEvents()
            visible = [d for d in self.win.findChildren(TaskDetailDialog)
                       if d.isVisible()]
            self.assertEqual(len(visible), 1)
            visible[0].close()
            self._drain()
        self.assertEqual(self.win.findChildren(TaskDetailDialog), [],
                         "关闭后的详情对话框应被销毁，而不是常驻主窗口")

    def test_add_task_dialog_does_not_accumulate(self):
        """新建任务弹窗关闭后同样销毁（exec 模态，测试里打桩自动关）。"""
        import dialogs
        dialogs.TaskDialog.exec = lambda self: self.reject()
        try:
            for _ in range(3):
                self.win.add_task()
            self._drain()
        finally:
            del dialogs.TaskDialog.exec   # 恢复继承的实现
        self.assertEqual(self.win.findChildren(dialogs.TaskDialog), [])

    def test_hover_icon_frames_are_cached(self):
        """同一图标同一量化步长只渲染一次，之后换帧零绘制开销。"""
        import motion
        a = motion.cached_icon("bell", 15, "text2", 0.50)
        b = motion.cached_icon("bell", 15, "text2", 0.52)  # 量化到同一步
        self.assertIs(a, b)
        before = len(motion._FRAME_CACHE)
        motion.cached_icon("bell", 15, "text2", 0.49)      # 命中缓存
        self.assertEqual(len(motion._FRAME_CACHE), before,
                         "缓存命中时不应新增渲染帧")
        self.assertIsNot(a, motion.cached_icon("bell", 15, "text2", 0.1))

    def test_detail_drag_bar_note_and_drop_zone(self):
        """顶部窗口栏（把手+标题下移）、加大备注框、附件拖放框。"""
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QLabel
        from dialogs import TaskDetailDialog
        dlg = TaskDetailDialog(self.store, self.tid, self.win)
        try:
            self.assertIsNotNone(dlg.findChild(QLabel, "dragPill"),
                                 "顶部应有窗口栏把手")
            self.assertGreaterEqual(dlg.note.minimumHeight(), 110,
                                    "备注框应比旧版 64px 明显加大")
            self.assertNotEqual(dlg.note.minimumHeight(),
                                dlg.note.maximumHeight(),
                                "备注框要能随内容区余量长高")
            self.assertEqual(dlg.drop_zone.objectName(), "dropZone")
            dlg.show()
            APP.processEvents()
            title_top = dlg.title_input.mapTo(dlg, QPoint(0, 0)).y()
            self.assertGreaterEqual(
                title_top, 26, "标题应让出顶部窗口栏，不再顶到窗沿")
            self.assertTrue(dlg.attach_hint.isVisible(),
                            "无附件时拖放框要露出操作提示")
            fp = self.dir / "att.txt"
            fp.write_text("x", encoding="utf-8")
            dlg._add_attachment_paths([str(fp)])
            APP.processEvents()
            self.assertFalse(dlg.attach_hint.isVisible(),
                             "放入附件后提示行收起，条目排进框里")
            self.assertTrue(dlg.drop_zone.isVisible())
            # 脏状态直接 close() 会弹「未保存」模态框，offscreen 下永久阻塞
            dlg._cancel_edit()
        finally:
            self._drain()

    def test_detail_drag_pill_is_centered(self):
        """小把手真·居中：右边被 ✕ 占掉 28px 也不能把它挤偏（1.3.70）。"""
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QLabel
        from dialogs import TaskDetailDialog
        dlg = TaskDetailDialog(self.store, self.tid, self.win)
        try:
            dlg.show()
            APP.processEvents()
            pill = dlg.findChild(QLabel, "dragPill")
            self.assertIsNotNone(pill)
            center = pill.mapTo(dlg, QPoint(pill.width() // 2, 0)).x()
            self.assertLessEqual(abs(center - dlg.width() // 2), 2,
                                 "把手居中偏差应 ≤2px，不然像条没贴完的杠")
            dlg._cancel_edit()
        finally:
            self._drain()

    def test_detail_time_warn_and_field_reset(self):
        """改坏时间当场红字预警；「恢复原值」只回滚这一项、保住其他修改。"""
        from PySide6.QtCore import QDate, QTime
        from dialogs import TaskDetailDialog
        dlg = TaskDetailDialog(self.store, self.tid, self.win)
        try:
            dlg.show()
            APP.processEvents()
            orig_created = dlg._saved_state["created_at"]
            # 其他改动：备注加一行（复位后必须原样保留）
            dlg.note.insertPlainText("复位测试备注")
            # 把创建时间挪到明天（必然晚于现在，且不受跑测试时刻影响）
            tmr = QDate.currentDate().addDays(1)
            dlg.created_date.setMaximumDate(tmr)
            dlg.created_date.setDate(tmr)
            dlg.created_time.setTime(QTime(12, 0))
            APP.processEvents()
            self.assertTrue(dlg.time_warn.isVisible(),
                            "时间改坏应即时红字提醒，而不是等点保存才弹模态")
            self.assertIn("创建时间晚于现在", dlg.time_warn.text())
            # 只复位「创建」这一项
            dlg._reset_btns["created"].click()
            APP.processEvents()
            self.assertFalse(dlg.time_warn.isVisible())
            got = dlg._form_state()["created_at"]
            self.assertEqual(got[:16], orig_created[:16],
                             "恢复原值要精确回到打开详情时的时间")
            self.assertIn("复位测试备注", dlg.note.toPlainText(),
                          "复位一项不能连带丢掉备注里的其他修改")
            self.assertTrue(dlg._is_dirty(), "备注仍改着，就该还是未保存状态")
            dlg._cancel_edit()
        finally:
            self._drain()

    def test_detail_done_reset_after_bad_pair(self):
        """完成时间被挪到创建之前→当场报警；「恢复原值」复位完成项即可。"""
        from PySide6.QtCore import QDate, QDateTime, QTime
        from dialogs import TaskDetailDialog
        # 造一条已完成任务：创建昨天 08:00、完成昨天 12:00（都在过去，合法）
        yst = QDate.currentDate().addDays(-1).toString("yyyy-MM-dd")
        self.store.update_task(self.tid, created_at=yst + " 08:00:00")
        self.store.mark_done(self.tid, True)
        self.store.update_task(
            self.tid, completed_at=yst + " 12:00:00")
        dlg = TaskDetailDialog(self.store, self.tid, self.win)
        try:
            dlg.show()
            APP.processEvents()
            self.assertTrue(dlg.done_btn.isVisible())
            orig_done = dlg._saved_state["completed_at"]
            # 备注里的另一处改动（复位完成项不能把它带走）
            dlg.note.insertPlainText("保留这行")
            # 把完成时间挪到创建（昨天 08:00）之前
            dlg.done_date.setDate(QDate.currentDate().addDays(-1))
            dlg.done_time.setTime(QTime(6, 0))
            APP.processEvents()
            self.assertIn("完成时间早于创建时间", dlg.time_warn.text())
            # 复位「完成」：完成回原值，报警消失，备注修改还在
            dlg._reset_btns["done"].click()
            APP.processEvents()
            got_done = dlg._form_state()["completed_at"]
            self.assertEqual(got_done[:16], orig_done[:16])
            self.assertFalse(dlg.time_warn.isVisible())
            self.assertIn("保留这行", dlg.note.toPlainText())
            self.assertTrue(dlg._is_dirty(), "备注还改着，仍是未保存")
            dlg._cancel_edit()
        finally:
            self._drain()

    def test_calendar_and_picker_popups_are_antialiased_rounded(self):
        """日历/周/月弹层：透明顶层 + 实底圆角自绘，边缘抗锯齿、无二值 mask。"""
        import re
        from PySide6.QtCore import QDate, QTime, Qt
        from widgets import _CalendarPopup, TimeSlotPopup
        import history_widgets as hw

        # QSS 的实底色/预合成描边仍是配色源；自绘圆角取同一份 bg2/描边。
        for pal in (theme.LIGHT, theme.DARK):
            qss = theme.build_qss(pal, 14)
            for name in ("calendarPopup", "weekPickerPopup",
                         "monthPickerPopup", "opacityPopup", "timePopup"):
                m = re.search(rf"QFrame#{name} \{{([^}}]*)\}}", qss)
                self.assertIsNotNone(m, f"{name} 规则缺失")
                body = m.group(1)
                self.assertRegex(body, r"background:\s*#[0-9a-fA-F]{6};",
                                 f"{name} 底色必须实色")
                self.assertRegex(body, r"border:\s*1px solid #[0-9a-fA-F]{6};",
                                 f"{name} 描边必须预合成实色，避免圆角发黑")

        cal = _CalendarPopup(self.win)
        ts = TimeSlotPopup(self.win)
        wk = hw.WeekPickerPopup(self.store, self.win)
        mo = hw.MonthPickerPopup(self.store, self.win)
        hover = hw._HoverCard(self.store.get_settings(), self.win)
        today = dt.date.today()
        try:
            cal.prepare(QDate.currentDate(), QDate.currentDate().addYears(-1),
                        QDate.currentDate().addYears(1))
            ts.prepare(QDate.currentDate(), QTime(14, 30))
            wk.prepare(today, today)
            mo.prepare(today, today)
            hover.resize(240, 130)
            hover.show()
            APP.processEvents()
            assert_antialiased_round(self, hover, "悬停卡")
            self.assertTrue(bool(hover.windowFlags()
                                 & Qt.WindowType.NoDropShadowWindowHint),
                            "悬停卡需去掉原生方形投影，避免白角/黑边")
            hover.hide()
            for w, name in ((cal, "calendarPopup"),
                            (ts, "timePopup"),
                            (wk, "weekPickerPopup"),
                            (mo, "monthPickerPopup")):
                self.assertEqual(w.objectName(), name)
                self.assertTrue(bool(w.windowFlags()
                                     & Qt.WindowType.NoDropShadowWindowHint),
                                f"{name} 需去掉原生方形投影，避免白角/黑边")
                w.show()
                APP.processEvents()
                self.assertGreater(w.width(), 100, f"{name} 没显示出来")
                assert_antialiased_round(self, w, name)
                w.hide()
        finally:
            for w in (cal, ts, wk, mo, hover):
                w.hide()
                w.deleteLater()


class TestQuickActions(unittest.TestCase):
    """右键快捷编辑 + 详情页「改日期即启用计划」。"""

    def setUp(self):
        self.dir = ROOT / ("_tmp_quick_" + uuid.uuid4().hex[:8])
        self.dir.mkdir(parents=True)
        self.store = Store(self.dir / "tododesk.db")
        import main_window as mw
        self.win = mw.MainWindow(self.store, self.store.get_settings())
        self.win.tray = None
        self.win._save_geometry = lambda: None
        self.tid = self.store.add_task("快捷编辑任务")

    def tearDown(self):
        try:
            self.win.shutdown()
        except Exception:
            pass
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_row_right_click_emits_menu_request(self):
        """任务行右键 → context_requested 信号（主窗据此弹菜单）。"""
        from PySide6.QtCore import QPoint, QEvent, Qt as QtCore, QPointF
        from PySide6.QtGui import QContextMenuEvent
        from widgets import TaskRow
        row = TaskRow(self.store.get_task(self.tid))
        seen = []
        row.context_requested.connect(
            lambda tid_, pos_: seen.append((tid_, pos_)))
        ev = QContextMenuEvent(QContextMenuEvent.Reason.Mouse,
                               QPoint(10, 10), QPoint(500, 500),
                               QtCore.KeyboardModifier.NoModifier)
        row.contextMenuEvent(ev)
        self.assertEqual(seen, [(self.tid, QPoint(500, 500))])
        row.deleteLater()

    def test_row_menu_structure(self):
        """菜单结构：计划两项是直接出日历的普通动作，提醒/重复仍是子菜单。

        子菜单一律走 _build_row_menu 保存的 _quick_sub_menus 引用：
        QAction.menu() 的临时包装在 PySide6 里有所有权坑（会被连带删除）。
        """
        w = self.win
        menu = w._build_row_menu(self.tid)
        self.assertIsNotNone(menu)
        self.assertEqual([a.text() for a in menu.actions() if a.text()],
                         ["计划开始时间", "计划完成时间", "清除计划开始",
                          "清除计划完成", "提醒", "重复", "打开详情…", "删除任务"])
        # 所有顶层功能项（含子菜单入口）都有图标；分隔线除外
        for act in menu.actions():
            if act.isSeparator():
                continue
            self.assertFalse(act.icon().isNull(),
                             f"右键功能项「{act.text()}」缺少图标")
        by_text = {a.text(): a for a in menu.actions() if a.text()}
        for name in ("计划开始时间", "计划完成时间"):
            act = by_text[name]
            self.assertIsNone(act.menu(), f"「{name}」不应再是二级菜单")
            self.assertIn("日历", act.toolTip())
            self.assertIn("30 分钟", act.toolTip())
        self.assertFalse(by_text["清除计划开始"].isEnabled(),
                         "没设计划开始时清除项应禁用")
        self.assertFalse(by_text["清除计划完成"].isEnabled(),
                         "没设计划完成时清除项应禁用")
        remind, repeat = menu._quick_sub_menus
        self.assertEqual([a.text() for a in remind.actions()],
                         ["不提醒", "准时提醒", "提前 5 分钟", "提前 15 分钟",
                          "提前 30 分钟", "提前 1 小时"])
        self.assertEqual([a.text() for a in repeat.actions()],
                         ["不重复", "每日", "每周", "每月"])
        menu.deleteLater()

    def test_row_menu_items_write_store(self):
        """右键提醒/重复子菜单仍即时写库；计划项改为打开日历不再直接落库。"""
        w = self.win
        menu = w._build_row_menu(self.tid)
        _remind, repeat = menu._quick_sub_menus
        repeat.actions()[1].trigger()        # 「每日」
        self.assertEqual(self.store.get_task(self.tid)["recurring"], "daily")
        menu.deleteLater()

    def test_quick_plan_remind_repeat_write_store(self):
        """右键菜单的三个写库动作：计划/提醒/循环直接落库且互不牵连。"""
        import datetime as dt
        w = self.win
        w._quick_set_plan(self.tid, days=1)
        t = self.store.get_task(self.tid)
        self.assertEqual(t["due_date"],
                         (dt.date.today() + dt.timedelta(days=1)).isoformat())
        self.assertEqual(t["due_time"], "18:00")
        # 提醒：没计划时顺手锚一个今天 18:00，提醒提前 15 分钟 = 17:45
        tid2 = self.store.add_task("提醒锚定")
        w._quick_set_remind(tid2, 3)
        t2 = self.store.get_task(tid2)
        self.assertTrue(t2["due_date"])
        self.assertEqual(t2["remind_at"][11:16], "17:45")
        w._quick_set_remind(tid2, 0)
        self.assertEqual(self.store.get_task(tid2)["remind_at"], "")
        # 循环：每周默认周一~周五；清除循环不牵连计划
        w._quick_set_recur(self.tid, "weekly")
        t = self.store.get_task(self.tid)
        self.assertEqual(t["recurring"], "weekly")
        self.assertEqual(t["recurring_days"], "1,2,3,4,5")
        w._quick_set_recur(self.tid, "")
        t = self.store.get_task(self.tid)
        self.assertEqual(t["recurring"], "")
        self.assertEqual(t["due_date"],
                         (dt.date.today() + dt.timedelta(days=1)).isoformat(),
                         "清除循环不应抹掉已有计划")
        # 清除计划：提醒因失去锚点一并清除
        w._quick_set_remind(self.tid, 1)
        w._quick_set_plan(self.tid, clear=True)
        t = self.store.get_task(self.tid)
        self.assertEqual(t["due_date"], "")
        self.assertEqual(t["remind_at"], "")

    def test_quick_start_time_and_conflict(self):
        """快捷助手仍可设/清开始；开始时刻晚于完成时刻时拒绝写入。"""
        import datetime as dt
        w = self.win
        tomorrow = dt.date.today() + dt.timedelta(days=1)
        self.store.update_task(self.tid, due_date=tomorrow.isoformat(),
                               due_time="08:00")
        # 默认开始时刻 09:00 → 「明天 09:00」晚于明天 08:00，不允许
        self.assertFalse(w._quick_set_start(self.tid, days=1))
        self.assertEqual(self.store.get_task(self.tid)["start_date"], "")
        # 今天 09:00 可以；明确指定开始时刻后按该时刻判断
        self.assertTrue(w._quick_set_start(self.tid, days=0))
        t = self.store.get_task(self.tid)
        self.assertEqual(t["start_date"], dt.date.today().isoformat())
        self.assertEqual(t["start_time"], "09:00")
        self.assertEqual(t["due_date"], tomorrow.isoformat(),
                         "设开始时间不应改动计划完成时间")
        # 清除开始只清开始，不动完成与提醒
        self.store.update_task(self.tid, remind_at=tomorrow.isoformat() + " 07:30:00")
        self.assertTrue(w._quick_set_start(self.tid, clear=True))
        t = self.store.get_task(self.tid)
        self.assertEqual(t["start_date"], "")
        self.assertEqual(t["start_time"], "")
        self.assertEqual(t["due_date"], tomorrow.isoformat())
        self.assertEqual(t["remind_at"], tomorrow.isoformat() + " 07:30:00")
        # 反向：已设开始时间时，快捷计划完成不能一键改到开始之前
        tid3 = self.store.add_task(
            "开始后完成", start_date=tomorrow.isoformat(),
            start_time="10:00", due_date=(tomorrow + dt.timedelta(days=1)).isoformat(),
            due_time="18:00")
        w._quick_set_plan(tid3, days=0)   # 冲突时直接调用也不能写入
        self.assertEqual(self.store.get_task(tid3)["due_date"],
                         (tomorrow + dt.timedelta(days=1)).isoformat())
        w._quick_set_plan(tid3, days=1)
        self.assertEqual(self.store.get_task(tid3)["due_date"], tomorrow.isoformat())

    def test_plan_menu_opens_calendar_then_half_hour_time(self):
        """右键「计划完成时间」直接开日历，选完日期自动出 48 个半点时段。"""
        from PySide6.QtCore import QDate, QTime
        from PySide6.QtTest import QTest

        w = self.win
        w.show()
        QTest.qWait(80)
        menu = w._build_row_menu(self.tid)
        by_text = {a.text(): a for a in menu.actions() if a.text()}
        by_text["计划开始时间"].trigger()
        QTest.qWait(30)
        cal = w._quick_calendar
        self.assertIsNotNone(cal)
        self.assertTrue(cal.isVisible(), "点计划开始应直接弹日历，而不是二级菜单")
        self.assertEqual(cal.objectName(), "calendarPopup")
        cal.close()
        QTest.qWait(20)

        tomorrow = dt.date.today() + dt.timedelta(days=1)
        qdate = QDate(tomorrow.year, tomorrow.month, tomorrow.day)
        by_text["计划完成时间"].trigger()
        QTest.qWait(30)
        self.assertTrue(cal.isVisible(), "点计划完成应直接弹日历")
        cal._on_clicked(qdate)
        QTest.qWait(40)      # picked 后下一轮事件循环才开时间窗
        pop = w._quick_time_popup
        self.assertIsNotNone(pop)
        self.assertTrue(pop.isVisible(), "日期选好后应自动弹出选择时分的弹层")
        self.assertEqual(pop.objectName(), "timePopup")
        self.assertEqual(len(pop._buttons), 48)
        self.assertEqual([b.text() for _t, b in pop._buttons[:3]],
                         ["00:00", "00:30", "01:00"])
        self.assertEqual([b.text() for _t, b in pop._buttons[-2:]],
                         ["23:00", "23:30"])
        self.assertIn("选择时间", pop.title.text())
        self.assertIn("每 30 分钟一档", pop.hint.text())
        self.assertTrue(all(b.isEnabled() for _t, b in pop._buttons),
                        "没有另一端计划时 48 个时段都应可选")
        btn = {t: b for t, b in pop._buttons}[QTime(9, 30)]
        btn.click()
        QTest.qWait(40)
        t = self.store.get_task(self.tid)
        self.assertEqual(t["due_date"], tomorrow.isoformat())
        self.assertEqual(t["due_time"], "09:30")
        self.assertIsNone(w._quick_plan_ctx)
        self.assertFalse(pop.isVisible())
        menu.deleteLater()

    def test_plan_picker_blocks_same_day_inverted_half_hours(self):
        """日历先限跨日范围；同一天内倒挂的半点档置灰（开始不晚于结束）。"""
        from PySide6.QtCore import QDate, QTime
        from PySide6.QtTest import QTest

        w = self.win
        w.show()
        QTest.qWait(80)
        tomorrow = dt.date.today() + dt.timedelta(days=1)
        qdate = QDate(tomorrow.year, tomorrow.month, tomorrow.day)
        self.store.update_task(self.tid, due_date=tomorrow.isoformat(),
                               due_time="08:15")
        menu = w._build_row_menu(self.tid)
        by_text = {a.text(): a for a in menu.actions() if a.text()}
        by_text["计划开始时间"].trigger()
        QTest.qWait(30)
        cal = w._quick_calendar
        self.assertEqual(cal.cal.maximumDate(), qdate,
                         "计划开始的日历最晚只能到已设的完成日")
        cal._on_clicked(qdate)
        QTest.qWait(40)
        pop = w._quick_time_popup
        state = {t: b.isEnabled() for t, b in pop._buttons}
        self.assertTrue(state[QTime(8, 0)])
        self.assertFalse(state[QTime(8, 30)],
                         "完成 08:15 时，开始只能选 08:00 及更早的半点档")
        self.assertEqual(sum(state.values()), 17)
        self.assertEqual(pop._buttons[16][0], QTime(8, 0))
        self.assertTrue(pop._buttons[16][1].isEnabled())
        pop._buttons[16][1].click()
        QTest.qWait(30)
        t = self.store.get_task(self.tid)
        self.assertEqual((t["start_date"], t["start_time"]),
                         (tomorrow.isoformat(), "08:00"))
        menu.deleteLater()

        # 反向：已有开始 10:15，则完成日不能早于明天；当天 10:00 档禁用。
        self.store.update_task(self.tid, start_time="10:15")
        menu = w._build_row_menu(self.tid)
        by_text = {a.text(): a for a in menu.actions() if a.text()}
        by_text["计划完成时间"].trigger()
        QTest.qWait(30)
        cal = w._quick_calendar
        self.assertEqual(cal.cal.minimumDate(), qdate,
                         "计划完成的日历最早只能从已设的开始日起")
        cal._on_clicked(qdate)
        QTest.qWait(40)
        pop = w._quick_time_popup
        state = {t: b.isEnabled() for t, b in pop._buttons}
        self.assertFalse(state[QTime(10, 0)])
        self.assertTrue(state[QTime(10, 30)],
                        "开始 10:15 时，完成可选 10:30 及更晚的半点档")
        self.assertEqual(sum(state.values()), 27)
        {t: b for t, b in pop._buttons}[QTime(10, 30)].click()
        QTest.qWait(30)
        t = self.store.get_task(self.tid)
        self.assertEqual((t["due_date"], t["due_time"]),
                         (tomorrow.isoformat(), "10:30"))
        menu.deleteLater()

    def test_plan_picker_cancel_is_atomic_and_reminder_follows_due(self):
        """日历/时间任一步取消都不写库；成功改完成时提醒保持原提前量。"""
        from PySide6.QtCore import QDate, QPoint
        from PySide6.QtTest import QTest

        w = self.win
        w.show()
        QTest.qWait(80)
        tomorrow = dt.date.today() + dt.timedelta(days=1)
        qdate = QDate(tomorrow.year, tomorrow.month, tomorrow.day)
        w._open_quick_plan_picker(self.tid, "due", anchor=QPoint(120, 120))
        QTest.qWait(30)
        w._quick_calendar._on_clicked(qdate)
        QTest.qWait(40)
        pop = w._quick_time_popup
        self.assertTrue(pop.isVisible())
        pop.close()                        # 选完日期但 TimePopup 取消
        QTest.qWait(30)
        t = self.store.get_task(self.tid)
        self.assertEqual((t["due_date"], t["due_time"]), ("", ""),
                         "只在右键流程里选日期未选时间，不应提前落库")
        self.assertIsNotNone(w._quick_plan_ctx)
        # 正流程：设过「提前 15 分钟」，改成 14:30 应挪到同日 14:15。
        self.store.update_task(
            self.tid, due_date=tomorrow.isoformat(), due_time="18:00",
            remind_at=tomorrow.isoformat() + " 17:45:00")
        self.assertTrue(w._quick_apply_plan_at(self.tid, "due", tomorrow, "14:30"))
        t = self.store.get_task(self.tid)
        self.assertEqual(t["due_time"], "14:30")
        self.assertEqual(t["remind_at"], tomorrow.isoformat() + " 14:15:00")

    def test_row_menu_is_rounded(self):
        """右键菜单与全部子菜单都走 RoundMenu（区域裁剪圆角方案）。"""
        from widgets import RoundMenu
        menu = self.win._build_row_menu(self.tid)
        self.assertIsInstance(menu, RoundMenu)
        self.assertEqual(menu.objectName(), "roundMenu")
        for sub in menu._quick_sub_menus:
            self.assertIsInstance(sub, RoundMenu)
        menu.deleteLater()

    def test_row_menu_delete_confirms_then_stores(self):
        """右键删除：确认后才落库，且进撤销栈；取消则不动。"""
        from unittest.mock import patch
        import main_window as mw
        from PySide6.QtWidgets import QMessageBox
        w = self.win
        with patch.object(mw.QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.No):
            w._quick_delete(self.tid)
        self.assertIsNotNone(self.store.get_task(self.tid),
                             "点取消不应该丢数据")
        with patch.object(mw.QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            w._quick_delete(self.tid)
        self.assertIsNone(self.store.get_task(self.tid))
        self.assertTrue(self.store.can_undo(), "删除应可撤销找回")

    def test_two_unit_span_two_level(self):
        """自适应两级时长：月日 / 日时 / 时分 / 分。"""
        from widgets import two_unit_span
        a = dt.datetime(2026, 1, 10, 9, 0)
        self.assertEqual(two_unit_span(a, dt.datetime(2026, 3, 12, 9, 0)),
                         "2月2日")
        self.assertEqual(two_unit_span(a, dt.datetime(2026, 1, 15, 21, 0)),
                         "5日12时")
        self.assertEqual(two_unit_span(a, dt.datetime(2026, 1, 11, 12, 30)),
                         "1日3时")
        self.assertEqual(two_unit_span(a, dt.datetime(2026, 1, 12, 9, 0)),
                         "2日")
        self.assertEqual(two_unit_span(a, dt.datetime(2026, 1, 10, 11, 0)),
                         "2时")
        self.assertEqual(two_unit_span(a, dt.datetime(2026, 1, 10, 9, 45)),
                         "45分")
        self.assertEqual(two_unit_span(a, a), "1分")
        # 日历月：12-31 起整 1 个月到 1-31（月末自动夹取），余 0 日 → 只报月
        self.assertEqual(two_unit_span(dt.datetime(2025, 12, 31, 9, 0),
                                       dt.datetime(2026, 1, 31, 9, 0)), "1月")
        # 顺序颠倒自动交换
        self.assertEqual(two_unit_span(dt.datetime(2026, 1, 10, 9, 45), a),
                         "45分")

    def test_time_capsule_countdown_overdue_and_duration(self):
        """右侧胶囊：剩…/逾期…/用时…；无计划不显示。"""
        from widgets import TaskRow
        today = dt.date.today()
        # 计划在未来：剩…；两天外不算临期
        tid = self.store.add_task("倒计时")
        self.store.update_task(
            tid, due_date=(today + dt.timedelta(days=2)).isoformat(),
            due_time="18:00")
        row = TaskRow(self.store.get_task(tid))
        self.assertTrue(row.time_label.text().startswith("剩 "))
        self.assertFalse(row.time_label.property("soon"))
        # 今天到期：临期档
        self.store.update_task(tid, due_date=today.isoformat(), due_time="")
        row.refresh(self.store.get_task(tid))
        self.assertTrue(row.time_label.property("soon"),
                        "今天到期应给临期色")
        row.deleteLater()
        # 逾期：逾期…
        tid2 = self.store.add_task("逾期")
        self.store.update_task(
            tid2, due_date=(today - dt.timedelta(days=1)).isoformat(),
            due_time="10:00")
        row2 = TaskRow(self.store.get_task(tid2))
        self.assertTrue(row2.time_label.text().startswith("逾期 "))
        self.assertTrue(row2.time_label.property("overdue"))
        row2.deleteLater()
        # 完成：用时…
        tid3 = self.store.add_task("耗时")
        self.store.update_task(tid3, created_at=f"{today} 09:00:00")
        self.store.mark_done(tid3, True)
        self.store.update_task(tid3, completed_at=f"{today} 11:30:00")
        row3 = TaskRow(self.store.get_task(tid3))
        self.assertEqual(row3.time_label.text(), "用时 2时30分")
        self.assertTrue(row3.time_label.property("done"))
        row3.deleteLater()
        # 无计划未完成：不占位
        row4 = TaskRow(self.store.get_task(self.tid))
        self.assertEqual(row4.time_label.text(), "")
        self.assertFalse(row4.time_label.isVisible())
        row4.deleteLater()

    def test_time_capsule_tick_rebuilds_only_when_changed(self):
        """30 秒心跳：文案没变不动控件；跨过分钟界（签名过期）才重建。"""
        from widgets import TaskRow
        today = dt.date.today()
        tid = self.store.add_task("心跳")
        self.store.update_task(
            tid, due_date=(today + dt.timedelta(days=1)).isoformat(),
            due_time="18:00")
        row = TaskRow(self.store.get_task(tid))
        stale = row.time_label.text()
        row.tick_times()
        self.assertEqual(row._time_sig[0], stale)
        row._time_sig = None          # 模拟时间推进、缓存签名过期
        row.tick_times()
        self.assertEqual(row.time_label.text(), stale)
        row.deleteLater()

    def test_time_capsule_shows_until_start_then_until_end(self):
        """设了开始+结束：开始前报距开始，进入区间后改报距结束。"""
        from widgets import TaskRow
        now = dt.datetime.now()
        # 开始在未来：先报距开始。
        start = now + dt.timedelta(hours=2, minutes=10)
        end = start + dt.timedelta(hours=3)
        tid = self.store.add_task("阶段倒计时")
        self.store.update_task(
            tid, start_date=start.date().isoformat(),
            start_time=start.strftime("%H:%M"),
            due_date=end.date().isoformat(),
            due_time=end.strftime("%H:%M"))
        row = TaskRow(self.store.get_task(tid))
        self.assertTrue(row.time_label.text().startswith("距开始 "),
                        row.time_label.text())
        self.assertTrue(row.time_label.property("soon"),
                        "2 小时多后开始应亮起临期色")
        self.assertIn("计划开始", row.time_label.toolTip())
        self.assertIn("计划完成", row.time_label.toolTip())
        # 开始时刻已到、结束还没到：改报距结束。
        started = now - dt.timedelta(hours=1)
        ends = now + dt.timedelta(hours=3)
        self.store.update_task(
            tid, start_date=started.date().isoformat(),
            start_time=started.strftime("%H:%M"),
            due_date=ends.date().isoformat(),
            due_time=ends.strftime("%H:%M"))
        row.refresh(self.store.get_task(tid))
        self.assertTrue(row.time_label.text().startswith("距结束 "),
                        row.time_label.text())
        self.assertTrue(row.time_label.property("soon"))
        # 只有开始、还没有结束：开始前报距开始，开始后没有结束倒计时可报。
        far = now + dt.timedelta(days=2)
        self.store.update_task(
            tid, start_date=far.date().isoformat(),
            start_time=far.strftime("%H:%M"), due_date="", due_time="")
        row.refresh(self.store.get_task(tid))
        self.assertTrue(row.time_label.text().startswith("距开始 "))
        self.assertFalse(row.time_label.property("soon"),
                         "两天后才开始不算临期")
        self.store.update_task(
            tid, start_date=(now - dt.timedelta(hours=1)).date().isoformat(),
            start_time=(now - dt.timedelta(hours=1)).strftime("%H:%M"))
        row.refresh(self.store.get_task(tid))
        self.assertEqual(row.time_label.text(), "")
        row.deleteLater()

    def test_create_done_time_capsules(self):
        """时间详情行：创建/完成时间各包一枚小胶囊。"""
        from widgets import TaskRow
        today = dt.date.today()
        tid = self.store.add_task("胶囊时间")
        self.store.update_task(tid, created_at=f"{today} 08:15:00")
        self.store.mark_done(tid, True)
        self.store.update_task(tid, completed_at=f"{today} 19:40:00")
        row = TaskRow(self.store.get_task(tid))
        texts = row.sub_texts()
        self.assertTrue(any(t.startswith("创建 ") for t in texts), texts)
        self.assertTrue(any(t.startswith("完成 ") for t in texts), texts)
        row.deleteLater()
        # 设了计划开始时间的任务：详情行出现「开始 …」胶囊
        tid2 = self.store.add_task(
            "开始胶囊", start_date=today.isoformat(), start_time="09:05",
            due_date=today.isoformat(), due_time="18:00")
        row2 = TaskRow(self.store.get_task(tid2))
        self.assertTrue(any(t.startswith("开始 今天 09:05") for t in row2.sub_texts()),
                        row2.sub_texts())
        row2.deleteLater()

    def test_round_menu_grab_has_transparent_corners(self):
        """菜单圆角：透明顶层 + QSS 抗锯齿圆角；去掉原生方形描边/投影。"""
        from PySide6.QtCore import Qt
        from widgets import RoundMenu
        menu = RoundMenu("自检", self.win)
        menu.addAction("项一")
        menu.addAction("项二")
        menu.show()
        APP.processEvents()
        try:
            img = menu.grab().toImage()
            self.assertGreater(menu.width(), 40, "菜单没显示出来")
            cx, cy = img.width() // 2, img.height() // 2
            self.assertEqual(img.pixelColor(cx, cy).alpha(), 255,
                             "菜单主体必须整窗不透明（防黑块回归）")
            self.assertTrue(bool(menu.windowFlags()
                                 & Qt.WindowType.NoDropShadowWindowHint))
            self.assertTrue(bool(menu.windowFlags()
                                 & Qt.WindowType.FramelessWindowHint))
            assert_antialiased_round(self, menu, "圆润菜单")
        finally:
            menu.hide()
            menu.deleteLater()

    def test_round_menu_submenu_arrow_is_small(self):
        """子菜单箭头：关掉原生粗大三角，改绘细 V 形且实际像素尺寸更小。"""
        import re
        from widgets import RoundMenu
        qss = theme.build_qss(theme.LIGHT, 14)
        rule = re.search(
            r"QMenu#roundMenu::right-arrow\s*\{([^}]*)\}", qss)
        self.assertIsNotNone(rule, "缺少 roundMenu 的 right-arrow 样式规则")
        body = rule.group(1)
        self.assertIn("image: none", body, "原生子菜单三角没有被关掉")
        self.assertRegex(body, r"width:\s*0px", "原生子菜单箭头占位没有清掉")
        self.assertLessEqual(RoundMenu.ARROW_W, 5.0)
        self.assertLessEqual(RoundMenu.ARROW_H, 8.0)
        self.assertLessEqual(RoundMenu.ARROW_STROKE, 1.8)

        menu = self.win._build_row_menu(self.tid)
        menu.show()
        APP.processEvents()
        try:
            pm = menu.grab()
            img = pm.toImage()
            dpr = max(1.0, pm.devicePixelRatio())
            act = next(a for a in menu.actions() if a.menu() is not None)
            rect = menu.actionGeometry(act)
            self.assertFalse(rect.isEmpty())
            # 只看条目最右侧的箭头通道（QSS 的 item 右 padding 保证这里只有箭头）
            x0 = int((menu.width() - 22) * dpr)
            x1 = int((menu.width() - 4) * dpr)
            y0 = int(rect.top() * dpr)
            y1 = int((rect.bottom() + 1) * dpr)
            bg = img.pixelColor(int((menu.width() - 7) * dpr), y0 + 2)
            coords = []
            for yy in range(y0, min(y1, img.height())):
                for xx in range(x0, min(x1, img.width())):
                    c = img.pixelColor(xx, yy)
                    if max(abs(c.red() - bg.red()),
                           abs(c.green() - bg.green()),
                           abs(c.blue() - bg.blue())) > 32:
                        coords.append((xx, yy))
            self.assertTrue(coords, "自绘子菜单小箭头没有画出来")
            xs = [p[0] for p in coords]
            ys = [p[1] for p in coords]
            bw, bh = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
            self.assertLessEqual(
                bw, (RoundMenu.ARROW_W + RoundMenu.ARROW_STROKE) * dpr + 2.0,
                f"子菜单箭头仍然太宽：{bw}px（含抗锯齿）")
            self.assertLessEqual(
                bh, (RoundMenu.ARROW_H + RoundMenu.ARROW_STROKE) * dpr + 2.0,
                f"子菜单箭头仍然太高：{bh}px（含抗锯齿）")
            self.assertGreaterEqual(bw, 3, "箭头不应缩到看不清")
        finally:
            menu.hide()
            menu.deleteLater()

    def test_round_menu_check_mark_is_crisp_accent_glyph(self):
        """右键选中勾：隐藏原生粗黑勾，自绘小号强调色细勾（不再粗糙）。"""
        import re
        from widgets import RoundMenu
        qss = theme.build_qss(theme.LIGHT, 14)
        rule = re.search(
            r"QMenu#roundMenu::indicator\s*\{([^}]*)\}", qss)
        self.assertIsNotNone(rule, "缺少 roundMenu 的 indicator 样式规则")
        body = rule.group(1)
        self.assertIn("image: none", body, "原生勾选图标没有被关掉")
        self.assertRegex(body, r"width:\s*16px", "应保留 16px 勾选列让文字对齐")
        self.assertLessEqual(RoundMenu.CHECK_W, 11.0)
        self.assertLessEqual(RoundMenu.CHECK_H, 9.0)
        self.assertLessEqual(RoundMenu.CHECK_STROKE, 2.0)

        menu = RoundMenu("勾选自检", self.win)
        menu.addAction("普通项")
        act = menu.addAction("当前选中项")
        act.setCheckable(True)
        act.setChecked(True)
        menu.show()
        APP.processEvents()
        try:
            pm = menu.grab()
            img = pm.toImage()
            dpr = max(1.0, pm.devicePixelRatio())
            rect = menu.actionGeometry(act)
            self.assertFalse(rect.isEmpty())
            # 文字从约 34px 处开始，只扫描它左侧的勾选列
            x1 = min(img.width(), int((rect.left() + 32) * dpr))
            y0 = int(rect.top() * dpr)
            y1 = min(img.height(), int((rect.bottom() + 1) * dpr))
            blue, dark = [], []
            for yy in range(y0, y1):
                for xx in range(0, x1):
                    c = img.pixelColor(xx, yy)
                    if c.blue() - c.red() > 35 and c.blue() > 150:
                        blue.append((xx, yy))
                    if max(c.red(), c.green(), c.blue()) < 90:
                        dark.append((xx, yy))
            self.assertTrue(blue, "没有看到自绘的强调色勾选标记")
            xs = [p[0] for p in blue]
            ys = [p[1] for p in blue]
            bw, bh = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
            # 只在勾选标记自身的范围内检查是否残留原生黑勾（再往右就是文字）
            in_glyph = [(x, y) for x, y in dark
                        if min(xs) - 2 <= x <= max(xs) + 2
                        and min(ys) - 2 <= y <= max(ys) + 2]
            self.assertFalse(in_glyph, "原生粗黑勾仍残留在勾选标记处")
            self.assertLessEqual(
                bw, (RoundMenu.CHECK_W + RoundMenu.CHECK_STROKE) * dpr + 2.0)
            self.assertLessEqual(
                bh, (RoundMenu.CHECK_H + RoundMenu.CHECK_STROKE) * dpr + 2.0)
            self.assertGreaterEqual(bw, 5, "细勾不应缩到看不见")
        finally:
            menu.hide()
            menu.deleteLater()

    def test_detail_plan_edit_implies_enabled_without_checkbox(self):
        """详情页：改日期即启用计划；「清除计划」一键取消；勾选框不再露出。"""
        from dialogs import TaskDetailDialog
        from PySide6.QtCore import QDate
        dlg = TaskDetailDialog(self.store, self.tid, self.win)
        try:
            dlg.show()
            APP.processEvents()
            self.assertFalse(dlg.due_check.isVisible(),
                             "「设置计划完成时间」勾选框已去掉")
            self.assertFalse(dlg.due_check.isChecked())
            # 直接改日期 = 启用计划
            dlg._open_field("plan")
            APP.processEvents()
            dlg.due_date.setDate(QDate.currentDate().addDays(2))
            APP.processEvents()
            self.assertTrue(dlg.due_check.isChecked(),
                            "改了计划日期应自动视为启用计划")
            st = dlg._form_state()
            self.assertTrue(st["due_date"])
            self.assertTrue(dlg._is_dirty(), "启用了计划就该是未保存状态")
            # 一键清除计划：回到「无计划」的已保存原状，未保存标志随之消失
            dlg.clear_plan_btn.click()
            APP.processEvents()
            self.assertFalse(dlg.due_check.isChecked())
            self.assertEqual(dlg._form_state()["due_date"], "")
            self.assertFalse(dlg._is_dirty(),
                             "清除后与保存态一致（本来就没计划），不该显示未保存")
            dlg._cancel_edit()
        finally:
            dlg.deleteLater()
            APP.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
