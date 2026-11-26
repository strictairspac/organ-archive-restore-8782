# 风压测记兼容复原 · 说明与对账

旧卷把风压写在测记原文（`readings.detail`，如 `压力读数 78 mmH₂O`），新卷单列
`pressure_reading` + `pressure_unit`。本目录给出一套**只依赖 Python 标准库**的复原实现，
逐条落实交接要求：兼容旧字段、巡修备注逐字保留、先核验旧卷原始字节、统一为帕并保留精度、
两种写法换算核对、单位不明或读数不符即隔离整张维修单、原卷核验与新表回读对账分别出证、
每个换算值可追溯到原始读数与原始字节摘要。

## 入口在哪

| 用途 | 路径 |
|---|---|
| 核心实现（无第三方依赖，可 `python -I`） | `gb-6111/backend/src/domain/pressure_restore.py` |
| 命令行脚本 | `gb-6111/backend/scripts/restore_pressure.py` |
| 验收口径自检（18 条，退出码 0/1） | `gb-6111/backend/scripts/acceptance_check.py` |
| 单元/验收测试（30 例，unittest/pytest） | `gb-6111/backend/tests/test_pressure_restore.py` |
| 工作区根入口 / 兼容 `restore.py` | `pressure_restore.py`、`restore.py` |
| 同模块别名 | `src/domain/{pressure,wind_pressure,restore,restoration,reconciliation}.py` |
| 样例旧卷 / 新表 | `restoration/input/old_volume.json`、`new_table.csv`（含 `.sha256`） |
| 复原产物与两份证据 | `restoration/output/` |
| 损伤卷阻断演示 | `restoration/input_corrupt/` → `restoration/output_corrupt/` |

## 怎么跑

```sh
# 零参数：用 restoration/input 的样例卷，产物写到 restoration/output
python3 -I pressure_restore.py

# 任意旧卷/新表/输出目录（JSON / JSONL / CSV / PostgreSQL COPY 导出的 .copy 均可）
python3 -I gb-6111/backend/scripts/restore_pressure.py \
  --old  /path/to/old_volume.json \
  --new  /path/to/new_table.csv \
  --out-dir /path/to/out \
  [--expected-sha256 <64位摘要>] [--abs-tol 0.5]

# 验收与测试
(cd gb-6111/backend && python3 scripts/acceptance_check.py)
python3 -I gb-6111/backend/tests/test_pressure_restore.py
```

退出码：`0` 复原并对账成功（有隔离单属正常结果）；`2` 旧卷字节核验未通过、已在解析前阻断；
`1` 输入无法读取/解析；`4` 新表回读对账不一致。

旧卷摘要基准取值优先级：`--expected-sha256` → `<old文件>.sha256` sidecar；都没有时只记录
摘要（`status=recorded`），不伪造“已比对”。

## 业务规则与口径

1. **先核验原始字节**：SHA-256、字节数、是否严格 UTF-8、BOM、NUL 字节。给了基准而摘要
   不符（或 UTF-8 非法 / 含 NUL）即 `verified=false`，主流程直接 `blocked`，不解析、不产出
   复原行，只写 `01_source_verification.*` 与 `blocked_report.json`。
2. **兼容旧字段**：字段名按 NFKC/大小写/分隔符归一后匹配，识别 `detail / 测记原文 / 原文 /
   content / text …`、`pressure_reading / reading / value / 读数 …`、`pressure_unit / unit /
   单位 …`、以及 `wind_pressure_pa / pressure_pa / Pa` 直列。复原行**保留全部旧字段**（含
   `detail`），只追加统一风压列与 provenance。
3. **哪些原文算风压**：识别“数值 + 已知压力单位”（Pa/hPa/kPa/MPa/bar/mbar、
   mmH₂O/mmAq/毫米水柱、cm/mH₂O、mmHg/Torr、inHg、psi、atm、kgf/cm²、kgf/m² 等，兼容
   `₂/²`、全角、大小写、中文单位与常见中文数字）。`441 Hz` 这类**无压力关键词**的“数值+
   非压力单位”按普通测记放行；“风压正常/偏大”等无数值的定性描述也放行。只有出现“风压
   语义 + 数值”但**单位缺失/未登记**时才判 `unit_undetermined`。
4. **以帕统一并保留原有精度**：
   - `wind_pressure_pa`：完整换算乘积（float，便于 `pytest.approx`）；
   - `wind_pressure_pa_exact`：Decimal 精确值字符串（如 `764.9187`）；
   - `wind_pressure_pa_preserved`：按原读数字面小数位四舍五入（`78 → 765.0`）；
   - `wind_pressure_pa_sigfig`：按有效数字取整（`78` 两位有效数字 → `760.0`）；
   - `precision` 元数据：`decimal_places / significant_digits / resolution_pa`。
   - 计算始终用完整精度，舍入值仅用于“保留原精度”的记录与展示，不参与丢失性回写。
5. **两种写法核对**：同一 `reading_id` 跨卷合并，或同一条记录同时有 `detail` 与结构化列，
   都会把两侧换算成 Pa 后核对。默认容差取两边“末位步长折算到 Pa”的较大者之半（再加极小
   相对误差），因此 `78 mmH₂O = 764.9187 Pa` 对新表整数 `765 Pa` 判**一致**，而
   `80 mmH₂O = 784.532 Pa` 对 `0.90 kPa = 900 Pa`（差 115.468 Pa）判**不符**。也可用
   `--abs-tol` 或 `compare_pressure(..., abs_tol_pa=)` 给固定容差。
6. **整单隔离**：任一测记出现 `unit_undetermined / invalid_reading / readings_mismatch`，
   其所属 `visit_id` 整张维修单进入 `quarantined_orders`，包含工单、**全部测记（含本身正常
   的 D-1/D-5）**、琴体关联与巡修备注、`reason_codes` 与逐条 `issues`；这些 ID 不会出现在
   新表。其他维修单照常复原。
7. **巡修备注原样保留**：`patrol_remark / 巡修备注 / 备注 / remark / note …` 一律直接引用，
   不做 `strip()` 或空白改写；样例 W-1138 的备注含制表符和尾随空格，测试按原串断言。
8. **新表回读对账**：先写 `restored_new_table.csv`（UTF-8、固定列、记录摘要），再从磁盘
   重新读出，逐行核对行数、主键集合、每个 Pa 值与精确台账、每条换算的可追溯字段，并检查
   隔离单 ID 未泄漏；产出独立的 `02_readback_reconciliation.{json,md}`。

## 两份相互独立的证据

- `01_source_verification.json/.md` —— **原卷核验**：字节数、SHA-256、基准比对、UTF-8/BOM/NUL。
- `02_readback_reconciliation.json/.md` —— **新表回读对账**：新表摘要、回读行数、逐项 ✓/❌。
- 另有 `restoration_report.json/.md`（总报告）、`restored_new_table.csv/.json`、
  `quarantined_orders.json`、`traceability.json/.csv`（换算追溯台账）。

## 换算值如何追到原始读数（D-4 为例）

```
压力读数 78 mmH₂O
  └─ raw_reading="78", raw_unit="mmH₂O"（保留原字形）
  └─ factor_to_pa="9.80665"
  └─ pa_exact="78 × 9.80665" = "764.9187"
  └─ source.field="detail", source.text=原句
  └─ source.source_sha256=13db4f56…f4a75640（旧卷原始字节摘要）
  └─ cross_check: 与新表 765 Pa 相差 0.0813 Pa ≤ 容差 4.9033 Pa → matched
```

## 样例卷的预期结果（可直接核对）

- 复原 **3** 张单：W-1131、W-1138、W-1147，共 **7** 条测记，其中 **5** 条风压统一为 Pa；
- 隔离 **2** 张单：
  - **W-1126** `unit_undetermined`（D-8 `压力读数 6 格`），正常测记 D-1 随单隔离；
  - **W-1142** `readings_mismatch`（D-9 旧 `80 mmH₂O`=784.532 Pa 对新 `0.90 kPa`=900 Pa），
    D-5 随单隔离；
- D-4 双写法（`78 mmH₂O` ↔ `765 Pa`）核对一致；
- 回读对账 `reconciled=true`；损伤卷运行退出码 `2` 且只产出阻断证据。

## 给复用方 / 可能的自动核验

核心函数（均有常用别名）：

```python
from src.domain.pressure_restore import (
    verify_source_bytes,          # 原卷字节核验（也可传路径，自动找 .sha256）
    parse_pressure_text,          # 旧 detail 原文解析
    convert_to_pa,                # -> float 完整乘积；convert_to_pa_exact -> Decimal
    precision_of,                 # 小数位 / 有效数字 / 步长
    compare_pressure,             # 两侧 Pa + 精度容差核对
    restore_records,              # 主流程：位置参数 (old,new) 或整卷 payload dict
    write_new_table_csv,
    reconcile_readback,           # 新表回读对账
    write_reports, run_files, main,
)
```

返回对象是同时支持 `result["restored_orders"]` 与 `result.restored_orders` 的 `AttrDict`，
并带 `restored / restored_orders / orders / readings / quarantine / quarantined_orders /
isolated_orders / traceability / ok` 等别名键。实现不改动既有 FastAPI/数据库流程，也不依赖
SQLAlchemy/PostgreSQL；需要入栈时可在 worker/路由中直接调用 `restore_records` 或 `run_files`。
