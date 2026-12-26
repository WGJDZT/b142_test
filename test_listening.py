"""No serial ports. Exercise the actual manual controls with a simulated drive."""
import struct
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from app import App
from core import STATE_REG, TARGET_SPEED_REG


class Motor:
    def __init__(self):
        self.state = self.target = 0
        self.writes = []
        self.closed = False
        self.stop_lost = False
        self.no_ack = False

    def identify(self):
        return "b142_V09(app)", "abc123"

    def check_layout(self, model):
        if model != "b142_V09(app)":
            raise AssertionError()

    def drive_state(self):
        return self.state, 0

    def telemetry(self):
        return 0, 12, 25, 123, 0

    def write(self, addr, value):
        self.writes.append((addr, value))
        if addr == STATE_REG:
            if value == b"\0" and self.stop_lost:
                raise TimeoutError("stop timeout")
            self.state = value[0]
            self.target = 0
            if self.no_ack:
                raise TimeoutError("missing ACK")
        elif addr == TARGET_SPEED_REG and self.state == 3:
            self.target = struct.unpack("<i", value)[0]
        else:
            raise AssertionError("unexpected write")

    def read(self, addr, size):
        if (addr, size) != (TARGET_SPEED_REG, 4):
            raise AssertionError("unexpected read")
        return struct.pack("<i", self.target)

    def close(self):
        self.closed = True


class ListeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as exc:
            raise unittest.SkipTest(str(exc))
        cls.root.withdraw()
        cls.pending = patch("app.report.has_pending", return_value=False)
        cls.pending.start()
        with patch("app.list_ports.comports", return_value=[]):
            cls.ui = App(cls.root)
        cls.ui.port.set("MOCK")

    @classmethod
    def tearDownClass(cls):
        for task in cls.root.tk.call("after", "info"):
            cls.root.after_cancel(task)
        cls.root.destroy()
        cls.pending.stop()

    def setUp(self):
        self.motor = Motor()
        self.factory = patch("app.Device", return_value=self.motor)
        self.factory.start()
        self.writer = patch("app.report.record_result")
        self.save = self.writer.start()

    def wait(self, predicate):
        end = time.monotonic() + 4
        while not predicate() and time.monotonic() < end:
            self.root.update()
            time.sleep(0.005)
        self.assertTrue(predicate(), self.ui.notice.get())

    def tearDown(self):
        self.motor.stop_lost = False
        if self.ui.listener:
            self.ui.sound(0)
            self.wait(lambda: self.ui.listener is None)
        self.writer.stop()
        self.factory.stop()
        self.save.assert_not_called()

    def test_forward_reverse_stop(self):
        self.ui.forward_btn.invoke()
        self.wait(lambda: self.motor.target == 52000)
        self.assertTrue(self.ui.stop_btn.instate(["!disabled"]))
        self.ui.start()
        self.assertFalse(self.ui.busy)
        self.ui.reverse_btn.invoke()
        self.wait(lambda: self.motor.target == -52000)
        self.ui.stop_btn.invoke()
        self.wait(lambda: self.ui.listener is None)
        self.assertEqual(self.motor.writes, [
            (1024, b"\x03"), (1092, struct.pack("<i", 52000)), (1024, b"\x00"),
            (1024, b"\x03"), (1092, struct.pack("<i", -52000)), (1024, b"\x00")])
        self.assertTrue(self.motor.closed)
        self.assertEqual(self.ui.sound_status.get(), "已停止")

    def test_manual_controls_borrow_the_persistent_handle(self):
        with patch.object(self.motor, "check_open", create=True):
            try:
                self.ui.connect_btn.invoke()
                self.wait(lambda: not self.ui.port_busy)
                self.assertIs(self.ui.connected_device, self.motor)
                self.ui.forward_btn.invoke()
                self.wait(lambda: self.motor.target == 52000)
                self.assertTrue(self.ui.connect_btn.instate(["disabled"]))
                self.ui.toggle_connection()
                self.assertFalse(self.motor.closed)
                self.ui.stop_btn.invoke()
                self.wait(lambda: self.ui.listener is None)
                self.assertFalse(self.motor.closed)
                self.assertIs(self.ui.connected_device, self.motor)
            finally:
                if self.ui.connected_device and not self.ui.listener:
                    self.ui.toggle_connection()
            self.assertTrue(self.motor.closed)

    def test_cancel_before_target(self):
        self.ui.reverse_btn.invoke()
        self.ui.stop_btn.invoke()
        self.wait(lambda: self.ui.listener is None)
        self.assertFalse(any(addr == 1092 for addr, _ in self.motor.writes))
        self.assertEqual(self.motor.state, 0)

    def test_no_replay_of_start_on_lost_ack(self):
        self.motor.no_ack = True
        self.ui.forward_btn.invoke()
        self.wait(lambda: self.ui.listener is None)
        self.assertEqual(self.motor.writes, [(1024, b"\x03"), (1024, b"\x00")])
        self.assertIsNone(self.ui.stop_uid)

    def test_stop_failure_blocks_reversal_and_allows_stop_retry(self):
        self.ui.forward_btn.invoke()
        self.wait(lambda: self.motor.target == 52000)
        self.motor.stop_lost = True
        self.ui.reverse_btn.invoke()
        self.wait(lambda: self.ui.listener is None)
        self.assertEqual(self.ui.stop_uid, "abc123")
        self.assertTrue(self.ui.forward_btn.instate(["disabled"]))
        self.assertTrue(self.ui.reverse_btn.instate(["disabled"]))
        self.assertTrue(self.ui.stop_btn.instate(["!disabled"]))
        self.assertNotIn((1092, struct.pack("<i", -52000)), self.motor.writes)
        self.motor.stop_lost = False
        self.ui.stop_btn.invoke()
        self.wait(lambda: self.ui.listener is None)
        self.assertIsNone(self.ui.stop_uid)
        self.assertEqual(self.motor.state, 0)

    def test_close_waits_for_standstill(self):
        self.ui.reverse_btn.invoke()
        self.wait(lambda: self.motor.target == -52000)
        with patch.object(self.root, "destroy") as destroy:
            self.ui.close()
            destroy.assert_not_called()
            self.wait(lambda: destroy.called)
            self.assertTrue(self.motor.closed)
            self.assertEqual(self.motor.state, 0)


if __name__ == "__main__":
    unittest.main()
