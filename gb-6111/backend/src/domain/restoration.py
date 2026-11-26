"""兼容别名：restoration，实现见 :mod:`src.domain.pressure_restore`。"""
from .pressure_restore import *  # noqa: F401,F403
from .pressure_restore import (  # noqa: F401
    main, reconcile_readback, restore_records, run_files, verify_source_bytes,
)

restore = restore_records
restoration = restore_records
run = restore_records
reconcile = reconcile_readback
verify_bytes = verify_source_bytes
