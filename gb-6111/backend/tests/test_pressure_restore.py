"""风压兼容复原的验收测试（标准库 unittest，亦可被 pytest 收集）。

运行（无需第三方依赖）::

    python -I gb-6111/backend/tests/test_pressure_restore.py
    # 或在 gb-6111/backend 下： python -m unittest tests.test_pressure_restore -v
"""
from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from src.domain import pressure_restore as pr  # noqa: E402


def volume_records():
    organs = [
        {"organ_id": "ORG-17", "label": "橡山礼堂管风琴"},
        {"organ_id": "ORG-22", "label": "澄木教学厅管风琴"},
        {"organ_id": "ORG-31", "label": "青松排练厅管风琴"},
    ]
    visits = [
        {"visit_id": "W-1126", "organ_id": "ORG-17", "service_day": "2026-11-02",
         "patrol_remark": "低音风箱补胶后观察；防潮管常开。"},
        {"visit_id": "W-1131", "organ_id": "ORG-17", "service_day": "2026-11-10",
         "patrol_remark": "巡修：触点四组已换，后场漏风待复查。"},
        {"visit_id": "W-1138", "organ_id": "ORG-22", "service_day": "2026-11-15",
         "patrol_remark": "北侧音管偏低；备注含\t制表符与首尾空格。 "},
        {"visit_id": "W-1142", "organ_id": "ORG-31", "service_day": "2026-11-18",
         "patrol_remark": "三号配重松脱，另核风压。"},
        {"visit_id": "W-1147", "organ_id": "ORG-22", "service_day": "2026-11-20",
         "patrol_remark": "新厅首次巡修，稳压观察。"},
    ]
    old_readings = [
        {"reading_id": "D-1", "visit_id": "W-1126", "detail": "低音风箱补胶\n连续试吹十分钟"},
        {"reading_id": "D-8", "visit_id": "W-1126", "detail": "压力读数 6 格，指针迟滞"},
        {"reading_id": "D-2", "visit_id": "W-1131", "detail": "主音栓调为 441 Hz"},
        {"reading_id": "D-3", "visit_id": "W-1131", "detail": "更换演奏台触点\t四组"},
        {"reading_id": "D-6", "visit_id": "W-1131", "detail": "主管静压 1.20 kPa，稳定"},
        {"reading_id": "D-4", "visit_id": "W-1138", "detail": "压力读数 78 mmH₂O"},
        {"reading_id": "D-5", "visit_id": "W-1142", "detail": "三号配重松脱"},
        {"reading_id": "D-9", "visit_id": "W-1142", "detail": "风压 80 mmH₂O"},
        {"reading_id": "D-10", "visit_id": "W-1147", "detail": "风箱余压 2.5 hPa"},
        {"reading_id": "D-11", "visit_id": "W-1147", "detail": "复检风压 0.500 kPa"},
    ]
    new_readings = [
        {"reading_id": "D-4", "visit_id": "W-1138", "pressure_reading": "765",
         "pressure_unit": "Pa", "inspector": "yangfan"},
        {"reading_id": "D-6", "visit_id": "W-1131", "pressure_reading": "1200",
         "pressure_unit": "Pa"},
        {"reading_id": "D-9", "visit_id": "W-1142", "pressure_reading": "0.90",
         "pressure_unit": "kPa"},
        {"reading_id": "D-12", "visit_id": "W-1147", "pressure_reading": "60",
         "pressure_unit": "Pa"},
    ]
    return organs, visits, old_readings, new_readings


class UnitConversionTests(unittest.TestCase):
    def test_seeded_fixture_78_mmh2o(self):
        # fixtures.py 里种下的 D-4 原句
        value = pr.convert_to_pa("78", "mmH₂O")
        self.assertAlmostEqual(value, 764.9187, places=6)
        exact = pr.convert_to_pa_exact("78", "mmH₂O")
        self.assertEqual(pr.dec_str(exact), "764.9187")

    def test_factor_table(self):
        self.assertAlmostEqual(pr.convert_to_pa(1, "Pa"), 1.0)
        self.assertAlmostEqual(pr.convert_to_pa(1, "hPa"), 100.0)
        self.assertAlmostEqual(pr.convert_to_pa(1, "kPa"), 1000.0)
        self.assertAlmostEqual(pr.convert_to_pa(1, "MPa"), 1_000_000.0)
        self.assertAlmostEqual(pr.convert_to_pa(1, "bar"), 100_000.0)
        self.assertAlmostEqual(pr.convert_to_pa(1, "mbar"), 100.0)
        self.assertAlmostEqual(pr.convert_to_pa(1, "atm"), 101325.0)
        self.assertAlmostEqual(pr.convert_to_pa(1, "psi"), 6894.757293168, places=6)
        # 760 mmHg 约等于一个标准大气压
        self.assertAlmostEqual(pr.convert_to_pa(760, "mmHg"), 101325.0, delta=0.02)

    def test_chinese_unit_aliases(self):
        self.assertEqual(pr.normalize_unit_name("毫米水柱"), "mmh2o")
        self.assertEqual(pr.normalize_unit_name("千帕"), "kpa")
        self.assertEqual(pr.normalize_unit_name("帕"), "pa")
        self.assertAlmostEqual(pr.convert_to_pa(1, "毫米水柱"), 9.80665, places=5)

    def test_unknown_unit_raises(self):
        self.assertIsNone(pr.normalize_unit_name("格"))
        with self.assertRaises(pr.UnknownUnitError):
            pr.convert_to_pa("6", "格")

    def test_precision_metadata(self):
        p78 = pr.precision_of("78")
        self.assertEqual((p78.decimal_places, p78.significant_digits), (0, 2))
        p120 = pr.precision_of("1.20")
        self.assertEqual((p120.decimal_places, p120.significant_digits), (2, 3))
        p090 = pr.precision_of("0.90")
        self.assertEqual((p090.decimal_places, p090.significant_digits), (2, 2))

    def test_precision_preserved_values(self):
        # 78（零小数位）-> 764.9187 保留同精度为整数 765；有效数字口径为 760
        self.assertEqual(pr.convert_to_pa_preserving_precision("78", "mmH₂O"), 765.0)
        self.assertEqual(pr.convert_to_pa_significant("78", "mmH₂O"), 760.0)
        # 1.20 kPa 有两位小数，保留两位 -> 1200.00
        self.assertEqual(pr.convert_to_pa_preserving_precision("1.20", "kPa"), 1200.00)


class TextParsingTests(unittest.TestCase):
    def test_parse_legacy_pressure_text_keeps_raw_literal(self):
        ext = pr.parse_pressure_text("压力读数 78 mmH₂O")
        self.assertEqual(ext.status, "ok")
        self.assertEqual(ext.chosen.value_text, "78")
        self.assertEqual(ext.chosen.unit_text, "mmH₂O")  # 原字形，不被归一化替换
        self.assertEqual(ext.chosen.unit_key, "mmh2o")
        self.assertAlmostEqual(float(ext.chosen.pa_exact), 764.9187, places=4)

    def test_non_pressure_readings_pass_through(self):
        for text in ["主音栓调为 441 Hz", "更换演奏台触点\t四组",
                     "低音风箱补胶\n连续试吹十分钟", "三号配重松脱",
                     "风压正常，无需处理", ""]:
            self.assertEqual(pr.parse_pressure_text(text).status, "no_pressure", text)

    def test_unknown_unit_is_hard_issue(self):
        ext = pr.parse_pressure_text("压力读数 6 格")
        self.assertEqual(ext.status, "unit_undetermined")
        self.assertEqual(ext.code, "not_pressure_unit")
        ext2 = pr.parse_pressure_text("主管风压约 85，待表具")
        self.assertEqual(ext2.status, "unit_undetermined")

    def test_chinese_numeral_pressure(self):
        ext = pr.parse_pressure_text("风压七十八毫米水柱")
        self.assertEqual(ext.status, "ok")
        self.assertAlmostEqual(float(ext.chosen.pa_exact), 764.9187, places=4)


class ByteVerificationTests(unittest.TestCase):
    def test_verify_digest_ok(self):
        data = "旧卷字节\n压力读数 78 mmH₂O\n".encode("utf-8")
        sv = pr.verify_source_bytes(data, pr.sha256_bytes(data))
        self.assertEqual(sv["status"], "verified")
        self.assertTrue(sv["verified"])
        self.assertTrue(sv["utf8_decodable"])

    def test_tampered_bytes_fail(self):
        data = b"organ-ledger,2026-11\nD-4,78 mmH2O\n"
        sv = pr.verify_source_bytes(data, "0" * 64)
        self.assertEqual(sv["status"], "digest_mismatch")
        self.assertFalse(sv["verified"])
        self.assertFalse(sv["digest_match"])

    def test_invalid_utf8_marked(self):
        sv = pr.verify_source_bytes(b"\xff\xfe\x00bad", pr.sha256_bytes(b"\xff\xfe\x00bad"))
        self.assertFalse(sv["verified"])
        self.assertFalse(sv["utf8_decodable"])
        self.assertTrue(sv["contains_nul"])

    def test_path_sidecar_discovery(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "old.copy"
            p.write_bytes(b"abc")
            (Path(td) / "old.copy.sha256").write_text(pr.sha256_bytes(b"abc") + "  old.copy\n")
            sv = pr.verify_source_bytes(p)
            self.assertEqual(sv["status"], "verified")
            self.assertEqual(sv["sidecar_sha256"], pr.sha256_bytes(b"abc"))


class RestorationFlowTests(unittest.TestCase):
    def setUp(self):
        self.organs, self.visits, self.old, self.new = volume_records()
        self.result = pr.restore_records(
            organs=self.organs, visits=self.visits,
            old_readings=self.old, new_readings=self.new,
            source_bytes=b"source-bytes", source_name="organ-ledger-2026-11.copy",
        )

    def test_counts_and_scope(self):
        c = self.result["counts"]
        self.assertEqual((c["orders_total"], c["orders_restored"], c["orders_quarantined"]),
                         (5, 3, 2))
        self.assertEqual(c["readings_restored"], 7)
        self.assertEqual(c["readings_in_quarantine"], 4)
        self.assertEqual(self.result["quarantined_order_ids"], ["W-1126", "W-1142"])
        restored_ids = {o["visit_id"] for o in self.result["restored_orders"]}
        self.assertEqual(restored_ids, {"W-1131", "W-1138", "W-1147"})

    def test_whole_order_quarantine_includes_good_reading(self):
        q1126 = next(q for q in self.result["quarantined_orders"] if q["visit_id"] == "W-1126")
        self.assertEqual(set(q1126["reading_ids"]), {"D-1", "D-8"})  # D-1 正常也随单隔离
        self.assertIn("unit_undetermined", q1126["reason_codes"])
        q1142 = next(q for q in self.result["quarantined_orders"] if q["visit_id"] == "W-1142")
        self.assertEqual(set(q1142["reading_ids"]), {"D-5", "D-9"})
        self.assertIn("readings_mismatch", q1142["reason_codes"])

    def test_other_orders_restored_normally(self):
        rows = {r["reading_id"]: r for r in self.result["restored_readings"]}
        self.assertIn("D-2", rows)
        self.assertAlmostEqual(rows["D-4"]["wind_pressure_pa"], 764.9187, places=4)
        self.assertAlmostEqual(rows["D-6"]["wind_pressure_pa"], 1200.0)
        self.assertAlmostEqual(rows["D-10"]["wind_pressure_pa"], 250.0)
        self.assertAlmostEqual(rows["D-11"]["wind_pressure_pa"], 500.0)
        self.assertAlmostEqual(rows["D-12"]["wind_pressure_pa"], 60.0)

    def test_legacy_detail_field_is_kept(self):
        rows = {r["reading_id"]: r for r in self.result["restored_readings"]}
        self.assertEqual(rows["D-4"]["detail"], "压力读数 78 mmH₂O")
        self.assertEqual(rows["D-2"]["detail"], "主音栓调为 441 Hz")
        self.assertIn("\t", rows["D-3"]["detail"])

    def test_patrol_remarks_verbatim(self):
        orders = {o["visit_id"]: o for o in self.result["restored_orders"]}
        self.assertEqual(orders["W-1138"]["patrol_remark"],
                         "北侧音管偏低；备注含\t制表符与首尾空格。 ")  # 尾部空格仍在
        q = next(q for q in self.result["quarantined_orders"] if q["visit_id"] == "W-1126")
        self.assertEqual(q["patrol_remark"], "低音风箱补胶后观察；防潮管常开。")

    def test_dual_write_cross_check(self):
        trace = {t["reading_id"]: t for t in self.result["trace"]}
        self.assertTrue(trace["D-4"]["dual_write"])
        self.assertTrue(trace["D-4"]["cross_check"]["matched"])  # 765 Pa 在原精度容差内
        self.assertTrue(trace["D-6"]["cross_check"]["matched"])
        self.assertFalse(trace["D-9"]["cross_check"]["matched"])

    def test_traceability_to_raw_reading_and_digest(self):
        d4 = next(t for t in self.result["trace"] if t["reading_id"] == "D-4")
        p = d4["provenance"]
        self.assertEqual(p["raw_reading"], "78")
        self.assertEqual(p["raw_unit"], "mmH₂O")
        self.assertEqual(p["factor_to_pa"], "9.80665")
        self.assertEqual(p["pa_exact"], "764.9187")
        self.assertEqual(p["source_sha256"], pr.sha256_bytes(b"source-bytes"))
        self.assertIn("压力读数 78 mmH₂O", d4["source"]["text"])

    def test_blocked_source_verification_short_circuits(self):
        blocked = pr.restore_records(
            old_readings=self.old, visits=self.visits,
            source_bytes=b"different", expected_sha256="f" * 64,
        )
        self.assertTrue(blocked["blocked"])
        self.assertEqual(blocked["status"], "source_verification_failed")
        self.assertEqual(blocked["restored_readings"], [])
        self.assertEqual(blocked["quarantined_orders"], [])

    def test_same_record_two_formats(self):
        rec = {"reading_id": "DX", "visit_id": "VX",
               "detail": "风压 1.0 kPa", "pressure_reading": "1000", "pressure_unit": "Pa"}
        out = pr.restore_records(old_readings=[rec], visits=[{"visit_id": "VX"}])
        row = out["restored_readings"][0]
        self.assertAlmostEqual(row["wind_pressure_pa"], 1000.0)
        self.assertTrue(out["trace"][0]["dual_write"])
        self.assertTrue(out["trace"][0]["cross_check"]["matched"])

    def test_new_unknown_unit_quarantines_order(self):
        rec = {"reading_id": "DY", "visit_id": "VY",
               "pressure_reading": "3", "pressure_unit": "档"}
        out = pr.restore_records(new_readings=[rec], visits=[{"visit_id": "VY"}])
        self.assertEqual(out["quarantined_order_ids"], ["VY"])

    def test_combined_pressure_text_field_alias(self):
        rec = {"reading_id": "K", "visit_id": "VK", "风压": "风压 3 kPa"}
        out = pr.restore_records(old_readings=[rec], visits=[{"visit_id": "VK"}])
        self.assertAlmostEqual(out["restored_readings"][0]["wind_pressure_pa"], 3000.0)
        self.assertEqual(out["trace"][0]["source"]["field"], "pressure_text")

    def test_remark_pressure_words_not_parsed(self):
        rec = {"reading_id": "L", "visit_id": "VL", "detail": "配重检查",
               "patrol_remark": "曾记 9 格风压，已恢复"}
        out = pr.restore_records(old_readings=[rec], visits=[{"visit_id": "VL"}])
        self.assertEqual(out["quarantined_order_ids"], [])
        reading = out["restored_readings"][0]
        self.assertIsNone(reading["wind_pressure_pa"])
        # 备注里的“9 格风压”不参与判读，且测记级备注逐字保留。
        self.assertEqual(reading["patrol_remark"], "曾记 9 格风压，已恢复")
        self.assertEqual(reading["巡修备注"], "曾记 9 格风压，已恢复")

    def test_mismatch_trace_keeps_both_conversions(self):
        t = {x["reading_id"]: x for x in self.result["trace"]}["D-9"]
        self.assertEqual(t["converted_pa"], "784.532")
        self.assertEqual(t["cross_check"]["pa_b"], "900")
        self.assertFalse(t["cross_check"]["matched"])


class ReadbackReconciliationTests(unittest.TestCase):
    def test_csv_roundtrip_reconciles_and_detects_tamper(self):
        _, visits, old, new = volume_records()
        result = pr.restore_records(visits=visits, old_readings=old, new_readings=new)
        with tempfile.TemporaryDirectory() as td:
            csv_path = pr.write_new_table_csv(result["restored_readings"], Path(td) / "t.csv")
            report = pr.reconcile_readback(csv_path, restoration=result)
            self.assertTrue(report["reconciled"], report["mismatches"])
            self.assertEqual(report["rows_read_back"], 7)

            # 回读对账必须能抓出目标表被改动
            text = csv_path.read_text(encoding="utf-8").replace("764.9187", "9999.0")
            csv_path.write_text(text, encoding="utf-8")
            report2 = pr.reconcile_readback(csv_path, restoration=result)
            self.assertFalse(report2["reconciled"])

    def test_quarantined_ids_must_not_leak(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "t.csv"
            with p.open("w", encoding="utf-8", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(pr.NEW_TABLE_COLUMNS))
                w.writeheader()
                w.writerow({"reading_id": "D-8", "visit_id": "W-1126",
                            "wind_pressure_pa": "", "restoration_status": "restored"})
            fake_restoration = {
                "restored_readings": [],
                "quarantined_orders": [{"reading_ids": ["D-8"]}],
            }
            report = pr.reconcile_readback(p, restoration=fake_restoration)
            self.assertFalse(report["reconciled"])
            self.assertTrue(any(c["check"] == "隔离单未泄漏进新表" and not c["ok"]
                                for c in report["checks"]))


class CliAndBundledExampleTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[3]
    BUNDLED_OLD = ROOT / "restoration" / "input" / "old_volume.json"

    def test_cli_run_files_and_exit_codes(self):
        _, visits, old, new = volume_records()
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            old_p, new_p, out = td / "old.json", td / "new.csv", td / "out"
            old_p.write_text(json.dumps({"visits": visits, "readings": old},
                                        ensure_ascii=False), encoding="utf-8")
            with new_p.open("w", encoding="utf-8", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=["reading_id", "visit_id",
                                                   "pressure_reading", "pressure_unit"],
                                   extrasaction="ignore")
                w.writeheader()
                w.writerows(new)
            code = pr.main(["--old", str(old_p), "--new", str(new_p),
                            "--out-dir", str(out), "--quiet"])
            self.assertEqual(code, 0)
            self.assertTrue((out / "01_source_verification.json").exists())
            self.assertTrue((out / "02_readback_reconciliation.json").exists())
            self.assertTrue((out / "restoration_report.md").exists())

            # 错误基准摘要 -> 阻断，退出码 2
            code2 = pr.main(["--old", str(old_p), "--new", str(new_p),
                             "--out-dir", str(td / "bad"),
                             "--expected-sha256", "0" * 64, "--quiet"])
            self.assertEqual(code2, 2)
            self.assertTrue((td / "bad" / "blocked_report.json").exists())

    @unittest.skipUnless(Path(__file__).resolve().parents[3].joinpath(
        "restoration/input/old_volume.json").exists(), "bundled example missing")
    def test_bundled_worked_example_is_fully_reconciled(self):
        with tempfile.TemporaryDirectory() as td:
            result = pr.run_files(out_dir=td)
            self.assertFalse(result["blocked"])
            self.assertEqual(result["source_verification"]["status"], "verified")
            self.assertTrue(result["readback_reconciliation"]["reconciled"])

    def test_root_shim_importable(self):
        shim = self.ROOT / "pressure_restore.py"
        if not shim.exists():
            self.skipTest("root shim absent")
        import importlib.util
        spec = importlib.util.spec_from_file_location("root_pressure_restore", shim)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertAlmostEqual(mod.convert_to_pa(78, "mmH₂O"), 764.9187, places=4)

    def test_domain_alias_modules_importable(self):
        from src.domain import pressure, wind_pressure, restore as restore_mod
        for mod in (pressure, wind_pressure, restore_mod):
            self.assertTrue(callable(mod.convert_to_pa))
            self.assertTrue(callable(mod.restore))


if __name__ == "__main__":
    unittest.main(verbosity=2)
