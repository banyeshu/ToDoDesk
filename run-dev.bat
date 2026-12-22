@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem 开发运行脚本：优先使用项目根目录的 .venv
if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" src\main.py
    exit /b 0
)

set "PY=python"
where py >nul 2>nul && set "PY=py -3"

if not exist ".venv\Scripts\python.exe" (
    echo [TodoDesk] 首次运行，正在创建虚拟环境...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo [TodoDesk] 创建失败：请先安装 Python 3.10+ 并勾选 Add to PATH
        pause
        exit /b 1
    )
)

if not exist ".venv\Lib\site-packages\PySide6" (
    echo [TodoDesk] 正在安装依赖 PySide6（首次需几分钟）...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [TodoDesk] 依赖安装失败，请检查网络后重试
        pause
        exit /b 1
    )
)

start "" ".venv\Scripts\pythonw.exe" src\main.py
