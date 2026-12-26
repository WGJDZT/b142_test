"""Exercise real Excel round trips in a private temporary directory."""
from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

import report
from core import ITEMS


PING = "  M:b142_V09(app);S:000123;HW:02;  "
NOW = datetime(2026, 12, 26, 23, 59, 57)
PASSED = dict.fromkeys(ITEMS, "PASS")


class ReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "测试报告"
        target = patch.object(report, "REPORT_DIR", self.folder)
        target.start()
        self.addCleanup(target.stop)

    def read(self, path):
        book = load_workbook(path)
        self.addCleanup(book.close)
        self.assertEqual(len(book.worksheets), 1)
        return book.active

    def test_table_content_and_layout(self):
        results = dict(zip(ITEMS, ("PASS", "FAIL", "ERROR", "未配置", "未执行", "PASS")))
        path = report.save_result(PING, results, NOW, batch=True)
        self.assertEqual(path, self.folder / "B142_2026-12-26.xlsx")
        sheet = self.read(path)
        self.assertEqual(list(sheet.values), [
            ("Ping 原文", *ITEMS.values(), "最后测试时间"),
            (PING, "OK", "NG", "ERROR", "未配置", "未执行", "OK", NOW),
        ])
        self.assertEqual(sheet.freeze_panes, "B2")
        self.assertEqual(sheet.auto_filter.ref, "A1:H2")
        self.assertNotEqual(sheet["B2"].fill, sheet["C2"].fill)

    def test_single_preserves_other_results_and_batch_resets_them(self):
        path = report.save_result(PING, PASSED, NOW, batch=True)
        later = NOW + timedelta(seconds=1)
        report.save_result(PING, {"default_params": "FAIL"}, later, batch=False)
        self.assertEqual(list(self.read(path).values)[1:], [
            (PING, "OK", "NG", "OK", "OK", "OK", "OK", later),
        ])
        last = later + timedelta(seconds=1)
        report.save_result(PING, {"version": "ERROR"}, last, batch=True)
        report.save_result(PING, PASSED, NOW, batch=True)
        self.assertEqual(list(self.read(path).values)[1:], [
            (PING, "ERROR", *("未执行",) * 5, last),
        ])

    def test_literal_ping_key_and_day_rollover(self):
        replies = [PING, PING.strip(), PING.replace("02", "03"), "=1+1"]
        for ping in replies:
            path = report.save_result(ping, PASSED, NOW, batch=True)
        report.save_result("=1+1", {"version": "FAIL"}, NOW, batch=False)
        tomorrow = report.save_result(PING, {"voltage_v": "PASS"}, NOW + timedelta(seconds=3), batch=False)
        self.assertEqual(tomorrow.name, "B142_2026-12-27.xlsx")
        self.assertEqual(set(self.folder.iterdir()), {path, tomorrow})
        today = self.read(path)
        self.assertEqual([cell.value for cell in today["A"][1:]], replies)
        self.assertEqual(today["A5"].data_type, "s")
        self.assertEqual(today["B5"].value, "NG")
        self.assertEqual(today.auto_filter.ref, "A1:H5")
        self.assertEqual(list(self.read(tomorrow).values)[1:], [
            (PING, "未执行", "未执行", "未执行", "OK", "未执行", "未执行", datetime(2026, 12, 27)),
        ])

    def test_locked_destination_and_invalid_input_never_damage_the_file(self):
        path = report.save_result(PING, PASSED, NOW, batch=True)
        before = path.read_bytes()
        with patch("report.os.replace", side_effect=PermissionError("Excel")), self.assertRaises(PermissionError):
            report.save_result(PING, {"version": "FAIL"}, NOW, batch=True)
        for ping, results in [("", PASSED), (PING, {"clear_fault": "PASS"}), (PING, {"version": "?"})]:
            with self.assertRaises(ValueError):
                report.save_result(ping, results, NOW, batch=False)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.folder.iterdir()), [path])

    def test_concurrent_clients_merge_individual_checks(self):
        def write(key):
            return report.save_result(PING, {key: "PASS"}, NOW, batch=False)
        with ThreadPoolExecutor(max_workers=len(ITEMS)) as pool:
            paths = list(pool.map(write, ITEMS))
        self.assertEqual(list(self.read(paths[0]).values)[1:], [(PING, *("OK",) * 6, NOW)])

    def test_checking_an_idle_station_creates_no_directory(self):
        self.assertFalse(report.has_pending())
        self.assertTrue(report.retry_pending())
        self.assertFalse(self.folder.exists())

    def test_source_and_onefile_choose_persistent_paths(self):
        base = self.folder.parent
        script = base / "_MEI0000" / "report.py"
        exe = base / "产线 B142.exe"
        with patch.object(report, "__file__", str(script)), \
                patch.object(report.sys, "executable", str(exe)), \
                patch.object(report.sys, "frozen", False, create=True):
            self.assertEqual(report._report_location(), (script.parent / "测试报告", False))
            report.sys.frozen = True
            self.assertEqual(report._report_location(), (self.folder, False))
            self.assertEqual(list(base.iterdir()), [])
            self.folder.mkdir()
            self.assertEqual(report._report_location(), (self.folder, False))
            self.assertEqual(list(self.folder.iterdir()), [])

    def test_onefile_read_only_falls_back_to_redirected_documents(self):
        base = self.folder.parent
        docs = base / "用户文档"
        fallback = docs / "KPOWER" / "B142" / "测试报告"
        with patch.object(report.sys, "frozen", True, create=True), \
                patch.object(report.sys, "executable", str(base / "B142.exe")), \
                patch.object(report, "_documents_dir", return_value=docs), \
                patch.object(Path, "open", side_effect=PermissionError("read-only")):
            folder, redirected = report._report_location()
        self.assertTrue(redirected)
        self.assertEqual(folder, fallback)
        self.assertEqual(list(base.iterdir()), [])
        with patch.object(report, "REPORT_DIR", folder):
            with patch("report._write_report", side_effect=PermissionError("Excel")):
                self.assertFalse(report.record_result(PING, PASSED, NOW, batch=True))
            self.assertTrue(report.has_pending())
            self.assertTrue(report.retry_pending())
        self.assertEqual(list(fallback.iterdir()), [fallback / "B142_2026-12-26.xlsx"])
        self.assertFalse(self.folder.exists())

    def test_busy_excel_replay_in_same_second_and_next_day(self):
        path = report.save_result(PING, PASSED, NOW, batch=True)
        before = path.read_bytes()
        first = NOW.replace(microsecond=100000)
        last = NOW.replace(microsecond=878123)
        tomorrow = NOW + timedelta(seconds=3)
        with patch("report._write_report", side_effect=PermissionError("Excel")):
            self.assertFalse(report.record_result(PING, {"version": "PASS"}, last, batch=False))
            self.assertFalse(report.record_result(PING, {"version": "FAIL"}, first, batch=True))
            self.assertFalse(report.record_result(PING, {"default_params": "FAIL"}, last, batch=False))
            self.assertTrue(report.has_pending())
            self.assertFalse(report.retry_pending())
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(report.record_result(PING, PASSED, tomorrow, batch=True))
        self.assertTrue(report.retry_pending())
        self.assertFalse(report.has_pending())
        self.assertTrue(report.record_result(PING, {"version": "ERROR"}, first, batch=True))
        self.assertEqual(list(self.read(path).values)[1:], [
            (PING, "OK", "NG", *("未执行",) * 4, last.replace(microsecond=878000)),
        ])
        self.assertEqual(set(self.folder.iterdir()), {path, report.report_path(tomorrow)})
        self.assertEqual(list(self.read(report.report_path(tomorrow)).values)[1:], [(PING, *("OK",) * 6, tomorrow)])

    def test_concurrent_queue_is_flushed_by_a_new_save(self):
        def queue(key):
            return report.record_result(PING, {key: "PASS"}, NOW, batch=False)
        with patch("report._write_report", side_effect=PermissionError("Excel")), \
                ThreadPoolExecutor(max_workers=len(ITEMS)) as pool:
            self.assertEqual(list(pool.map(queue, ITEMS)), [False] * len(ITEMS))
        self.assertTrue(report.has_pending())
        self.assertTrue(report.record_result(PING, {"version": "FAIL"}, NOW, batch=False))
        self.assertFalse(report.has_pending())
        path = report.report_path(NOW)
        self.assertEqual(list(self.folder.iterdir()), [path])
        self.assertEqual(list(self.read(path).values)[1:], [(PING, "NG", *("OK",) * 5, NOW)])

    def test_unwritable_queue_is_reported(self):
        with patch("report.os.replace", side_effect=PermissionError("Read only")), self.assertRaises(PermissionError):
            report.record_result(PING, PASSED, NOW, batch=True)
        self.assertEqual(list(self.folder.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
