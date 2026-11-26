"""可直接运行的风压复原脚本引导器。

用法::

    python restore_pressure.py --old old_volume.json --new new_table.csv --out-dir out/
"""
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from src.domain.pressure_restore import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
