"""兼容别名：风压（wind pressure）复原，实现见 :mod:`src.domain.pressure_restore`。"""
from .pressure_restore import *  # noqa: F401,F403
from .pressure_restore import (  # noqa: F401
    AttrDict, compare_pressure, convert_to_pa, convert_to_pa_exact,
    convert_to_pa_preserving_precision, convert_to_pa_significant, main,
    parse_pressure_text, precision_of, reconcile_readback, restore_records,
    run_files, verify_source_bytes, write_reports,
)

to_pa = convert_to_pa
restore = restore_records
reconcile = reconcile_readback
verify_bytes = verify_source_bytes
