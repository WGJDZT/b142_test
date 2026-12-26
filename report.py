"""One local worksheet per day, keyed by the complete Ping reply."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core import ITEMS


def _documents_dir() -> Path:
    if os.name == "nt":
        # Honor Windows folder redirection, including OneDrive and network paths.
        import ctypes
        folder = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, folder) == 0 and folder.value:
            return Path(folder.value)  # CSIDL_PERSONAL
    return Path.home() / "Documents"


def _report_location() -> tuple[Path, bool]:
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parent / "测试报告", False
    # In a one-file build __file__ points to a temporary unpack directory.
    directory = Path(sys.executable).resolve().parent / "测试报告"
    try:
        # os.access() can misreport Windows ACLs. Probe once, without creating
        # a report directory or attempting to modify a workbook open in Excel.
        parent = directory if directory.exists() else directory.parent
        probe = parent / f".b142-{os.urandom(12).hex()}.tmp"
        with probe.open("xb"):
            pass
        probe.unlink()
    except OSError:
        return _documents_dir() / "KPOWER" / "B142" / "测试报告", True
    return directory, False


REPORT_DIR, USING_DOCUMENTS = _report_location()
HEADERS = ("Ping 原文", *ITEMS.values(), "最后测试时间")
LABELS = {"PASS": "OK", "FAIL": "NG", "ERROR": "ERROR", "未配置": "未配置", "未执行": "未执行"}
COLORS = {
    "OK": ("00654D", "E1F7EF"),
    "NG": ("A11532", "FFE2E7"),
    "ERROR": ("A0400C", "FFEBD9"),
    "未配置": ("855807", "FFF2C9"),
    "未执行": ("56647A", "F0F3F8"),
}


def report_path(when: datetime) -> Path:
    return REPORT_DIR / f"B142_{when:%Y-%m-%d}.xlsx"


@contextmanager
def _writer_lock(path):
    # Lock the whole read/modify/replace cycle, even across separate app instances.
    lock = path.with_suffix(".lock")
    auto_delete = getattr(os, "O_TEMPORARY", 0)  # Windows removes it even on process exit.
    deadline = time.monotonic() + 5
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY | auto_delete)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"另一进程正在写入报告，请稍后重试：{path}") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        os.close(fd)
        if not auto_delete:
            lock.unlink(missing_ok=True)


def _style(cell, fg, bg, *, header=False, bold=False, left=False):
    cell.font = Font(name="Microsoft YaHei", size=11 if header else 10,
                     bold=header or bold, color=fg)
    cell.fill = PatternFill("solid", fgColor=bg)
    cell.alignment = Alignment(horizontal="left" if left else "center", vertical="center",
                               indent=1 if left else 0, wrap_text=left)


def _new_report():
    book = Workbook()
    sheet = book.active
    sheet.title = "出货检测"
    sheet.sheet_properties.tabColor = "FF7900"
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "B2"
    sheet.append(HEADERS)
    sheet.row_dimensions[1].height = 31
    widths = [64, *(max(16, len(title) * 2 + 7) for title in ITEMS.values()), 26]
    for cell, width in zip(sheet[1], widths):
        sheet.column_dimensions[cell.column_letter].width = width
        _style(cell, "251904", "FF850D", header=True)
    return book


def _update(sheet, row, ping, results, when, batch):
    stamp = sheet.cell(row, len(HEADERS))
    if isinstance(stamp.value, datetime) and stamp.value > when:
        return  # An older delivery must not overwrite a later test.

    identity = sheet.cell(row, 1)
    identity.value = ping
    identity.data_type = "s"  # A Ping beginning with "=" is always literal text.
    identity.number_format = "@"
    stripe = "FFF6EE" if row % 2 == 0 else "FFFFFF"
    _style(identity, "20314A", stripe, left=True)
    lines = sum(1 + len(line) // 57 for line in ping.splitlines())
    sheet.row_dimensions[row].height = min(408, max(26, 17 * lines + 6))
    for col, key in enumerate(ITEMS, 2):
        cell = sheet.cell(row, col)
        if not batch and key not in results and cell.value is not None:
            continue
        label = LABELS[results.get(key, "未执行")]
        cell.value = label
        _style(cell, *COLORS[label], bold=label != "未执行")
    stamp.value = when
    stamp.number_format = "yyyy-mm-dd hh:mm:ss"
    _style(stamp, "20314A", stripe)


def _validate(ping, results):
    if not isinstance(ping, str) or not ping.strip() or len(ping) > 32767:
        raise ValueError("无法保存空白或超长的 Ping 原文")
    if not results or results.keys() - ITEMS.keys() or any(s not in LABELS for s in results.values()):
        raise ValueError("报告缺少结果或包含未知项目、状态")


@contextmanager
def _atomic_file(path):
    file = tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False)
    tmp = Path(file.name)
    try:
        with file:
            yield file
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _write_report(path, records):
    book = load_workbook(path) if path.exists() else _new_report()
    try:
        sheet = book.worksheets[0]
        if tuple(cell.value for cell in sheet[1]) != HEADERS:
            raise ValueError("报告表头与测试项目不符，已保留原文件")
        rows = {cell.value: cell.row for (cell,) in sheet.iter_rows(min_row=2, max_col=1)}
        next_row = sheet.max_row + 1
        # A stable sort also preserves arrival order for identical timestamps.
        for ping, results, iso, batch in sorted(records, key=lambda entry: entry[2]):
            when = datetime.fromisoformat(iso)
            _validate(ping, results)
            if report_path(when) != path or not isinstance(batch, bool):
                raise ValueError("待写记录与报告不匹配")
            if ping not in rows:
                rows[ping] = next_row
                next_row += 1
            # Excel stores milliseconds. Truncate to avoid rounding into the next day.
            when = when.replace(microsecond=when.microsecond // 1000 * 1000)
            _update(sheet, rows[ping], ping, results, when, batch)
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}{sheet.max_row}"
        with _atomic_file(path) as file:
            book.save(file)
    finally:
        book.close()


def _commit(ping, results, when, batch, *, queue_on_error):
    _validate(ping, results)
    path = report_path(when)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".pending")
    with _writer_lock(path):
        records = json.loads(pending.read_text(encoding="utf-8")) if pending.exists() else []
        records.append((ping, results, when.replace(tzinfo=None).isoformat(), batch))
        try:
            _write_report(path, records)
        except (OSError, BadZipFile):
            if not queue_on_error:
                raise
            with _atomic_file(pending) as file:
                file.write(json.dumps(records, ensure_ascii=False).encode("utf-8"))
            return False
        pending.unlink(missing_ok=True)
        return True


def save_result(ping: str, results: dict[str, str], when: datetime, *, batch: bool) -> Path:
    """Write immediately. A locked workbook raises PermissionError."""
    _commit(ping, results, when, batch, queue_on_error=False)
    return report_path(when)


def record_result(ping: str, results: dict[str, str], when: datetime, *, batch: bool) -> bool:
    """Return False only once an unwritable report's results are safely queued."""
    return _commit(ping, results, when, batch, queue_on_error=True)


def has_pending() -> bool:
    return any(REPORT_DIR.glob("B142_*.pending"))


def retry_pending() -> bool:
    """Commit each day's backlog independently, including after a restart or midnight."""
    for pending in REPORT_DIR.glob("B142_*.pending"):
        path = pending.with_suffix(".xlsx")
        try:
            with _writer_lock(path):
                if pending.exists():
                    _write_report(path, json.loads(pending.read_text(encoding="utf-8")))
                    pending.unlink()
        except (OSError, BadZipFile, ValueError, TypeError, KeyError, IndexError):
            continue  # Leave the original queue intact, then try the other days.
    return not has_pending()
