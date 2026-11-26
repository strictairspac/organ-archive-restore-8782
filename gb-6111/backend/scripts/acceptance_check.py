"""风压兼容复原 · 验收口径自检（只用标准库）。

运行::

    cd gb-6111/backend
    python -m scripts.acceptance_check
    # 或隔离模式 / 任意目录：
    python -I /workspace/gb-6111/backend/scripts/acceptance_check.py

退出码 0 表示下列验收口径全部成立：

1. 旧卷原始字节先做 SHA-256/UTF-8 核验，基准不符即在解析前阻断；
2. 旧字段 detail（风压写在原文里）与新字段 pressure_reading/pressure_unit 都兼容；
3. 巡修备注逐字保留（含制表符、首尾空格）；
4. 风压统一为帕，完整换算精度 + 按原读数精度的帕值 + 精度元数据；
5. 同一测记两种写法并存时按换算后的 Pa 核对（精度容差）；
6. 单位无法确定 / 两边对不上 -> 隔离整张维修单（含正常测记与备注），其余照常复原；
7. 新表落盘后真实回读对账，隔离单不泄漏，Pa 逐行一致且可追溯到原始读数/字节摘要；
8. 原卷核验与回读对账是两份相互独立的证据。
"""
from __future__ import annotations

import sys
import tempfile
import traceback
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from src.domain import pressure_restore as pr  # noqa: E402

CHECKS: list[tuple[str, object]] = []


def check(title):
    def wrapper(fn):
        CHECKS.append((title, fn))
        return fn
    return wrapper


ORGANS = [{"organ_id": "ORG-22", "label": "澄木教学厅管风琴"}]
VISITS = [
    {"visit_id": "W-1138", "organ_id": "ORG-22", "service_day": "2026-11-15",
     "patrol_remark": "北侧音管偏低；备注含\t制表符与首尾空格。 "},
    {"visit_id": "W-1126", "organ_id": "ORG-22", "service_day": "2026-11-02",
     "patrol_remark": "补胶后观察。"},
    {"visit_id": "W-1142", "organ_id": "ORG-22", "service_day": "2026-11-18",
     "patrol_remark": "另核风压。"},
    {"visit_id": "W-1147", "organ_id": "ORG-22", "service_day": "2026-11-20",
     "patrol_remark": "稳压观察。"},
]
OLD = [
    {"reading_id": "D-4", "visit_id": "W-1138", "detail": "压力读数 78 mmH₂O"},
    {"reading_id": "D-1", "visit_id": "W-1126", "detail": "低音风箱补胶，连续试吹"},
    {"reading_id": "D-8", "visit_id": "W-1126", "detail": "压力读数 6 格"},
    {"reading_id": "D-5", "visit_id": "W-1142", "detail": "配重松脱"},
    {"reading_id": "D-9", "visit_id": "W-1142", "detail": "风压 80 mmH₂O"},
    {"reading_id": "D-10", "visit_id": "W-1147", "detail": "余压 2.5 hPa"},
]
NEW = [
    {"reading_id": "D-4", "visit_id": "W-1138",
     "pressure_reading": "765", "pressure_unit": "Pa"},       # 精度内容差，应一致
    {"reading_id": "D-9", "visit_id": "W-1142",
     "pressure_reading": "0.90", "pressure_unit": "kPa"},     # 784.532 vs 900，对不上
]
SOURCE_BYTES = ("旧卷\n" + "压力读数 78 mmH₂O\n").encode("utf-8")
SOURCE_DIGEST = pr.sha256_bytes(SOURCE_BYTES)
RESULT = pr.restore_records(
    organs=ORGANS, visits=VISITS, old_readings=OLD, new_readings=NEW,
    source_bytes=SOURCE_BYTES, source_name="organ-ledger-2026-11.copy",
)
ROWS = {r["reading_id"]: r for r in RESULT["restored_readings"]}
TRACE = {t["reading_id"]: t for t in RESULT["trace"]}
QUAR = {q["visit_id"]: q for q in RESULT["quarantined_orders"]}
ORDERS = {o["visit_id"]: o for o in RESULT["restored_orders"]}


@check("旧卷字节：正确 SHA-256 基准核验为 verified")
def _():
    sv = pr.verify_source_bytes(SOURCE_BYTES, SOURCE_DIGEST)
    assert sv["status"] == "verified" and sv["verified"] is True


@check("旧卷字节：基准不符判 digest_mismatch 且不可信")
def _():
    sv = pr.verify_source_bytes(SOURCE_BYTES, "0" * 64)
    assert sv["status"] == "digest_mismatch" and sv["verified"] is False


@check("先核验后解析：字节不过则阻断，不产出任何复原行/隔离单")
def _():
    blocked = pr.restore_records(old_readings=OLD, source_bytes=SOURCE_BYTES,
                                 expected_sha256="f" * 64)
    assert blocked["blocked"] and blocked["restored_readings"] == []
    assert blocked["quarantined_orders"] == []


@check("兼容旧字段：从 detail 原文解析 78 mmH₂O")
def _():
    ext = pr.parse_pressure_text("压力读数 78 mmH₂O")
    assert ext.status == "ok" and ext.chosen.unit_text == "mmH₂O"
    assert abs(float(ext.chosen.pa_exact) - 764.9187) < 1e-9


@check("非压力原文（441 Hz / 中文数字 / 定性风压）不误判")
def _():
    for text in ["主音栓调为 441 Hz", "更换触点\t四组", "风压正常", ""]:
        assert pr.parse_pressure_text(text).status == "no_pressure", text


@check("统一为帕：kPa/hPa 等系数正确")
def _():
    assert pr.convert_to_pa(1, "kPa") == 1000.0
    assert pr.convert_to_pa(2.5, "hPa") == 250.0
    assert abs(pr.convert_to_pa(760, "mmHg") - 101325.0) < 0.02


@check("保留原有精度：完整值 764.9187，零小数位口径 765，两位有效数字 760")
def _():
    assert ROWS["D-4"]["wind_pressure_pa_exact"] == "764.9187"
    assert ROWS["D-4"]["wind_pressure_pa_preserved"] == 765.0
    assert ROWS["D-4"]["wind_pressure_pa_sigfig"] == 760.0
    p = pr.precision_of("1.20")
    assert (p.decimal_places, p.significant_digits) == (2, 3)


@check("两种写法并存：78 mmH₂O 与 765 Pa 按精度容差核对一致")
def _():
    assert TRACE["D-4"]["dual_write"] is True
    assert TRACE["D-4"]["cross_check"]["matched"] is True


@check("两边读数对不上：80 mmH₂O(784.532Pa) 对 0.90kPa(900Pa) 判不符")
def _():
    assert TRACE["D-9"]["cross_check"]["matched"] is False
    assert "W-1142" in QUAR and "readings_mismatch" in QUAR["W-1142"]["reason_codes"]


@check("单位无法确定：6 格 -> unit_undetermined 并隔离 W-1126")
def _():
    assert "W-1126" in QUAR and "unit_undetermined" in QUAR["W-1126"]["reason_codes"]


@check("隔离整张维修单：正常测记 D-1 与冲突单 D-5 都随单隔离")
def _():
    assert set(QUAR["W-1126"]["reading_ids"]) == {"D-1", "D-8"}
    assert set(QUAR["W-1142"]["reading_ids"]) == {"D-5", "D-9"}
    assert "D-1" not in ROWS and "D-5" not in ROWS


@check("其余维修单照常复原：W-1138、W-1147 在场，D-10=250Pa")
def _():
    assert set(ORDERS) == {"W-1138", "W-1147"}
    assert abs(ROWS["D-10"]["wind_pressure_pa"] - 250.0) < 1e-9


@check("旧字段保留：复原行仍带 detail 原文（含制表符）")
def _():
    assert ROWS["D-4"]["detail"] == "压力读数 78 mmH₂O"


@check("巡修备注原样保留：不 strip，制表符/首尾空格都在")
def _():
    remark = ORDERS["W-1138"]["patrol_remark"]
    assert remark == "北侧音管偏低；备注含\t制表符与首尾空格。 "
    assert remark.endswith(" ") and "\t" in remark


@check("换算可追溯：Pa 值能追到原始读数/单位/系数/原卷 SHA-256")
def _():
    prov = TRACE["D-4"]["provenance"]
    assert prov["raw_reading"] == "78" and prov["raw_unit"] == "mmH₂O"
    assert prov["factor_to_pa"] == "9.80665" and prov["pa_exact"] == "764.9187"
    assert prov["source_sha256"] == SOURCE_DIGEST


@check("新表回读对账：落盘 CSV 后真实回读，7 项以上检查全部一致")
def _():
    with tempfile.TemporaryDirectory() as td:
        csv_path = pr.write_new_table_csv(
            RESULT["restored_readings"], Path(td) / "new_table.csv")
        report = pr.reconcile_readback(csv_path, restoration=RESULT)
        assert report["reconciled"] is True, report["mismatches"]
        assert report["rows_read_back"] == len(RESULT["restored_readings"]) >= 2
        assert len(report["checks"]) >= 7


@check("回读对账能抓篡改：改掉 Pa 单元格后 reconciled=False")
def _():
    with tempfile.TemporaryDirectory() as td:
        p = pr.write_new_table_csv(RESULT["restored_readings"], Path(td) / "t.csv")
        p.write_text(p.read_text(encoding="utf-8").replace("764.9187", "1.0"),
                     encoding="utf-8")
        report = pr.reconcile_readback(p, restoration=RESULT)
        assert report["reconciled"] is False


@check("两份证据相互独立：source_verification 与 readback_reconciliation 分段落盘")
def _():
    with tempfile.TemporaryDirectory() as td:
        paths = pr.write_reports(RESULT, td)
        assert Path(paths["source_verification_json"]).is_file()
        # 先做回读再写报告才会有 02
        rr = pr.reconcile_readback(paths["new_table_csv"], restoration=RESULT)
        pr.write_reports(RESULT, td)
        assert rr["report"] == "readback_reconciliation"
        assert Path(td, "01_source_verification.md").is_file()
        assert Path(td, "02_readback_reconciliation.md").is_file()


def main() -> int:
    passed = 0
    failed = []
    for title, fn in CHECKS:
        try:
            fn()
            print(f"  ✓ {title}")
            passed += 1
        except Exception:  # noqa: BLE001
            print(f"  ✗ {title}")
            traceback.print_exc()
            failed.append(title)
    print(f"\n验收口径：{passed}/{len(CHECKS)} 通过")
    if failed:
        print("未通过：")
        for t in failed:
            print(f"  - {t}")
        return 1
    print("全部成立，退出码 0。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
