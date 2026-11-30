"""启动 App_Demo2：``.venv/Scripts/python.exe -m App_Demo2``。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    from App_Demo2.demo_app import main as _main
    return _main()


if __name__ == "__main__":
    raise SystemExit(main())
