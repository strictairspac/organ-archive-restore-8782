# 新表回读对账

- 新表：`/workspace/restoration/output/restored_new_table.csv`
- 新表 SHA-256：`3119d10bd281ad5d3a614c1826112a3ffc0175e1b55c01690f2594dd6479bddc`
- 回读行数：7 / 期望 7
- 结论：**reconciled**（reconciled=True）

| 检查项 | 结果 | 明细 |
|---|---|---|
| 行数一致 | ✅ | `{"readback": 7, "expected": 7}` |
| 主键集合一致 | ✅ | `{"missing": [], "unexpected": []}` |
| D-2 风压为空 | ✅ | `""` |
| D-3 风压为空 | ✅ | `""` |
| D-6 Pa 回读一致 | ✅ | `{"readback": "1200.0", "expected": "1200"}` |
| D-6 换算可追溯 | ✅ | `{"raw_reading": "1.20", "raw_unit": "kPa"}` |
| D-4 Pa 回读一致 | ✅ | `{"readback": "764.9187", "expected": "764.9187"}` |
| D-4 换算可追溯 | ✅ | `{"raw_reading": "78", "raw_unit": "mmH₂O"}` |
| D-10 Pa 回读一致 | ✅ | `{"readback": "250.0", "expected": "250"}` |
| D-10 换算可追溯 | ✅ | `{"raw_reading": "2.5", "raw_unit": "hPa"}` |
| D-11 Pa 回读一致 | ✅ | `{"readback": "500.0", "expected": "500"}` |
| D-11 换算可追溯 | ✅ | `{"raw_reading": "0.500", "raw_unit": "kPa"}` |
| D-12 Pa 回读一致 | ✅ | `{"readback": "60.0", "expected": "60"}` |
| D-12 换算可追溯 | ✅ | `{"raw_reading": "60", "raw_unit": "Pa"}` |
| 隔离单未泄漏进新表 | ✅ | `{"leaked": []}` |
