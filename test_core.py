import struct
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from core import ITEMS, PARAMETERS, REPLY_GAP_S, Device, judge, load_config, run_test, signed_rpm


class ShippingTests(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(Path(__file__).with_name("thresholds.json"))

    def test_bridge_gap_only_waits_for_remaining_time_and_never_replays(self):
        with patch("core.KPCDDriver") as driver, patch("core.time") as clock:
            dev = Device("MOCK", 115200, 0xFE)
            send = driver.return_value.send_and_receive
            send.side_effect = [Mock(payload=b"first"), TimeoutError(), Mock(payload=b"last")]
            clock.monotonic.side_effect = [1, 1.1, 1.101, 1.25, 1.30, 1.31]
            self.assertEqual(dev.request(1), b"first")
            with self.assertRaises(TimeoutError):
                dev.write(1024, b"\x00")
            self.assertEqual(dev.request(1), b"last")
            self.assertEqual(send.call_count, 3)
            clock.sleep.assert_called_once()
            self.assertAlmostEqual(clock.sleep.call_args.args[0], REPLY_GAP_S - 0.001)

    def test_v09_and_whitelist(self):
        device = Device.__new__(Device)
        for model in ("b142_v09", "b142_V09(app)", "B142_v09(app)"):
            device.request = Mock(return_value=f"M:{model}; S: abc; SW: v1.42".encode())
            self.assertEqual(run_test(device, self.cfg, "version"), ("abc", "PASS", f"M: {model}"))
            device.request.assert_called_once_with(1)
            self.assertEqual(run_test(device, {"allowed_versions": ["v1.42"]}, "version")[1], "FAIL")
            self.assertEqual(run_test(device, {"allowed_versions": []}, "version")[1], "未配置")
        for model in ("b142_V07(app)", "b142_V08(app)", "b142_V09(bl)", "b142_v090", "other_v09"):
            device.request = Mock(return_value=f"M:{model}; S: abc".encode())
            self.assertEqual(run_test(device, self.cfg, "version")[1], "FAIL")
            with self.assertRaises(ValueError):
                run_test(device, self.cfg, "default_params")
            self.assertEqual(device.request.call_args_list, [call(1), call(1)])

    def test_v09_reads_active_parameters_only(self):
        device = Device.__new__(Device)
        device.request = Mock(side_effect=[
            b"M:b142_V09(app); S: abc; SW: v1.42",
            b"\0" + struct.pack("<HH", 0x4B50, 0x0300),
            b"\0" + struct.pack("<hh", -12000, 12000),
            b"\0" + struct.pack("<10H", 16500, 65535, 100, 160, 500, 2000, 2000, 850, 650, 400),
        ])
        rows = []
        uid, status, message = run_test(device, self.cfg, "default_params", rows.append)
        self.assertEqual(device.ping_text, "M:b142_V09(app); S: abc; SW: v1.42")
        self.assertEqual((uid, status), ("abc", "PASS"))
        self.assertIn("11/11", message)
        self.assertEqual(rows, [(-12000, 12000, 16500, 100, 160, 500, 2000, 2000, 850, 650, 400)])
        self.assertEqual(device.request.call_args_list, [
            call(1), call(5, b"\x00\x00\x00\x04"),
            call(5, b"\x00\xec\x01\x04"), call(5, b"\x00\x22\x01\x14"),
        ])

    def test_each_nondefault_value_fails_even_if_in_setting_range(self):
        for i, address in enumerate((492, 494, 290, 294, 296, 298, 300, 302, 304, 306, 308)):
            with self.subTest(address=hex(address)):
                data = bytearray(496)
                struct.pack_into("<hh", data, 492, -12000, 12000)
                struct.pack_into("<10H", data, 290, 16500, 5, 100, 160, 500, 2000, 2000, 850, 650, 400)
                value = struct.unpack_from("<h", data, address)[0] - 1
                struct.pack_into("<h", data, address, value)
                device = Mock()
                device.identify.return_value = ("b142_V09(app)", "abc")
                device.read.side_effect = lambda start, size: data[start:start + size]
                rows = []
                _, status, message = run_test(device, self.cfg, "default_params", rows.append)
                self.assertEqual(status, "FAIL")
                self.assertIn("10/11", message)
                self.assertEqual(PARAMETERS[i].address, address)
                self.assertIn(PARAMETERS[i].name, message)
                self.assertEqual(rows[0][i], value)
                device.write.assert_not_called()

    def test_bad_layout_or_short_reply_never_returns_a_verdict(self):
        device = Device.__new__(Device)
        for replies in (
            [b"\0" + struct.pack("<HH", 0x4B50, 0x0200)],
            [b"\0" + struct.pack("<HH", 0x4B50, 0x0300), b"\0" * 5, b"\0" * 20],
            [b"\0" + struct.pack("<HH", 0x4B50, 0x0300), b"\x01" + bytes(4)],
        ):
            device.request = Mock(side_effect=[b"M:b142_V09(app); S: abc", *replies])
            report = Mock()
            with self.assertRaises(ValueError):
                run_test(device, self.cfg, "default_params", report)
            report.assert_not_called()

    def test_v09_current_limits_match_default_check(self):
        device = Mock()
        device.identify.return_value = ("b142_V09(app)", "abc")
        for lo, hi, verdict in ((-12000, 12000, "PASS"), (-3400, 3400, "FAIL"), (-12000, -1, "FAIL")):
            device.read.return_value = struct.pack("<hh", lo, hi)
            self.assertEqual(run_test(device, self.cfg, "current_limits")[1], verdict)
        device.write.assert_not_called()

    def test_no_fixture_test(self):
        self.assertEqual(tuple(ITEMS), ("version", "default_params", "speed_rpm",
                                       "voltage_v", "temperature_c", "current_limits"))
        device = Mock()
        with self.assertRaises(ValueError):
            run_test(device, self.cfg, "stall_protected")
        self.assertEqual(device.mock_calls, [])

    def test_encoder_crosses_zero_both_directions(self):
        for start, end, sign in ((4090, 4, 1), (4, 4090, -1)):
            self.assertAlmostEqual(signed_rpm([(0, start), (.02, end)], 600, 1),
                                   sign * 60 * 10 / (4096 * .02))
        with self.assertRaises(ValueError):
            signed_rpm([(0, 0), (.1, 0)], 600, 1)

    def test_telemetry_wire_offsets_and_scaling(self):
        device = Device.__new__(Device)
        device.request = lambda port, data: (
            b"\0" + struct.pack("<h4xhhHH", -201, 123, -15, 4095, 501)
            if (port, data) == (5, struct.pack("<BHB", 0, 1180, 14)) else b""
        )
        self.assertEqual(device.telemetry(), (-201, 12.3, -1.5, 4095, 501))
        device.request = lambda *_: b"\x01" + bytes(14)
        with self.assertRaises(ValueError):
            device.telemetry()

    def test_thresholds_fail_closed_and_include_boundaries(self):
        self.cfg["limits"]["voltage_v"] = None
        self.assertEqual(judge(self.cfg, {"voltage_v": 12})[0], "未配置")
        self.cfg["limits"]["voltage_v"] = [11, 12]
        self.assertEqual(judge(self.cfg, {"voltage_v": 11.5})[0], "PASS")
        self.assertEqual(judge(self.cfg, {"voltage_v": 12})[0], "FAIL")
        self.assertEqual(judge(self.cfg, {"voltage_v": 12.01})[0], "FAIL")

if __name__ == "__main__":
    unittest.main()

