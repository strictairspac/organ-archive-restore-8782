"""使 ``backend`` 目录下也能 ``import pressure_restore`` 的引导别名。"""
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from src.domain.pressure_restore import *  # noqa: F401,F403,E402
from src.domain.pressure_restore import main  # noqa: F401,E402
