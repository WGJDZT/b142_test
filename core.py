import json
import struct
import time
from pathlib import Path
from typing import NamedTuple

from kpcd_core_library import KPCDDriver, KPCDPacket


VERSION = "b142_v09"
ITEMS = {
    "version": "获取版本号",
    "default_params": "默认参数检测",
    "speed_rpm": "测试转速与电流",
    "voltage_v": "测试电压",
    "temperature_c": "测试温度",
    "current_limits": "读取电流指令限幅",
}
UNITS = {"speed_rpm": "rpm", "current_a": "A", "voltage_v": "V", "temperature_c": "°C"}
COUNTS = 4096
STATE_REG = 1024
TARGET_SPEED_REG = 1092
SPEED_TARGET = 52000
# Allow the USB serial bridge to turn around after each reply on this station.
REPLY_GAP_S = 0.003


class Parameter(NamedTuple):
    address: int
    name: str
    default: int
    physical: str


SPEED_LIMITS = (
    Parameter(0x01EC, "速度环输出下限", -12000, "-3.66 A"),
    Parameter(0x01EE, "速度环输出上限", 12000, "3.66 A"),
)
PROTECTIONS = (
    Parameter(0x0122, "软件过流阈值", 16500, "5.04 A"),
    Parameter(0x0126, "欠压保护阈值", 100, "10 V"),
    Parameter(0x0128, "过压保护阈值", 160, "16 V"),
    Parameter(0x012A, "电压保护延时", 500, "500 ms"),
    Parameter(0x012C, "堵转速度阈值", 2000, "1.83 rpm"),
    Parameter(0x012E, "堵转保护时间", 2000, "2000 ms"),
    Parameter(0x0130, "过温保护阈值", 850, "85 ℃"),
    Parameter(0x0132, "高温预警阈值", 650, "65 ℃"),
    Parameter(0x0134, "堵转 PWM 阈值", 400, "19.53%"),
)
PARAMETERS = SPEED_LIMITS + PROTECTIONS


def version_id(model):
    # V09 reports M:b142_V09(app). Never strip an arbitrary suffix such as (bl).
    return VERSION if model.casefold() in (VERSION, VERSION + "(app)") else model


def read_group(device, params, fmt):
    """Read active registers. Offset-based decoding skips 0x0124 (OCP delay)."""
    start = params[0].address
    data = device.read(start, params[-1].address + 2 - start)
    return tuple(struct.unpack_from(fmt, data, p.address - start)[0] for p in params)


def check_defaults(device, on_parameters=None):
    values = read_group(device, SPEED_LIMITS, "<h") + read_group(device, PROTECTIONS, "<H")
    if on_parameters is not None:
        on_parameters(values)
    errors = [f"{p.name} {value}（应为 {p.default}）"
              for p, value in zip(PARAMETERS, values) if value != p.default]
    total = len(PARAMETERS)
    if not errors:
        return "PASS", f"{total}/{total} 项与默认值一致"
    more = f" 等 {len(errors)} 项不符" if len(errors) > 1 else ""
    return "FAIL", f"{total - len(errors)}/{total} 项一致 · {errors[0]}{more}"


def number(value, lo, hi):
    if type(value) not in (int, float) or not lo <= value <= hi:
        raise ValueError(f"数值 {value!r} 不在 {lo}–{hi} 内")
    return value


def load_config(path, item=None):
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    versions = cfg["allowed_versions"]
    if not isinstance(versions, list) or any(not isinstance(v, str) or not v.strip() for v in versions):
        raise ValueError("allowed_versions 必须为非空版本字符串的数组")
    # Ignore the two retired bounds in older station files.
    if isinstance(cfg.get("limits"), dict):
        for key in ("stall_trip_ms", "stall_peak_a"):
            cfg["limits"].pop(key, None)
    if item in ("version", "default_params"):
        return cfg
    number(cfg["sample_ms"], 5, 500)
    if type(cfg["samples"]) is not int:
        raise ValueError("samples 必须为整数")
    number(cfg["samples"], 3, 500)
    max_rpm = number(cfg["max_encoder_rpm"], 1, 20000)
    if cfg["sample_ms"] * max_rpm >= 30000:
        raise ValueError("采样周期太长：两点间可能转过半圈")
    number(cfg["encoder_turns_per_output_turn"], 0.01, 10000)
    if "current_below_ma" in cfg:
        number(cfg["current_below_ma"], 0, 1e6)
    direction_limits = cfg.get("speed_direction_limits")
    if direction_limits is not None:
        if type(direction_limits["encoder_sign"]) is not int or direction_limits["encoder_sign"] not in (-1, 1):
            raise ValueError("encoder_sign 必须为 1 或 -1")
        number(direction_limits["forward_above_rpm"], 0, 1e6)
        number(direction_limits["reverse_below_rpm"], -1e6, 0)
    if not isinstance(cfg["limits"], dict) or set(cfg["limits"]) != set(UNITS):
        raise ValueError("limits 中的项目与 B142 模板不一致")
    for key, bounds in cfg["limits"].items():
        if bounds is None:
            continue
        if not isinstance(bounds, list) or len(bounds) != 2:
            raise ValueError(f"{key} 需要 [最小值, 最大值] 或 null")
        lo = number(bounds[0], -1e6, 1e6)
        number(bounds[1], lo, 1e6)
    return cfg


class Device:
    def __init__(self, port, baud, address):
        self.address = address
        self.ping_text = ""
        self._next_request = 0.0
        self.driver = KPCDDriver(port, baud, timeout=0.15)
        self.driver.ser.write_timeout = 0.15

    def close(self):
        self.driver.close()

    def check_open(self):
        # Windows checks the OS handle without transmitting or consuming data.
        if not self.driver.ser.is_open:
            raise OSError("串口已关闭")
        return self.driver.ser.in_waiting

    def request(self, port, data=b""):
        delay = self._next_request - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        try:
            return self.driver.send_and_receive(
                KPCDPacket(dst_mac=self.address, dst_port=port, payload=data)
            ).payload
        finally:
            self._next_request = time.monotonic() + REPLY_GAP_S

    def read(self, address, size):
        reply = self.request(5, struct.pack("<BHB", 0, address, size))
        if len(reply) != size + 1 or reply[0] != 0:
            raise ValueError(f"寄存器 0x{address:04x} 回复异常：{reply.hex(' ')}")
        return reply[1:]

    def identify(self):
        raw = self.request(1).decode("ascii")
        fields = dict(part.strip().split(":", 1) for part in raw.split(";")
                      if ":" in part)
        model = fields.get("M", "").strip()
        if not model:
            raise ValueError("设备 Ping 回复中没有 M 字段")
        serial = fields.get("S", "").strip()
        # Keep the original response, including SW and any extra fields. Never
        # associate an interrupted batch with a replacement servo on this port.
        if serial and not getattr(self, "ping_text", ""):
            self.ping_text = raw
        return model, serial

    def check_layout(self, model):
        if version_id(model) != VERSION or self.read(0, 4) != struct.pack("<HH", 0x4B50, 0x0300):
            raise ValueError(f"需要 B142 V09 app 的 0x0300 寄存器布局，当前型号为 {model or '未知'}")

    def scale(self):
        return number(struct.unpack("<f", self.read(164, 4))[0], 1e-8, 1)

    def telemetry(self):
        current, voltage, temperature, encoder, pwm = struct.unpack(
            "<h4xhhHH", self.read(1180, 14))
        if not 0 <= encoder < COUNTS:
            raise ValueError("磁编码器读数超出 12 位范围")
        return current, voltage / 10, temperature / 10, encoder, pwm

    def drive_state(self):
        return tuple(self.read(STATE_REG, 2))

    def write(self, address, data):
        reply = self.request(5, struct.pack("<BH", 0x20, address) + data)
        if reply != b"\x00":
            raise ValueError(f"寄存器 0x{address:04x} 写入回复异常：{reply.hex(' ')}")


def unwrap_step(previous, current):
    return (current - previous + COUNTS // 2) % COUNTS - COUNTS // 2


def signed_rpm(points, max_rpm, ratio):
    delta = 0
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        dt = t1 - t0
        step = unwrap_step(p0, p1)
        if dt <= 0 or dt * max_rpm >= 30 or abs(step) > dt * max_rpm * COUNTS / 60 + 1:
            raise ValueError("采样间隔或编码器变化超出测速范围，无法可靠解卷绕")
        delta += step
    return 60 * delta / (COUNTS * (points[-1][0] - points[0][0]) * ratio)


def samples(device, cfg):
    period = cfg["sample_ms"] / 1000
    for _ in range(cfg["samples"]):
        before = time.monotonic()
        data = device.telemetry()
        after = time.monotonic()
        yield (before + after) / 2, data
        time.sleep(max(0, period - (time.monotonic() - before)))


def sample_both_directions(device, cfg):
    captures = []
    for label, target in (("正转", SPEED_TARGET), ("反转", -SPEED_TARGET)):
        state, fault = device.drive_state()
        if state or fault:
            raise ValueError(f"{label}前舵机须停止且无故障（state={state}，fault=0x{fault:02X}）")
        try:
            device.write(STATE_REG, b"\x03")
            # The firmware clears tgt_speed when it switches control modes.
            time.sleep(0.2)
            if device.drive_state() != (3, 0):
                raise RuntimeError(f"{label}未进入速度模式或舵机已报故障")
            command = struct.pack("<i", target)
            device.write(TARGET_SPEED_REG, command)
            time.sleep(1.0)
            readings = list(samples(device, cfg))
            if device.drive_state() != (3, 0) or device.read(TARGET_SPEED_REG, 4) != command:
                raise RuntimeError(f"{label}期间速度指令被改变或舵机已退出速度模式")
            captures.append((label, target, readings))
        finally:
            try:
                device.write(STATE_REG, b"\x00")
                if device.drive_state()[0] != 0:
                    raise RuntimeError("state 未归零")
            except Exception as exc:
                raise RuntimeError(f"{label}停车未确认，请立即检查舵机并切断驱动电源：{exc}") from exc
        if target > 0:
            time.sleep(0.5)
    return captures


def judge_speed(cfg, captures):
    results = []
    direction_limits = cfg.get("speed_direction_limits")
    for label, target, readings in captures:
        points = [(t, data[3]) for t, data in readings]
        rpm = signed_rpm(points, cfg["max_encoder_rpm"], cfg["encoder_turns_per_output_turn"])
        if direction_limits is None:
            status, detail = judge(cfg, {"speed_rpm": abs(rpm)})
        else:
            signed = rpm * direction_limits["encoder_sign"]
            if target > 0:
                limit = direction_limits["forward_above_rpm"]
                passed, operator = signed > limit, ">"
            else:
                limit = direction_limits["reverse_below_rpm"]
                passed, operator = signed < limit, "<"
            status = "PASS" if passed else "FAIL"
            detail = f"{signed:+.3f} rpm（要求 {operator} {limit:g} rpm，{status}）"
        results.append((rpm, status, f"{label} {detail}，编码器方向 {rpm:+.3f} rpm"))

    forward, reverse = results
    detail = f"{forward[2]} / {reverse[2]}"
    if forward[0] * reverse[0] >= 0:
        return "FAIL", f"{detail} / 未测到方向相反的转动"
    statuses = {forward[1], reverse[1]}
    return ("FAIL" if "FAIL" in statuses else "未配置" if "未配置" in statuses else "PASS"), detail


def judge_current(cfg, captures, scale):
    limit = cfg.get("current_below_ma")
    statuses, details = [], []
    for label, _, readings in captures:
        mean_a = sum(abs(data[0] * scale) for _, data in readings) / len(readings)
        if limit is None:
            status, detail = judge(cfg, {"current_a": mean_a})
        else:
            mean_ma = mean_a * 1000
            status = "PASS" if mean_ma < limit else "FAIL"
            detail = f"{mean_ma:.3f} mA（要求 < {limit:g} mA，{status}）"
        statuses.append(status)
        details.append(f"{label} {detail}")
    status = "FAIL" if "FAIL" in statuses else "未配置" if "未配置" in statuses else "PASS"
    return status, " / ".join(details)


def judge(cfg, readings):
    ok = True
    missing = False
    parts = []
    for key, value in readings.items():
        limits = cfg["limits"][key]
        strict = key in ("voltage_v", "temperature_c")
        bounds = "阈值未设置" if limits is None else f"({limits[0]}, {limits[1]})" if strict else str(limits)
        parts.append(f"{value:.3f} {UNITS[key]}（{bounds}）")
        missing |= limits is None
        if limits is not None:
            ok &= limits[0] < value < limits[1] if strict else limits[0] <= value <= limits[1]
    return ("FAIL" if not ok else "未配置" if missing else "PASS"), " / ".join(parts)


def run_test(device, cfg, item, on_parameters=None, expected_uid=None):
    if item not in ITEMS and item != "clear_fault":
        raise ValueError(f"未知测试项目 {item}")
    model, uid = device.identify()
    if expected_uid and uid != expected_uid:
        raise RuntimeError("测试过程中设备 UID 已改变，请重新测试")
    if item == "version":
        allowed = cfg["allowed_versions"]
        if not allowed:
            return uid, "未配置", f"M: {model}（JSON 的 allowed_versions 为空）"
        status = "PASS" if version_id(model) in {version_id(v) for v in allowed} else "FAIL"
        return uid, status, f"M: {model}"
    device.check_layout(model)
    if item == "clear_fault":
        if device.drive_state()[0] != 0:
            raise RuntimeError("请先停止舵机再清除故障")
        device.write(STATE_REG + 1, b"\x00")
        _, fault = device.drive_state()
        status = "PASS" if fault == 0 else "FAIL"
        detail = f"错误码 0x{fault:02X}"
    elif item == "default_params":
        status, detail = check_defaults(device, on_parameters)
    elif item == "speed_rpm":
        scale = device.scale()
        captures = sample_both_directions(device, cfg)
        speed_status, speed_detail = judge_speed(cfg, captures)
        current_status, current_detail = judge_current(cfg, captures, scale)
        statuses = {speed_status, current_status}
        status = "FAIL" if "FAIL" in statuses else "未配置" if "未配置" in statuses else "PASS"
        detail = f"转速 {speed_status} · {speed_detail}\n电流 {current_status} · {current_detail}"
    elif item == "current_limits":
        limits = read_group(device, SPEED_LIMITS, "<h")
        expected = tuple(p.default for p in SPEED_LIMITS)
        status = "PASS" if limits == expected else "FAIL"
        detail = f"min = {limits[0]}，max = {limits[1]}（要求 {expected[0]} / {expected[1]}）"
    else:
        readings = list(samples(device, cfg))
        col = {"voltage_v": 1, "temperature_c": 2}[item]
        values = [data[col] for _, data in readings]
        status, detail = judge(cfg, {item: sum(values) / len(values)})
    return uid, status, detail



