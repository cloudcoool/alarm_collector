"""机台数据采集器 2.0 桌面界面。"""

import json
import queue
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from urllib.parse import urlsplit

import alarm_collector as collector
import mapped_source
import mapped_runner
from mapping_panel import MappingPanel
from alarm_settings import DEFAULTS, STATE_FILE, load_settings, save_settings


COLUMNS = (
    ("code_column", "警报码"),
    ("description_column", "警报描述"),
    ("active_column", "发生时间"),
    ("inactive_column", "结束时间"),
    ("id_column", "递增记录 ID（可选）"),
)


class CollectorWindow:
    def __init__(self, root, settings):
        self.root = root
        self.values = {key: tk.StringVar(value=settings[key]) for key in DEFAULTS if key != "tasks"}
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.mode = "idle"
        self.closing = False
        self.controls = []
        self.columns = {}
        self.table_preview_window = None
        self.log_lines = 0
        self.status = tk.StringVar(value="就绪")
        self.elapsed = tk.StringVar(value="00:00:00")
        self.run_started_at = None
        self.notice = tk.StringVar(value="配置机台连接后，在「采集任务」选择来源表和要上报的栏位。")
        self._build(settings["tasks"])
        self.saved_form = self._form_values()
        self._set_mode("idle")
        root.protocol("WM_DELETE_WINDOW", self._close)
        root.after(80, self._receive)

    def _build(self, tasks):
        root = self.root
        root.title("机台数据采集器 2.0")
        width = min(1200, root.winfo_screenwidth() - 36)
        height = min(835, root.winfo_screenheight() - 80)
        root.geometry(f"{width}x{height}")
        root.minsize(min(width, 660), min(height, 450))
        root.configure(bg="#f3f6f7")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        style = ttk.Style(root)
        style.theme_use("clam")
        font = ("Microsoft YaHei UI", 10)
        root.option_add("*Font", font)
        style.configure(".", background="#f3f6f7", foreground="#19323b", font=font)
        style.configure("TNotebook", borderwidth=0)
        style.configure("TNotebook.Tab", padding=(16, 7), background="#e7edef")
        style.map("TNotebook.Tab", background=[("selected", "#ffffff")],
                  foreground=[("selected", "#07665e")])
        style.configure("Panel.TLabelframe", background="#ffffff", bordercolor="#cbd8da")
        style.configure("Panel.TLabelframe.Label", background="#ffffff", font=(font[0], 11, "bold"))
        style.configure("Panel.TFrame", background="#ffffff")
        style.configure("Field.TLabel", background="#ffffff")
        style.configure("Help.TLabel", background="#ffffff", foreground="#48636b")
        style.configure("Panel.TRadiobutton", background="#ffffff")
        style.configure("TButton", padding=(10, 5))
        style.configure("Start.TButton", background="#086b63", foreground="#ffffff")
        style.map("Start.TButton", background=[("disabled", "#cbd8d8"), ("active", "#075b54")],
                  foreground=[("disabled", "#54686c")])

        header = tk.Frame(root, bg="#173840", padx=20, pady=12)
        header.grid(row=0, column=0, sticky="ew")
        tk.Label(header, text="机台数据采集器 2.0", fg="white", bg="#173840",
                 font=(font[0], 16, "bold")).pack(side="left")
        tk.Label(header, textvariable=self.status, bg="#23505a", fg="#e8ffff",
                 padx=12, pady=4).pack(side="right")
        tk.Label(header, textvariable=self.elapsed, font=("Consolas", 12),
                 fg="white", bg="#173840").pack(side="right", padx=(4, 16))
        tk.Label(header, text="本次运行时间", fg="#d5e7e9", bg="#173840").pack(side="right")

        self.tabs = ttk.Notebook(root)
        self.tabs.grid(row=1, column=0, padx=14, pady=(12, 4), sticky="nsew")
        connections = self._scroll_page("连接设置")
        task_page = self._scroll_page("采集任务")
        mappings = self._scroll_page("警报栏位")
        self.task_tab = self.tabs.tabs()[1]
        self.alarm_tab = self.tabs.tabs()[2]
        self.logs_tab = ttk.Frame(self.tabs, padding=12)
        self.tabs.add(self.logs_tab, text="采集记录")
        mode = ttk.Frame(connections)
        mode.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(mode, text="采集模式").pack(side="left", padx=(0, 12))
        for value, label in (("mapped", "自定义采集任务"), ("alarm", "原版警报接口")):
            radio = ttk.Radiobutton(mode, text=label, value=value, variable=self.values["mode"],
                                    command=self._switch_mode)
            radio.pack(side="left", padx=(0, 12))
            self.controls.append(radio)
        sources = ttk.Frame(connections)
        sources.grid(row=1, column=0, sticky="ew")
        connections.columnconfigure(0, weight=1)
        self._connections(sources)
        self._mappings(mappings)
        self.mapping_panel = MappingPanel(task_page, tasks, self._mapped_action, self._close_table_preview)
        self.mapping_panel.pack(fill="both", expand=True)
        for key in ("mysql_host", "mysql_port", "mysql_database", "mysql_user", "mysql_password"):
            self.values[key].trace_add("write", lambda *_: self.mapping_panel.clear_metadata())
        for key in ("node_url", "node_token"):
            self.values[key].trace_add("write", lambda *_: self.mapping_panel.invalidate_preview())
        self.logs = self._viewer(self.logs_tab, height=8)
        self.logs_tab.columnconfigure(0, weight=1)
        self.logs_tab.rowconfigure(0, weight=1)

        bottom = ttk.Frame(root, padding=(16, 5, 16, 10))
        bottom.grid(row=2, column=0, sticky="ew")
        bottom.columnconfigure(0, weight=1)
        ttk.Label(bottom, textvariable=self.notice, anchor="w", wraplength=450).grid(
            row=0, column=0, sticky="ew", padx=(0, 8))
        self._action(bottom, "保存设置", self._save).grid(row=0, column=1, padx=(0, 6))
        self.start_button = self._action(bottom, "开始采集", self._start, style="Start.TButton")
        self.start_button.grid(row=0, column=2)
        self._switch_mode()
        self.stop_button = ttk.Button(bottom, text="停止", command=self._stop)
        self.stop_button.grid(row=0, column=3, padx=(6, 0))
        bottom.bind("<Configure>", lambda e: bottom.winfo_children()[0].configure(
            wraplength=max(140, e.width - 355)))

    def _scroll_page(self, title):
        tab = ttk.Frame(self.tabs)
        self.tabs.add(tab, text=title)
        tab.rowconfigure(0, weight=1)
        tab.columnconfigure(0, weight=1)
        canvas = tk.Canvas(tab, highlightthickness=0, bg="#f3f6f7", yscrollincrement=20)
        canvas.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(tab, orient="vertical", command=canvas.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        canvas.configure(yscrollcommand=scroll.set)
        frame = ttk.Frame(canvas, padding=10)
        item = canvas.create_window(0, 0, window=frame, anchor="nw")
        last_region = None
        last_width = None

        def size_content(_):
            nonlocal last_region
            region = canvas.bbox(item)
            if region != last_region:
                last_region = region
                canvas.configure(scrollregion=region)

        def size_viewport(event):
            nonlocal last_width
            if event.width != last_width:
                last_width = event.width
                canvas.itemconfigure(item, width=event.width)

        frame.bind("<Configure>", size_content)
        canvas.bind("<Configure>", size_viewport)

        def scroll_page(event):
            target = str(event.widget)
            if target != str(canvas) and not target.startswith(str(canvas) + "."):
                return
            if isinstance(event.widget, (tk.Text, ttk.Combobox)) or not event.delta:
                return
            if canvas.yview() != (0.0, 1.0):
                steps = max(1, abs(event.delta) // 120)
                canvas.yview_scroll(-steps if event.delta > 0 else steps, "units")

        self.root.bind("<MouseWheel>", scroll_page, add="+")
        return frame

    def _panel(self, parent, title, column):
        parent.columnconfigure(column, weight=1, uniform="panels")
        panel = ttk.LabelFrame(parent, text=title, style="Panel.TLabelframe", padding=12)
        panel.grid(row=0, column=column, padx=(0, 5) if column == 0 else (5, 0),
                   sticky="nsew")
        panel.columnconfigure(0, weight=1)
        return panel

    def _entry(self, parent, index, key, caption, *, secret=False, choices=False):
        row = index * 2
        ttk.Label(parent, text=caption, style="Field.TLabel").grid(
            row=row, column=0, sticky="w", pady=(3, 2))
        if choices:
            entry = ttk.Combobox(parent, textvariable=self.values[key], width=15)
        else:
            entry = ttk.Entry(parent, textvariable=self.values[key], show="*" if secret else "", width=15)
        entry.grid(row=row + 1, column=0, sticky="ew", pady=(0, 4))
        self.controls.append(entry)
        return entry

    def _action(self, parent, text, callback, **kwargs):
        button = ttk.Button(parent, text=text, command=callback, **kwargs)
        self.controls.append(button)
        return button

    def _switch_mode(self):
        mapped = self.values["mode"].get() == "mapped"
        self.tabs.hide(self.alarm_tab if mapped else self.task_tab)
        self.tabs.add(self.task_tab if mapped else self.alarm_tab)
        if hasattr(self, "start_button"):
            self.start_button.configure(text="启动全部任务" if mapped else "开始警报采集")
        self._close_table_preview()

    def _connections(self, frame):
        db = self._panel(frame, "机台 MySQL", 0)
        self._entry(db, 0, "mysql_host", "主机名或 IP")
        self._entry(db, 1, "mysql_port", "端口")
        self._entry(db, 2, "mysql_database", "数据库名称")
        self._entry(db, 3, "mysql_user", "用户名")
        self._entry(db, 4, "mysql_password", "密码", secret=True)
        self._entry(db, 5, "mysql_read_timeout", "MySQL 读取超时（秒）")
        self._action(db, "测试连接", lambda: self._query("connection")).grid(
            row=12, column=0, sticky="w", pady=(10, 2))

        target = self._panel(frame, "Node-RED 上报", 1)
        self._entry(target, 0, "device_id", "设备编号（原版警报模式选用）")
        self._entry(target, 1, "node_url", "默认接口完整地址（HTTP POST）")
        self._entry(target, 2, "node_token", "共用 Bearer 令牌（可选，发送至各任务接口）", secret=True)
        self._entry(target, 3, "interval", "MySQL 轮询间隔（秒）")
        self._entry(target, 4, "send_interval", "最短上报间隔（秒，0 表示不额外等待）")
        ttk.Label(target, text="首次采集范围", style="Field.TLabel").grid(row=10, column=0, sticky="w")
        for row, (key, text) in enumerate((("latest", "从启动时起采集新增数据"),
                                            ("history", "包括现存的历史数据")), 11):
            radio = ttk.Radiobutton(target, text=text, value=key, variable=self.values["start_mode"],
                                    style="Panel.TRadiobutton")
            radio.grid(row=row, column=0, sticky="w", pady=2)
            self.controls.append(radio)
        ttk.Label(target, text="已有采集进度时自动续传。", style="Help.TLabel").grid(
            row=13, column=0, sticky="w", pady=(5, 0))

    def _mappings(self, frame):
        fields = self._panel(frame, "MySQL 来源", 0)
        self.table_box = self._entry(fields, 0, "table", "警报表名或查找关键字（如 alarm）", choices=True)
        buttons = ttk.Frame(fields, style="Panel.TFrame")
        buttons.grid(row=2, column=0, sticky="ew")
        self._action(buttons, "按关键字查表", lambda: self._query("search_tables")).grid(
            row=0, column=0, sticky="w")
        self._action(buttons, "读取表名", lambda: self._query("tables")).grid(
            row=0, column=1, padx=5)
        self._action(buttons, "读取栏位", lambda: self._query("columns")).grid(
            row=1, column=0, sticky="w", pady=(4, 0))
        self._action(buttons, "预览最近 20 条", lambda: self._query("table_preview")).grid(
            row=1, column=1, padx=5, pady=(4, 0))
        for index, (key, title) in enumerate(COLUMNS, 2):
            self.columns[key] = self._entry(fields, index, key, title, choices=True)
        ttk.Label(fields, text="记录 ID 留空时，程序扫描并比对警报记录。", style="Help.TLabel",
                  wraplength=270).grid(row=14, column=0, sticky="w", pady=(4, 0))
        self.values["table"].trace_add("write", self._forget_columns)
        for key in ("active_column", "id_column"):
            self.values[key].trace_add("write", self._close_table_preview)
        for key in ("mysql_host", "mysql_port", "mysql_database", "mysql_user", "mysql_password"):
            self.values[key].trace_add("write", self._forget_tables)

        sample = self._panel(frame, "上报 JSON 预览", 1)
        sample.rowconfigure(2, weight=1)
        actions = ttk.Frame(sample, style="Panel.TFrame")
        actions.grid(row=0, column=0, sticky="w", pady=(2, 6))
        self._action(actions, "预览上报 JSON", lambda: self._query("preview")).pack(side="left")
        self.send_button = self._action(actions, "测试发送", self._send_preview)
        self.send_button.pack(side="left", padx=(6, 0))
        ttk.Label(sample, text="预览后可直接编辑。测试发送会调用实际接口，可能写入警报记录。",
                  style="Help.TLabel", wraplength=265).grid(row=1, column=0, sticky="w", pady=(0, 5))
        self.preview_text = self._viewer(sample, row=2, height=10)
        self.preview_text.configure(undo=True, maxundo=100)
        self._text(self.preview_text, "请选择警报栏位，再点“预览上报 JSON”。")
        self.reply_title = tk.StringVar(value="上次测试回执")
        ttk.Label(sample, textvariable=self.reply_title, style="Field.TLabel").grid(
            row=3, column=0, sticky="w", pady=(7, 2))
        self.reply_text = self._viewer(sample, row=4, height=3)
        self._has_preview = False
        for key in ("mysql_host", "mysql_port", "mysql_database", "table", "device_id"):
            self.values[key].trace_add("write", self._invalidate_preview)
        for key, _ in COLUMNS:
            self.values[key].trace_add("write", self._invalidate_preview)

    def _forget_tables(self, *_):
        self.table_box.configure(values=())
        self._forget_columns()

    def _forget_columns(self, *_):
        for cb in self.columns.values():
            cb.configure(values=())
        self._close_table_preview()

    def _close_table_preview(self, *_):
        if self.table_preview_window is not None:
            self.table_preview_window.destroy()
            self.table_preview_window = None

    @staticmethod
    def _preview_cell(value):
        if value is None:
            return "NULL"
        if isinstance(value, (bytes, bytearray, memoryview)):
            prefix = bytes(value[:32]).hex(" ")
            return f"0x{prefix}…（{len(value)} 字节）" if len(value) > 32 else "0x" + prefix
        return str(value).replace("\x00", r"\0").replace("\r", r"\r").replace("\n", r"\n").replace("\t", r"\t")

    def _show_table_preview(self, names, rows, title=None, summary=None):
        self._close_table_preview()
        window = self.table_preview_window = tk.Toplevel(self.root)
        window.title(title or f"{self.values['mysql_database'].get()}.{self.values['table'].get()} · 最近发生的警报")
        window.transient(self.root)
        window.protocol("WM_DELETE_WINDOW", self._close_table_preview)
        width = min(1040, window.winfo_screenwidth() - 50)
        height = min(590, window.winfo_screenheight() - 90)
        window.geometry(f"{width}x{height}")
        panel = ttk.Frame(window, padding=12)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        time_column = self.values["active_column"].get().strip()
        if summary is None:
            summary = f"按「{time_column}」从新到旧排列，显示 {len(rows)} 条警报。" if rows else "暂无可按发生时间预览的警报。"
        ttk.Label(panel, text=summary).grid(row=0, column=0, sticky="w", pady=(0, 8))
        ids = [f"col_{index}" for index in range(len(names))]
        grid = ttk.Treeview(panel, show="headings", columns=ids)
        scrollbar_y = ttk.Scrollbar(panel, orient="vertical", command=grid.yview)
        scrollbar_x = ttk.Scrollbar(panel, orient="horizontal", command=grid.xview)
        grid.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)
        grid.grid(row=1, column=0, sticky="nsew")
        scrollbar_y.grid(row=1, column=1, sticky="ns")
        scrollbar_x.grid(row=2, column=0, sticky="ew")
        display_rows = [tuple(self._preview_cell(value) for value in row) for row in rows]
        font = tkfont.nametofont("TkDefaultFont", root=window)
        for index, (identifier, name) in enumerate(zip(ids, names)):
            samples = [name] + [row[index][:60] for row in display_rows]
            column_width = min(360, max(90, max(font.measure(sample) for sample in samples) + 24))
            grid.heading(identifier, text=name, anchor="w")
            grid.column(identifier, width=column_width, minwidth=50, stretch=False, anchor="w")
        for row in display_rows:
            grid.insert("", "end", values=row)
        window.bind("<Escape>", lambda _: self._close_table_preview())
        grid.focus_set()

    def _invalidate_preview(self, *_):
        if self._has_preview:
            self._text(self.preview_text, "设置已变更，请重新读取预览。")
            self._has_preview = False
            self._sync_preview_controls()

    def _sync_preview_controls(self):
        editable = self._has_preview and self.mode == "idle"
        self.preview_text.configure(state="normal" if editable else "disabled")
        self.send_button.state(["!disabled"] if editable else ["disabled"])

    @staticmethod
    def _viewer(parent, row=0, height=8):
        holder = ttk.Frame(parent)
        holder.grid(row=row, column=0, sticky="nsew")
        widget = tk.Text(holder, wrap="char", state="disabled", width=1, height=height,
                         bg="#f7fafb", fg="#19323b", font=("Consolas", 10),
                         relief="flat", padx=9, pady=8)
        scrollbar = ttk.Scrollbar(holder, command=widget.yview)
        widget.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        widget.pack(side="left", expand=True, fill="both")
        return widget

    @staticmethod
    def _text(widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("end", text)
        widget.configure(state="disabled")

    def _log(self, message):
        line = str(message).replace("\n", " ")
        self.logs.configure(state="normal")
        self.logs.insert("end", f"{datetime.now():%H:%M:%S}  {line}\n")
        if self.log_lines >= 400:
            self.logs.delete("1.0", "2.0")
        else:
            self.log_lines += 1
        self.logs.see("end")
        self.logs.configure(state="disabled")

    def _refresh_elapsed(self):
        if self.run_started_at is None:
            return
        minutes, seconds = divmod(int(time.monotonic() - self.run_started_at), 60)
        hours, minutes = divmod(minutes, 60)
        display = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        if display != self.elapsed.get():
            self.elapsed.set(display)

    def _set_mode(self, mode):
        if mode == "running" and self.run_started_at is None:
            self.run_started_at = time.monotonic()
            self.elapsed.set("00:00:00")
        elif mode == "idle" and self.run_started_at is not None:
            self._refresh_elapsed()
            self.run_started_at = None
        self.mode = mode
        labels = {"idle": "就绪", "query": "读取中", "running": "采集中",
                  "sending": "测试发送中", "stopping": "正在停止"}
        self.status.set(labels[mode])
        for widget in self.controls:
            widget.state(["!disabled"] if mode == "idle" else ["disabled"])
        self.stop_button.state(["!disabled"] if mode == "running" else ["disabled"])
        self.mapping_panel.set_busy(mode != "idle")
        self._sync_preview_controls()

    def _form_values(self):
        return {**{key: variable.get() for key, variable in self.values.items()},
                "tasks": self.mapping_panel.tasks()}

    def _settings(self, action):
        cfg = {key: value if key in ("mysql_password", "node_token", "tasks") else value.strip()
               for key, value in self._form_values().items()}
        numeric_fields = [
            ("mysql_port", "MySQL 端口", 1, 65535),
            ("mysql_read_timeout", "MySQL 读取超时", 1, 600),
        ]
        if action in ("save", "run", "mapped_run"):
            numeric_fields.extend([
                ("interval", "MySQL 轮询间隔", 1, None),
                ("send_interval", "最短上报间隔", 0, 3600),
            ])
        for key, label, minimum, maximum in numeric_fields:
            try:
                number = int(cfg[key] or DEFAULTS[key])
                if number < minimum or (maximum is not None and number > maximum):
                    raise ValueError
            except ValueError:
                allowed = f"{minimum} 至 {maximum} 的整数" if maximum is not None else "正整数"
                raise ValueError(f"{label}应为{allowed}。")
            cfg[key] = number
        if action == "save":
            return cfg
        required = [("mysql_host", "MySQL 主机"), ("mysql_database", "数据库名称"), ("mysql_user", "用户名")]
        if action == "search_tables":
            required.append(("table", "要查找的表名关键字，例如 alarm"))
        if action in ("columns", "table_preview", "preview", "run"):
            required.append(("table", "警报表"))
        if action in ("preview", "run"):
            required.extend(pair for pair in COLUMNS if pair[0] != "id_column")
        if action == "run":
            required.append(("node_url", "Node-RED 接口完整地址"))
        for key, title in required:
            if not cfg[key]:
                raise ValueError(f"请填写{title}。")
        if action == "run":
            url = urlsplit(cfg["node_url"])
            if url.scheme not in ("http", "https") or not url.hostname:
                raise ValueError("Node-RED 地址必须包含 http:// 或 https:// 和服务器地址。")
        return cfg

    def _save(self):
        try:
            save_settings(self._settings("save"))
        except Exception as error:
            self._error(error)
            return False
        self.saved_form = self._form_values()
        self.notice.set("设置已保存，下次启动会自动读取。")
        return True

    def _redact(self, message):
        for key in ("mysql_password", "node_token"):
            secret = self.values[key].get()
            if secret:
                message = message.replace(secret, "***")
        return message

    def _error(self, error):
        message = self._redact(str(error))
        self._log(message)
        self.notice.set("操作未完成，详情见采集记录。")
        if not self.closing:
            messagebox.showerror("操作未完成", message, parent=self.root)

    def _query(self, action):
        jobs = {"connection": collector.test_connection, "tables": collector.list_tables,
                "search_tables": lambda cfg: collector.search_tables(cfg, cfg["table"]),
                "columns": collector.list_columns, "choose_time_column": collector.list_columns,
                "table_preview": collector.preview_table,
                "preview": collector.preview}
        try:
            cfg = self._settings(action)
        except ValueError as error:
            self._error(error)
            return
        if action == "table_preview":
            self._close_table_preview()
            if not cfg["active_column"]:
                action = "choose_time_column"
        self._set_mode("query")
        self.notice.set("正在验证 MySQL 连接和数据库名…" if action == "connection" else "正在从机台 MySQL 读取数据…")
        self._launch(action, lambda: jobs[action](cfg))

    def _mapped_action(self, action, argument=None):
        if self.mode != "idle":
            return
        if action == "start_current":
            self._start_current()
            return
        panel = self.mapping_panel
        task = panel.current_task()
        if action == "send":
            draft = panel.editor_text()
            endpoint = {"node_url": task["node_url"].strip() or self.values["node_url"].get().strip(),
                        "node_token": self.values["node_token"].get()}
            self._set_mode("sending")
            self.notice.set("正在发送编辑框内的 JSON…")
            self._launch("mapped_send", lambda: collector.send_preview(endpoint, draft))
            return
        try:
            cfg = self._settings("mapped_query")
            if action == "columns":
                cfg["table"] = argument
                operation = lambda: (argument, collector.list_columns(cfg))
            elif action == "tables":
                operation = lambda: collector.list_tables(cfg)
            elif action == "search_tables":
                operation = lambda: collector.search_tables(cfg, argument)
            elif action == "raw":
                table = collector.quote_identifier(task["table"])
                order_names = list(dict.fromkeys(c for c in (task["order_column"], task["id_column"]) if c))
                order = ", ".join(collector.quote_identifier(name) + " DESC" for name in order_names)
                sql = f"SELECT * FROM {table}" + (f" ORDER BY {order}" if order else "") + " LIMIT 20"

                def operation():
                    with collector.open_mysql(cfg, "预览主表") as conn, conn.cursor() as cursor:
                        cursor.execute(sql, ())
                        return [column[0] for column in cursor.description], cursor.fetchall()
            elif action in ("preview", "rows"):
                read = mapped_source.preview if action == "preview" else mapped_source.preview_rows
                operation = lambda: read(cfg, task)
            else:
                raise ValueError("无法识别此任务操作。")
        except (KeyError, ValueError) as error:
            self._error(error)
            return
        self._set_mode("query")
        self.notice.set("正在读取机台 MySQL…")
        self._launch("mapped_" + action, operation)

    def _mapped_result(self, action, result):
        panel = self.mapping_panel
        if action in ("tables", "search_tables"):
            panel.set_tables(result)
            self.notice.set(f"找到 {len(result)} 张表，可从表名下拉框选择。")
        elif action == "columns":
            table, columns = result
            panel.set_columns(table, columns)
            self.notice.set(f"已读取 {table} 的 {len(columns)} 个栏位。")
        elif action == "preview":
            panel.show_preview(result)
            self.notice.set("可编辑这条 JSON 后测试发送。" if result is not None else "表中暂无数据。")
        elif action in ("raw", "rows"):
            names, rows = result
            task = panel.current_task()
            if action == "raw":
                panel.set_columns(task["table"], names)
            order = task["order_column"] or task["id_column"]
            detail = f"按 {order} 降序" if order else "未设置排序，显示样本"
            label = "主表原始栏位" if action == "raw" else "映射后的栏位"
            self._show_table_preview(names, rows, f'{task["table"]} · {label}', f"{detail}，共 {len(rows)} 行。")
            self.notice.set(f"已预览 {len(rows)} 行。")
        elif action == "send":
            status, body = result
            panel.show_reply(f"HTTP {status}", self._redact(body).replace("\x00", r"\0") or "（响应正文为空）")
            self.notice.set(f"测试请求返回 HTTP {status}。")
            self._log(self.notice.get())

    def _send_preview(self):
        if self.mode != "idle" or not self._has_preview:
            return
        cfg = {"node_url": self.values["node_url"].get().strip(),
               "node_token": self.values["node_token"].get()}
        draft = self.preview_text.get("1.0", "end-1c")
        self._set_mode("sending")
        self.notice.set("正在向配置的 Node-RED 接口发送当前 JSON…")
        self.reply_title.set("本次测试回执")
        self._text(self.reply_text, "")
        self._launch("send_preview", lambda: collector.send_preview(cfg, draft))

    def _start_current(self):
        self._start(current_only=True)

    def _start(self, *, current_only=False):
        mapped = self.values["mode"].get() == "mapped"
        if self.mode != "idle" or (current_only and not mapped):
            return
        try:
            cfg = self._settings("mapped_run" if mapped else "run")
            run_cfg = cfg
            if current_only:
                run_cfg = {**cfg, "tasks": [self.mapping_panel.current_task()]}
            if mapped:
                mapped_runner.validate_config(run_cfg)
            save_settings(cfg)
        except Exception as error:
            self._error(error)
            return
        self.saved_form = self._form_values()
        self.stop_event = threading.Event()
        self._set_mode("running")
        self.tabs.select(self.logs_tab)
        if current_only:
            scope = f"当前任务「{run_cfg['tasks'][0]['name']}」"
        elif mapped:
            scope = f"全部 {len(run_cfg['tasks'])} 个任务"
        else:
            scope = "原版警报采集"
        self.notice.set(f"正在运行{scope}。")
        self._log(f"已启动{scope}。")
        runner = mapped_runner.run if mapped else collector.run
        self._launch("run", lambda: runner(
            run_cfg, STATE_FILE, self.stop_event, lambda msg: self.events.put(("log", msg, None))))

    def _launch(self, action, operation):
        def work():
            try:
                result = operation()
            except Exception as error:
                self.events.put(("error", action, error))
            else:
                self.events.put(("done", action, result))
        threading.Thread(target=work, daemon=True).start()

    def _receive(self):
        self._refresh_elapsed()
        for _ in range(100):
            try:
                event, action, result = self.events.get_nowait()
            except queue.Empty:
                break
            if event == "log":
                self._log(action)
                continue
            self._set_mode("idle")
            if self.closing:
                self.root.destroy()
                return
            if event == "error":
                if action == "mapped_send":
                    self.mapping_panel.show_reply("测试发送未完成", self._redact(str(result)))
                if action == "send_preview":
                    self.reply_title.set("测试发送未完成")
                    self._text(self.reply_text, self._redact(str(result)))
                self._error(result)
                if action in ("tables", "search_tables") and isinstance(result, ConnectionError):
                    self.tabs.select(self.alarm_tab)
                    self.notice.set("可用同一 ODBC 数据源在数据库客户端查看表名，再手动输入完整表名读取栏位。")
                continue
            if action.startswith("mapped_"):
                self._mapped_result(action[7:], result)
            elif action == "connection":
                mapped = self.values["mode"].get() == "mapped"
                self.tabs.select(self.task_tab if mapped else self.alarm_tab)
                self.notice.set(f"已连接数据库 {result}。已知完整表名时可直接读取栏位，也可按关键字查表。")
                if not mapped:
                    self.table_box.focus_set()
            elif action == "tables":
                self.table_box.configure(values=result)
                self.tabs.select(self.alarm_tab)
                self.notice.set(f"已读取 {len(result)} 个表名。选择警报表后点击“读取栏位”。")
            elif action == "search_tables":
                self.table_box.configure(values=result)
                if len(result) == 1:
                    self.table_box.current(0)
                    self.notice.set(f"已选中唯一匹配的表 {result[0]}，可点击“读取栏位”。")
                elif result:
                    self.notice.set(f"已找到 {len(result)} 个匹配表名，请在下拉框中选择后点击“读取栏位”。")
                else:
                    self.notice.set("没有匹配的表。可换一个表名关键字，或输入已知的完整表名。")
                self.table_box.focus_set()
            elif action in ("columns", "choose_time_column"):
                for cb in self.columns.values():
                    cb.configure(values=result)
                if action == "choose_time_column":
                    self.columns["active_column"].focus_set()
                    self.notice.set("请在“发生时间”中选取实际列名，再点“预览最近 20 条”。")
                else:
                    self.notice.set(f"已读取 {len(result)} 个栏位，请选择实际列名。")
            elif action == "table_preview":
                names, rows = result
                for cb in self.columns.values():
                    cb.configure(values=names)
                self._show_table_preview(names, rows)
                self.notice.set(f"已预览 {len(rows)} 行，栏位下拉框已更新。")
            elif action == "preview":
                text = json.dumps(result, ensure_ascii=False, indent=2) if result is not None else "表中暂无记录。"
                self._text(self.preview_text, text)
                self.preview_text.edit_reset()
                self._has_preview = result is not None
                self._sync_preview_controls()
                self.notice.set("可编辑预览内容，再点击“测试发送”。" if self._has_preview else "表中暂无记录。")
            elif action == "send_preview":
                status, body = result
                title = "上次测试回执" if 200 <= status < 300 else "测试请求失败"
                self.reply_title.set(f"{title} · HTTP {status}")
                self._text(self.reply_text, self._redact(body).replace("\x00", r"\0") or "（响应正文为空）")
                summary = f"测试请求返回 HTTP {status}。"
                self.notice.set(summary)
                self._log(summary)
            elif action == "run":
                self._log("采集已停止。")
                self.notice.set("采集已停止。")
        self.root.after(80, self._receive)

    def _stop(self):
        self.stop_event.set()
        self._set_mode("stopping")
        self.notice.set("正在等待当前操作结束…")

    def _close(self):
        if self.closing:
            return
        if self.saved_form != self._form_values():
            save = messagebox.askyesnocancel("保存设置", "关闭前保存修改的设置吗？", parent=self.root)
            if save is None or (save and not self._save()):
                return
        if self.mode in ("idle", "query"):
            self.root.destroy()
            return
        self.closing = True
        if self.mode == "sending":
            self.notice.set("正在等待本次测试请求结束…")
        else:
            self._stop()


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        settings = load_settings()
    except Exception as error:
        messagebox.showerror("无法读取采集设置", str(error), parent=root)
        root.destroy()
        return
    CollectorWindow(root, settings)
    root.deiconify()
    root.mainloop()


if __name__ == "__main__":
    main()
