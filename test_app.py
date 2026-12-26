"""Exercise the Tk workflow without opening any serial port."""
import struct
import tempfile
import time
import tkinter as tk
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from openpyxl import load_workbook
import report
from app import App
from core import Device, ITEMS, PARAMETERS


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as exc:
            raise unittest.SkipTest(str(exc))
        cls.root.withdraw()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.storage = patch.object(report, "REPORT_DIR", Path(cls.tmp.name))
        cls.storage.start()
        with patch("app.list_ports.comports", return_value=[]):
            cls.ui = App(cls.root)
        cls.ui.port.set("MOCK")

    @classmethod
    def tearDownClass(cls):
        for task in cls.root.tk.call("after", "info"):
            cls.root.after_cancel(task)
        cls.root.destroy()
        cls.storage.stop()
        cls.tmp.cleanup()

    def setUp(self):
        self.ui.clear()
        self.dev = Device.__new__(Device)
        self.dev.driver = Mock()
        self.dev.ping_text = "M:b142_V09(app); S: unit01; SW: v1.42"
        self.dev.identify = Mock(return_value=("b142_V09(app)", "unit01"))
        self.dev.read = Mock(side_effect=self.read)
        self.dev.write = Mock()
        self.overcurrent = [16500]

    def read(self, address, size):
        if (address, size) == (0x0122, 20):
            value = self.overcurrent.pop(0)
            if isinstance(value, Exception):
                raise value
            return struct.pack("<10H", value, 5, 100, 160, 500, 2000, 2000, 850, 650, 400)
        return {
            (0, 4): struct.pack("<HH", 0x4B50, 0x0300),
            (0x01EC, 4): struct.pack("<hh", -12000, 12000),
            (164, 4): struct.pack("<f", 0.000305),
        }[address, size]

    def execute(self, item=None):
        with patch("app.Device", return_value=self.dev):
            self.ui.start(item)
            deadline = time.monotonic() + 5
            while self.ui.busy and time.monotonic() < deadline:
                self.root.update()
                time.sleep(0.005)
            self.assertFalse(self.ui.busy)
        self.dev.driver.close.assert_called_once()
        return {key: label.cget("text") for key, (label, _) in self.ui.rows.items()}

    def values(self, address):
        return self.ui.parameter_table.item(str(address), "values")

    def wait_port(self):
        deadline = time.monotonic() + 5
        while (self.ui.port_busy or self.ui.busy) and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.005)
        self.assertFalse(self.ui.port_busy or self.ui.busy)

    def test_explicit_link_uses_one_handle_and_fresh_ping_after_motor_change(self):
        ui, dev = self.ui, self.dev
        dev.check_open = Mock()
        pings = ["M:b142_V09(app); S: " + x + "; SW: v1.42" for x in ("init", "one", "two")]
        def identify():
            self.assertFalse(dev.ping_text)
            dev.ping_text = pings.pop(0)
            return "b142_V09(app)", dev.ping_text.split("; S: ")[1].split(";")[0]
        dev.ping_text = ""
        dev.identify.side_effect = identify
        with patch("app.Device", return_value=dev) as factory, \
                patch("app.report.record_result", return_value=True) as save:
            try:
                ui.connect_btn.invoke()
                self.wait_port()
                self.assertEqual(ui.connect_btn.cget("text"), "断开")
                self.assertTrue(all(c.instate(["disabled"]) for c in ui.port_controls))
                ui.check_port_btn.invoke()
                self.assertIn("本上位机", ui.notice.get())
                save.assert_not_called()
                for unit in ("one", "two"):
                    ui.start("version")
                    self.wait_port()
                    self.assertIn("; S: " + unit + ";", save.call_args.args[0])
                    dev.driver.close.assert_not_called()
                factory.assert_called_once()
            finally:
                if ui.connected_device:
                    ui.connect_btn.invoke()
            self.assertEqual(ui.connect_btn.cget("text"), "连接")
            self.assertTrue(all(c.instate(["!disabled"]) for c in ui.port_controls))
            dev.driver.close.assert_called_once()

    def test_port_probe_and_failed_open_do_not_create_report(self):
        with patch("app.check_available", return_value="COM7 空闲，可连接。"), \
                patch("app.Device", side_effect=PermissionError()) as factory, \
                patch("app.report.record_result") as save:
            self.ui.check_port_btn.invoke()
            self.wait_port()
            self.assertEqual(self.ui.link_badge.cget("text"), "空闲")
            factory.assert_not_called()
            self.ui.connect_btn.invoke()
            self.wait_port()
            self.assertIsNone(self.ui.connected_device)
            self.assertIn("占用", self.ui.notice.get())
            self.assertEqual(self.ui.connect_btn.cget("text"), "连接")
            save.assert_not_called()

    def test_read_only_and_reset(self):
        states = self.execute("default_params")
        self.assertEqual(states["default_params"], "PASS")
        self.assertEqual(len(self.ui.parameter_table.get_children()), 11)
        for p in PARAMETERS:
            self.assertEqual(self.values(p.address)[4:], (str(p.default), "—", "PASS"))
        self.dev.write.assert_not_called()
        self.ui.clear()
        self.assertEqual(self.values(0x0122)[4:], ("—", "—", "未测试"))

    def test_report_receives_only_finished_items(self):
        with patch("app.report.record_result", return_value=True) as save:
            self.execute("default_params")
            save.assert_called_once()
            self.assertEqual(save.call_args.args[:2], (self.dev.ping_text, {"default_params": "PASS"}))
            self.assertFalse(save.call_args.kwargs["batch"])

    def test_missing_ping_never_writes(self):
        self.dev.ping_text = ""
        self.dev.identify.side_effect = TimeoutError()
        with patch("app.report.record_result") as save:
            self.execute("version")
            save.assert_not_called()

    def test_clear_fault_does_not_write_report(self):
        self.dev.drive_state = Mock(return_value=(0, 0))
        with patch("app.report.record_result") as save:
            self.execute("clear_fault")
            save.assert_not_called()

    def test_failed_recheck_stops_before_motion(self):
        self.overcurrent = [13000, 14000]
        states = self.execute()
        self.assertEqual(states["default_params"], "FAIL")
        self.assertEqual(self.values(0x0122)[4:], ("13000", "14000", "FAIL"))
        self.assertEqual(self.values(0x0126)[4:], ("100", "100", "PASS"))
        self.assertEqual(states["speed_rpm"], "未执行")
        self.dev.write.assert_not_called()

    def test_error_during_recheck_does_not_show_pass(self):
        self.overcurrent = [13000, TimeoutError("no response")]
        states = self.execute()
        self.assertEqual(states["default_params"], "ERROR")
        self.assertEqual(self.values(0x0122)[4:], ("13000", "—", "ERROR"))
        self.assertEqual(states["speed_rpm"], "未执行")
        self.dev.write.assert_not_called()

    def test_wrong_version_stops_before_register_access(self):
        self.dev.identify.return_value = ("b142_V08(app)", "unit01")
        states = self.execute()
        self.assertEqual(states["version"], "FAIL")
        self.assertEqual(states["default_params"], "未执行")
        self.dev.read.assert_not_called()
        self.dev.write.assert_not_called()

    def test_changed_device_stops_before_motion(self):
        self.dev.identify.side_effect = [("b142_V09(app)", uid) for uid in ("a", "a", "b")]
        states = self.execute()
        self.assertEqual(states["speed_rpm"], "ERROR")
        self.dev.write.assert_not_called()

    def test_batch_recovers_on_recheck(self):
        self.overcurrent = [13000, 16500]
        def readings(step):
            return [(i * .02, (100, 12.0, 25.0, 1024 + step * i, 0)) for i in range(3)]
        captures = [("正转", 52000, readings(-82)), ("反转", -52000, readings(82))]
        with patch("core.sample_both_directions", return_value=captures) as motion, \
                patch("core.samples", return_value=readings(0)):
            states = self.execute()
        self.assertEqual(states, {key: "PASS" for key in ITEMS})
        with report.report_path(datetime.now()).open("rb") as f:
            book = load_workbook(f)
            self.assertEqual(tuple(book.active.values)[1][:-1], (self.dev.ping_text, *["OK"] * 6))
            book.close()
        self.assertEqual(self.values(0x0122)[4:], ("13000", "16500", "PASS"))
        motion.assert_called_once()
        self.dev.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
