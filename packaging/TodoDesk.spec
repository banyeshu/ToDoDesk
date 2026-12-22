# -*- mode: python ; coding: utf-8 -*-
# TodoDesk 绿色版打包配置（从 packaging/ 目录执行）

a = Analysis(
    ['../src/main.py'],
    pathex=['../src'],
    binaries=[],
    datas=[('../assets/icon.ico', '.')],
    hiddenimports=['search'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtQuickControls2',
        'PySide6.QtNetwork', 'PySide6.QtWebEngineCore', 'PySide6.QtSvg',
        'PySide6.QtOpenGL', 'PySide6.QtOpenGLWidgets', 'PySide6.QtPdf',
        'PySide6.QtPdfWidgets', 'PySide6.QtPos', 'PySide6.QtSerialPort',
        'PySide6.QtTest', 'PySide6.QtSql', 'PySide6.QtDBus',
        'PySide6.QtBluetooth', 'PySide6.QtDesigner', 'PySide6.QtHelp',
        'PySide6.QtMultimedia', 'PySide6.QtPrintSupport', 'PySide6.QtCharts',
        'PySide6.QtDataVisualization', 'PySide6.QtSensors', 'PySide6.QtSpatialAudio',
        'PySide6.QtWebSockets', 'PySide6.QtWebChannel', 'PySide6.QtXml',
        'PySide6.QtUiTools', 'tkinter', 'unittest', 'pdb',
    ],
    noarchive=False,
)

# 瘦身：PySide6 的 hook 会把 QtQml/QtQuick/Network 等 DLL 一并收进来，
# 即使 excludes 已排除对应 Python 模块。这里再按二进制名过滤一遍。
_DROP_BIN = (
    "qt6qml", "qt6quick", "qt6quickcontrols", "qt6network", "qt6pdf",
    "qt6svg", "qt6opengl", "qt6virtualkeyboard", "qt6designer", "qt6sql",
    "qt6test", "qt6multimedia", "qt6websockets", "qt6webchannel", "qt6dbus",
    "qt6positioning", "qt6sensors", "qt6serialport", "qt6bluetooth",
    "qml", "libcrypto", "libssl", "qt6texttospeech", "qt6remoteobjects",
    "opengl32sw", "qt6quick3d", "qt6shadertools", "qt6graphs",
)
_KEEP_PLUGINS = (
    "pyside6/plugins/platforms/qwindows",
    "pyside6/plugins/styles/",
    "pyside6/plugins/imageformats/qjpeg",
    "pyside6/plugins/imageformats/qgif",
    "pyside6/plugins/imageformats/qico",
)
a.binaries = [x for x in a.binaries
              if not any(k in x[0].lower() for k in _DROP_BIN)]
a.binaries = [x for x in a.binaries
              if "pyside6/plugins/" not in x[0].lower()
              or any(k in x[0].lower() for k in _KEEP_PLUGINS)]
a.datas = [x for x in a.datas
           if not any(k in x[0].lower() for k in _DROP_BIN)]
# 只保留中文翻译（QMessageBox 等标准按钮），其它语言包不打包
a.datas = [x for x in a.datas
           if "pyside6/translations" not in x[0].lower()
           or "zh_cn" in x[0].lower()]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='TodoDesk',
    icon='../assets/icon.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='TodoDesk',
)
