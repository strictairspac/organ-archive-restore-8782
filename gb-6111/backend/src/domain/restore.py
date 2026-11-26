"""兼容别名：维修卷复原入口，实现见 :mod:`src.domain.pressure_restore`。"""
from .pressure_restore import *  # noqa: F401,F403
from .pressure_restore import (  # noqa: F401
    AttrDict, compare_pressure, convert_to_pa, convert_to_pa_exact, main,
    parse_pressure_text, reconcile_readback, restore_records, run_files,
    verify_source_bytes, write_reports,
)

restore = restore_records
restore_volume = restore_records
restore_orders = restore_records
reconcile = reconcile_readback
verify_bytes = verify_source_bytes
