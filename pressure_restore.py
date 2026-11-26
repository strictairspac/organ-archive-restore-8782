#!/usr/bin/env python3
"""工作区根入口：风压测记兼容复原。

无需安装第三方依赖，可直接运行::

    python3 pressure_restore.py \
        --old restoration/input/old_volume.json \
        --new restoration/input/new_table.csv \
        --out-dir restoration/output

也可作为库使用：``from pressure_restore import restore_records, convert_to_pa``。
真正的实现位于 ``gb-6111/backend/src/domain/pressure_restore.py``。
"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent / "gb-6111" / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from src.domain.pressure_restore import *  # noqa: F401,F403,E402
from src.domain.pressure_restore import (  # noqa: E402
    main, run_files, restore_records, convert_to_pa, parse_pressure_text,
    verify_source_bytes, reconcile_readback, write_reports,
)

if __name__ == "__main__":
    raise SystemExit(main())
