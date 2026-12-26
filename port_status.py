"""Non-transmitting serial port availability probe for Windows workstations."""
import ctypes
import os
import re
from ctypes import wintypes

import serial


def describe_open_error(port, exc):
    code = getattr(exc, "winerror", None)
    text = str(exc)
    if code in (5, 32, 33) or isinstance(exc, PermissionError) or "PermissionError" in text:
        return f"{port} 被其他程序占用或访问受限，请关闭其他串口工具后重试。"
    if code in (2, 3, 1167) or "FileNotFoundError" in text:
        return f"未找到 {port}，请检查 USB 连接并刷新串口。"
    return f"{port} 无法打开 · {exc}"


def check_available(port):
    if not port:
        return "请先选择串口。"
    try:
        if os.name == "nt":
            if not re.fullmatch(r"COM[1-9][0-9]*", port, re.I):
                return "请选择有效的 COM 串口。"
            # Use the same exclusive access as a real connection, without
            # changing the serial settings or sending a Ping or drive command.
            api = ctypes.WinDLL("kernel32", use_last_error=True)
            create = api.CreateFileW
            create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                               wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
            create.restype = wintypes.HANDLE
            close = api.CloseHandle
            close.argtypes = (wintypes.HANDLE,)
            close.restype = wintypes.BOOL
            handle = create("\\\\.\\" + port, 0xC0000000, 0, None, 3, 0, None)
            if handle == wintypes.HANDLE(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            if not close(handle):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            with serial.Serial(port, timeout=0, exclusive=True):
                pass
    except OSError as exc:
        return describe_open_error(port, exc)
    return f"{port} 空闲，可连接。"
