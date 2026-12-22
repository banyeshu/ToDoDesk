"""开机自启：注册表 Run 键 + 启动文件夹快捷方式，双通道写入并回读校验。

旧实现只有一句 winreg.SetValueEx，外面套 `except Exception: pass`：
安全软件拦截注册表写入、或绿色版换版本目录后登记的还是旧路径时，
勾选框照样显示已开启，实际什么都没发生，用户只能看到"不生效"。

现在三条通道，依次尝试、写后回读校验：
1) 注册表 Run 项（最标准，任务管理器里可见）；
2) 启动文件夹快捷方式（注册表被安全软件锁死时的备胎）；
3) 「登录时启动」的计划任务（由 Task Scheduler 服务执行：登录后系统拉起程序，
   进程拿到的是正常登录令牌，不受「被哪个进程拉起」影响）。低完整性实例也能
   靠它把自启真正建起来，之后程序自己再把注册表项补上。
* 已登记成当前 exe 时只读不写，重勾不会再失败一次；
* 每次启动若设置为开，自动用当前 exe 路径重写（换版本目录后自愈）；
* 失败原因原样返回给界面，不再静默吞掉。
"""

from __future__ import annotations

import functools
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

_log = logging.getLogger(__name__)

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "TodoDesk"
LNK_NAME = "今日待办.lnk"
TASK_NAME = "TodoDesk"
# 登录时自动启动的那一次要静默进托盘，而不是把主窗口怼到用户脸上
AUTO_START_ARG = "--auto-start"


def _brief(text: str, limit: int = 80) -> str:
    """把注册表/ PowerShell 的长报错压成一句人话。"""
    t = (text or "").strip()
    low = t.lower()
    if "拒绝访问" in t or "unauthorizedaccess" in low or "access is denied" in low:
        return "系统拒绝写入（权限或安全软件拦截）"
    first = t.splitlines()[0] if t else ""
    if not first:
        return "未知原因"
    return first[:limit] + ("…" if len(first) > limit else "")


def _frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def target_command() -> tuple[str, str, str]:
    """(目标程序, 启动参数, 工作目录)，注册表与快捷方式共用同一份。

    打包版优先用与版本无关的稳定路径（TodoDesk-shared\\bin\\TodoDesk.exe），
    这样换版本目录后登记仍然指向存在的程序，不用用户再点一次开关。
    """
    exe = launch_exe()
    if _frozen():
        return exe, "", os.path.dirname(exe)
    script = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    return exe, script, os.path.dirname(script) or os.getcwd()


def command_line(extra: str = "") -> str:
    """注册表/快捷方式里要写的那条命令行（extra 一般是 --auto-start）。"""
    exe, args, _ = target_command()
    tail = f' "{args}"' if args else ""
    tail += f" {extra}" if extra else ""
    return f'"{exe}"{tail}'


# ---------------------------------------------------------------- 注册表通道
def read_run_value() -> str | None:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_READ) as k:
            return str(winreg.QueryValueEx(k, VALUE_NAME)[0])
    except Exception:
        return None


def write_run_value(value: str) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                        winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, value)


def delete_run_value() -> None:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, VALUE_NAME)
    except FileNotFoundError:
        pass


# ------------------------------------------------------- 启动文件夹通道
def startup_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData/Roaming")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def lnk_path() -> Path:
    return startup_dir() / LNK_NAME


def create_lnk(exe: str, args: str, workdir: str) -> None:
    """用系统自带 PowerShell 生成 .lnk，不额外引入 pywin32 依赖。"""
    p = lnk_path()
    p.parent.mkdir(parents=True, exist_ok=True)

    def q(s: str) -> str:
        return "'" + s.replace("'", "''") + "'"

    ps = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(" + q(str(p)) + ");"
        "$s.TargetPath=" + q(exe) + ";"
        "$s.Arguments=" + q(args) + ";"
        "$s.WorkingDirectory=" + q(workdir) + ";"
        "$s.IconLocation=" + q(exe + ",0") + ";"
        "$s.Description=" + q("今日待办") + ";"
        "$s.Save()")
    r = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-Command", ps],
        capture_output=True, text=True, timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not p.is_file():
        raise OSError(_brief(r.stderr) if (r.stderr or "").strip() else "无法创建启动快捷方式")


def delete_lnk() -> None:
    try:
        lnk_path().unlink()
    except FileNotFoundError:
        pass


def lnk_points_to(exe: str) -> bool:
    """.lnk 里直接存了目标路径字符串，读原始字节比对即可，无需 COM。"""
    try:
        data = lnk_path().read_bytes()
    except OSError:
        return False
    want = exe.lower()
    for enc in ("utf-16-le", "mbcs"):
        try:
            if want in data.decode(enc, errors="ignore").lower():
                return True
        except LookupError:
            continue
    return False


# ------------------------------------------------------------ 计划任务通道
# 低完整性/受限进程写不了 HKCU\...\Run 与启动文件夹（Windows 强制完整性策略），
# 但「登录时启动」的计划任务由 Task Scheduler 服务（SYSTEM）执行：登录后由系统
# 拉起程序，进程拿到的是正常登录令牌，不再受「被哪个进程拉起」影响；那之后程序
# 自己就能把注册表项补上。做法参照 SnowAir（Native/Src/Setting.cpp registerLogonTask）。
#
# 用 /XML 注册而不是 schtasks /TR：<Command> 不经过命令行解析，带空格/中文的路径
# 原样保留；还能关掉两个让自启「时灵时不灵」的默认值——DisallowStartIfOnBatteries
# （笔记本不插电不启动）与 ExecutionTimeLimit=PT72H（常驻满三天被计划任务杀掉）。
TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>今日待办 开机自启</Description>
    <URI>\\TodoDesk</URI>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>@SID@</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>@SID@</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>@EXE@</Command>
      <Arguments>@ARGS@</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def _run_hidden(args: list, timeout: int = 30) -> tuple:
    """静默跑一个程序（不弹控制台），返回 (退出码, 输出)。拉不起来返回 -1。"""
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        msg = ((r.stdout or "") + (r.stderr or "")).strip()
        return r.returncode, msg
    except Exception as exc:
        return -1, str(exc)


def _current_sid() -> str:
    """当前登录用户的 SID 字符串（任务按 SID 绑定用户，只在该用户登录时触发）。"""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        import ctypes.wintypes as w

        a32 = ctypes.WinDLL("advapi32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        tok = w.HANDLE()
        # TOKEN_QUERY = 0x0008
        if not a32.OpenProcessToken(w.HANDLE(k32.GetCurrentProcess()), 0x0008,
                                    ctypes.byref(tok)):
            return ""
        need = w.DWORD(0)
        a32.GetTokenInformation(tok, 1, None, 0, ctypes.byref(need))  # TokenUser=1
        buf = ctypes.create_string_buffer(max(int(need.value), 1))
        sid = ""
        if a32.GetTokenInformation(tok, 1, buf, need.value, ctypes.byref(need)):
            # TOKEN_USER = { SID_AND_ATTRIBUTES { PSID Sid; DWORD Attributes; } }
            sid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p * 2)).contents[0]
            text = ctypes.c_wchar_p()
            if a32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(text)):
                sid = text.value or ""
                k32.LocalFree(text)
        k32.CloseHandle(tok)
        return sid
    except Exception:
        return ""


def _xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


def task_program() -> tuple:
    """计划任务要执行的东西：(程序, 参数)。绿色版是 exe + --auto-start。"""
    exe, args, _ = target_command()
    if args:            # 开发态：python.exe 加脚本路径
        return exe, f'"{args}" {AUTO_START_ARG}'
    return exe, AUTO_START_ARG


def task_xml(program: str = "", arguments: str = "") -> str:
    """生成任务定义 XML（SID / exe / 参数 三处占位符替换）。"""
    program = program or task_program()[0]
    if not arguments:
        arguments = task_program()[1]
    xml = TASK_XML.replace("@SID@", _current_sid())
    xml = xml.replace("@EXE@", _xml_escape(program))
    return xml.replace("@ARGS@", _xml_escape(arguments))


def _task_xml_path() -> Path:
    """临时 XML 放哪：优先 %TEMP%，不可写就用程序目录（受限环境常见）。"""
    name = f"_tododesk_task_{os.getpid()}.xml"
    try:
        import tempfile
        return Path(tempfile.gettempdir()) / name
    except Exception:
        return program_dir() / name


def create_task() -> None:
    """注册「登录时启动」的计划任务；失败抛 OSError。"""
    program, arguments = task_program()
    p = _task_xml_path()
    # schtasks /XML 只认 Unicode 文件：UTF-16LE + BOM
    p.write_bytes(b"\xff\xfe" + task_xml(program, arguments).encode("utf-16-le"))
    try:
        rc, msg = _run_hidden(["schtasks", "/Create", "/TN", TASK_NAME,
                               "/XML", str(p), "/F"])
    finally:
        try:
            p.unlink()
        except OSError:
            pass
    if rc != 0:
        raise OSError(_brief(msg) if msg else f"schtasks 返回 {rc}")


def delete_task() -> None:
    """删掉计划任务（不存在时静默忽略）。"""
    _run_hidden(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], timeout=20)


def task_command() -> "str | None":
    """已登记任务里要执行的程序路径；没有任务或查询失败返回 None。"""
    rc, msg = _run_hidden(["schtasks", "/Query", "/TN", TASK_NAME, "/XML"], timeout=20)
    if rc != 0 or not msg:
        return None
    import re
    m = re.search(r"<Command>(.*?)</Command>", msg, re.S)
    if not m:
        return None
    return (m.group(1).replace("&amp;", "&").replace("&lt;", "<")
            .replace("&gt;", ">").replace("&quot;", '"').strip())


def task_points_to(exe: str) -> bool:
    got = task_command()
    return bool(got) and os.path.normcase(got) == os.path.normcase(exe)

# ------------------------------------------------------- 权限环境（写不进去的真因）
# 登记开机自启要写 HKCU\...\Run 或启动文件夹，两处都是「中等完整性」资源。
# 程序若被别的程序以受限/低完整性方式拉起（预览面板、沙箱、部分安装器），
# Windows 的强制完整性策略会直接拒绝，报错只有一句「拒绝访问」，看不出是权限
# 环境的问题。这里把真实原因摊开，别再让用户去猜安全软件。
@functools.lru_cache(maxsize=1)
def _token_flags() -> tuple[int, bool]:
    """(完整性级别, 是否受限令牌)；取不到时返回 (-1, False)。

    0x1000 低 / 0x2000 中 / 0x3000 高；-1 表示非 Windows 或查询失败。
    """
    if sys.platform != "win32":
        return -1, False
    try:
        import ctypes
        import ctypes.wintypes as w

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        a32 = ctypes.WinDLL("advapi32", use_last_error=True)

        class _Sa(ctypes.Structure):
            _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", w.DWORD)]

        class _Tml(ctypes.Structure):
            _fields_ = [("Label", _Sa)]

        tok = w.HANDLE()
        # TOKEN_QUERY = 0x0008，TokenIntegrityLevel = 25
        if not a32.OpenProcessToken(w.HANDLE(k32.GetCurrentProcess()), 0x0008,
                                    ctypes.byref(tok)):
            return -1, False
        need = w.DWORD(0)
        a32.GetTokenInformation(tok, 25, None, 0, ctypes.byref(need))
        level = -1
        buf = ctypes.create_string_buffer(max(int(need.value), 1))
        if a32.GetTokenInformation(tok, 25, buf, need.value, ctypes.byref(need)):
            tml = ctypes.cast(buf, ctypes.POINTER(_Tml)).contents
            arr = (ctypes.c_ubyte * 40).from_address(tml.Label.Sid)
            count = arr[1]
            if count >= 1:
                level = int.from_bytes(
                    bytes(arr[8 + 4 * (count - 1):8 + 4 * count]), "little")
        restricted = bool(a32.IsTokenRestricted(tok))
        k32.CloseHandle(tok)
        return level, restricted
    except Exception:
        return -1, False


def blocked_by_permissions() -> bool:
    """当前进程是否根本没有登记自启的权限（受限令牌或低完整性）。"""
    level, restricted = _token_flags()
    return restricted or 0 <= level <= 0x1000


def permission_note() -> str:
    """权限受限时给用户一句能照着做的话，正常环境返回空串。"""
    level, restricted = _token_flags()
    if restricted:
        return ("这次的程序运行在受限/沙箱环境里（常见于从预览面板、安装器或"
                "别的程序里点开），Windows 不允许它登记开机启动。")
    if 0 <= level <= 0x1000:
        return ("这次的程序是「低完整性」进程（被别的程序以受限方式拉起），"
                "Windows 不允许低完整性进程写开机启动项。")
    return ""


def run_key_writable() -> bool:
    """只开不写：预检 Run 键能不能写。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE):
            return True
    except Exception:
        return False


def startup_dir_writable() -> bool:
    """试着在启动文件夹建个空文件再删掉，验证真的可写。"""
    try:
        probe = startup_dir() / ".tododesk_write_test"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


def diagnose() -> str:
    """一行诊断：登记现状 + 权限环境 + 两条通道可写性（写日志/给人看）。"""
    exe, _, _ = target_command()
    st = state()
    level, restricted = _token_flags()
    level_txt = {0x1000: "低", 0x2000: "中", 0x3000: "高"}.get(level, str(level))
    return "；".join([
        f"exe={exe}",
        f"完整性={level_txt}{'(受限令牌)' if restricted else ''}",
        f"注册表={'已登记' if st['run'] else '未登记'}"
        f"({'当前路径' if st['run_ok'] else '路径不符'})",
        f"快捷方式={'有' if st['lnk'] else '无'}"
        f"({'当前路径' if st['lnk_ok'] else '路径不符'})",
        f"计划任务={'已登记' if st['task'] else '无'}"
        f"({'当前路径' if st['task_ok'] else '路径不符'})",
        f"注册表可写={'是' if run_key_writable() else '否'}",
        f"启动文件夹可写={'是' if startup_dir_writable() else '否'}",
    ])


def registered_channel() -> str:
    """已登记渠道：'注册表' / '启动文件夹' / ''（未登记或路径不是当前 exe）。"""
    st = state()
    if st["run_ok"]:
        return "注册表"
    if st["lnk_ok"]:
        return "启动文件夹"
    if st["task_ok"]:
        return "计划任务"
    return ""


def registered_alive() -> bool:
    """开机时确实会启动本程序（哪怕登记路径还是上一版目录）。"""
    try:
        return bool(state().get("alive"))
    except Exception:
        return False


def status_text() -> str:
    """自启的真实状态一句话（挂在设置页「开机自启」开关的悬停提示里）。"""
    channel = registered_channel()
    if channel:
        how = "（由系统任务计划执行，最稳）" if channel == "计划任务" else ""
        return f"已登记（{channel}{how}），下次登录 Windows 会自动启动"
    if registered_alive():
        return ("已登记（指向上一个版本的目录），开机仍会自动启动程序；"
                "下次权限正常的启动会自动改指当前版本")
    if blocked_by_permissions():
        if uac_disabled():
            return (f"当前权限受限，登记不了；登记被拒时程序会在目录里生成"
                    f"「{HELPER_SCRIPT}」，双击按 1 即可（本机 UAC 已关闭，"
                    "提权按钮无效）")
        return "当前权限受限，登记不了；点上面的开关会给出「以管理员权限登记」"
    return "尚未登记；打开开关立即写入，登录 Windows 时自动启动"


def log_state(text: str, log_dir: str = "") -> None:
    """把自启的结论追加到 <数据目录>/autostart.log，方便事后定位（不参与业务）。"""
    if not log_dir:
        return
    try:
        p = Path(log_dir) / "autostart.log"
        if p.is_file() and p.stat().st_size > 200_000:
            keep = p.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]
            p.write_text("\n".join(keep) + "\n", encoding="utf-8")
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with p.open("a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {text}\n")
    except Exception:
        _log.info("写自启日志失败：%s", text)


# ------------------------------------------------- 兜底脚本（低权限也能登记）
# 低完整性/受限进程写不了启动项，这是 Windows 的强制策略，程序里再试也没用。
# 但资源管理器拉起的进程权限是正常的：必要时给一个双击就能用的 .cmd。
# 1.3.71 起【按需生成】：程序目录平时不再放脚本，只有登记/补登记真被系统
# 拒了（低完整性或受限令牌），调用方才现生成一份——权限正常的机器上目录
# 永远干净。脚本自身只做三件事：定位 TodoDesk.exe（优先稳定路径）、去掉
# 目录的低完整性标签、把开关交给程序自带的 --fix-autostart 流程（按 1 开、
# 按 2 关）。通道选择与回读校验只有一份实现（本模块），脚本不复制渠道细节。
HELPER_SCRIPT = "开机自启设置.cmd"


def uac_disabled() -> bool:
    """本机是否关掉了 UAC（EnableLUA=0）：关了以后「以管理员身份运行」不会提权。"""
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System") as k:
            return int(winreg.QueryValueEx(k, "EnableLUA")[0]) == 0
    except Exception:
        return False


def program_dir() -> Path:
    """程序所在目录：绿色版就是 TodoDesk.exe 旁边那个目录。"""
    if _frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def stable_dir() -> Path:
    """与版本无关的启动目录：<dist>/TodoDesk-shared/bin。

    build.py 会在那里建一个指向最新绿色版的目录联接（junction）。开机登记
    写的是这条稳定路径，所以换版本目录、删旧目录都不影响下次开机启动。
    """
    return program_dir().parent / "TodoDesk-shared" / "bin"


def stable_exe() -> str:
    """稳定路径下的程序本体；没有（老布局/开发态）时返回空串。"""
    if not _frozen():
        return ""
    p = stable_dir() / "TodoDesk.exe"
    try:
        return str(p) if p.is_file() else ""
    except OSError:
        return ""


def launch_exe() -> str:
    """登记、自检统一用「程序本体」的稳定路径。"""
    return stable_exe() or (os.path.abspath(sys.executable) if sys.executable else "")


def _known_exes() -> list:
    """程序本体可能被登记成的路径：稳定路径 + 当前真实 exe。

    换版本后旧登记指向的是上一个版本目录（当时还没稳定路径），只要它仍是
    本次实际运行的 exe 就一样算「已登记」，不必逼用户重新点一次。
    """
    out = []
    for p in (launch_exe(), os.path.abspath(sys.executable) if sys.executable else ""):
        if p and p not in out:
            out.append(p)
    return out


def helper_text() -> str:
    """一体化兜底脚本正文（按需生成，1.3.71；CRLF，chcp 65001 保证中文不乱码）。

    脚本只做三件事：定位 TodoDesk.exe（优先稳定路径）、去掉目录的低完整性
    标签、把开关交给程序自己的 --fix-autostart 流程。通道选择与回读校验
    只有一份实现（本模块），脚本不再复制 reg/schtasks 细节。
    """
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal",
        'set "EXE=%~dp0TodoDesk.exe"',
        # 有稳定路径就用稳定路径：以后换版本目录也不用再运行这个脚本
        'if exist "%~dp0..\\TodoDesk-shared\\bin\\TodoDesk.exe" '
        'set "EXE=%~dp0..\\TodoDesk-shared\\bin\\TodoDesk.exe"',
        'if not exist "%EXE%" (',
        "  echo 没找到 TodoDesk.exe：%EXE%",
        "  echo 请把这个脚本放回 TodoDesk.exe 所在目录再双击。",
        "  pause",
        "  exit /b 1",
        ")",
        "rem 去掉程序目录的「低完整性」标签：目录带 Low 标签时程序每次都被降权，",
        "rem 设置里的开机自启开关就永远写不进注册表（Windows 强制策略，不是程序 bug）。",
        'icacls "%~dp0..\\.." /setintegritylevel Medium:(OI)(CI) >nul 2>&1',
        'icacls "%~dp0.." /setintegritylevel Medium:(OI)(CI) >nul 2>&1',
        'icacls "%~dp0." /setintegritylevel Medium:(OI)(CI) /T /C /Q >nul 2>&1',
        f'choice /c 12 /m "开机自启：按 1 开启，按 2 关闭（{HELPER_SCRIPT}）"',
        "if errorlevel 2 goto off",
        'call "%EXE%" --fix-autostart',
        "goto end",
        ":off",
        'call "%EXE%" --fix-autostart-off',
        ":end",
        "exit /b 0",
    ]
    return "\r\n".join(lines) + "\r\n"


def write_helper_scripts(folder: str = "", program: str = "") -> list:
    """把一体化 .cmd 放到程序目录（1.3.71 起仅在登记被系统拒了时调用）；内容没变就不重写。

    program 参数保留是为了兼容老的打包调用签名：现在脚本只调用
    TodoDesk.exe --fix-autostart，计划任务 XML 由程序按本机 SID 现生成，
    构建期不再需要预先指定稳定路径。
    """
    base = Path(folder) if folder else program_dir()
    out = []
    try:
        base.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    try:
        p = base / HELPER_SCRIPT
        text = helper_text()
        # 必须按原样（newline=""）比较：默认的通用换行会把 CRLF 折成 LF，
        # 于是「内容没变」永远判成变了，每次启动都重写一遍文件。
        same = False
        if p.is_file():
            with open(p, "r", encoding="utf-8", errors="replace", newline="") as fh:
                same = fh.read() == text
        if not same:
            with open(p, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        out.append(p)
    except Exception:
        _log.info("生成自启脚本失败：%s", HELPER_SCRIPT)
    return out


def advice_text() -> str:
    """登记失败时给一条真能走通的路（按本机环境挑）。"""
    tips = [f"1）双击程序目录里的「{HELPER_SCRIPT}」按 1：由资源管理器启动，"
            "权限正常，一次就能登记好（按 2 可关闭）。"]
    if uac_disabled():
        tips.append("2）这台机器关掉了 UAC，「以管理员权限登记」不会真正提权，"
                    "所以别再点它；上面这一条就够了。")
    else:
        tips.append("2）或者右键 TodoDesk.exe →「以管理员身份运行」一次，程序会自己补登记。")
    tips.append("3）程序每次正常启动都会自动试一次「登录时启动」的计划任务"
                "（由系统服务执行，不受当前权限限制）；实在都被拦，就把程序目录"
                "加进安全软件的信任列表再试。")
    return "\n".join(tips)


# ---------------------------------------------------------------- 对外接口
def _cmd_exe(value: str) -> str:
    v = value.strip()
    if v.startswith('"'):
        end = v.find('"', 1)
        return v[1:end] if end > 0 else v[1:]
    return v.split(" ")[0]


def _live_target(value: str) -> bool:
    """登记项指向的程序文件是否真实存在（旧版本目录还在就算能启动）。"""
    exe = _cmd_exe(value) if value else ""
    try:
        return bool(exe) and os.path.isfile(exe)
    except OSError:
        return False


def state() -> dict:
    """登记现状。

    run_ok/lnk_ok/task_ok：登记的就是「现在这个程序」（稳定路径或当前 exe），
    换版本后不需要再改；alive：登记项指向的 exe 至少真实存在，开机确实能启动
    （可能还指着上一个版本的目录，程序会在权限正常的启动里自动改指）。
    """
    exes = _known_exes()
    exe = exes[0] if exes else ""
    run = read_run_value()
    task = task_command()
    run_ok = bool(run) and any(
        os.path.normcase(_cmd_exe(run)) == os.path.normcase(x) for x in exes)
    task_ok = bool(task) and any(
        os.path.normcase(task) == os.path.normcase(x) for x in exes)
    lnk_ok = any(lnk_points_to(x) for x in exes)
    return {
        "exe": exe,
        "exes": exes,
        "run": run,
        "run_ok": run_ok,
        "lnk": lnk_path().is_file(),
        "lnk_ok": lnk_ok,
        "task": task,
        "task_ok": task_ok,
        "alive": run_ok or lnk_ok or task_ok
        or _live_target(run) or _live_target(task),
    }


def _drop_other_channels(keep: str) -> None:
    """只留一个渠道：多个同时存在会在登录时启动多次（单实例会挡，但没必要）。"""
    if keep != "注册表":
        try:
            delete_run_value()
        except Exception:
            pass
    if keep != "启动文件夹":
        try:
            delete_lnk()
        except Exception:
            pass
    if keep != "计划任务":
        try:
            delete_task()
        except Exception:
            pass


def apply(enable: bool) -> tuple[bool, str]:
    """开启/关闭自启，返回 (是否成功, 渠道或失败原因)。"""
    if not enable:
        problems = []
        st = state()
        # 只删「确实存在」的登记项：低权限环境下 OpenKey 本身就报拒绝访问，
        # 若因此把「关闭」也判失败并回滚勾选，开关就永远关不掉（用户看到
        # 的就是"一直是开的"）。
        if st.get("run"):
            try:
                delete_run_value()
            except Exception as e:  # 删除失败也要让调用方知道
                problems.append(f"注册表：{_brief(str(e))}")
        if st.get("lnk"):
            try:
                delete_lnk()
            except Exception as e:
                problems.append(f"启动文件夹：{_brief(str(e))}")
        if st.get("task"):
            try:
                delete_task()
                if task_command():
                    problems.append("计划任务：删除后仍能查到")
            except Exception as e:
                problems.append(f"计划任务：{_brief(str(e))}")
        if problems:
            return False, "；".join(problems)
        return True, "已关闭"

    exe, args, workdir = target_command()
    if not exe or not os.path.isfile(exe):
        return False, f"找不到程序本体：{exe}"
    # 已经登记成当前 exe 就不用再写：低权限进程读得动注册表却写不动，
    # 用管理员或计划任务登记过之后，这里直接认账，用户重新勾选不会再失败一次
    st = state()
    if st.get("run_ok") or st.get("lnk_ok") or st.get("task_ok"):
        return True, "已登记"

    # 通道 1：注册表 Run 项（最标准，任务管理器「启动」里可见）
    reg_err = ""
    try:
        write_run_value(command_line(AUTO_START_ARG))
        got = read_run_value()
        if got and os.path.normcase(_cmd_exe(got)) == os.path.normcase(exe):
            _drop_other_channels("注册表")
            return True, "注册表"
        reg_err = f"写入后回读不一致：{got or '空'}"
    except OSError as e:
        reg_err = _brief(e.strerror or str(e))

    # 通道 2：启动文件夹快捷方式
    lnk_args = (args + " " + AUTO_START_ARG).strip()
    try:
        create_lnk(exe, lnk_args, workdir)
        if lnk_points_to(exe):
            _drop_other_channels("启动文件夹")
            return True, "启动文件夹"
        lnk_err = "快捷方式已生成但内容校验失败"
    except Exception as e:
        lnk_err = str(e) or e.__class__.__name__

    # 通道 3：登录时启动的计划任务（系统服务执行，不受「谁拉起我们」影响）
    try:
        create_task()
        if task_points_to(exe):
            _drop_other_channels("计划任务")
            return True, "计划任务"
        task_err = "任务已登记但内容校验失败"
    except Exception as e:
        task_err = str(e) or e.__class__.__name__

    detail = f"注册表（{reg_err}）；启动文件夹（{lnk_err}）；计划任务（{task_err}）"
    note = permission_note()
    if note:
        return False, note + "\n" + detail
    return False, detail

def sync() -> tuple[bool, str]:
    """启动时自愈：设置开着就确保登记的是当前 exe。

    绿色版每次升级都会换目录名（TodoDesk-1.3.43-green），旧登记指向已删除的
    exe，开机会静默失败——这里在每次启动时把路径改回来。
    """
    st = state()
    if st["run_ok"] or st["lnk_ok"] or st["task_ok"]:
        return True, "已就绪"
    # 调用方只在设置里开着自启时才会进来：登记缺失（如导入备份后）或路径
    # 过期（换了版本目录）都按当前 exe 重新登记
    _log.info("自启登记需修正（%s / %s / %s），改指当前 exe：%s",
              st["run"], st["lnk"], st["task"], st["exe"])
    ok, detail = apply(True)
    if not ok and st.get("alive"):
        # 写不进去、但旧登记还能开机启动：不算「失效」，别在界面上吓用户
        return True, "已登记（上一版目录）"
    return ok, detail
