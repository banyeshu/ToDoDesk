"""TodoDesk 数据层 —— SQLite 存储。

四张表：
  - tasks       待办任务（含状态、优先级、分类、截止/提醒、循环、星标）
  - attachments 任务附件（文件/文件夹/图片）
  - settings    键值对设置
  - activity    任务变更日志（创建/编辑/完成/附件/备注等历程）

使用标准库 sqlite3，单文件、进程内、零额外依赖。
"""

from __future__ import annotations

import os
import sys
import json
import hashlib
import logging
import sqlite3
import shutil
import zipfile
import tempfile
import datetime as dt
from pathlib import Path


APP_DIR_NAME = "TodoDesk"
LEGACY_APP_DIR_NAME = "TodoDeskPySide6"
# 数据库结构版本（PRAGMA user_version）：每次改表都 +1 并写增量迁移
SCHEMA_VERSION = 10
_log = logging.getLogger(__name__)

# 历史图起点：有计划开始日就用它，没有才退回创建日（1.3.80）。
# 与 history_model.history_start_date 同一口径；SQL 查询里直接内联使用。
_HISTORY_START_SQL = (
    "CASE WHEN start_date<>'' THEN start_date ELSE substr(created_at,1,10) END"
)


def _history_life_bounds(t: dict, today_iso: str | None = None) -> tuple[str, str]:
    """与周视图同源的历史生命周期 [起, 止]（YYYY-MM-DD）。

    起点：计划开始日优先，没有才退回创建日（与 `_HISTORY_START_SQL` 一致）；
    终点：已完成 = max(起, 计划完成, 实际完成)，保留提前完成的计划区间；
    未完成 = max(起, 今天, 计划完成)。处理日只在这个生命周期内有效。
    """
    start = (str(t.get("start_date") or "")[:10]
             or str(t.get("created_at") or "")[:10])
    if not start:
        return "", ""
    due = str(t.get("due_date") or "")[:10]
    if t.get("status") == 1:
        done = str(t.get("completed_at") or "")[:10]
        end = max([start] + ([due] if due else []) + ([done] if done else []))
    else:
        today = today_iso or dt.date.today().isoformat()
        end = max([start, today] + ([due] if due else []))
    return start, end


def _history_touch_allowed(t: dict, day: str, today_iso: str) -> bool:
    """只看历史生命周期内的“处理日”。

    今天提前编辑/设置一个明天才开工的任务，不应在今天的月/日历史里出现。
    已完成也一样：完成后再改备注、或把完成时间往回调，所产生的 edit/note
    记录都在完成日之后，不能把已经结束的历史条再次拉长。
    """
    start, end = _history_life_bounds(t, today_iso)
    if not start:
        return False
    return start <= str(day)[:10] <= end


def _file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def next_recurring_date(d: dt.date, recur: str, days_csv: str = "") -> dt.date:
    """循环任务的下一期日期（与完成后 spawn 的推算规则一致）。"""
    if recur == "monthly":
        month, year = d.month + 1, d.year
        if month > 12:
            month, year = 1, year + 1
        return dt.date(year, month, min(d.day, _days_in_month(year, month)))
    if recur == "weekly":
        days = [int(x) for x in (days_csv or "").split(",") if x.strip().isdigit()]
        if days:
            cur = d.isoweekday()
            nxt = [wd for wd in sorted(days) if wd > cur]
            target = nxt[0] if nxt else sorted(days)[0]
            delta = (target - cur) % 7 or 7
            return d + dt.timedelta(days=delta)
        return d + dt.timedelta(days=7)
    return d + dt.timedelta(days=1)


def next_occurrence(d: dt.date, recur: str, days_csv: str = "",
                    today: dt.date | None = None) -> dt.date:
    """下一次出现的循环日：推算结果已到/已过时，滚动到未来最近的循环日。

    月循环 11 号的实例拖延多日后补完成，下一期仍是下月 11 号，
    而不是已经过去的本期次月。
    """
    today = today or dt.date.today()
    nd = next_recurring_date(d, recur, days_csv)
    while nd <= today:
        nd = next_recurring_date(nd, recur, days_csv)
    return nd


def _fmt_dt(s: str) -> str:
    """把 'YYYY-MM-DD HH:MM:SS' 转成 'MM-DD HH:MM'（去掉年份便于展示）。"""
    if not s:
        return ""
    try:
        d = dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        return f"{d.month:02d}-{d.day:02d} {d.hour:02d}:{d.minute:02d}"
    except Exception:
        return s


def _span_seconds(start: str, end: str) -> int:
    """两个时间戳之间的秒数。"""
    try:
        a = dt.datetime.strptime(start, "%Y-%m-%d %H:%M:%S")
        b = dt.datetime.strptime(end, "%Y-%m-%d %H:%M:%S")
        return max(0, int((b - a).total_seconds()))
    except Exception:
        return 0


def humanize_duration(seconds: int) -> str:
    """把秒数转成自适应颗粒度的中文时长（分钟 / 小时 / 天）。"""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} 秒"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} 分钟"
    hours = seconds // 3600
    if hours < 24:
        rem = (seconds % 3600) // 60
        return f"{hours} 小时 {rem} 分钟" if rem else f"{hours} 小时"
    days = seconds // 86400
    rem_hours = (seconds % 86400) // 3600
    return f"{days} 天 {rem_hours} 小时" if rem_hours else f"{days} 天"


def _parse_date(s: str) -> dt.date:
    """从 'YYYY-MM-DD HH:MM:SS' 取日期部分，失败返回今天。"""
    try:
        return dt.datetime.strptime(s[:10], "%Y-%m-%d").date()
    except Exception:
        return dt.date.today()


def _was_late(t: dict) -> bool:
    """完成时是否逾期：有计划日按计划日比，无计划日按创建日比（跨天即逾期）。"""
    done_day = (t.get("completed_at") or "")[:10]
    if not done_day:
        return False
    anchor = t.get("due_date") or (t.get("created_at") or "")[:10]
    return bool(anchor) and done_day > anchor


def _days_in_month(y: int, m: int) -> int:
    if m == 12:
        nxt = dt.date(y + 1, 1, 1)
    else:
        nxt = dt.date(y, m + 1, 1)
    return (nxt - dt.date(y, m, 1)).days


def _exe_dir_readonly() -> Path | None:
    """只读得到 exe 同级 data 目录，不创建目录、不写探针。

    指针判断"当前运行目录是否更新"时不能有副作用，
    否则每次启动都会顺手改磁盘（也影响测试）。
    """
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent / "data"


def _exe_data_dir() -> Path | None:
    """打包版数据目录：exe 同级的 data/（绿色版、安装版统一）。

    目录不存在时自动创建；不可写（如装在 Program Files 又无权限）返回 None，
    由 Store 回退到用户目录。
    """
    if not getattr(sys, "frozen", False):
        return None
    d = Path(sys.executable).resolve().parent / "data"
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write_test"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError:
        _log.warning("程序目录 data/ 不可写，将回退到用户目录：%s", d)
        return None
    return d


def _app_dirs() -> list[Path]:
    """按优先级列出可用的数据目录（不创建）。"""
    dirs: list[Path] = []
    env_dir = os.environ.get("TODODESK_DATA_DIR")
    if env_dir:
        dirs.append(Path(env_dir))
    exe_dir = _exe_data_dir()
    if exe_dir is not None:
        dirs.append(exe_dir)
    roaming = Path(os.environ.get("APPDATA") or os.path.expanduser("~"))
    local = Path(os.environ.get("LOCALAPPDATA") or roaming)
    dirs.append(roaming / APP_DIR_NAME)
    dirs.append(local / APP_DIR_NAME)
    return dirs


def _legacy_dir() -> Path:
    base = Path(os.environ.get("APPDATA") or os.path.expanduser("~"))
    return base / LEGACY_APP_DIR_NAME


def _quarantine_db(path: Path) -> Path | None:
    """把结构不兼容的旧库改名保留，返回新路径；不删除用户数据。"""
    if not path.exists():
        return None
    dest = path.with_name(
        f"{path.stem}.incompatible-{dt.datetime.now():%Y%m%d-%H%M%S}{path.suffix}")
    try:
        path.replace(dest)
        for suffix in ("-wal", "-shm"):
            p = Path(str(path) + suffix)
            if p.exists():
                p.replace(str(dest) + suffix)
        return dest
    except OSError:
        return None


def _is_current_db(path: Path) -> bool:
    """判断一个库是不是当前 tasks 结构（旧原型库是 id/data JSON，不能直接迁移）。"""
    try:
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            cols = {r[1] for r in con.execute("PRAGMA table_info(tasks)")}
            return not cols or {"title", "status", "created_at"} <= cols
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return False


def _migrate_legacy_data(force: bool = False):
    """首次运行：把旧版用户目录数据搬到 exe/data。

    旧版可能把数据放在 %APPDATA%/TodoDesk（1.3.x）或
    %APPDATA%/TodoDeskPySide6（更早）。只迁移一次，marker 防止用户
    主动删库后又被旧数据“复活”；显式 TODODESK_DATA_DIR 时不迁移。
    """
    try:
        if os.environ.get("TODODESK_DATA_DIR"):
            return
        exe_dir = _exe_data_dir()
        if exe_dir is None:
            # 源码运行：保留旧行为，TodoDeskPySide6 -> %APPDATA%/TodoDesk
            legacy = _legacy_dir()
            if not (legacy / "tododesk.db").exists():
                return
            roaming = Path(os.environ.get("APPDATA") or os.path.expanduser("~"))
            target = roaming / APP_DIR_NAME
            if (target / "tododesk.db").exists():
                return
            target.mkdir(parents=True, exist_ok=True)
            for name in ("tododesk.db", "tododesk.db-wal", "tododesk.db-shm", "config.json"):
                src = legacy / name
                if src.exists():
                    shutil.copy2(src, target / name)
            return

        marker = exe_dir / ".migrated"
        if not force and (marker.exists() or (exe_dir / "tododesk.db").exists()):
            return
        roaming = Path(os.environ.get("APPDATA") or os.path.expanduser("~"))
        for src in (roaming / APP_DIR_NAME, _legacy_dir()):
            src_db = src / "tododesk.db"
            if not src_db.exists():
                continue
            if not _is_current_db(src_db):
                _log.warning("跳过不兼容的旧数据库（结构过旧）：%s", src_db)
                continue
            # 用 sqlite backup 而不是直接复制文件：旧库可能是 WAL 模式，
            # 直接复制 -wal/-shm 在旧进程仍打开时会得到不一致快照。
            try:
                src_con = sqlite3.connect(f"file:{src_db.as_posix()}?mode=ro",
                                          uri=True)
                dst_con = sqlite3.connect(str(exe_dir / "tododesk.db"))
                try:
                    src_con.backup(dst_con)
                finally:
                    dst_con.close()
                    src_con.close()
            except (sqlite3.Error, OSError):
                _log.warning("迁移旧数据库失败，跳过：%s", src_db, exc_info=True)
                continue
            if (src / "config.json").exists():
                shutil.copy2(src / "config.json", exe_dir / "config.json")
            att = src / "attachments"
            if att.is_dir():
                shutil.copytree(att, exe_dir / "attachments", dirs_exist_ok=True)
            break
        try:
            marker.write_text("migrated from user profile\n", encoding="utf-8")
        except OSError:
            pass
    except Exception:
        # 迁移失败不阻塞启动：Store 仍会按候选目录回退
        _log.warning("旧数据目录迁移失败", exc_info=True)


def _adopt_sibling_data() -> str | None:
    """绿色版常见坑：每个版本目录各带一份 data/，换目录后像"数据丢了"。

    当前库为空、且同级的其它 TodoDesk-* 目录里有任务时，自动接续那份数据
    （先备份原有空库），避免用户重启/换版本后以为任务消失。
    只读扫描，不改动其它目录。
    """
    if not getattr(sys, "frozen", False) or os.environ.get("TODODESK_DATA_DIR"):
        return None
    exe_dir = _exe_data_dir()
    if exe_dir is None:
        return None
    mine = exe_dir / "tododesk.db"
    try:
        if mine.exists():
            con = sqlite3.connect(f"file:{mine.as_posix()}?mode=ro", uri=True)
            try:
                if con.execute("SELECT count(*) FROM tasks").fetchone()[0] > 0:
                    return None
            finally:
                con.close()
        # exe_dir 本身就是 <版本目录>/data，上一级才是放各版本目录的位置
        parent = exe_dir.parent.parent
        if parent is None or not parent.is_dir():
            return None
        best, best_key = None, (-1.0, 0)
        for sib in parent.glob("TodoDesk-*"):
            cand = sib / "data" / "tododesk.db"
            if not cand.exists() or cand.resolve() == mine.resolve():
                continue
            if not _is_current_db(cand):
                continue
            try:
                con = sqlite3.connect(f"file:{cand.as_posix()}?mode=ro", uri=True)
                try:
                    n = con.execute("SELECT count(*) FROM tasks").fetchone()[0]
                finally:
                    con.close()
            except (sqlite3.Error, OSError):
                continue
            # dbx 式选择：优先最近使用（mtime），其次任务数
            key = (cand.stat().st_mtime, n)
            if key > best_key:
                best, best_key = cand, key
        if best is None or best_key[1] == 0:
            return None
        if mine.exists():
            _quarantine_db(mine)
        src = sqlite3.connect(f"file:{best.as_posix()}?mode=ro", uri=True)
        dst = sqlite3.connect(str(mine))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        att_src = best.parent / "attachments"
        if att_src.is_dir():
            shutil.copytree(att_src, exe_dir / "attachments", dirs_exist_ok=True)
        # 接续后写入共享指针：之后的其它版本目录也直接跟随这份数据
        _write_pointer(exe_dir)
        _log.warning("已接续同级版本目录的数据：%s（%d 个任务）", best, best_key[1])
        return str(best)
    except Exception:
        _log.warning("接续同级数据目录失败", exc_info=True)
        return None


def _pointer_file() -> Path:
    """共享数据指针：让所有绿色版版本目录都接续同一份数据（dbx 式升级）。

    指针放在各版本目录的公共父目录下（如 dist/TodoDesk-shared/），
    与数据同盘，不依赖 C 盘用户目录；该处不可写时回退 %APPDATA%。
    """
    if getattr(sys, "frozen", False):
        try:
            exe_dir = _exe_data_dir()
            if exe_dir is not None:
                # exe_dir 是 <某目录>/TodoDesk-x.y-green/data，向上取到版本目录的父级
                parent = exe_dir.parent.parent
                d = parent / "TodoDesk-shared"
                d.mkdir(parents=True, exist_ok=True)
                probe = d / ".probe"
                probe.write_text("", encoding="utf-8")
                probe.unlink()
                return d / "data-dir.txt"
        except OSError:
            pass
    base = Path(os.environ.get("APPDATA") or os.path.expanduser("~"))
    return base / APP_DIR_NAME / "data-dir.txt"


def _version_key(name: str) -> tuple:
    """把目录名里的版本号解析成可比较的 tuple（如 TodoDesk-1.3.27-green）。"""
    import re
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", name)
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def _my_version_key() -> tuple:
    try:
        from version import __version__
        return _version_key(__version__)
    except Exception:
        return (0, 0, 0)


def _is_version_dir(d: Path) -> bool:
    """d 是否位于形如 TodoDesk-1.3.53-green 的版本目录下（d 通常是它的 data）。"""
    import re
    return bool(re.match(r"TodoDesk-\d+\.\d+\.\d+", d.parent.name))


def _read_pointer() -> Path | None:
    try:
        txt = _pointer_file().read_text(encoding="utf-8").strip()
        if not txt:
            return None
        p = Path(txt)
        if not ((p / "tododesk.db").exists() and _is_current_db(p / "tododesk.db")):
            return None
        # 指针指向的目录比当前 exe 旧时，自动改跟随当前 exe 自己的 data：
        # 否则用户双击了新版本，实际读写的仍是旧目录（界面/版本像没更新）。
        # 但只对「按版本号命名的绿色版目录」这么做：像 dist/TodoDesk-shared/data
        # 这种与版本无关的共享数据目录是刻意的长期位置，绝不能被换掉。
        exe_dir = _exe_dir_readonly()
        if (exe_dir is not None and p.resolve() != exe_dir.resolve()
                and _is_version_dir(p)):
            # 只在当前 exe 目录已有数据（或可写）时才改跟随，避免新建空库顶掉旧数据
            can_follow = (exe_dir / "tododesk.db").exists() or exe_dir.is_dir()
            if can_follow and _version_key(p.parent.name) < _my_version_key():
                concrete = _exe_data_dir() or exe_dir
                _write_pointer(concrete)
                return concrete
        return p
    except OSError:
        pass
    return None


def _write_pointer(d: Path) -> None:
    try:
        f = _pointer_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(str(d) + "\n", encoding="utf-8")
    except OSError as exc:
        _log.warning("写入数据指针失败：%s", exc)


def _app_dir() -> Path:
    d = _app_dirs()[0]
    d.mkdir(parents=True, exist_ok=True)
    return d


def db_path() -> Path:
    return _app_dir() / "tododesk.db"


def _config_file() -> Path:
    return _app_dir() / "config.json"


def _load_config() -> dict:
    for d in (_app_dir(), _legacy_dir()):
        try:
            with open(d / "config.json", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            continue
    return {}


def _save_config(cfg: dict):
    try:
        _config_file().parent.mkdir(parents=True, exist_ok=True)
        with open(_config_file(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _resolve_db_path() -> str:
    """实际数据库路径。

    打包版固定用 exe/data（除非显式设置 TODODESK_DATA_DIR）；
    源码运行仍支持 config.json 的 storage_dir。
    """
    if (getattr(sys, "frozen", False)
            and not os.environ.get("TODODESK_DATA_DIR")):
        # dbx 式升级：跟随共享指针，所有版本目录共用同一份数据
        ptr = _read_pointer()
        if ptr is not None:
            return str(ptr / "tododesk.db")
        d = _exe_data_dir()
        if d is not None:
            _write_pointer(d)
            return str(d / "tododesk.db")
    cfg = _load_config()
    sd = cfg.get("storage_dir", "")
    if sd:
        p = Path(sd) / "tododesk.db"
        if p.exists():
            return str(p)
    return str(db_path())



def _tmp_candidate() -> str | None:
    """最后兜底的临时目录候选。

    %TEMP% 不可写时 tempfile.gettempdir() 会直接抛 RuntimeError（受限实例常见），
    所以这里只当「多一个候选」，拿不到就返回 None——不能让它把整个 Store() 拖崩，
    否则用户看到的会是「数据库无法打开」这种完全跑偏的报错。
    """
    try:
        root = tempfile.gettempdir()
    except Exception:
        return None
    return str(Path(root) / APP_DIR_NAME / "tododesk.db")

class StoreOpenError(RuntimeError):
    """所有候选目录都不可写时的明确错误（带候选路径，便于用户排查）。"""


class Store:
    """任务与设置的数据访问封装。"""

    def __init__(self, path: str | os.PathLike | None = None):
        if path:
            candidates = [str(path)]
        else:
            _migrate_legacy_data()
            _adopt_sibling_data()
            candidates = [str(_resolve_db_path())]
            candidates += [str(d / "tododesk.db") for d in _app_dirs()]
            # 最后兜底：临时目录（极端情况下至少能启动，不至于弹 traceback）
            tmp = _tmp_candidate()
            if tmp:
                candidates.append(tmp)
        seen, ordered = set(), []
        for c in candidates:
            if c not in seen:
                seen.add(c)
                ordered.append(c)

        errors = []
        self.conn = None
        exe_dir = _exe_data_dir()
        explicit = bool(path)
        for cand in ordered:
            retried = False
            while True:
                try:
                    Path(cand).parent.mkdir(parents=True, exist_ok=True)
                    conn = sqlite3.connect(cand, check_same_thread=False)
                    self.conn = conn
                    conn.row_factory = sqlite3.Row
                    # 旧原型库（tasks.id/data JSON）结构不兼容，先隔离备份，
                    # 再用全新库启动，避免 "no such column: status" 崩溃。
                    cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)")}
                    if cols and not {"title", "status", "created_at"} <= cols:
                        raise sqlite3.OperationalError("旧版数据库结构不兼容")
                    conn.execute("PRAGMA journal_mode=WAL")
                    # 每约 256 页(≈1MB)自动合并一次，缩小“只存在于 WAL”的窗口
                    conn.execute("PRAGMA wal_autocheckpoint=256")
                    conn.execute("PRAGMA synchronous=FULL")
                    conn.execute("PRAGMA foreign_keys=ON")
                    self.path = cand
                    self.conn = conn
                    self._create_schema()
                    self._migrate()
                    break
                except (sqlite3.Error, OSError) as exc:
                    errors.append(f"{cand} -> {exc}")
                    try:
                        if self.conn is not None:
                            self.conn.close()
                    except Exception:
                        pass
                    self.conn = None
                    msg = str(exc)
                    can_quarantine = (explicit
                                      or (exe_dir is not None
                                          and Path(cand).parent == exe_dir))
                    if (not retried and can_quarantine
                            and isinstance(exc, sqlite3.OperationalError)
                            and ("no such column" in msg or "不兼容" in msg
                                 or "no column" in msg)):
                        moved = _quarantine_db(Path(cand))
                        if moved is not None:
                            _log.warning("已隔离旧结构数据库：%s", moved)
                            if not explicit and exe_dir is not None:
                                # 隔离后可重新尝试从旧用户目录迁移有效数据
                                _migrate_legacy_data(force=True)
                            retried = True
                            continue
                    break
            if self.conn is not None:
                break
        if self.conn is None:
            raise StoreOpenError(
                "无法打开数据库，请检查磁盘权限或设置 TODODESK_DATA_DIR。\n"
                + "\n".join(errors))
        if self.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
            _log.warning("WAL 模式不可用，已回退到其它日志模式：%s", self.path)
        # 变更订阅：视图层不再靠手工 refresh_all，由数据层通知
        self._listeners: list = []
        self._undo_stack: list = []   # (描述, 逆操作回调)，最多 30 步
        # 逾期口径缓存（避免每行任务都查一次 settings 表）
        self._overdue_no_due = self.get_setting("overdue_no_due", "1") == "1"

    def _migrate(self):
        """按 SCHEMA_VERSION 做增量迁移；每一步都幂等，可重复执行。"""
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(tasks)")}
        # v8：计划开始时间（可空；已有的计划完成 / 逾期 / 提醒语义不变）
        if "start_date" not in cols:
            self.conn.execute(
                "ALTER TABLE tasks ADD COLUMN start_date TEXT NOT NULL DEFAULT ''"
            )
        if "start_time" not in cols:
            self.conn.execute(
                "ALTER TABLE tasks ADD COLUMN start_time TEXT NOT NULL DEFAULT ''"
            )
        if "recurring_days" not in cols:
            self.conn.execute(
                "ALTER TABLE tasks ADD COLUMN recurring_days TEXT NOT NULL DEFAULT ''"
            )
        # v10：备注富文本（粗体/斜体/下划线/字色/文字底色）；note 继续存纯文本，
        # 搜索、悬停卡、通知与旧版本都只读 note，不会看到 HTML 标签。
        if "note_html" not in cols:
            self.conn.execute(
                "ALTER TABLE tasks ADD COLUMN note_html TEXT NOT NULL DEFAULT ''"
            )
        attach_cols = {r["name"] for r in self.conn.execute(
            "PRAGMA table_info(attachments)")}
        if "content_hash" not in attach_cols:
            self.conn.execute(
                "ALTER TABLE attachments ADD COLUMN content_hash TEXT NOT NULL DEFAULT ''"
            )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_attach_hash ON attachments(content_hash)"
        )
        # v3：提醒去重表，重启后不再重复弹同一条提醒
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS reminders_fired ("
            " task_id INTEGER NOT NULL,"
            " remind_at TEXT NOT NULL,"
            " fired_at TEXT NOT NULL,"
            " PRIMARY KEY (task_id, remind_at))"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_reminders_task ON reminders_fired(task_id)"
        )
        current = self.conn.execute("PRAGMA user_version").fetchone()[0]
        # 幂等执行：即使版本已经是 5，也修复仍残留的绝对路径
        self._migrate_attachment_paths()
        if current < 7:
            # v7：移除分类功能，category 列不再使用（SQLite >= 3.35 支持 DROP）
            tcols = {r["name"] for r in self.conn.execute("PRAGMA table_info(tasks)")}
            if "category" in tcols:
                try:
                    self.conn.execute("ALTER TABLE tasks DROP COLUMN category")
                except sqlite3.OperationalError as exc:
                    # 旧版 SQLite 不支持 DROP COLUMN：列保留但代码不再读写
                    _log.warning("category 列删除失败（不影响使用）：%s", exc)
        if current < 6:
            self._backfill_attachment_hashes()
        if current != SCHEMA_VERSION:
            self.conn.execute(f"PRAGMA user_version={int(SCHEMA_VERSION)}")
        self.conn.commit()

    def _migrate_attachment_paths(self):
        """把旧版绝对附件路径改成相对数据目录，随 data/ 整体移动不再失效。"""
        storage = Path(self.storage_dir()).resolve()
        rows = self.conn.execute(
            "SELECT id,task_id,path FROM attachments").fetchall()
        for r in rows:
            raw = r["path"] or ""
            p = Path(raw)
            if not raw or not p.is_absolute():
                continue
            rel = None
            try:
                rel = p.resolve().relative_to(storage)
            except (ValueError, OSError):
                # 数据目录换位置时，尝试当前任务附件目录下的同名文件
                candidate = (Path(self.task_attachments_dir(r["task_id"])) / p.name)
                if candidate.exists():
                    try:
                        rel = candidate.resolve().relative_to(storage)
                    except (ValueError, OSError):
                        rel = None
            if rel is not None:
                self.conn.execute(
                    "UPDATE attachments SET path=? WHERE id=?",
                    (rel.as_posix(), r["id"]))

    def _backfill_attachment_hashes(self):
        """为旧附件补 SHA-256，后续新增同内容文件可直接复用。"""
        rows = self.conn.execute(
            "SELECT id,task_id,path FROM attachments "
            "WHERE content_hash='' AND kind!='folder'").fetchall()
        for r in rows:
            p = self._resolve_attachment_path(r["path"])
            if p is not None and p.is_file():
                try:
                    self.conn.execute(
                        "UPDATE attachments SET content_hash=? WHERE id=?",
                        (_file_sha256(p), r["id"]))
                except OSError:
                    pass

    def _resolve_attachment_path(self, raw: str) -> Path | None:
        if not raw:
            return None
        p = Path(raw)
        return p if p.is_absolute() else Path(self.storage_dir()) / p

    # ------------------------------------------------------------- 变更订阅
    def subscribe(self, fn):
        """注册变更回调 fn(kind, task_id)；返回取消订阅函数。"""
        self._listeners.append(fn)

        def _off():
            try:
                self._listeners.remove(fn)
            except ValueError:
                pass

        return _off

    def _emit(self, kind: str, task_id: int | None = None, **info):
        """广播数据变更。回调异常只记录，不影响写入与其它订阅者。"""
        for fn in list(self._listeners):
            try:
                fn(kind, task_id, **info)
            except Exception:
                _log.exception("store listener failed: kind=%s task=%s", kind, task_id)

    # ------------------------------------------------------------------ schema
    def _create_schema(self):
        c = self.conn
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                title        TEXT NOT NULL,
                note         TEXT NOT NULL DEFAULT '',
                note_html    TEXT NOT NULL DEFAULT '',   -- v10：备注富文本片段（纯文本另存 note）
                status       INTEGER NOT NULL DEFAULT 0,   -- 0 未完成 / 1 已完成
                priority     INTEGER NOT NULL DEFAULT 1,   -- 0 低 / 1 中 / 2 高
                start_date   TEXT NOT NULL DEFAULT '',     -- 计划开始 YYYY-MM-DD
                start_time   TEXT NOT NULL DEFAULT '',     -- 计划开始 HH:MM
                due_date     TEXT NOT NULL DEFAULT '',     -- YYYY-MM-DD
                due_time     TEXT NOT NULL DEFAULT '',     -- HH:MM
                remind_at    TEXT NOT NULL DEFAULT '',     -- YYYY-MM-DD HH:MM:SS
                recurring    TEXT NOT NULL DEFAULT '',     -- ''/daily/weekly/monthly
                recurring_days TEXT NOT NULL DEFAULT '',  -- 每周哪几天 '1,3,5'（周1..7）
                starred      INTEGER NOT NULL DEFAULT 0,
                created_at   TEXT NOT NULL,
                completed_at TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS attachments (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id    INTEGER NOT NULL,
                name       TEXT NOT NULL,
                path       TEXT NOT NULL,
                kind       TEXT NOT NULL DEFAULT 'file',   -- file/folder/image
                size       TEXT NOT NULL DEFAULT '',
                content_hash TEXT NOT NULL DEFAULT '',     -- SHA-256，重复内容只存一份
                created_at TEXT NOT NULL,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS activity (
                id      INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                ts      TEXT NOT NULL,                -- YYYY-MM-DD HH:MM:SS
                kind    TEXT NOT NULL,                -- create/edit/note/complete/uncomplete/attach_add/attach_del/star
                detail  TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS import_records (
                source_key  TEXT PRIMARY KEY,          -- 来源文件名::工作表::行号
                task_id     INTEGER NOT NULL,
                source      TEXT NOT NULL DEFAULT '',
                imported_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
            CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(due_date);
            -- v4：月/周/日视图大量按“日期部分”过滤，表达式索引避免全表扫描
            CREATE INDEX IF NOT EXISTS idx_tasks_created_day
                ON tasks(substr(created_at, 1, 10));
            CREATE INDEX IF NOT EXISTS idx_tasks_completed_day
                ON tasks(substr(completed_at, 1, 10));
            CREATE INDEX IF NOT EXISTS idx_tasks_status_due
                ON tasks(status, due_date);
            CREATE INDEX IF NOT EXISTS idx_tasks_created
                ON tasks(created_at);
            CREATE INDEX IF NOT EXISTS idx_activity_day_kind
                ON activity(substr(ts, 1, 10), kind);
            CREATE INDEX IF NOT EXISTS idx_attach_task ON attachments(task_id);
            CREATE INDEX IF NOT EXISTS idx_activity_task ON activity(task_id);
            CREATE INDEX IF NOT EXISTS idx_import_task ON import_records(task_id);
            """
        )
        self.conn.commit()

    # ------------------------------------------------------------------ utils
    @staticmethod
    def now() -> str:
        return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def today() -> str:
        return dt.date.today().isoformat()

    # ---------------------------------------------------------------- settings
    def get_setting(self, key: str, default=None):
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key=?", (key,)
        ).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value):
        try:
            self.conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            self.conn.commit()
        except sqlite3.OperationalError:
            # WAL/磁盘异常时尝试恢复：删除 WAL/SHM 并重连
            self._recover_conn()
            self.conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            self.conn.commit()
        if key == "overdue_no_due":
            self._overdue_no_due = str(value) == "1"

    def _recover_conn(self):
        """WAL 损坏导致 disk I/O error 时重连。

        绝不直接删除 -wal：里面可能有尚未合并回主库的已提交数据。
        先尝试 checkpoint，失败才把 WAL 改名保留（可事后抢救），再重连。
        """
        try:
            self.conn.execute("PRAGMA wal_checkpoint(FULL)")
        except Exception:
            pass
        try:
            self.conn.close()
        except Exception:
            pass
        wal = self.path + "-wal"
        if os.path.exists(wal):
            stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            try:
                os.replace(wal, f"{wal}.corrupt-{stamp}")
                _log.warning("WAL 无法合并，已改名保留：%s", f"{wal}.corrupt-{stamp}")
            except OSError:
                pass
        for suf in ("-shm",):
            try:
                os.remove(self.path + suf)
            except OSError:
                pass
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")

    def get_settings(self) -> dict:
        rows = self.conn.execute("SELECT key,value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}

    # ---------------------------------------------------------------- activity
    FIELD_LABELS = {
        "title": "标题", "due_date": "计划日期", "due_time": "计划时间",
        "start_date": "计划开始日期", "start_time": "计划开始时间",
        "recurring": "循环", "priority": "优先级",
        "remind_at": "提醒", "recurring_days": "每周重复日",
    }
    RECUR_NAMES = {"daily": "每日", "weekly": "每周", "monthly": "每月"}

    def _log(self, task_id: int, kind: str, detail: str = ""):
        """写入一条变更日志。备注类 10 分钟内合并为一条（打字不刷屏）。"""
        now = self.now()
        if kind == "note":
            row = self.conn.execute(
                "SELECT id, ts, detail FROM activity WHERE task_id=? AND kind='note' "
                "ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()
            if row and _span_seconds(row["ts"], now) < 600:
                # 保留首次的前缀（添加/修改/清空），仅更新时间与内容
                if (row["detail"].startswith("添加备注")
                        and detail.startswith("修改备注")):
                    detail = "添加备注" + detail[len("修改备注"):]
                self.conn.execute(
                    "UPDATE activity SET ts=?, detail=? WHERE id=?",
                    (now, detail, row["id"]))
                self.conn.commit()
                return
        self.conn.execute(
            "INSERT INTO activity(task_id,ts,kind,detail) VALUES (?,?,?,?)",
            (task_id, now, kind, detail))
        self.conn.commit()

    def activity_timeline(self, task_id: int) -> list[dict]:
        """任务历程：真实日志 + 旧任务（无日志）合成创建/完成节点。"""
        rows = self.conn.execute(
            "SELECT ts,kind,detail FROM activity WHERE task_id=? "
            "ORDER BY ts ASC, id ASC", (task_id,)).fetchall()
        items = [{"ts": r["ts"], "kind": r["kind"], "detail": r["detail"]}
                 for r in rows]
        if items:
            return items
        # 旧任务兜底：从现有字段合成基础历程
        t = self.get_task(task_id)
        if not t:
            return []
        create_detail = "创建待办"
        if t["due_date"]:
            create_detail += f"，计划 {t['due_date']}" + (f" {t['due_time']}" if t["due_time"] else "")
        if t["recurring"]:
            create_detail += f"，{self.RECUR_NAMES.get(t['recurring'], '循环')}"
        items.append({"ts": t["created_at"], "kind": "create",
                      "detail": create_detail})
        if t["status"] == 1 and t["completed_at"]:
            late = _was_late(t)
            items.append({
                "ts": t["completed_at"], "kind": "complete",
                "detail": "逾期完成" if late else "按时完成"})
        return items

    # ------------------------------------------------------------------- tasks
    def add_task(self, title: str, note="", priority=1,
                 due_date="", due_time="", remind_at="", recurring="",
                 recurring_days="", starred=0, created_at="",
                 start_date="", start_time="", note_html="") -> int:
        created = created_at or self.now()
        cur = self.conn.execute(
            """INSERT INTO tasks
               (title,note,status,priority,start_date,start_time,
                due_date,due_time,
                remind_at,recurring,recurring_days,starred,created_at,completed_at,
                note_html)
               VALUES (?,?,0,?,?,?,?,?,?,?,?,?,?,'',?)""",
            (title, note, priority, start_date, start_time, due_date, due_time,
             remind_at, recurring, recurring_days, starred, created,
             str(note_html or "")),
        )
        self.conn.commit()
        tid = cur.lastrowid
        detail = f"创建待办「{title}」"
        if start_date:
            detail += f"，开始 {start_date}" + (f" {start_time}" if start_time else "")
        if due_date:
            detail += f"，计划 {due_date}" + (f" {due_time}" if due_time else "")
        if recurring:
            detail += f"，{self.RECUR_NAMES.get(recurring, '循环')}"
        if note:
            detail += "，附备注"
        self._log(tid, "create", detail)
        if created != self.now():
            # 回填的创建时间：历程创建节点也落在同一天，详情页两处一致
            self.conn.execute(
                "UPDATE activity SET ts=? WHERE task_id=? AND kind='create'",
                (created, tid))
            self.conn.commit()
        self._emit("task_added", tid)
        return tid

    def update_task(self, task_id: int, **fields):
        allowed = {
            "title", "note", "status", "priority", "due_date",
            "due_time", "remind_at", "recurring", "recurring_days", "starred",
            "created_at", "completed_at", "start_date", "start_time",
            "note_html",
        }
        # 只改纯文本（导入/脚本/旧调用）时，旧的富文本片段已不对应，一并清空；
        # 富文本编辑器保存时会同时传 note 与 note_html，不受影响。
        if "note" in fields and "note_html" not in fields:
            fields["note_html"] = ""
        sets, vals = [], []
        for k, v in fields.items():
            if k in allowed:
                sets.append(f"{k}=?")
                vals.append(v)
        if not sets:
            return
        old = self.conn.execute(
            "SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        self.conn.execute(
            f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", (*vals, task_id)
        )
        self.conn.commit()
        if old is None:
            return
        # 改期/改提醒时间后允许再次提醒
        if {"remind_at", "due_date", "due_time"} & set(fields):
            self.clear_reminders(task_id)
        self._sync_activity_times(dict(old), fields, task_id)
        self._log_changes(dict(old), fields, task_id)
        self._emit("task_updated", task_id)

    def _sync_activity_times(self, old: dict, fields: dict, task_id: int):
        """修正创建/完成时间后，把历程里的对应节点一起挪到新时间。

        详情页顶部信息行直接读任务字段，下面的「任务历程」读 activity 日志；
        只改字段会让两处时间对不上，所以这里同步历程节点。
        取消完成（status 同时变化）不算时间修正，历史完成记录保留不动。
        """
        status_changed = ("status" in fields
                          and old.get("status", 0) != fields["status"])
        if "created_at" in fields:
            new_c = str(fields["created_at"] or "")
            if new_c and new_c != str(old.get("created_at") or ""):
                self.conn.execute(
                    "UPDATE activity SET ts=? WHERE task_id=? AND kind='create'",
                    (new_c, task_id))
        if "completed_at" in fields and not status_changed:
            new_s = str(fields["completed_at"] or "")
            old_s = str(old.get("completed_at") or "")
            if new_s and new_s != old_s:
                self.conn.execute(
                    "UPDATE activity SET ts=? WHERE task_id=? AND kind='complete' "
                    "AND ts=?", (new_s, task_id, old_s))
        self.conn.commit()

    def _log_changes(self, old: dict, fields: dict, task_id: int):
        """按字段差异写变更日志：完成/取消单独记，备注走合并，其余聚合一条。"""
        edits, note_new = [], ""
        status_changed = ("status" in fields
                          and old.get("status", 0) != fields["status"])
        for k, v in fields.items():
            ov = old.get(k, "")
            if k == "status":
                continue
            if k == "note_html":
                continue
            if str(ov) == str(v):
                continue
            if k == "completed_at":
                # 完成/取消完成另有日志，只有单独改时间时才记一条
                if not status_changed:
                    edits.append("完成时间「%s」→「%s」" % (
                        self._field_text(k, ov), self._field_text(k, v)))
                continue
            if k == "created_at":
                edits.append("创建时间「%s」→「%s」" % (
                    self._field_text(k, ov), self._field_text(k, v)))
                continue
            if k == "note":
                note_new = str(v)
                continue
            if k == "starred":
                self._log(task_id, "star",
                          "加星标" if v else "取消星标")
                continue
            label = self.FIELD_LABELS.get(k, k)
            ov_txt, nv_txt = self._field_text(k, ov), self._field_text(k, v)
            edits.append(f"{label}「{ov_txt}」→「{nv_txt}」")
        if edits:
            self._log(task_id, "edit", "；".join(edits))
        if "note" in fields:
            old_note = str(old.get("note", ""))
            new_note = str(fields["note"])
            if old_note != new_note:
                summary = (new_note[:60] + "…") if len(new_note) > 60 else new_note
                txt = "添加备注" if not old_note else "修改备注"
                self._log(task_id, "note",
                          f"{txt}：{summary}" if summary else "清空备注")
        # 只改了粗体/颜色/底色（纯文本没变）也留一条备注历程，说明当天动过备注；
        # 纯文本也变时已记「添加/修改备注」，不重复。
        plain_changed = ("note" in fields
                         and str(old.get("note", "")) != str(fields.get("note", "")))
        if ("note_html" in fields and not plain_changed
                and str(old.get("note_html") or "")
                != str(fields.get("note_html") or "")):
            self._log(task_id, "note", "调整备注格式")
        # 完成 / 取消完成
        if "status" in fields:
            old_st = old.get("status", 0)
            new_st = fields["status"]
            if old_st != new_st:
                if new_st == 1:
                    probe = {
                        "due_date": old.get("due_date", ""),
                        "created_at": old.get("created_at", ""),
                        "completed_at": fields.get("completed_at") or self.now(),
                    }
                    self._log(task_id, "complete",
                              "逾期完成" if _was_late(probe) else "按时完成")
                else:
                    self._log(task_id, "uncomplete", "取消完成，重新打开")

    def _field_text(self, k: str, v) -> str:
        if v == "" or v is None:
            return "无"
        if k == "recurring":
            return self.RECUR_NAMES.get(str(v), str(v))
        if k == "priority":
            return {0: "低", 1: "中", 2: "高"}.get(v, str(v))
        return str(v)

    # ------------------------------------------------------------------ 撤销
    def _snapshot_task(self, task_id: int):
        """完整抓取任务及其附属记录（附件行、提醒去重行），供撤销恢复。"""
        row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return None
        return {
            "task": dict(row),
            "attachments": [dict(r) for r in self.conn.execute(
                "SELECT * FROM attachments WHERE task_id=?", (task_id,))],
            "fired": [dict(r) for r in self.conn.execute(
                "SELECT * FROM reminders_fired WHERE task_id=?", (task_id,))],
        }

    def _restore_task_snapshot(self, snap: dict):
        """把快照原样写回（保留原 id 与创建时间），并广播刷新。"""
        t = snap["task"]
        cols = list(t.keys())
        self.conn.execute(
            "INSERT OR REPLACE INTO tasks(%s) VALUES (%s)" % (
                ",".join(cols), ",".join("?" * len(cols))),
            [t[c] for c in cols])
        for a in snap["attachments"]:
            acols = list(a.keys())
            self.conn.execute(
                "INSERT OR REPLACE INTO attachments(%s) VALUES (%s)" % (
                    ",".join(acols), ",".join("?" * len(acols))),
                [a[c] for c in acols])
        for f in snap["fired"]:
            self.conn.execute(
                "INSERT OR REPLACE INTO reminders_fired(task_id,remind_at,fired_at) "
                "VALUES (?,?,?)", (f["task_id"], f["remind_at"], f["fired_at"]))
        self.conn.commit()
        self._log(t["id"], "edit", "撤销删除，任务已恢复")
        self._emit("reloaded")

    def push_undo(self, description: str, fn):
        """登记一个撤销动作（最多保留 30 步）。"""
        self._undo_stack.append((description, fn))
        if len(self._undo_stack) > 30:
            self._undo_stack.pop(0)

    def can_undo(self) -> bool:
        return bool(self._undo_stack)

    def undo_last(self):
        """执行最近一次撤销，返回描述；无可撤销时返回 None。"""
        if not self._undo_stack:
            return None
        desc, fn = self._undo_stack.pop()
        fn()
        return desc

    def delete_task(self, task_id: int):
        snap = self._snapshot_task(task_id)
        title = snap["task"]["title"] if snap else ""
        self.conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        self.clear_reminders(task_id)
        self.conn.commit()
        if snap is not None:
            self.push_undo(
                "撤销删除「%s」" % title,
                lambda: self._restore_task_snapshot(snap))
        self._emit("task_deleted", task_id)

    def get_task(self, task_id: int) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE id=?", (task_id,)
        ).fetchone()
        return self._row_to_task(row) if row else None

    def _row_to_task(self, r: sqlite3.Row) -> dict:
        d = dict(r)
        d["overdue"] = self._is_overdue(d)
        d["due_label"] = self._due_label(d)
        d["start_label"] = self._start_label(d)
        d["created_label"] = _fmt_dt(d["created_at"])
        d["completed_label"] = _fmt_dt(d["completed_at"]) if d["completed_at"] else ""
        # 逾期时长（秒 + 人类可读）
        if d["overdue"]:
            d["overdue_span"] = self._overdue_span(d)
            d["overdue_span_label"] = humanize_duration(d["overdue_span"])
        else:
            d["overdue_span"] = 0
            d["overdue_span_label"] = ""
        # 完成耗时（创建 → 完成）
        if d["status"] == 1 and d["completed_at"]:
            d["duration_span"] = _span_seconds(d["created_at"], d["completed_at"])
            d["duration_span_label"] = humanize_duration(d["duration_span"])
        else:
            d["duration_span"] = 0
            d["duration_span_label"] = ""
        # 附件信息（供任务行显示图标 + 存在状态）
        d["attachments"] = self.list_attachments(d["id"])
        return d

    @property
    def overdue_no_due(self) -> bool:
        """无截止日任务是否按创建日判逾期（历史视图与主列表共用）。"""
        return self._overdue_no_due

    def _is_overdue(self, t: dict) -> bool:
        if t["status"] == 1:
            return False
        if t["due_date"]:
            return t["due_date"] < self.today()
        # 无计划日期：默认不算逾期（旧版按"创建日早于今天"算，会让所有
        # 没设截止日的旧任务永久标红）。可在设置里打开兼容口径。
        if self._overdue_no_due:
            return False
        return t["created_at"][:10] < self.today()

    def _overdue_span(self, t: dict) -> int:
        """逾期时长（秒）。

        - 有计划日期：当前时间 - 计划日期（默认 23:59:59）
        - 无计划日期：当前时间 - 创建日期次日 0 点
        """
        now = dt.datetime.now()
        if t.get("due_date"):
            due = self._parse_due_datetime(t)
            if due:
                return max(0, int((now - due).total_seconds()))
        # 无计划日期：从创建次日 0 点起算
        try:
            created = dt.datetime.strptime(t["created_at"], "%Y-%m-%d %H:%M:%S")
            next_day = (created + dt.timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0)
            return max(0, int((now - next_day).total_seconds()))
        except Exception:
            return 0

    def _parse_due_datetime(self, t: dict) -> dt.datetime | None:
        try:
            d = dt.date.fromisoformat(t["due_date"])
            if t.get("due_time"):
                tm = dt.time.fromisoformat(t["due_time"])
                return dt.datetime.combine(d, tm)
            return dt.datetime.combine(d, dt.time(23, 59, 59))
        except Exception:
            return None

    def _due_label(self, t: dict) -> str:
        if not t["due_date"]:
            return ""
        if t["due_date"] == self.today():
            base = "今天"
        else:
            try:
                d = dt.date.fromisoformat(t["due_date"])
                base = f"{d.month:02d}-{d.day:02d}"
            except ValueError:
                base = t["due_date"]
        return f"{base} {t['due_time']}".strip() if t["due_time"] else base

    def _start_label(self, t: dict) -> str:
        """计划开始时间展示文案：今天 / MM-DD / YYYY-MM-DD，与时刻拼起来。"""
        start = t.get("start_date") or ""
        if not start:
            return ""
        if start == self.today():
            base = "今天"
        else:
            try:
                d = dt.date.fromisoformat(start)
                base = f"{d.month:02d}-{d.day:02d}"
            except ValueError:
                base = start
        tm = t.get("start_time") or ""
        return f"{base} {tm}".strip() if tm else base

    def tasks_for_week_view(self, start_iso: str, end_iso: str,
                            today_iso: str) -> list[dict]:
        """周视图专用查询：只返回「可能出现在这一周」的任务。

        判定口径与 _week_chains 的 key_days 一致：创建日 / 计划日 / 完成日
        任一落在本周，或任务在本周内仍在进行（未完成且开始于本周之前、
        尚未在更早日期结束），或本周内有处理记录。设了计划开始日期的任务
        还要按 [计划开始, 计划完成] 与本周是否有交集来带入（1.3.80）。

        其余任务不查、不转换，避免上千条任务每次翻周都全量遍历。
        """
        q = """
            SELECT t.id,t.title,t.note,t.status,t.priority,
                   t.start_date,t.start_time,t.due_date,t.due_time,
                   t.remind_at,t.recurring,
                   t.recurring_days,t.starred,t.created_at,t.completed_at
              FROM tasks t
             WHERE substr(t.created_at,1,10) <= ?
               AND (
                    substr(t.created_at,1,10) >= ?                       -- 本周创建
                 OR (t.due_date != '' AND t.due_date >= ? AND t.due_date <= ?)  -- 本周到期
                 OR (t.completed_at != '' AND substr(t.completed_at,1,10) >= ?
                     AND substr(t.completed_at,1,10) <= ?)               -- 本周完成
                 OR (t.start_date != '' AND t.start_date <= ? AND (
                      t.status = 0
                      OR (t.due_date != '' AND t.due_date >= ?)          -- 完成未结的计划区间
                      OR (t.completed_at != '' AND substr(t.completed_at,1,10) >= ?)
                    ))                                                    -- 1.3.80：计划开始→结束跨本周
                 OR (t.status = 0 AND substr(t.created_at,1,10) < ?)      -- 之前创建、本周仍未完成
                 OR (t.status = 0 AND EXISTS (
                      SELECT 1 FROM activity a
                       WHERE a.task_id = t.id
                         AND a.kind IN ('edit','note','attach_add','attach_del')
                         AND substr(a.ts,1,10) >= ? AND substr(a.ts,1,10) <= ?
                    ))                                                    -- 未完成任务本周处理过
               )
        """
        args = (end_iso, start_iso, start_iso, end_iso,
                start_iso, end_iso, end_iso, start_iso, start_iso,
                start_iso, start_iso, end_iso)
        rows = self.conn.execute(q, args).fetchall()
        return [dict(r) for r in rows]

    def tasks_light(self) -> list[dict]:
        """轻量任务列表：只转换周/月视图需要的字段。

        list_tasks() 会为每条任务计算逾期时长、完成耗时、日期标签等
        （内含多次 strptime），任务上千条时单次就要 200ms 以上。
        周/月视图只用原始字段，用这个函数可以跳过全部派生计算。
        """
        rows = self.conn.execute(
            "SELECT id,title,note,status,priority,due_date,due_time,"
            "remind_at,recurring,recurring_days,starred,created_at,completed_at "
            "FROM tasks").fetchall()
        return [dict(r) for r in rows]

    def list_tasks(self, status: int | None = None,
                   include_done: bool = True) -> list[dict]:
        q = "SELECT * FROM tasks WHERE 1=1"
        args: list = []
        if status is not None:
            q += " AND status=?"
            args.append(status)
        if not include_done:
            q += " AND status=0"
        q += " ORDER BY status ASC, starred DESC, priority DESC, due_date ASC, id DESC"
        rows = self.conn.execute(q, args).fetchall()
        return [self._row_to_task(r) for r in rows]

    def pending(self) -> list[dict]:
        return [t for t in self.list_tasks(include_done=False) if t["status"] == 0]

    def overdue_light(self) -> list[dict]:
        """逾期任务轻量查询：只取月视图算「逾期结转」需要的字段。

        overdue_tasks() 会为每条未完成任务计算逾期时长（含多次 strptime）
        等派生信息，2000 条任务时单次 300ms；月视图只需要 due_date 与
        created_at，用这个直接跳过全部派生计算。
        """
        no_due_overdue = not self._overdue_no_due
        today = self.today()
        q = ("SELECT id,due_date,created_at,start_date FROM tasks "
             "WHERE status=0 AND due_date!='' AND due_date<?")
        rows = self.conn.execute(q, (today,)).fetchall()
        out = [dict(r) for r in rows]
        if no_due_overdue:
            extra = self.conn.execute(
                "SELECT id,due_date,created_at,start_date FROM tasks "
                "WHERE status=0 AND due_date='' "
                f"AND {_HISTORY_START_SQL}<?",
                (today,)).fetchall()
            out.extend(dict(r) for r in extra)
        return out

    def overdue_tasks(self) -> list[dict]:
        return [t for t in self.pending() if t["overdue"]]

    def today_tasks(self) -> list[dict]:
        """今日待办 = 未完成且未逾期，并且今天已进入计划区间。

        - 计划完成日不晚于今天（原有口径）；
        - 或已设计划开始且开始日不晚于今天、完成日在未来（「今天该开始做了」）；
        - 未设计划完成且未到开始日的任务不算今日；无任何计划日仍按原口径进今日。
        循环任务未来期照旧不预告（到当天才出现）。
        """
        today = self.today()
        return [t for t in self.pending()
                if not t["overdue"] and self._planned_for_today(t, today)]

    def planned_tasks(self) -> list[dict]:
        """计划待办 = 未完成、未进入今日区间、未来才开始/到期的任务。

        循环任务不进此分组（未来循环期到当天才出现）。
        """
        today = self.today()
        out = []
        for t in self.pending():
            if t.get("recurring") or t["overdue"]:
                continue
            if self._planned_for_today(t, today):
                continue
            # 未来完成日，或只有未来开始日（无完成日），都归计划
            out.append(t)
        return out

    @staticmethod
    def _planned_for_today(t: dict, today: str) -> bool:
        """计划区间是否已覆盖今天（决定今日/计划两组，不含逾期/循环判断）。"""
        due = t.get("due_date") or ""
        start = t.get("start_date") or ""
        if due:
            if due <= today:
                return True
            # 完成日在未来：只有今天或更早已经开始，才进入今日待办
            return bool(start and start <= today)
        # 没有完成日：单纯未来才开始的任务先放计划，不提前占今日
        return not (start and start > today)

    def done_tasks(self, limit: int | None = None,
                   today_only: bool = False) -> list[dict]:
        """已完成任务（按完成时间倒序）。

        today_only=True 时只返回今天完成的任务：跨天之后昨日完成的
        不再占据今日页的「完成」分组（历史里仍可查看）。
        """
        q = "SELECT * FROM tasks WHERE status=1"
        args: list = []
        if today_only:
            q += " AND substr(completed_at,1,10)=?"
            args.append(self.today())
        q += " ORDER BY completed_at DESC"
        if limit:
            q += f" LIMIT {int(limit)}"
        rows = self.conn.execute(q, args).fetchall()
        return [self._row_to_task(r) for r in rows]

    def search_tasks(self, keyword: str) -> list[dict]:
        """模糊搜索标题 / 备注 / 附件名：匹配度优先，同日按日期从新到旧。

        返回任务仍是常规 task dict，另带 `_search`：分数、命中字段与字符
        区间、备注/附件摘录，供搜索列表原地高亮（备注命中不再需要进详情）。
        """
        import search as _search

        query = str(keyword or "").strip()
        if not _search.split_terms(query):
            return []
        rows = self.conn.execute("SELECT * FROM tasks").fetchall()
        names_by_task: dict[int, list[str]] = {}
        for a in self.conn.execute(
                "SELECT task_id,name FROM attachments ORDER BY id ASC"):
            names_by_task.setdefault(a["task_id"], []).append(a["name"])
        scored = []
        for row in rows:
            raw = dict(row)
            meta = _search.score_task(
                raw, query, names_by_task.get(raw["id"], ()))
            if meta is not None:
                scored.append((meta, row))
        # 高分在前；同分时日期新的在前；再同则后建的任务在前，保证稳定。
        scored.sort(
            key=lambda pair: (
                pair[0]["score"], _search.task_date_key(dict(pair[1])),
                pair[1]["id"]),
            reverse=True,
        )
        result = []
        for meta, row in scored:
            task = self._row_to_task(row)
            task["_search"] = meta
            result.append(task)
        return result

    def tasks_by_due_date(self, date_iso: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE due_date=? ORDER BY priority DESC, id DESC",
            (date_iso,),
        ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def tasks_for_date_light(self, date_iso: str) -> list[dict]:
        """单日议程轻量查询：口径同 tasks_for_date，但跳过派生计算。

        右侧议程只用标题/状态/计划日，无需逾期时长、完成耗时等，
        上千条任务时能省掉逐条 strptime。
        """
        today = self.today()
        eff = _HISTORY_START_SQL
        q = ("SELECT id,title,note,status,priority,start_date,start_time,"
             "due_date,due_time,remind_at,recurring,recurring_days,starred,"
             "created_at,completed_at "
             f"FROM tasks WHERE due_date=? OR "
             f"(due_date='' AND {eff}=?) OR "
             f"(status=0 AND due_date>? AND {eff}=?) OR "
             "(status=1 AND substr(completed_at,1,10)=?) "
             "ORDER BY due_date DESC, id DESC")
        rows = self.conn.execute(
            q, (date_iso, date_iso, today, date_iso, date_iso)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["overdue"] = self._is_overdue(d)
            out.append(d)
        return out

    def tasks_overdue_on(self, date_iso: str) -> list[dict]:
        """某天仍在逾期状态的任务（轻量字段，月视图右侧明细用）。

        与月视图「逾期结转」角标同一口径：计划日早于当天，或按设置把
        创建日早于当天的无计划日任务也算逾期；未来日期不产生结转。
        """
        today = self.today()
        if date_iso > today:
            return []
        eff = _HISTORY_START_SQL
        cond = "(status=0 AND due_date!='' AND due_date<?)"
        args: list = [date_iso]
        if not self._overdue_no_due:
            cond += " OR (status=0 AND due_date='' " \
                    f"AND {eff}<?)"
            args.append(date_iso)
        q = ("SELECT id,title,note,status,priority,start_date,start_time,"
             "due_date,due_time,remind_at,recurring,recurring_days,starred,"
             "created_at,completed_at "
             f"FROM tasks WHERE {cond} ORDER BY due_date ASC, id DESC")
        rows = self.conn.execute(q, args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["overdue"] = True
            out.append(d)
        return out

    def tasks_for_date(self, date_iso: str, include_completed_on: bool = False) -> list[dict]:
        """某日期的任务：有计划日期按计划日期，无计划日期按创建日期归属。

        计划待办（未完成、计划日在未来）额外在其创建日也可见。
        include_completed_on=True 时，也包含在该日期完成的任务（按 completed_at 归属），
        用于月视图显示当天已完成标志。
        """
        today = self.today()
        eff = _HISTORY_START_SQL
        q = ("SELECT * FROM tasks WHERE due_date=? OR "
             f"(due_date='' AND {eff}=?) OR "
             f"(status=0 AND due_date>? AND {eff}=?)")
        args: list = [date_iso, date_iso, today, date_iso]
        if include_completed_on:
            q += " OR (status=1 AND substr(completed_at,1,10)=?)"
            args.append(date_iso)
        q += " ORDER BY due_date DESC, id DESC"
        rows = self.conn.execute(q, args).fetchall()
        return [self._row_to_task(r) for r in rows]

    def tasks_between(self, start: str, end: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE due_date>=? AND due_date<=? ORDER BY due_date ASC, id DESC",
            (start, end),
        ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def tasks_for_month(self, start: str, end: str) -> list[dict]:
        """一次取出与某月相关的任务，供月视图按天分组。

        包含：当月到期、无截止日且当月创建、未完成且未来到期但在当月创建、
        当月完成。避免月视图对 31 天逐日查库。
        """
        today = self.today()
        eff = _HISTORY_START_SQL
        q = ("SELECT * FROM tasks WHERE "
             "(due_date>=? AND due_date<=?) OR "
             f"(due_date='' AND {eff}>=? AND {eff}<=?) OR "
             f"(status=0 AND due_date>? AND {eff}>=? AND {eff}<=?) OR "
             "(status=1 AND substr(completed_at,1,10)>=? "
             " AND substr(completed_at,1,10)<=?) "
             "ORDER BY due_date DESC, id DESC")
        args = [start, end, start, end, today, start, end, start, end]
        rows = self.conn.execute(q, args).fetchall()
        return [self._row_to_task(r) for r in rows]

    def tasks_ongoing_on(self, date_iso: str) -> list[dict]:
        """某天仍在「进行中」的任务（月视图右侧议程用）。

        进行中 = 未完成、当天已创建，且计划日为空或不早于当天；
        已过截止日的归「逾期结转」角标，不重复算进行中。
        只取轻量字段，跳过逾期时长等派生计算。
        """
        eff = _HISTORY_START_SQL
        q = ("SELECT id,title,note,status,priority,start_date,start_time,"
             "due_date,due_time,remind_at,recurring,recurring_days,starred,"
             "created_at,completed_at "
             "FROM tasks WHERE status=0 "
             f"AND {eff}<=? AND (due_date='' OR due_date>=?) "
             "ORDER BY created_at ASC, id DESC")
        rows = self.conn.execute(q, (date_iso, date_iso)).fetchall()
        return [dict(r) for r in rows]

    def tasks_ongoing_before(self, date_iso: str) -> list[dict]:
        """创建日早于 date_iso、仍未完成的任务（跨月进行中的「带入」部分）。

        月视图用它把上月就开始、这个月还在做的任务接进来，
        避免「跨月的日期里完全看不到」。
        """
        eff = _HISTORY_START_SQL
        q = ("SELECT id,title,note,status,priority,start_date,start_time,"
             "due_date,due_time,remind_at,recurring,recurring_days,starred,"
             "created_at,completed_at "
             "FROM tasks WHERE status=0 "
             f"AND {eff}<? AND (due_date='' OR due_date>=?) "
             "ORDER BY created_at ASC, id DESC")
        rows = self.conn.execute(q, (date_iso, date_iso)).fetchall()
        return [dict(r) for r in rows]

    def tasks_for_month_light(self, start: str, end: str) -> list[dict]:
        """月视图专用轻量查询：口径同 tasks_for_month，但跳过派生计算。

        月视图只用标题/状态/日期字段。任务多时 _row_to_task 的逐条
        strptime（逾期时长、完成耗时…）会占掉刷新时间的大头，这里
        直接返回原始字段 + overdue 布尔，月视图要的就是这个口径。
        """
        today = self.today()
        eff = _HISTORY_START_SQL
        q = ("SELECT id,title,note,status,priority,start_date,start_time,"
             "due_date,due_time,remind_at,recurring,recurring_days,starred,"
             "created_at,completed_at "
             "FROM tasks WHERE "
             "(due_date>=? AND due_date<=?) OR "
             f"(due_date='' AND {eff}>=? AND {eff}<=?) OR "
             f"(status=0 AND due_date>? AND {eff}>=? AND {eff}<=?) OR "
             "(status=1 AND substr(completed_at,1,10)>=? "
             " AND substr(completed_at,1,10)<=?) "
             "ORDER BY due_date DESC, id DESC")
        args = [start, end, start, end, today, start, end, start, end]
        rows = self.conn.execute(q, args).fetchall()
        no_due_overdue = not self.overdue_no_due
        out = []
        for r in rows:
            d = dict(r)
            due = d.get("due_date") or ""
            if d["status"] == 0:
                if due:
                    d["overdue"] = due < today
                else:
                    d["overdue"] = (no_due_overdue
                                    and (d.get("created_at") or "")[:10] < today)
            else:
                d["overdue"] = False
            out.append(d)
        return out

    # 处理节点：未完成任务的内容/属性变更（周/月/日视图的「当天动过」标记）
    TOUCH_KINDS = ("edit", "note", "attach_add", "attach_del")

    def activity_touch_days(self, start_iso: str,
                            end_iso: str) -> dict[int, set[str]]:
        """时间段内各任务的「处理日」（ISO 日期集合）。

        处理 = 修改标题/字段 / 备注 / 附件增删（重新打开不计）；
        创建、完成、星标不计。只收历史生命周期内的处理日：已完成任务保留
        完成前的处理日（回看时能看到“哪天编辑过”再完成），完成后的编辑
        （例如把完成时间往回调）不再计入，避免历史条一直被拉到今天。
        """
        rows = self.conn.execute(
            "SELECT a.task_id AS tid, substr(a.ts,1,10) AS d, "
            "t.start_date,t.status,t.due_date,t.completed_at,t.created_at "
            "FROM activity a "
            "JOIN tasks t ON t.id = a.task_id "
            "WHERE a.kind IN (?,?,?,?) "
            "AND substr(a.ts,1,10) BETWEEN ? AND ?",
            (*self.TOUCH_KINDS, start_iso, end_iso)).fetchall()
        out: dict[int, set[str]] = {}
        today = self.today()
        for r in rows:
            if not _history_touch_allowed(dict(r), r["d"], today):
                continue
            out.setdefault(r["tid"], set()).add(r["d"])
        return out

    def tasks_touched_between(self, start_iso: str,
                             end_iso: str) -> list[dict]:
        """时间段内当天有处理记录的轻量任务列表。

        与 activity_touch_days 使用同一处理口径，但一次返回任务明细，
        供月视图把「当天有处理」也计入当日总任务并显示在右侧栏。
        """
        q = ("SELECT DISTINCT t.id,t.title,t.note,t.status,t.priority,"
             "t.start_date,t.start_time,t.due_date,t.due_time,t.remind_at,"
             "t.recurring,"
             "t.recurring_days,t.starred,t.created_at,t.completed_at, "
             "substr(a.ts,1,10) AS touch_day "
             "FROM activity a JOIN tasks t ON t.id = a.task_id "
             "WHERE a.kind IN (?,?,?,?) "
             "AND substr(a.ts,1,10) BETWEEN ? AND ? "
             "ORDER BY t.id DESC")
        rows = self.conn.execute(
            q, (*self.TOUCH_KINDS, start_iso, end_iso)).fetchall()
        today = self.today()
        out: dict[int, dict] = {}
        for r in rows:
            d = dict(r)
            day = d.pop("touch_day", "")
            if not _history_touch_allowed(d, day, today):
                continue
            if d["id"] in out:
                continue
            d["overdue"] = self._is_overdue(d)
            out[d["id"]] = d
        return list(out.values())

    def snapshot_for_date(self, date_iso: str) -> dict:
        """某一天的当天详情：只含与该天相关的任务（与周视图按天胶囊口径一致）。

        - 待办：计划到期日=当天，或当天创建且无计划日
        - 逾期：截至当天仍未完成且已过期（计划日早于当天 / 无计划但创建早于当天）
        - 已完成：完成时间在当天（不含更早完成的历史任务）
        """
        end_dt = f"{date_iso} 23:59:59"
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE created_at<=? ORDER BY id DESC",
            (end_dt,),
        ).fetchall()
        pending, overdue, done = [], [], []
        today_iso = self.today()
        for r in rows:
            t = self._row_to_task(r)
            if t["status"] == 1:
                if t["completed_at"] and t["completed_at"][:10] == date_iso:
                    done.append(t)
            elif t.get("recurring") and t["due_date"] > today_iso:
                continue  # 未来循环期不预告，到当天才出现
            else:
                due = t["due_date"]
                created = t["created_at"][:10]
                if date_iso > today_iso:
                    # 未来日：没有"逾期/滞留"概念，只显示计划日=当天的计划待办
                    if due == date_iso:
                        pending.append(t)
                elif due and due < date_iso:
                    overdue.append(t)
                elif not due and created < date_iso:
                    # 与主列表口径一致：overdue_no_due=True 表示“无截止日不算逾期”
                    if self._overdue_no_due:
                        pending.append(t)
                    else:
                        overdue.append(t)
                elif due == date_iso or (not due and created == date_iso):
                    pending.append(t)
                elif (due and due > today_iso and created == date_iso
                      and not t.get("recurring")):
                    # 计划待办创建日：计划日在未来，当天也可见
                    pending.append(t)
        # 当日处理：未完成任务当天有变更记录，且未出现在上面任一分组
        touched_ids = {r["task_id"] for r in self.conn.execute(
            "SELECT DISTINCT a.task_id FROM activity a "
            "JOIN tasks t ON t.id = a.task_id "
            "WHERE a.kind IN (?,?,?,?) AND substr(a.ts,1,10)=? "
            "AND t.status=0",
            (*self.TOUCH_KINDS, date_iso))}
        have = {t["id"] for t in pending + overdue + done}
        touched = [t for t in (self.get_task(i)
                               for i in sorted(touched_ids - have,
                                               reverse=True))
                   if t]
        return {"pending": pending, "overdue": overdue, "done": done,
                "touched": touched}

    def mark_done(self, task_id: int, done: bool = True):
        row = self.conn.execute(
            "SELECT status, completed_at FROM tasks WHERE id=?", (task_id,)).fetchone()
        prev = dict(row) if row else None
        self.update_task(task_id, status=1 if done else 0,
                         completed_at=self.now() if done else "")
        if prev is not None:
            title = self.get_task(task_id)["title"]
            self.push_undo(
                "撤销%s「%s」" % ("完成" if done else "取消完成", title),
                lambda: self.update_task(
                    task_id, status=prev["status"],
                    completed_at=prev["completed_at"]))
            return
        d = dt.date.fromisoformat(t["due_date"])
        recur = t["recurring"]
        nd = next_occurrence(d, recur, t.get("recurring_days", ""))
    def spawn_next_recurring(self, task_id: int):
        """循环任务完成后，生成下一周期任务。"""
        t = self.get_task(task_id)
        if not t or t["status"] != 1 or not t["recurring"] or not t["due_date"]:
            return
        d = dt.date.fromisoformat(t["due_date"])
        recur = t["recurring"]
        nd = next_occurrence(d, recur, t.get("recurring_days", ""))
        remind = ""
        if t["remind_at"]:
            try:
                base = dt.datetime.fromisoformat(t["remind_at"])
                delta = (base.date() - d).days
                remind = (dt.datetime.combine(nd, base.time()) + dt.timedelta(days=delta)).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                pass
        # 计划开始时间跟着下一期顺延相同天数，保持「开始→完成」间隔一致
        next_start_date = ""
        if t.get("start_date"):
            try:
                shift = (nd - d).days
                next_start_date = (
                    dt.date.fromisoformat(t["start_date"])
                    + dt.timedelta(days=shift)).isoformat()
            except ValueError:
                next_start_date = ""
        return self.add_task(
            title=t["title"], note=t["note"], priority=t.get("priority", 1),
            note_html=t.get("note_html", ""),
            due_date=nd.isoformat(), due_time=t["due_time"], remind_at=remind,
            recurring=t["recurring"], recurring_days=t.get("recurring_days", ""),
            starred=t.get("starred", 0),
            start_date=next_start_date, start_time=t.get("start_time", ""),
        )

    def toggle_star(self, task_id: int) -> bool:
        t = self.get_task(task_id)
        if not t:
            return False
        new = 0 if t["starred"] else 1
        self.update_task(task_id, starred=new)
        return bool(new)

    def counts(self) -> dict:
        pending = self.pending()
        done = self.conn.execute(
            "SELECT COUNT(*) AS c FROM tasks WHERE status=1").fetchone()["c"]
        overdue = sum(1 for t in pending if t["overdue"])
        today_n = sum(1 for t in pending if not t["overdue"])
        return {
            "pending": len(pending),
            "done": done,
            "overdue": overdue,
            "today": today_n,
        }

    # ------------------------------------------------------------ attachments
    def attachments_dir(self) -> str:
        """附件文件存储根目录（程序数据目录下 attachments/）。"""
        d = Path(self.storage_dir()) / "attachments"
        d.mkdir(parents=True, exist_ok=True)
        return str(d)

    def task_attachments_dir(self, task_id: int) -> str:
        """单个任务的附件存储子目录。"""
        d = Path(self.attachments_dir()) / str(task_id)
        d.mkdir(parents=True, exist_ok=True)
        return str(d)

    def import_attachment_file(self, task_id: int, src_path: str, kind: str) -> dict:
        """将图片/文件复制到程序附件目录，返回 (name, stored_path, kind, size)。

        文件夹不复制，仅记录原路径（映射关联）。
        """
        name = os.path.basename(src_path.rstrip("\\/"))
        if kind == "folder":
            return {"name": name, "path": src_path, "kind": "folder", "size": ""}
        digest = _file_sha256(src_path)
        # 内容相同的图片/文件只保留一份实体；数据库仍保留各自的展示名
        existing = self.conn.execute(
            "SELECT path FROM attachments WHERE content_hash=? "
            "AND content_hash!='' AND kind!='folder' LIMIT 1",
            (digest,)).fetchall()
        for row in existing:
            old = self._resolve_attachment_path(row["path"])
            if old is not None and old.is_file():
                raw = row["path"]
                try:
                    raw = old.relative_to(Path(self.storage_dir())).as_posix()
                except ValueError:
                    pass
                return {"name": name, "path": raw, "kind": kind,
                        "size": _human_file_size(os.path.getsize(str(old))),
                        "content_hash": digest}
        # 图片 / 文件：复制到任务附件目录
        dest_dir = Path(self.task_attachments_dir(task_id))
        dest = dest_dir / name
        # 同名文件自动加序号
        if dest.exists():
            stem, ext = os.path.splitext(name)
            i = 1
            while dest.exists():
                dest = dest_dir / f"{stem}_{i}{ext}"
                i += 1
        shutil.copy2(src_path, str(dest))
        size = _human_file_size(os.path.getsize(str(dest))) if dest.exists() else ""
        # 存相对路径：整个 data/ 目录换位置后附件仍能找到
        rel = dest.relative_to(Path(self.storage_dir())).as_posix()
        return {"name": name, "path": rel, "kind": kind, "size": size,
                "content_hash": digest}

    def add_attachment(self, task_id: int, name: str, path: str, kind: str,
                       size="", content_hash=""):
        cur = self.conn.execute(
            "INSERT INTO attachments(task_id,name,path,kind,size,content_hash,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (task_id, name, path, kind, size, content_hash, self.now()),
        )
        self.conn.commit()
        kname = {"image": "图片", "folder": "文件夹", "file": "文件"}.get(kind, kind)
        size_txt = f"（{size}）" if size else ""
        self._log(task_id, "attach_add", f"附上{kname} {name}{size_txt}")
        self._emit("task_updated", task_id)
        return cur.lastrowid

    # ---------------------------------------------------------------- reminders
    def reminder_already_fired(self, task_id: int, remind_at: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM reminders_fired WHERE task_id=? AND remind_at=?",
            (task_id, remind_at)).fetchone()
        return row is not None

    def mark_reminder_fired(self, task_id: int, remind_at: str):
        self.conn.execute(
            "INSERT OR REPLACE INTO reminders_fired(task_id, remind_at, fired_at) "
            "VALUES (?,?,?)", (task_id, remind_at, self.now()))
        self.conn.commit()

    def clear_reminders(self, task_id: int):
        self.conn.execute(
            "DELETE FROM reminders_fired WHERE task_id=?", (task_id,))
        self.conn.commit()

    def list_attachments(self, task_id: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM attachments WHERE task_id=? ORDER BY id ASC", (task_id,)
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            p = self._resolve_attachment_path(d.get("path") or "")
            d["path"] = str(p) if p is not None else ""
            d["exists"] = p.exists() if p is not None else False
            result.append(d)
        return result

    def delete_attachment(self, attach_id: int):
        row = self.conn.execute(
            "SELECT task_id,name,kind FROM attachments WHERE id=?",
            (attach_id,)).fetchone()
        self.conn.execute("DELETE FROM attachments WHERE id=?", (attach_id,))
        self.conn.commit()
        if row:
            kname = {"image": "图片", "folder": "文件夹", "file": "文件"}.get(
                row["kind"], row["kind"])
            self._log(row["task_id"], "attach_del", f"移除{kname} {row['name']}")
            self._emit("task_updated", row["task_id"])

    def clear_attachments(self, task_id: int):
        for a in self.list_attachments(task_id):
            self.delete_attachment(a["id"])

    # ------------------------------------------------------ import bookkeeping
    def import_task_id(self, source_key: str) -> int | None:
        """查一条导入来源对应到哪个任务；用于重复导入时幂等跳过。"""
        row = self.conn.execute(
            "SELECT task_id FROM import_records WHERE source_key=?",
            (str(source_key),)).fetchone()
        return int(row["task_id"]) if row else None

    def register_import_record(self, source_key: str, task_id: int,
                               source: str = ""):
        """登记来源键 → 任务 id。重复登记不覆盖首个映射（幂等）。"""
        self.conn.execute(
            "INSERT OR IGNORE INTO import_records"
            "(source_key,task_id,source,imported_at) VALUES (?,?,?,?)",
            (str(source_key), int(task_id), str(source), self.now()))
        self.conn.commit()

    def count_import_records(self) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM import_records").fetchone()[0])

    # ------------------------------------------------------------------ backup
    def snapshot_backup(self, keep: int = 7) -> list[str]:
        """每次启动做一份轻量快照（同一天只留一份，默认保留 7 天）。

        用 SQLite 在线备份 API，备份出来的是包含 WAL 内容的一致快照，
        即使上一次是强制关机/断电也能回到前一天的数据。
        """
        out: list[str] = []
        try:
            bd = Path(self.get_setting("backup_dir", "")
                      or str(Path(self.path).parent / "backups"))
            snap = bd / "auto"
            snap.mkdir(parents=True, exist_ok=True)
            today = dt.date.today().isoformat()
            dest = snap / f"tododesk-{today}.db"
            if not dest.exists():
                con = sqlite3.connect(str(dest))
                try:
                    self.conn.backup(con)
                finally:
                    con.close()
                out.append(str(dest))
            olds = sorted(snap.glob("tododesk-*.db"))
            for p in olds[:-keep] if len(olds) > keep else []:
                try:
                    p.unlink()
                except OSError:
                    pass
        except Exception:
            _log.warning("自动快照失败", exc_info=True)
        return out

    def backup(self) -> str:
        """全量备份：zip 包 = tododesk.db + attachments/（文件/图片实体）。

        文件夹附件仅是路径映射（记录在库中），不涉及实体文件。
        """
        bd = self.get_setting("backup_dir", "") or str(Path(self.path).parent / "backups")
        d = Path(bd)
        d.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = d / f"tododesk-{stamp}.zip"
        # 同一秒内连续备份（如导入前的自动备份）不得覆盖已有文件：
        # 否则会正好覆盖用户要导入的那个备份
        n = 1
        while dest.exists():
            dest = d / f"tododesk-{stamp}-{n}.zip"
            n += 1
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        self.conn.commit()
        with zipfile.ZipFile(str(dest), "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(self.path, "tododesk.db")
            att = Path(self.attachments_dir())
            if att.exists():
                for p in att.rglob("*"):
                    if p.is_file():
                        zf.write(str(p), "attachments/" + p.relative_to(att).as_posix())
        return str(dest)

    def storage_dir(self) -> str:
        """当前数据库所在目录（绝对路径，避免界面上显示成 "."）。"""
        return str(Path(self.path).resolve().parent)

    def backup_dir(self) -> str:
        """当前备份目录（绝对路径）。"""
        custom = self.get_setting("backup_dir", "")
        if custom:
            return str(Path(custom).resolve())
        return str(Path(self.path).resolve().parent / "backups")

    def set_backup_dir(self, d: str):
        self.set_setting("backup_dir", d)

    def restore(self, src_db: str) -> str:
        """导入备份：zip 包恢复数据库+附件实体；旧 .db 仅恢复数据库。

        覆盖前自动备份当前数据（误导入可找回）。
        """
        src = Path(src_db)
        if not src.exists():
            raise FileNotFoundError(f"备份文件不存在：{src_db}")
        if src.resolve() == Path(self.path).resolve():
            raise ValueError("不能导入当前正在使用的数据库")

        # zip 包：解出 tododesk.db 与 attachments/（防 zip slip 路径逃逸）
        tmpdir = None
        db_path = str(src)
        if zipfile.is_zipfile(str(src)):
            tmpdir = tempfile.mkdtemp(prefix="td_restore_")
            root = Path(tmpdir)
            with zipfile.ZipFile(str(src)) as zf:
                names = zf.namelist()
                if "tododesk.db" not in names:
                    raise ValueError("不是有效的 TodoDesk 备份包")
                for name in names:
                    np = (root / name).resolve()
                    if not np.is_relative_to(root):
                        raise ValueError(f"备份包含非法路径：{name}")
                zf.extractall(tmpdir)
            db_path = str(root / "tododesk.db")

        probe = sqlite3.connect(db_path)
        try:
            tables = {r[0] for r in probe.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "tasks" not in tables:
                raise ValueError("不是有效的 TodoDesk 备份文件")
        finally:
            probe.close()
        # 覆盖前先备份当前数据，误导入可找回
        self.backup()
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        self.conn.commit()
        self.conn.close()
        shutil.copy2(db_path, self.path)
        for suf in ("-wal", "-shm"):
            try:
                os.remove(self.path + suf)
            except OSError:
                pass
        # 附件实体：zip 备份整目录替换（换电脑/清库场景不丢附件）
        if tmpdir:
            att_src = Path(tmpdir) / "attachments"
            att_dst = Path(self.attachments_dir())
            if att_src.is_dir():
                if att_dst.exists():
                    shutil.rmtree(att_dst)
                shutil.copytree(att_src, att_dst)
            shutil.rmtree(tmpdir, ignore_errors=True)
        # 重连并补齐旧备份可能缺失的表/列
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._create_schema()
        self._migrate()
        self._overdue_no_due = self.get_setting("overdue_no_due", "1") == "1"
        self._emit("reloaded")
        return self.path

    def move_storage(self, new_dir: str) -> str:
        """把数据库迁移到新目录（热切换连接，无需重启）。返回新路径。"""
        new_dir = Path(new_dir)
        new_dir.mkdir(parents=True, exist_ok=True)
        new_path = new_dir / "tododesk.db"
        if new_path.resolve() == Path(self.path).resolve():
            return self.path
        # 合并 WAL 到主库，确保数据完整落盘
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        self.conn.commit()
        self.conn.close()
        # 复制到新位置
        shutil.copy2(self.path, str(new_path))
        # 清理旧 wal/shm
        for suf in ("-wal", "-shm"):
            try:
                os.remove(self.path + suf)
            except OSError:
                pass
        # 更新 config.json 记录新存储目录
        cfg = _load_config()
        cfg["storage_dir"] = str(new_dir)
        _save_config(cfg)
        # 重新打开新位置
        self.path = str(new_path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._emit("reloaded")
        return self.path

    def checkpoint(self) -> bool:
        """把 WAL 中的已提交数据合并回主库。

        正常退出前调用，避免“数据只在 -wal 里”导致拷走 db 文件后丢数据。
        """
        try:
            self.conn.commit()
            # TRUNCATE 会等所有读者，某些情况下会一直阻塞（退出时表现为
            # 窗口关不掉）。先设 busy_timeout 让等锁超时报错，再退回不等
            # 读者的 PASSIVE，保证退出流程不会被 checkpoint 拖死。
            try:
                self.conn.execute("PRAGMA busy_timeout=1500")
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                _log.info("WAL checkpoint(TRUNCATE) 未完成，改用 PASSIVE")
                self.conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            return True
        except Exception:
            _log.warning("WAL checkpoint 失败", exc_info=True)
            return False

    def close(self):
        # 先落盘：否则刚创建的任务可能只存在于 -wal，重启/断电后易丢
        self.checkpoint()
        try:
            self.conn.close()
        except Exception:
            pass


def _human_file_size(n: int) -> str:
    """字节数转人类可读大小。"""
    for unit in ["B", "KB", "MB", "GB"]:
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"
