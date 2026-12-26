import os
import queue
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from serial.tools import list_ports

from core import ITEMS, PARAMETERS, VERSION, Device, load_config, run_test
from listening import Listening
import report
from port_status import check_available, describe_open_error


INK, ORANGE, RUST, SLATE, SURFACE = "#242628", "#ed6d34", "#ab4110", "#545961", "#f3f3f2"
COLORS = {"PASS": "#007758", "FAIL": "#bf243c", "ERROR": "#ab3612", "测试中": RUST, "复测中": "#975506"}
BADGES = {"PASS": "#dcf7ec", "FAIL": "#ffe3e8", "ERROR": "#ffeadf", "测试中": "#ffeadf", "复测中": "#fff0cf"}


class App:
    def __init__(self, root):
        self.root = root
        root.title("B142 舵机出货测试  ·  快捷键版 1.0.0  ·  KPOWER 伟创动力")
        if getattr(sys, "frozen", False) and os.name == "nt":
            try:
                root.iconbitmap(default=sys.executable)
            except tk.TclError:
                pass
        # Size text, rows and the window together, including on high-DPI displays.
        scale = min(max(1, root.winfo_fpixels("1i") / 96),
                    root.winfo_screenwidth() / 1090, root.winfo_screenheight() / 840)
        self.scale = scale
        def px(value):
            return round(scale * value)

        def font(size, weight="normal"):
            return ("Microsoft YaHei UI", -px(size), weight)

        normal, bold = font(14), font(14, "bold")
        root.minsize(px(920), px(640))
        left = max(0, (root.winfo_screenwidth() - px(1060)) // 2)
        top = max(0, (root.winfo_screenheight() - px(740)) // 3)
        root.geometry(f"{px(1060)}x{px(740)}+{left}+{top}")
        root.configure(background=SURFACE)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=normal, foreground=INK)
        style.configure("Shell.TFrame", background=SURFACE)
        style.configure("Header.TFrame", background="white")
        style.configure("Title.TLabel", background="white", foreground=INK, font=font(23, "bold"))
        style.configure("Subtitle.TLabel", background="white", foreground=SLATE, font=font(12))
        style.configure("Card.TFrame", background="white")
        style.configure("Card.TLabel", background="white", foreground=SLATE, font=font(13))
        style.configure("Detail.TLabel", background="white", foreground="#43484f", font=font(13))
        style.configure("Section.TLabel", background="white", foreground=SLATE, font=font(13, "bold"))
        style.configure("Footer.TLabel", background=SURFACE, foreground=SLATE, font=font(13))
        style.configure("TEntry", padding=px(4), bordercolor="#d9d9d7", lightcolor="white", darkcolor="white")
        style.configure("TCombobox", padding=px(4), bordercolor="#d9d9d7", arrowcolor=RUST,
                        background="#fff1e8", lightcolor="white", darkcolor="white")
        for widget in ("TCombobox", "TEntry"):
            style.map(widget, bordercolor=[("focus", ORANGE)])
        for kind, bg, fg, hover, pressed in (
                ("TButton", "#e9eaeb", "#393d42", "#dedfe2", "#cfcfd0"),
                ("Run.TButton", "#fff0e7", RUST, "#ffe0cc", "#ffcfb0"),
                ("Primary.TButton", "#bc4814", "white", "#cc5218", "#ac3b08"),
                ("Start.TButton", ORANGE, "#28140a", "#ff8651", "#e05b22"),
                ("Spin.TButton", "#34363b", "white", "#4c5158", "#23262b"),
                ("Stop.TButton", "#cf1f32", "white", "#ee3446", "#ad1121")):
            main = kind in ("Start.TButton", "Stop.TButton")
            style.configure(kind, borderwidth=0, focusthickness=0, background=bg, foreground=fg,
                            padding=(px(17 if main else 10), px(9 if main else 6)),
                            font=font(16 if main else 13, "bold"), width=0)
            disabled = ("#ffdee1", "#b72132") if kind == "Stop.TButton" else ("#efefef", "#797d84")
            style.map(kind, background=[("disabled", disabled[0]), ("pressed", pressed), ("active", hover)],
                      foreground=[("disabled", disabled[1])])
        style.configure("TNotebook", background=SURFACE, borderwidth=0, tabmargins=0,
                        bordercolor="white", lightcolor="white", darkcolor="white")
        style.configure("TNotebook.Tab", padding=(px(17), px(7)), font=bold, borderwidth=0,
                        background=SURFACE, foreground=SLATE, focuscolor=RUST, bordercolor=SURFACE,
                        lightcolor=SURFACE, darkcolor=SURFACE)
        style.map("TNotebook.Tab", background=[("selected", "#bc4814"), ("active", "#ffe3d1")],
                  foreground=[("selected", "white"), ("active", RUST)],
                  padding=[("selected", (px(17), px(7)))])
        style.configure("Treeview", rowheight=px(25), background="white", fieldbackground="white",
                        font=font(13), foreground=SLATE, borderwidth=0, bordercolor="white")
        style.configure("Treeview.Heading", padding=(3, px(6)), font=font(13, "bold"),
                        foreground="#633d2b", background="#ffebde", borderwidth=0)
        self.results = queue.Queue()
        self.busy = False
        self.connected_device = None
        self.port_busy = False
        self.close_after_port = False
        self.listener = None
        self.stop_uid = None
        self.close_after_stop = False
        self.recovering = False
        self.uid = None
        tk.Frame(root, height=px(4), bg=ORANGE).pack(fill="x")
        self.header = ttk.Frame(root, padding=(px(20), px(10)), style="Header.TFrame")
        self.header.pack(fill="x")
        try:
            from PIL import Image, ImageTk
            with Image.open(Path(__file__).with_name("kpower_logo.png")) as source:
                source.thumbnail((px(166), px(54)), Image.Resampling.LANCZOS)
                self.logo = ImageTk.PhotoImage(source, master=root)
            tk.Label(self.header, image=self.logo, bg="white", bd=0).pack(side="left")
        except (tk.TclError, ImportError, OSError):
            tk.Label(self.header, text="KPOWER\n伟创动力", bg="white", fg=RUST,
                     font=font(16, "bold")).pack(side="left")
        tk.Frame(self.header, width=1, bg="#e2e0df").pack(side="left", fill="y", padx=px(20), pady=px(4))
        name = ttk.Frame(self.header, style="Header.TFrame")
        name.pack(side="left")
        ttk.Label(name, text="B142  舵机出货测试", style="Title.TLabel").pack(anchor="w")
        ttk.Label(name, text=f"{VERSION}    /    KPCD 串口    ·    转速测试将自动正反转",
                  style="Subtitle.TLabel").pack(anchor="w")
        auto = ttk.Button(self.header, text="▶  依次测试  [空格]", command=self.start, style="Start.TButton")
        auto.pack(side="right")
        score = ttk.Frame(self.header, style="Header.TFrame")
        score.pack(side="right", padx=px(26))
        self.summary = tk.Label(score, bg="white", fg=SLATE, text="等待检测", font=font(19, "bold"), pady=0)
        self.summary.pack(anchor="e")
        self.total = ttk.Label(score, text=f"0 / {len(ITEMS)} 项通过", style="Subtitle.TLabel")
        self.total.pack(anchor="e")
        self.progress = tk.Canvas(root, height=px(4), highlightthickness=0, bg="#ffe1d1")
        self.progress.pack(fill="x")
        self.bar = self.progress.create_rectangle(0, 0, 0, px(4), fill=ORANGE, outline="")
        self.fraction = self.target = 0
        self.animation = None
        self.progress.bind("<Configure>", lambda e: self.draw_progress())
        body = ttk.Frame(root, padding=(px(16), px(9)), style="Shell.TFrame")
        body.pack(fill="both", expand=True)
        setup = ttk.Frame(body, padding=(px(13), px(7)), style="Card.TFrame")
        setup.pack(fill="x", pady=(0, px(8)))
        self.port = tk.StringVar()
        self.baud = tk.StringVar(value="115200")
        self.address = tk.StringVar(value="0xFE")
        self.path = tk.StringVar(value=str(Path(__file__).with_name("thresholds.json")))
        self.notice = tk.StringVar(value="请选择串口。转速与电流测试会自动正反转。")
        self.path_label = tk.StringVar()
        serial_box = ttk.Frame(setup, style="Card.TFrame")
        serial_box.grid(row=0, column=0, columnspan=5, sticky="ew", pady=(0, px(6)))
        ttk.Label(serial_box, text="串口", style="Section.TLabel").pack(side="left", padx=(0, px(7)))
        self.ports = ttk.Combobox(serial_box, textvariable=self.port, width=8, font=normal)
        self.ports.pack(side="left")
        refresh = ttk.Button(serial_box, text="刷新", command=self.refresh)
        refresh.pack(side="left", padx=px(5))
        self.check_port_btn = ttk.Button(serial_box, text="检测占用", style="Run.TButton",
                                         command=lambda: self.check_port(), cursor="hand2")
        self.check_port_btn.pack(side="left")
        self.connect_btn = ttk.Button(serial_box, text="连接", width=6, style="Primary.TButton",
                                      command=lambda: self.toggle_connection(), cursor="hand2")
        self.connect_btn.pack(side="left", padx=(px(5), 0))
        self.port_controls = [self.ports, refresh]
        self.controls = [self.ports, refresh, auto]
        for label, variable, width in (("波特率", self.baud, 8), ("设备地址", self.address, 6)):
            ttk.Label(serial_box, text=label, style="Card.TLabel").pack(side="left", padx=(px(14), px(5)))
            entry = ttk.Entry(serial_box, textvariable=variable, width=width, font=normal)
            entry.pack(side="left")
            self.port_controls.append(entry)
            self.controls.append(entry)
        ttk.Label(setup, text="阈值配置", style="Section.TLabel").grid(row=1, column=0, sticky="w")
        clear_fault = ttk.Button(serial_box, text="清除故障  [↑]", command=lambda: self.start("clear_fault"))
        clear_fault.pack(side="right")
        self.controls.append(clear_fault)
        self.link_badge = tk.Label(serial_box, text="未连接", fg=SLATE, bg="#f3f3f2",
                                   font=font(12, "bold"), padx=px(9), pady=px(4), bd=0)
        self.link_badge.pack(side="left", padx=(px(12), 0))
        ttk.Label(setup, textvariable=self.path_label, style="Detail.TLabel", width=23).grid(
            row=1, column=1, sticky="w", padx=px(10))
        self.path.trace_add("write", lambda *_: self.update_path_label())
        self.update_path_label()
        choose = ttk.Button(setup, text="更换配置…", command=self.choose)
        choose.grid(row=1, column=2, sticky="w")
        setup.columnconfigure(3, weight=1)
        self.controls.append(choose)
        self.report_status = tk.StringVar(value="")
        ttk.Label(setup, textvariable=self.report_status, anchor="e", wraplength=px(340),
                  style="Section.TLabel").grid(row=1, column=3, sticky="ew", padx=px(12))
        self.report_btn = ttk.Button(setup, text="打开报告", style="Run.TButton",
                                     command=lambda: self.open_report(), cursor="hand2")
        self.report_btn.grid(row=1, column=4, sticky="e")

        audio = ttk.Frame(body, style="Card.TFrame", padding=(px(13), px(8)))
        audio.pack(fill="x", pady=(0, px(9)))
        audio.columnconfigure(0, weight=1)
        title = ttk.Frame(audio, style="Card.TFrame")
        title.grid(row=0, column=0, sticky="w")
        ttk.Label(title, text="独立听音", style="Card.TLabel", font=bold, foreground=INK).pack(side="left")
        ttk.Label(title, text="不记入报告", style="Subtitle.TLabel").pack(side="left", padx=px(10))
        ttk.Label(audio, text="断线可能不停转，未确认停车请断电", style="Subtitle.TLabel",
                  foreground="#a83723").grid(row=1, column=0, sticky="w")
        self.sound_status = tk.StringVar(value="未启动")
        ttk.Label(audio, textvariable=self.sound_status, style="Section.TLabel", foreground=RUST,
                  anchor="e", wraplength=px(235)).grid(row=0, column=1, rowspan=2, sticky="e", padx=px(8))
        self.forward_btn = ttk.Button(audio, text="正转  +52000  [→]", style="Spin.TButton",
                                      command=lambda: self.sound(52000), cursor="hand2")
        self.reverse_btn = ttk.Button(audio, text="反转  −52000  [←]", style="Spin.TButton",
                                      command=lambda: self.sound(-52000), cursor="hand2")
        self.stop_btn = ttk.Button(audio, text="■  停止  [↓]", style="Stop.TButton", state="disabled",
                                   command=lambda: self.sound(0), cursor="hand2")
        for col, button in enumerate((self.forward_btn, self.reverse_btn, self.stop_btn), 2):
            button.grid(row=0, column=col, rowspan=2, sticky="nsew", padx=(px(8), 0))

        footer = ttk.Frame(body, style="Shell.TFrame")
        footer.pack(fill="x", side="bottom", pady=(8, 0))
        reset = ttk.Button(footer, text="清空 / 下一台", command=self.clear)
        reset.pack(side="right")
        self.controls.append(reset)
        ttk.Label(footer, textvariable=self.notice, wraplength=round(650 * scale), style="Footer.TLabel").pack(
            side="left", fill="x", expand=True)

        self.tabs = ttk.Notebook(body)
        self.tabs.pack(fill="both", expand=True)
        summary = ttk.Frame(self.tabs, style="Card.TFrame")
        self.tabs.add(summary, text=" 出货检测 ")
        canvas = tk.Canvas(summary, background="white", highlightthickness=0)
        scroll = ttk.Scrollbar(summary, command=canvas.yview, orient="vertical")
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        card = ttk.Frame(canvas, padding=(14, 8), style="Card.TFrame")
        window = canvas.create_window(0, 0, anchor="nw", window=card)

        def fit_results(_event=None):
            # Retry messages can take several lines on a small display.
            height = max(canvas.winfo_height(), card.winfo_reqheight())
            canvas.itemconfigure(window, width=canvas.winfo_width(), height=height)
            canvas.configure(scrollregion=(0, 0, canvas.winfo_width(), height))
            if height > canvas.winfo_height() and not scroll.winfo_manager():
                scroll.pack(side="right", fill="y", before=canvas)
            elif height == canvas.winfo_height() and scroll.winfo_manager():
                scroll.pack_forget()

        self.fit_results = fit_results
        canvas.bind("<Configure>", fit_results)
        card.bind("<Configure>", fit_results)
        root.bind("<MouseWheel>", lambda event: canvas.yview_scroll(-int(event.delta / 120), "units")
                  if summary.winfo_ismapped() and scroll.winfo_manager() else None, add="+")
        self.rows = {}
        header = ttk.Frame(card, style="Card.TFrame")
        header.grid(row=0, column=2, sticky="ew", pady=(0, 6))
        for col, text in enumerate(("检测项目", "结果")):
            ttk.Label(card, text=text, style="Section.TLabel").grid(row=0, column=col, sticky="w")
        ttk.Label(header, text="实测值与判定范围", style="Section.TLabel").pack(side="left")
        ttk.Label(header, text="点击左侧项目可单测", style="Card.TLabel").pack(side="right")
        card.columnconfigure(2, weight=1)
        for row, (item, label) in enumerate(ITEMS.items(), 1):
            card.rowconfigure(2 * row, weight=1)
            tk.Frame(card, bg="#e8e6e4", height=1).grid(
                row=2 * row - 1, column=0, columnspan=3, sticky="ew")
            button = ttk.Button(card, text=f"{row:02d}   {label}", width=21, style="Run.TButton",
                                command=lambda key=item: self.start(key))
            button.grid(row=2 * row, column=0, sticky="ew", padx=(0, 16), pady=4)
            status = ttk.Label(card, text="未测试", width=8, style="Card.TLabel", font=bold,
                               anchor="center", padding=(px(4), px(4)), background="#f0f3f9", foreground="#7785a1")
            status.grid(row=2 * row, column=1, sticky="w", padx=(0, px(15)))
            detail = ttk.Label(card, text="—", style="Detail.TLabel", wraplength=px(560), width=1)
            detail.grid(row=2 * row, column=2, sticky="ew")
            detail.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(100, e.width - 6)))
            self.rows[item] = status, detail
            self.controls.append(button)
        self.build_parameter_tab()
        for c in self.controls:
            if isinstance(c, ttk.Button):
                c.configure(cursor="hand2")
        self.refresh()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda _: self.sound(0))
        for field in (self.port, self.baud, self.address, self.path):
            field.trace_add("write", lambda *_: self.clear())
        self.port.trace_add("write", lambda *_: self.port_badge("未连接"))
        self.root.after(16, self.poll)
        self.root.after(500, self.retry_reports)
        self.root.after(1000, self.check_link)
        self.install_shortcuts()
        self.ports.bind("<<ComboboxSelected>>", lambda _: self.root.after_idle(self.root.focus_set))

    def install_shortcuts(self):
        # Handle a dedicated key before ttk buttons can treat Space as a click.
        tag = f"B142Keys{id(self)}"
        self.pressed_keys = set()
        for key in ("space", "Up", "Right", "Left", "Down"):
            self.root.bind_class(tag, f"<KeyPress-{key}>", self.shortcut)
            self.root.bind_class(tag, f"<KeyRelease-{key}>",
                                 lambda e: self.pressed_keys.discard(e.keysym))

        def attach(widget):
            widget.bindtags((tag, *widget.bindtags()))
            for child in widget.winfo_children():
                attach(child)

        attach(self.root)
        self.root.bind("<FocusOut>", self.shortcut_focus_out, add="+")

    def shortcut_focus_out(self, event):
        # Releases outside the application are not delivered to this window.
        if event.widget is self.root:
            self.pressed_keys.clear()

    def shortcut(self, event):
        key = event.keysym
        editable = event.widget.winfo_class() in {
            "TEntry", "Entry", "TCombobox", "Text", "Spinbox", "TSpinbox"
        }
        if editable and not (self.listener or self.stop_uid):
            return  # Preserve normal input, selection and combobox navigation.
        if key in self.pressed_keys:
            return "break"
        self.pressed_keys.add(key)
        if key == "Down":
            self.sound(0)
            return "break"
        # Shift, Ctrl and Windows Alt combinations must not operate the motor.
        if event.state & 0x20005 or self.port_busy or self.busy or self.stop_uid:
            return "break"
        if key in ("Right", "Left"):
            self.sound(52000 if key == "Right" else -52000)
        elif not self.listener:
            if key == "space":
                self.start()
            elif key == "Up":
                self.start("clear_fault")
        return "break"

    def update_path_label(self):
        self.path_label.set(Path(self.path.get()).name)

    def close(self):
        if self.port_busy:
            self.close_after_port = True
            return
        if self.listener:
            self.close_after_stop = True
            self.sound(0)
            return
        if self.busy:
            self.notice.set("检测中，请等待本次检测完成后关闭。")
            return
        if self.stop_uid and not messagebox.askyesno(
                "未确认停车", "请立即切断驱动电源。已断电并确认电机停稳，仍要退出吗？", parent=self.root):
            return
        self.release_connection()
        self.root.destroy()

    def port_badge(self, text):
        if text in ("已连接", "空闲"):
            fg, bg = COLORS["PASS"], BADGES["PASS"]
        elif text in ("占用或受限", "无法连接", "已掉线", "不可用"):
            fg, bg = COLORS["FAIL"], BADGES["FAIL"]
        elif text in ("检测中", "连接中", "串口已打开"):
            fg, bg = RUST, BADGES["测试中"]
        else:
            fg, bg = SLATE, SURFACE
        self.link_badge.configure(text=text, fg=fg, bg=bg)

    def release_connection(self):
        dev, self.connected_device = self.connected_device, None
        if dev is not None:
            try:
                dev.close()
            except OSError as exc:
                self.notice.set(f"关闭串口时出错 · {exc}")
        self.port_badge("未连接")
        self.set_controls()

    def check_link(self):
        # The test/listening worker has exclusive use of the handle while active.
        if self.connected_device is not None and not (self.port_busy or self.busy or self.listener):
            try:
                self.connected_device.check_open()
            except OSError:
                self.release_connection()
                self.port_badge("已掉线")
                self.notice.set("串口连接已断开，请检查 USB 并重新连接。")
        self.root.after(1000, self.check_link)

    def check_port(self):
        if self.port_busy or self.busy or self.listener or self.stop_uid:
            return
        if self.connected_device is not None:
            self.notice.set(f"{self.port.get()} 已由本上位机连接，点击「断开」可释放串口。")
            return
        self.port_action(False)

    def toggle_connection(self):
        if self.port_busy or self.busy or self.listener or self.stop_uid:
            return
        if self.connected_device is not None:
            self.notice.set(f"{self.port.get()} 已断开，串口已释放。")
            self.release_connection()
            return
        self.port_action(True)

    def port_action(self, connect):
        port = self.port.get().strip()
        if not port:
            self.notice.set("请先选择串口。")
            return
        if connect:
            try:
                settings = self.connection()
            except ValueError as exc:
                self.notice.set(str(exc))
                return
        self.port_busy = True
        self.set_controls()
        self.port_badge("连接中" if connect else "检测中")
        self.notice.set(f"{port} 正在连接…" if connect else f"{port} 正在检测占用…")

        def worker():
            dev = None
            try:
                if connect:
                    dev = Device(*settings)
                    try:
                        model, uid = dev.identify()
                        badge = "已连接"
                        message = f"{port} 已连接 · {model} · UID {uid or '未返回'}"
                    except (TimeoutError, ValueError):
                        badge = "串口已打开"
                        message = f"{port} 串口已打开，未收到有效的舵机 Ping，请检查接线、波特率和地址。"
                else:
                    message = check_available(port)
                    badge = "空闲" if "空闲" in message else "不可用"
            except Exception as exc:
                message = describe_open_error(port, exc)
                badge = "无法连接"
                if dev is not None:
                    try:
                        dev.close()
                    except OSError:
                        pass
                    dev = None
            self.results.put(("port", dev, message, "占用或受限" if "占用" in message else badge))

        threading.Thread(target=worker, daemon=False).start()

    def connection(self):
        port = self.port.get().strip()
        baud, address = int(self.baud.get()), int(self.address.get(), 0)
        if not port or not 0 < baud <= 4000000 or not 1 <= address <= 254:
            raise ValueError("请输入串口、有效波特率和 1–254 的单播地址")
        return port, baud, address

    def set_controls(self):
        locked = bool(self.listener or self.stop_uid)
        connected = self.connected_device is not None
        blocked = self.busy or locked or self.port_busy
        for control in self.controls:
            disabled = blocked or (connected and control in self.port_controls)
            control.configure(state="disabled" if disabled else "normal")
        self.connect_btn.configure(text="断开" if connected else "连接",
                                   style="Spin.TButton" if connected else "Primary.TButton",
                                   state="disabled" if blocked else "normal")
        self.check_port_btn.configure(state="disabled" if blocked else "normal")
        stopping = self.listener is not None and self.listener.target == 0
        for button in (self.forward_btn, self.reverse_btn):
            button.configure(state="disabled" if self.busy or self.port_busy or self.stop_uid or stopping else "normal")
        self.stop_btn.configure(state="normal" if locked else "disabled")

    def sound(self, target):
        if self.busy or self.port_busy or (self.stop_uid and target):
            return
        if self.listener:
            if target == self.listener.target or not self.listener.target:
                return
            self.listener.request(target)
            self.sound_status.set("换向前停车…" if target else "正在停车…")
            self.set_controls()
            return
        if not target and not self.stop_uid:
            return
        try:
            connection = self.connection()
        except ValueError as exc:
            self.notice.set(str(exc))
            return
        self.listener = Listening(target, self.stop_uid)
        self.sound_status.set("正在识别舵机…" if target else "重试停车…")
        self.set_controls()
        threading.Thread(target=self.listener.run, args=(Device, connection, self.results, self.connected_device),
                         daemon=False).start()

    def open_report(self):
        try:
            path = report.report_path(datetime.now())
            path.parent.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path if path.exists() else path.parent))
        except OSError as exc:
            messagebox.showerror("无法打开报告", str(exc), parent=self.root)

    def retry_reports(self):
        if not self.busy and not self.recovering and report.has_pending():
            self.recovering = True

            def retry():
                try:
                    ok = report.retry_pending()
                    self.results.put(("report_retry", ok, ""))
                except Exception as exc:
                    self.results.put(("report_retry", False, str(exc)))

            threading.Thread(target=retry, daemon=False).start()
        self.root.after(4000, self.retry_reports)

    def refresh(self):
        ports = [p.device for p in list_ports.comports()]
        self.ports["values"] = ports
        if not self.port.get() and ports:
            self.port.set(ports[0])

    def clear(self):
        self.uid = None
        self.config = None
        self.report_status.set("")
        self.update_parameters()
        for status, detail in self.rows.values():
            status.configure(text="未测试", foreground="#7785a1", background="#f0f3f9")
            detail.configure(text="—", foreground="#405273")
        self.root.after_idle(self.fit_results)
        self.notice.set("准备就绪，请选择检测项目。")
        self.update_score()

    def choose(self):
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if path:
            self.path.set(path)

    def build_parameter_tab(self):
        panel = ttk.Frame(self.tabs, padding=(12, 10), style="Card.TFrame")
        self.tabs.add(panel, text=f" 默认参数明细（{len(PARAMETERS)} 项） ")
        toolbar = ttk.Frame(panel, style="Card.TFrame")
        toolbar.pack(fill="x", pady=(0, 8))
        check = ttk.Button(toolbar, text="默认参数检测", style="Primary.TButton",
                           command=lambda: self.start("default_params"))
        check.pack(side="left", padx=(0, 12))
        self.controls.append(check)
        self.parameter_summary = ttk.Label(toolbar, style="Section.TLabel", wraplength=round(660 * self.scale))
        self.parameter_summary.pack(side="left")
        ttk.Label(panel, text="只读检测当前生效值，按寄存器原值逐项比对。全部一致才通过。",
                  style="Detail.TLabel").pack(side="bottom", anchor="w", pady=(6, 0))
        columns = ("寄存器", "参数名称", "默认值", "对应物理量", "首次读数", "复测读数", "结果")
        table = self.parameter_table = ttk.Treeview(
            panel, columns=columns, show="headings", height=len(PARAMETERS), selectmode="none")
        scroll = ttk.Scrollbar(panel, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        table.pack(fill="both", expand=True)
        for col, width in zip(columns, (92, 170, 88, 110, 96, 96, 84)):
            anchor = "w" if col == "参数名称" else "center"
            table.heading(col, text=col, anchor=anchor)
            size = round(width * self.scale)
            table.column(col, width=size, minwidth=size, anchor=anchor)
        table.tag_configure("FAIL", foreground="#ac1839", background="#ffdee7")
        table.tag_configure("alt", background="#faf8f6")
        table.tag_configure("ERROR", background="#fff1e5", foreground="#ab4a13")
        table.tag_configure("PASS", foreground="#096640", background="#eefaf4")
        for p in PARAMETERS:
            table.insert("", "end", iid=str(p.address))
        self.update_parameters()

    def update_parameters(self, attempts=(), status="未测试", message=""):
        self.parameter_summary.configure(
            text=f"{status}  {message}", foreground=COLORS.get(status, "#314b6a"))
        for i, p in enumerate(PARAMETERS):
            first = attempts[0][i] if attempts else "—"
            retry = attempts[1][i] if len(attempts) > 1 else "—"
            verdict = status
            if attempts and status in ("PASS", "FAIL"):
                verdict = "PASS" if attempts[-1][i] == p.default else "FAIL"
            values = (f"0x{p.address:04X}", p.name, p.default, p.physical, first, retry, verdict)
            tag = "alt" if verdict not in COLORS and i % 2 else verdict
            self.parameter_table.item(str(p.address), values=values, tags=(tag,))

    def start(self, item=None):
        if self.busy or self.port_busy or self.listener or self.stop_uid:
            return
        try:
            port, baud, address = self.connection()
            cfg = load_config(self.path.get(), item)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if item is None or item == "clear_fault":
                self.notice.set(f"无法开始：{exc}")
            else:
                self.show(item, "ERROR", str(exc))
                self.update_score()
                self.root.after_idle(self.fit_results)
            return
        if cfg != getattr(self, "config", None):
            self.clear()
            self.config = cfg
        self.busy = True
        self.set_controls()
        if item != "clear_fault":
            self.report_status.set("")
        items = tuple(ITEMS) if item is None else (item,)
        for key in items:
            if key in self.rows:
                self.show(key, "等待测试", "")

        self.update_score()

        shared = self.connected_device

        def worker():
            key = items[0]
            first_failure = None
            attempts = []
            stopped = ""
            batch_uid = None
            dev = None
            outcomes = {}
            try:
                dev = shared if shared is not None else Device(port, baud, address)
                if shared is not None:
                    # A new motor may be plugged into the same serial adapter.
                    dev.ping_text = ""
                try:
                    for key in items:
                        first_failure = None
                        attempts = []
                        self.results.put(("start", key))
                        result = run_test(dev, cfg, key, attempts.append, batch_uid)
                        batch_uid = result[0]
                        if item is None and result[1] == "FAIL":
                            first_failure = f"首次 FAIL · {result[2]}"
                            self.results.put(("retry", key, first_failure))
                            uid, status, detail = run_test(dev, cfg, key, attempts.append, batch_uid)
                            result = uid, status, f"{first_failure}\n复测 {status} · {detail}"
                        outcomes[key] = result[1]
                        self.results.put(("result", key, *result, attempts))
                        if item is None and key in ("version", "default_params") and result[1] != "PASS":
                            stopped = f"{ITEMS[key]}未通过，依次测试已停止，未启动正反转。"
                            break
                        if result[1] == "ERROR":
                            break
                finally:
                    if shared is None:
                        dev.close()
            except Exception as exc:
                message = f"{first_failure}\n复测 ERROR · {exc}" if first_failure else str(exc)
                outcomes[key] = "ERROR"
                self.results.put(("result", key, None, "ERROR", message, attempts))
            finally:
                if item != "clear_fault":
                    ping = getattr(dev, "ping_text", "")
                    if ping:
                        try:
                            ok = report.record_result(ping, outcomes, datetime.now(), batch=item is None)
                            self.results.put(("report", ok, ""))
                        except Exception as exc:
                            self.results.put(("report", False, str(exc)))
                    else:
                        self.results.put(("report", False, "未收到含序列号的完整 Ping"))
                self.results.put(("done", items, stopped))

        threading.Thread(target=worker, daemon=False).start()

    def draw_progress(self):
        self.progress.coords(self.bar, 0, 0, self.progress.winfo_width() * self.fraction,
                             self.progress.winfo_height())

    def animate(self):
        self.animation = None
        self.fraction += (self.target - self.fraction) * .32
        if abs(self.target - self.fraction) < .002:
            self.fraction = self.target
        else:
            self.animation = self.root.after(16, self.animate)
        self.draw_progress()

    def update_score(self):
        states = [widget.cget("text") for widget, _ in self.rows.values()]
        passed = states.count("PASS")
        errors = sum(s in ("FAIL", "ERROR", "未配置") for s in states)
        caption, color = "等待检测", SLATE
        if self.busy:
            caption, color = "检测中", RUST
        elif errors:
            caption, color = f"{errors} 项异常", COLORS["FAIL"]
        elif passed == len(states):
            caption, color = "全部通过", COLORS["PASS"]
        elif passed:
            caption, color = "部分完成", COLORS["PASS"]
        self.summary.configure(text=caption, fg=color)
        self.total.configure(text=f"{passed} / {len(states)} 项通过")
        self.target = (passed + errors) / len(states)
        self.progress.itemconfigure(self.bar, fill=COLORS["FAIL"] if errors else ORANGE)
        if self.animation is None:
            self.animate()

    def show(self, item, result, message, attempts=()):
        status, detail = self.rows[item]
        status.configure(text=result, foreground=COLORS.get(result, "#7583a0"),
                         background=BADGES.get(result, "#f0f3f9"))
        detail.configure(text=message or "—", foreground=COLORS[result] if result in ("FAIL", "ERROR") else "#405273")
        if item == "default_params":
            self.update_parameters(attempts, result, message)

    def poll(self):
        # Drain a burst in one graphical frame, then do a single status/layout pass.
        changed = False
        try:
            while True:
                event = self.results.get_nowait()
                changed = True
                self.handle_event(event)
        except queue.Empty:
            if changed:
                self.update_score()
                self.root.after_idle(self.fit_results)
        finally:
            self.root.after(16 if self.busy else 48, self.poll)

    def handle_event(self, event):
        if event[0] == "port":
            _, self.connected_device, message, badge = event
            self.port_busy = False
            self.port_badge(badge)
            if self.connected_device is not None:
                self.clear()
            self.set_controls()
            self.notice.set(message)
            if self.close_after_port:
                self.root.after_idle(self.close)
            return
        if event[0] in ("report", "report_retry"):
            if event[0] == "report_retry":
                self.recovering = False
            if event[2]:
                self.report_status.set(f"报告未写入 · {event[2][:26]}")
            elif event[1]:
                self.report_status.set("已保存至文档 / KPOWER / B142" if report.USING_DOCUMENTS else "本地报告已保存")
            else:
                self.report_status.set("报告待写入，请关闭 Excel")
            return
        if event[0] == "listening":
            self.sound_status.set(event[1])
            return
        if event[0] == "listening_done":
            _, error, self.stop_uid = event
            self.listener = None
            self.set_controls()
            closing, self.close_after_stop = self.close_after_stop, False
            if self.stop_uid:
                self.release_connection()
                self.sound_status.set("未确认停车，请立即断电")
                self.notice.set(f"停车未确认，请立即断电。{error}")
            elif error:
                self.sound_status.set("听音已中止")
                self.notice.set(f"听音中止 · {error}")
            else:
                self.sound_status.set("已停止")
                self.notice.set("听音结束，未计入出货检测报告。")
            if closing and not self.stop_uid:
                self.root.after_idle(self.close)
            return
        if event[0] in ("start", "retry"):
            item = event[1]
            retrying = event[0] == "retry"
            if item in self.rows:
                self.show(item, "复测中" if retrying else "测试中", event[2] if retrying else "")
            if retrying:
                self.notice.set(f"{ITEMS[item]}首次未通过，正在复测…")
            else:
                self.notice.set(f"正在{ITEMS.get(item, '清除故障')}…")
            return
        if event[0] == "done":
            if event[2]:
                self.notice.set(event[2])
            for item in event[1]:
                if item in self.rows and self.rows[item][0].cget("text") in ("等待测试", "未测试"):
                    self.show(item, "未执行", "")
            self.busy = False
            self.set_controls()
            return
        _, item, uid, result, message, attempts = event
        if uid and self.uid and uid != self.uid:
            cfg = self.config
            self.clear()
            self.config = cfg
        if uid:
            self.uid = uid
            if self.connected_device is not None:
                self.port_badge("已连接")
        if item == "clear_fault":
            self.notice.set(f"清除故障 {result} · {message}")
        else:
            self.show(item, result, message, attempts)
            self.notice.set(f"设备 UID：{uid}" if uid else ("测试完成。" if result != "ERROR" else "请检查串口、配置和设备连接。"))



if __name__ == "__main__":
    window = tk.Tk()
    App(window)
    window.mainloop()
