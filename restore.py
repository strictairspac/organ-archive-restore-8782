#!/usr/bin/env python3
"""兼容入口：``python restore.py ...`` 等价于 ``python pressure_restore.py ...``。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pressure_restore import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
