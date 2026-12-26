"""Exercise Tk bindings in a private embedded window. Never send system keys."""
import tempfile
import tkinter as tk
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, call, patch

from app import App


class ShortcutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.device = stack.enter_context(patch("app.Device"))
        stack.enter_context(patch("app.list_ports.comports", return_value=[]))
        stack.enter_context(patch("app.report.REPORT_DIR", Path(stack.enter_context(tempfile.TemporaryDirectory()))))
        cls.start = stack.enter_context(patch.object(App, "start"))
        cls.sound = stack.enter_context(patch.object(App, "sound"))
        try:
            host = tk.Tk()
        except tk.TclError as exc:
            raise unittest.SkipTest(str(exc))
        host.withdraw()
        stack.callback(host.destroy)
        host.report_callback_exception = Mock()
        # Embedding lets Tk move its internal focus between actual child widgets
        # while the native host stays withdrawn. No deiconify or focus_force.
        container = tk.Frame(host, container=True)
        container.place(x=0, y=0, width=2400, height=1600)
        cls.window = tk.Toplevel(host, use=str(container.winfo_id()))
        stack.callback(cls.window.destroy)
        cls.ui = App(cls.window)
        host.update()
        cls.host = host

    @classmethod
    def tearDownClass(cls):
        for task in cls.host.tk.call("after", "info"):
            cls.window.after_cancel(task)

    def setUp(self):
        self.ui.listener = self.ui.stop_uid = None
        self.ui.busy = self.ui.port_busy = False
        self.ui.set_controls()
        self.start.reset_mock()
        self.sound.reset_mock()
        self.focus(self.window)

    def tearDown(self):
        self.assertFalse(self.host.winfo_ismapped())
        self.host.report_callback_exception.assert_not_called()
        self.device.assert_not_called()

    def focus(self, widget):
        for _ in range(3):
            widget.focus_set()
            self.host.update()
            if self.host.focus_get() is widget:
                break
        self.assertIs(self.host.focus_get(), widget)

    def press(self, key, repeats=1, state=0):
        widget = self.host.focus_get()
        for _ in range(repeats):
            widget.event_generate(f"<KeyPress-{key}>", state=state)
        widget.event_generate(f"<KeyRelease-{key}>", state=state)
        self.host.update()

    def test_five_keys_ignore_auto_repeat_and_rearm_on_release(self):
        for key, action, expected in (("space", self.start, call()), ("Up", self.start, call("clear_fault")),
                                      ("Right", self.sound, call(52000)), ("Left", self.sound, call(-52000)),
                                      ("Down", self.sound, call(0))):
            with self.subTest(key=key):
                self.start.reset_mock()
                self.sound.reset_mock()
                self.press(key, repeats=4)
                self.assertEqual(action.call_args_list, [expected])
                self.press(key)
                self.assertEqual(action.call_args_list, [expected, expected])
                other = self.start if action is self.sound else self.sound
                other.assert_not_called()

    def test_space_preempts_focused_button(self):
        self.focus(self.ui.forward_btn)
        self.press("space")
        self.start.assert_called_once_with()
        self.sound.assert_not_called()

    def test_editing_serial_settings_never_starts_a_test_or_motion(self):
        fields = [w for w in self.ui.port_controls if w.winfo_class() in ("TEntry", "TCombobox")]
        self.assertEqual(len(fields), 3)
        for field in fields:
            with self.subTest(widget=field):
                self.focus(field)
                for key in ("space", "Up", "Right", "Left"):
                    self.press(key)
                self.start.assert_not_called()
                self.sound.assert_not_called()

    def test_busy_and_modified_keys_cannot_initiate_actions(self):
        for flag in ("busy", "port_busy", "stop_uid"):
            with patch.object(self.ui, flag, True):
                for key in ("space", "Up", "Right", "Left"):
                    self.press(key)
        for state in (1, 4, 0x20000):
            for key in ("space", "Up", "Right", "Left"):
                self.press(key, state=state)
        self.start.assert_not_called()
        self.sound.assert_not_called()

    def test_down_stops_listening_while_test_keys_are_blocked(self):
        self.ui.listener = Mock(target=52000)
        self.ui.set_controls()
        self.press("space")
        self.press("Up")
        self.press("Down", repeats=3)
        self.start.assert_not_called()
        self.sound.assert_called_once_with(0)


if __name__ == "__main__":
    unittest.main()
