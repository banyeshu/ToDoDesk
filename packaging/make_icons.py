"""重新生成应用图标资源。

唯一来源是 src/icons.py 的 app_pixmap()，这里只负责导出多尺寸 ico / png。
用法：.venv\\Scripts\\python.exe packaging\\make_icons.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtWidgets import QApplication  # noqa: E402

APP = QApplication.instance() or QApplication([])

import icons  # noqa: E402


def main():
    assets = ROOT / "assets"
    icons.save_ico(str(assets / "icon.ico"))
    icons.app_pixmap(1024).save(str(assets / "icon.png"))
    icons.app_pixmap(256).save(str(assets / "screenshots" / "应用图标.png"))
    print("icon.ico / icon.png updated")


if __name__ == "__main__":
    main()
