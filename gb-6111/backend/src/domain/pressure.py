"""风压复原入口的兼容别名模块，实现见 :mod:`src.domain.pressure_restore`。"""
from .pressure_restore import *  # noqa: F401,F403
from . import pressure_restore as _impl  # noqa: F401

# 显式导出常用名，避免静态检查 / 星号导入差异。
from .pressure_restore import (  # noqa: F401
    AttrDict,
    compare_pressure,
    convert_to_pa,
    convert_to_pa_exact,
    convert_to_pa_preserving_precision,
    convert_to_pa_significant,
    main,
    parse_pressure_text,
    precision_of,
    reconcile_readback,
    restore_records,
    run_files,
    verify_source_bytes,
    write_reports,
)

restore = restore_records
reconcile = reconcile_readback
verify_bytes = verify_source_bytes
parse_detail = parse_pressure_text
