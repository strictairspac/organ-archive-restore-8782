# 风压兼容复原 · 验收记录

任务口径：旧卷风压写在测记原文，新卷单列读数和单位；兼容旧字段，巡修备注原样保留；
先核验旧卷原始字节，再以帕统一记录风压并保留原有精度；同一测记两种写法并存时按换算读数
核对；单位无法确定或两边对不上即隔离整张维修单，其余照常复原；分别给出原卷核验与新表回读
对账；换算值可追溯到原始读数。

## 验收环境（如实记录）

- 容器内无 Docker / PostgreSQL / Redis，系统 Python 为 `3.11.2`，**未安装** pip/pytest、
  SQLAlchemy、FastAPI（`python3 -m pytest` / `pip` 均不可用）。
- 因此核心实现刻意做成**零第三方依赖**，全部用标准库完成，并用 `python3 -I`（隔离模式，
  不读 PYTHONPATH/user-site）运行，符合“处理数据文件用 `-I`”的安全约定。
- 既有 FastAPI/PostgreSQL 全栈未在本容器启动；本次为**纯增量**：未改动任何既有
  `scenario.py / relations.py / archive.py / fixtures.py` 等文件，故不改变原 COPY 复原流程。
  全栈仍按 `gb-6111/README.md` 的 `docker compose up` 方式验收。

## 交付物

| 文件 | 说明 |
|---|---|
| `gb-6111/backend/src/domain/pressure_restore.py` | 核心引擎 + CLI（约 1600 行，标准库） |
| `gb-6111/backend/scripts/restore_pressure.py` | 脚本引导器 |
| `gb-6111/backend/scripts/acceptance_check.py` | 18 条验收口径自检 |
| `gb-6111/backend/tests/test_pressure_restore.py` | 30 个 unittest 用例（pytest 可收集） |
| `gb-6111/backend/pressure_restore.py`、`src/domain/{pressure,wind_pressure,restore,restoration,reconciliation}.py` | 入口/命名兼容别名 |
| `/workspace/pressure_restore.py`、`/workspace/restore.py` | 工作区根入口 |
| `restoration/input/` | 样例旧卷 `old_volume.json`(+`.sha256`) 与新表 `new_table.csv` |
| `restoration/input_corrupt/` | 字节损伤卷（保留原 sidecar） |
| `restoration/output/` | 正式复原产物与两份证据 |
| `restoration/output_corrupt/` | 损伤卷“仅阻断证据”输出 |
| `/workspace/RESTORATION.md` | 规则、入口与对账说明 |

## 执行的检查与真实结果

### 1. 语法/导入

```text
$ python3 -I -m compileall -q gb-6111/backend/src \
    gb-6111/backend/scripts gb-6111/backend/tests \
    gb-6111/backend/pressure_restore.py
COMPILE_OK
```

所有兼容别名模块（`pressure / wind_pressure / restore / restoration / reconciliation`、
backend 根模块、`/workspace/pressure_restore.py`）均导入成功，
`convert_to_pa('78','mmH₂O') == 764.9187`。

### 2. 单元测试

```text
$ cd gb-6111/backend && python3 -I tests/test_pressure_restore.py
...
Ran 30 tests in 0.015s

OK
```

覆盖：单位系数与中文别名、精度元数据与两种取整口径、原文解析、441 Hz/中文数字/定性
“风压正常”不误判、未知单位、字节核验（正确摘要/篡改/非法 UTF-8/sidecar）、整单隔离范围、
备注逐字（含 Tab 与尾随空格）、旧 `detail` 保留、双写一致/不符、追溯字段与原卷摘要、
阻断短路、同记录双写法、新表未知单位、CSV 回读一致与抓篡改、隔离 ID 不泄漏、CLI 退出码、
随仓样例端到端、根 shim 与别名模块导入。

### 3. 验收口径自检（与任务逐条对应）

```text
$ python3 gb-6111/backend/scripts/acceptance_check.py
  ✓ 旧卷字节：正确 SHA-256 基准核验为 verified
  ✓ 旧卷字节：基准不符判 digest_mismatch 且不可信
  ✓ 先核验后解析：字节不过则阻断，不产出任何复原行/隔离单
  ✓ 兼容旧字段：从 detail 原文解析 78 mmH₂O
  ✓ 非压力原文（441 Hz / 中文数字 / 定性风压）不误判
  ✓ 统一为帕：kPa/hPa 等系数正确
  ✓ 保留原有精度：完整值 764.9187，零小数位口径 765，两位有效数字 760
  ✓ 两种写法并存：78 mmH₂O 与 765 Pa 按精度容差核对一致
  ✓ 两边读数对不上：80 mmH₂O(784.532Pa) 对 0.90kPa(900Pa) 判不符
  ✓ 单位无法确定：6 格 -> unit_undetermined 并隔离 W-1126
  ✓ 隔离整张维修单：正常测记 D-1 与冲突单 D-5 都随单隔离
  ✓ 其余维修单照常复原：W-1138、W-1147 在场，D-10=250Pa
  ✓ 旧字段保留：复原行仍带 detail 原文（含制表符）
  ✓ 巡修备注原样保留：不 strip，制表符/首尾空格都在
  ✓ 换算可追溯：Pa 值能追到原始读数/单位/系数/原卷 SHA-256
  ✓ 新表回读对账：落盘 CSV 后真实回读，7 项以上检查全部一致
  ✓ 回读对账能抓篡改：改掉 Pa 单元格后 reconciled=False
  ✓ 两份证据相互独立：source_verification 与 readback_reconciliation 分段落盘

验收口径：18/18 通过
全部成立，退出码 0。
```

`python -m scripts.acceptance_check`（模块方式）同样退出码 0。

### 4. 样例卷端到端

```text
$ python3 -I /workspace/pressure_restore.py
复原 3 张维修单、7 条测记；隔离 2 张问题维修单（W-1126、W-1142）。
原卷核验：verified sha256=13db4f568dc2cc194311b262387d613b21171432ee0c084d36914110f4a75640
回读对账：reconciled（7 行，15 项检查）
```

- 复原：W-1131（D-2 `441 Hz`、D-3 含 Tab、D-6 `1.20 kPa`=1200 Pa 双写一致）、
  W-1138（D-4 `78 mmH₂O`=764.9187 Pa ↔ 新表 `765 Pa` 精度容差内一致）、
  W-1147（D-10 `2.5 hPa`=250、D-11 `0.500 kPa`=500、D-12 新表 `60 Pa`）。
- 隔离：W-1126（D-8 `压力读数 6 格` → `unit_undetermined`，D-1 随单）、
  W-1142（D-9 `80 mmH₂O`=784.532 Pa 与新表 `0.90 kPa`=900 Pa 不符 →
  `readings_mismatch`，D-5 随单）。
- 备注逐字断言通过，例：W-1138 =
  `"北侧音管偏低，复测需搭架；备注含\t制表符与首尾空格。 "`（尾随空格保留）。

### 5. 旧卷原始字节核验与损伤阻断

`restoration/input/old_volume.json.sha256` 为
`13db4f568dc2cc194311b262387d613b21171432ee0c084d36914110f4a75640`，
正常运行 `status=verified, digest_match=true`。

对中段翻转一个字节、沿用原 sidecar 的损伤卷：

```text
$ python3 -I .../pressure_restore.py \
    --old restoration/input_corrupt/old_volume.json \
    --new restoration/input/new_table.csv \
    --out-dir restoration/output_corrupt
[阻断] 原卷字节核验未通过：digest_mismatch (sha256=6ef2e86b…, expected=13db4f56…)
exit=2
```

`restoration/output_corrupt/` 只有 `01_source_verification.{json,md}` 与
`blocked_report.json`，没有新表/复原行，符合“只输出阻断证据”。

### 6. 对仓内初始演示数据的兼容性

直接对 `src/domain/fixtures.py::BASE_RECORDS` 运行：4 张单、5 条测记全部复原、0 隔离；
D-4 `压力读数 78 mmH₂O` → `764.9187` Pa（按原小数位口径 765），`detail` 原句保留；
`主音栓调为 441 Hz` 未被误判为压力单位问题。证明旧字段口径与现有种子数据相容。

## 产物复核入口

- 原卷核验：`restoration/output/01_source_verification.md`
- 回读对账：`restoration/output/02_readback_reconciliation.md`
- 总报告：`restoration/output/restoration_report.md`
- 追溯台账：`restoration/output/traceability.csv`（每个 Pa 值可回到 raw reading/unit/factor）

## 未做 / 边界

- 未在本容器运行 Docker 全栈与 PostgreSQL COPY 临时表流程（环境缺依赖）；风压复原是纯应用层
  逻辑，未改动既有数据库路径。需要时可在 `scenario.run`/worker 中直接调用
  `restore_records(payload)` 或 `run_files(...)` 接入。
- 换算系数采用常用约定（mmH₂O=9.80665、mmHg=133.322387415 等）；如档案侧指定地方重力或
  其他 mmHg 定义，只需在 `PRESSURE_FACTORS` 调整系数，追溯链会记录所用系数。
