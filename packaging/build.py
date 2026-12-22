"""一键打包 TodoDesk：绿色免安装版 -> 便携 zip。

只产出免安装版本：dist/TodoDesk-<ver>-green/ 与 dist/TodoDesk-<ver>-portable.zip。
绿色版目录里已包含 data/ 与使用说明.txt；开机自启的兜底脚本（开机自启设置.cmd）
不再预置——1.3.71 起只有登记真被系统拒了，程序才在目录里按需生成。

安装程序已停用（1.3.53 起）：不再调用 csc，不再生成 TodoDesk-Setup-*.exe。

用法：
    python packaging/build.py
    python packaging/build.py --no-zip       # 只出可运行的绿色版目录，不压 zip
    REUSE_GREEN=1 python packaging/build.py   # 复用已有绿色版，只重打 zip
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
DIST = ROOT / "dist"
BUILD = ROOT / "build"
sys.path.insert(0, str(SRC))

from version import __version__  # noqa: E402

GREEN_NOTE = r"""TodoDesk 绿色免安装版
====================

1. 双击 TodoDesk.exe 运行；点关闭按钮默认最小化到托盘，右键托盘图标 -> 退出应用。
2. 本目录下的 data\ 文件夹用于便携模式：数据库、附件都存在这里，
   可把整个文件夹拷到 U 盘或另一台电脑继续用。
3. 数据固定放在本目录的 data\ 下；若该目录不可写，会自动回退到 %APPDATA%\TodoDesk。
4. 升级：把新版本的 exe 与 _internal\ 覆盖到本目录即可，data\ 不要动。
5. 开机自启：程序设置里打开开关即可（登记状态悬停开关可见）。只有登记被系统
   拒绝（权限受限/安全软件拦截）时，程序才会在本目录现生成「开机自启设置.cmd」：
   双击按 1 登记、按 2 撤销——脚本会顺带去掉目录上的「低完整性」标签，并走
   程序自带的三通道登记流程。平时目录里没有也不需要这个脚本。
   登记写的是 ..\TodoDesk-shared\bin\TodoDesk.exe 这个固定路径，以后换版本免再点。
6. 卸载绿色版：直接删除整个文件夹（数据在 data\ 里，一起删除）。
"""


def run(cmd, cwd=None):
    print(">>", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None, check=True)


def _live_data_dirs(green: Path) -> list[Path]:
    """重建 green 目录前需要保住的数据目录（只取真实存在的）。"""
    cands: list[Path] = []
    if (green / "data").is_dir():
        cands.append(green / "data")
    ptr = DIST / "TodoDesk-shared" / "data-dir.txt"
    if ptr.is_file():
        try:
            live = Path(ptr.read_text(encoding="utf-8").strip())
        except OSError:
            live = None
        if live and live.is_dir() and live not in cands:
            cands.append(live)
    return cands


def _freshest(dirs: list[Path]) -> Path | None:
    def stamp(d: Path) -> float:
        return max((p.stat().st_mtime for p in d.rglob("*") if p.is_file()),
                   default=0.0)
    return max(dirs, key=stamp) if dirs else None


def _snapshot_data(src: Path, dst: Path) -> None:
    """用 SQLite 在线备份 API 给数据目录做一致快照（含附件/备份）。

    旧实现直接 copytree：如果用户正开着旧版程序，WAL 里的写入可能只拷到一半，
    留下的库看起来正常却少了最近操作。改成 backup API 后，读到的是一致快照；
    附件/备份/日志按文件复制。build 期间无需关闭正在运行的旧版。
    """
    dst.mkdir(parents=True, exist_ok=True)
    db_src = src / "tododesk.db"
    if db_src.exists():
        src_con = sqlite3.connect(
            "file:" + db_src.as_posix() + "?mode=ro", uri=True, timeout=8)
        dst_con = sqlite3.connect(str(dst / "tododesk.db"))
        try:
            src_con.backup(dst_con)
        finally:
            dst_con.close()
            src_con.close()
    for name in ("attachments", "backups"):
        sub = src / name
        if sub.is_dir():
            shutil.copytree(sub, dst / name, dirs_exist_ok=True)
    for name in ("autostart.log",):
        f = src / name
        if f.is_file():
            try:
                shutil.copy2(f, dst / name)
            except OSError:
                pass


def build_green() -> Path:
    DIST.mkdir(parents=True, exist_ok=True)
    tmp = DIST / "_green_tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    run([sys.executable, "-m", "PyInstaller", "TodoDesk.spec", "--noconfirm",
         "--distpath", str(tmp), "--workpath", str(BUILD / "green")], cwd=ROOT / "packaging")

    green = DIST / f"TodoDesk-{__version__}-green"
    # 关键：重建目录绝不能吞掉用户数据——先把最新的 data/ 完整复制出来，
    # 新目录就位后再原样搬回去（含附件、自动备份、设置）。
    keep = DIST / "_data_keep"
    shutil.rmtree(keep, ignore_errors=True)
    src = _freshest(_live_data_dirs(green))
    if src is not None:
        _snapshot_data(src, keep)
        print("保留数据:", src)
    if green.exists():
        try:
            shutil.rmtree(green)
        except OSError as exc:
            stale = DIST / f"_old_green_{int(os.getpid())}"
            print(f"旧目录被占用（{exc}），改名到 {stale.name}")
            green.rename(stale)
    shutil.move(str(tmp / "TodoDesk"), str(green))
    shutil.rmtree(tmp, ignore_errors=True)
    (green / "data").mkdir(exist_ok=True)
    if keep.is_dir():
        for item in keep.iterdir():
            dst = green / "data" / item.name
            if item.is_dir():
                shutil.copytree(item, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dst)
        shutil.rmtree(keep, ignore_errors=True)
        print("数据已带入新目录:", green / "data")
    (green / "使用说明.txt").write_text(GREEN_NOTE, encoding="utf-8")
    # 1.3.71：打包不再附带自启脚本——平时目录保持干净，只有开机自启登记
    # 真被系统拒了，程序才会在目录里现生成一个「开机自启设置.cmd」。
    return green


def _db_mtime(d: Path) -> float:
    """数据目录的新鲜度：主库与 -wal 取最大 mtime。

    WAL 模式下最近的写入还躺在 tododesk.db-wal 里，只看主库会把「刚用过一次」
    的目录误判成旧的。
    """
    stamps = []
    for name in ("tododesk.db", "tododesk.db-wal"):
        try:
            stamps.append((d / name).stat().st_mtime)
        except OSError:
            pass
    return max(stamps, default=0.0)


def _db_stamp(d: Path) -> tuple:
    """数据目录的新鲜度：(库内最近活动时间, 文件 mtime)。

    只看 mtime 不可靠：SQLite 的 WAL 里最新写入不一定更新主库时间，而「刚被
    用过一次」的目录也可能因为 checkpoint 让 mtime 回退。库里的 activity.ts
    才是用户真正最后一次操作的时间。
    """
    last = ""
    try:
        con = sqlite3.connect(
            "file:" + (d / "tododesk.db").as_posix() + "?mode=ro", uri=True)
        try:
            row = con.execute("select max(ts) from activity").fetchone()
            last = str(row[0]) if row and row[0] else ""
        finally:
            con.close()
    except sqlite3.Error:
        pass
    return (last, _db_mtime(d))


def ensure_shared_data(green: Path) -> Path:
    """把数据统一到与版本无关的 dist/TodoDesk-shared/data，并写共享指针。

    这样换版本只是换程序目录，数据永远只有一份，不会出现「新版本读了构建时
    的旧快照」。构建时取最新的一份（mtime 最大）搬过来；已有的共享库不会被
    旧快照覆盖。用 sqlite3 backup API，带 -wal 的场景也不会丢。
    """
    shared_root = DIST / "TodoDesk-shared"
    shared = shared_root / "data"
    shared.mkdir(parents=True, exist_ok=True)
    cands = [p / "data" for p in DIST.glob("TodoDesk-*-green") if (p / "data").is_dir()]
    cands.append(green / "data")
    cands = [d for d in cands if (d / "tododesk.db").exists()]
    ptr = shared_root / "data-dir.txt"
    try:
        old = Path(ptr.read_text(encoding="utf-8").strip())
        if old.is_dir() and old not in cands:
            cands.append(old)
    except OSError:
        pass

    best = max(cands, key=_db_stamp, default=None)
    target_db = shared / "tododesk.db"
    if best is not None and _db_stamp(best) > _db_stamp(shared):
        src = sqlite3.connect("file:" + (best / "tododesk.db").as_posix() + "?mode=ro", uri=True)
        dst = sqlite3.connect(str(target_db))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        att = best / "attachments"
        if att.is_dir():
            shutil.copytree(att, shared / "attachments", dirs_exist_ok=True)
        print("数据已同步到共享目录:", best, "->", shared)
    elif target_db.exists():
        print("共享数据目录已是最新:", shared)
    ptr.write_text(str(shared), encoding="utf-8")
    return shared


def mirror_shared_to_green(green: Path, shared: Path) -> None:
    """把版本目录里的 data 对齐到共享库。

    版本目录的 data 只在「这个目录被单独拷走」时作为起步数据；如果它留着旧的
    快照，单独拷到别的机器就会看到过期的任务。这里用 backup API 同步主库，
    附件/备份/日志按名字补齐，-wal/-shm 不复制（备份出来的库自成一体）。
    """
    src_db = shared / "tododesk.db"
    dst = green / "data"
    if not src_db.exists():
        return
    dst.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect("file:" + src_db.as_posix() + "?mode=ro", uri=True)
    con = sqlite3.connect(str(dst / "tododesk.db"))
    try:
        src.backup(con)
    finally:
        con.close()
        src.close()
    for name in ("attachments", "backups"):
        s = shared / name
        if s.is_dir():
            shutil.copytree(s, dst / name, dirs_exist_ok=True)
    for name in ("autostart.log", "selftest.log"):
        s = shared / name
        if s.is_file():
            try:
                shutil.copy2(s, dst / name)
            except OSError:
                pass


def link_shared_bin(green: Path) -> Path | None:
    """把 TodoDesk-shared\bin 做成指向最新绿色版的目录联接（junction）。

    开机自启登记写的是这条与版本无关的路径：以后换版本目录、删掉旧目录，
    下次开机依然能找到程序。junction 普通权限就能建，不需要管理员。
    """
    shared = DIST / "TodoDesk-shared"
    shared.mkdir(parents=True, exist_ok=True)
    link = shared / "bin"
    if link.exists() or link.is_symlink():
        try:
            os.rmdir(link)  # junction 用 rmdir 只删联接本身，不碰目标目录内容
        except OSError:
            try:
                shutil.rmtree(link)
            except OSError as exc:
                print("清理旧稳定路径失败:", exc)
                return None
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(green)],
                       capture_output=True)
    if r.returncode != 0:
        out = (r.stdout or b"") + (r.stderr or b"")
        print("创建稳定启动路径失败（不影响构建）:",
              out.decode("mbcs", "replace").strip())
        return None
    print("稳定启动路径:", link, "->", green.name)
    return link


def zip_dir(path: Path, archive_name: str) -> Path:
    """打便携包：跳过 data/ 与 backups/，避免把用户数据装进分发文件。"""
    zpath = DIST / (archive_name + ".zip")
    zpath.unlink(missing_ok=True)
    skip_top = {"data", "backups"}
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(path.rglob("*")):
            rel = p.relative_to(path.parent)
            if rel.parts[1] in skip_top:
                continue
            if p.is_dir() or "__pycache__" in rel.parts:
                continue
            z.write(p, rel.as_posix())
    return zpath


def drop_legacy_setup():
    """安装程序已停用：清掉 dist 里遗留的 TodoDesk-Setup-*。"""
    for p in DIST.glob("TodoDesk-Setup-*"):
        try:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
            print("已移除旧安装包:", p.name)
        except PermissionError:
            print("跳过被占用的旧安装包:", p.name, flush=True)


def main():
    drop_legacy_setup()
    # --no-zip：只要「能跑的 exe」，不压便携包
    no_zip = "--no-zip" in sys.argv or os.environ.get("TODODESK_NO_ZIP") == "1"
    green = DIST / f"TodoDesk-{__version__}-green"
    if os.environ.get("REUSE_GREEN") != "1" or not green.is_dir():
        green = build_green()
    print("绿色版:", green)
    shared = ensure_shared_data(green)
    print("数据目录:", shared)
    mirror_shared_to_green(green, shared)
    print("版本目录数据已对齐共享库")
    link_shared_bin(green)
    if no_zip:
        print("按要求跳过便携 zip；直接运行:", green / "TodoDesk.exe")
    else:
        print("便携包:", zip_dir(green, f"TodoDesk-{__version__}-portable"))
    shutil.rmtree(BUILD, ignore_errors=True)


if __name__ == "__main__":
    main()
