"""Dedicated serial owner for manual listening. No report or production test calls."""
import struct
import threading
import time

from core import SPEED_TARGET, STATE_REG, TARGET_SPEED_REG, unwrap_step


def stop_drive(dev):
    """An ACK can be lost. Only the idempotent stop may be tried again."""
    problem = "未读到停止状态"
    for _ in range(2):
        try:
            dev.write(STATE_REG, b"\x00")
        except Exception as exc:
            problem = str(exc)
        try:
            state, _ = dev.drive_state()
            if state == 0:
                break
            problem = f"state={state}"
        except Exception as exc:
            problem = str(exc)
    else:
        raise RuntimeError(problem)

    # State zero removes drive but the shaft can still coast. Confirm actual rest.
    started = time.monotonic()
    previous = dev.telemetry()[3]
    stable = 0
    while time.monotonic() - started < 2.5:
        time.sleep(0.08)
        *_, position, pwm = dev.telemetry()
        stable = stable + 1 if not pwm and abs(unwrap_step(previous, position)) <= 2 else 0
        if stable >= 3 and time.monotonic() - started >= 0.5 and dev.drive_state()[0] == 0:
            return
        previous = position
    raise RuntimeError("编码器或 PWM 未确认停稳")


class Listening:
    """One worker owns a port from first motion to verified stop, including reversals."""

    def __init__(self, target, retry_uid=None):
        if target not in (SPEED_TARGET, -SPEED_TARGET, 0) or (not target and not retry_uid):
            raise ValueError("听音指令无效")
        self.target = target
        self.uid = retry_uid
        self.must_stop = bool(retry_uid)
        self.changed = threading.Event()
        self.lock = threading.Lock()

    def request(self, target):
        with self.lock:
            # A stop request is final, even during mode entry or a direction change.
            if self.target and target != self.target and target in (0, SPEED_TARGET, -SPEED_TARGET):
                self.target = target
                self.changed.set()

    def _drive(self, dev, target, notify):
        if dev.drive_state() != (0, 0):
            raise RuntimeError("舵机须停止且无故障才能听音")
        if self.changed.is_set():
            return
        command = struct.pack("<i", target)
        self.must_stop = True
        try:
            dev.write(STATE_REG, b"\x03")
            if self.changed.wait(0.2):
                return
            if dev.drive_state() != (3, 0):
                raise RuntimeError("未进入速度模式或舵机已报故障")
            if self.changed.is_set():
                return
            dev.write(TARGET_SPEED_REG, command)
            first = True
            while not self.changed.is_set():
                state, fault = dev.drive_state()
                if (state, fault) != (3, 0):
                    raise RuntimeError(f"速度模式已退出，状态 {state}，故障 0x{fault:02X}")
                if self.changed.is_set():
                    break
                if dev.read(TARGET_SPEED_REG, 4) != command:
                    raise RuntimeError("速度指令读回不一致")
                if first:
                    notify("正转中  +52000" if target > 0 else "反转中  −52000")
                    first = False
                if self.changed.wait(0.12):
                    break
        finally:
            notify("正在确认停稳…")
            stop_drive(dev)
            self.must_stop = False

    def run(self, device_factory, connection, events, shared=None):
        def notify(text):
            events.put(("listening", text))

        dev = None
        error = ""
        try:
            dev = shared if shared is not None else device_factory(*connection)
            while True:
                with self.lock:
                    target = self.target
                    self.changed.clear()
                if not target and not self.must_stop:
                    break
                model, uid = dev.identify()
                if not uid or (self.uid and self.uid != uid):
                    raise RuntimeError("设备 UID 缺失或已变化")
                self.uid = uid
                dev.check_layout(model)
                if not target:
                    stop_drive(dev)
                    self.must_stop = False
                    break
                self._drive(dev, target, notify)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        finally:
            if dev is not None and shared is None:
                try:
                    dev.close()
                except Exception as exc:
                    error = error or str(exc)
            events.put(("listening_done", error, self.uid if self.must_stop else None))
