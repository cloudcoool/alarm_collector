"""Edit named MySQL-to-JSON tasks in the desktop collector."""

from copy import deepcopy
import json
import tkinter as tk
from tkinter import messagebox, ttk
from uuid import uuid4


def new_task(name="任务 1"):
    return dict(uid=uuid4().hex, name=name, table="", order_column="", id_column="",
                node_url="", prefix="", joins=[], fields=[])


class MappingPanel(ttk.Frame):
    def __init__(self, parent, tasks, on_action, on_change):
        super().__init__(parent)
        self._tasks = deepcopy(tasks) or [new_task()]
        self._index = 0
        self.on_action = on_action
        self.on_change = on_change
        self._busy = self._loading = self._has_preview = False
        self.table_names = ()
        self.columns = {}
        self.controls = []
        self.dialog = None
        self.variables = {key: tk.StringVar(self) for key in
                          ("name", "table", "order_column", "id_column", "prefix", "node_url")}
        self.columnconfigure(0, weight=1)
        self._build()
        self._load()
        for key, variable in self.variables.items():
            variable.trace_add("write", lambda *_, key=key: self._edit_value(key))

    @property
    def _task(self):
        return self._tasks[self._index]

    def tasks(self):
        return [self._export_task(task) for task in self._tasks]

    def current_task(self):
        return self._export_task(self._task)

    @staticmethod
    def _export_task(task):
        result = deepcopy(task)
        for key in ("name", "table", "node_url", "order_column", "id_column"):
            result[key] = result[key].strip()
        return result

    def _track(self, widget):
        self.controls.append(widget)
        return widget

    def _button(self, parent, text, command):
        return self._track(ttk.Button(parent, text=text, command=command))

    @staticmethod
    def _section(parent, title):
        return ttk.Labelframe(parent, text=title, padding=(8, 4, 8, 8))

    def _build(self):
        toolbar = ttk.Frame(self)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 5))
        toolbar.columnconfigure(1, weight=1)
        ttk.Label(toolbar, text="当前任务").grid(row=0, column=0, padx=(0, 8))
        self.task_box = self._track(ttk.Combobox(toolbar, state="readonly", width=18))
        self.task_box.grid(row=0, column=1, sticky="ew")
        self.task_box.bind("<<ComboboxSelected>>", self._select)
        self._button(toolbar, "启动当前任务", lambda: self.on_action("start_current")).grid(
            row=0, column=2, padx=(8, 4))
        self._button(toolbar, "新增任务", self._add_task).grid(row=0, column=3, padx=(0, 3))
        self._button(toolbar, "删除任务", self._remove_task).grid(row=0, column=4)

        self.setup = ttk.Frame(self)
        self.setup.grid(row=1, column=0, sticky="ew")
        self.source = self._section(self.setup, "主表")
        self.output = self._section(self.setup, "任务设置")
        self.source.columnconfigure(1, weight=1)
        self.output.columnconfigure(1, weight=1)
        self.table_box = self._entry(self.source, 0, "表名", "table", choices=True)
        actions = ttk.Frame(self.source)
        actions.grid(row=1, column=0, columnspan=2, sticky="w")
        for title, action in (("读取表名", "tables"), ("按名称查找", "search_tables"),
                              ("读取栏位", "columns")):
            self._button(actions, title, lambda a=action: self._metadata_action(a)).pack(side="left", padx=(0, 3))
        self.order_box = self._entry(self.source, 2, "时间 / 排序列", "order_column", choices=True)
        self.id_box = self._entry(self.source, 3, "递增 ID（可选）", "id_column", choices=True)
        self._button(self.source, "预览主表 20 行", lambda: self.on_action("raw", None)).grid(
            row=4, column=1, sticky="w", pady=(2, 0))
        self._entry(self.output, 0, "任务名称", "name")
        self._entry(self.output, 1, "Node-RED 地址", "node_url")
        ttk.Label(self.output, text="留空使用连接设置中的接口。").grid(row=2, column=1, sticky="w")
        self._entry(self.output, 3, "JSON 键名前缀", "prefix")
        ttk.Label(self.output, text="前缀会加到本任务的每个键名前。").grid(row=4, column=0, columnspan=2, sticky="w")

        joins_line = ttk.Frame(self)
        joins_line.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        self.joins_toggle = ttk.Button(joins_line, command=self._toggle_joins)
        self.joins_toggle.pack(side="left")
        self.join_panel = self._section(self, "按主表栏位匹配关联表的唯一栏位")
        self.join_panel.columnconfigure(0, weight=1)
        self.join_tree = self._tree(self.join_panel, ("关联表", "主表栏位", "关联表唯一栏位"), 3)
        self._list_actions(self.join_panel, "joins")
        self._joins_open = False

        self.mapping = ttk.Frame(self)
        self.mapping.grid(row=4, column=0, sticky="ew", pady=(6, 0))
        self.field_panel = self._section(self.mapping, "栏位映射")
        self.field_panel.columnconfigure(0, weight=1)
        self.field_tree = self._tree(self.field_panel, ("来源表", "来源栏位", "输出 JSON 键名"), 8)
        self._list_actions(self.field_panel, "fields")
        actions = ttk.Frame(self.field_panel)
        actions.grid(row=2, column=0, sticky="w", pady=(5, 0))
        self._button(actions, "批量添加", self._bulk_add).pack(side="left")
        self._button(actions, "预览映射后 20 行", lambda: self.on_action("rows", None)).pack(side="left", padx=4)
        self.sample = self._section(self.mapping, "上报 JSON")
        self.sample.columnconfigure(0, weight=1)
        actions = ttk.Frame(self.sample)
        actions.grid(row=0, column=0, sticky="w", pady=(0, 4))
        self._button(actions, "预览 JSON", lambda: self.on_action("preview", None)).pack(side="left")
        self.send_button = self._button(actions, "测试发送", lambda: self.on_action("send", None))
        self.send_button.pack(side="left", padx=4)
        self.preview_text = self._text_box(self.sample, 1, 7, editable=True)
        ttk.Label(self.sample, text="预览可编辑。测试发送会调用实际接口。").grid(row=2, column=0, sticky="w")
        self.reply_title = tk.StringVar(self, "测试回执")
        ttk.Label(self.sample, textvariable=self.reply_title).grid(row=3, column=0, sticky="w", pady=(5, 0))
        self.reply = self._text_box(self.sample, 4, 2)
        self._compact = None
        self._layout(False)
        # Swapping rows changes the panel's requested width. Observe the outer
        # window so a canvas sizing its content cannot feed back into this choice.
        top = self.winfo_toplevel()
        def resize(event):
            if event.widget is top and event.width > 1:
                self._layout(event.width < 790)
        binding = top.bind("<Configure>", resize, add="+")
        self.bind("<Destroy>", lambda event: top.unbind("<Configure>", binding)
                  if event.widget is self else None)

    def _layout(self, compact):
        if compact == self._compact:
            return
        self._compact = compact
        for frame, left, right in ((self.setup, self.source, self.output),
                                   (self.mapping, self.field_panel, self.sample)):
            frame.columnconfigure(0, weight=1, uniform="pair")
            frame.columnconfigure(1, weight=0 if compact else 1, uniform="" if compact else "pair")
            left.grid(row=0, column=0, sticky="nsew", padx=(0, 0 if compact else 4))
            right.grid(row=int(compact), column=0 if compact else 1, sticky="nsew",
                       padx=(0 if compact else 4, 0), pady=(4 if compact else 0, 0))

    def _entry(self, parent, row, label, key, choices=False):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 6), pady=3)
        kind = ttk.Combobox if choices else ttk.Entry
        widget = self._track(kind(parent, textvariable=self.variables[key], width=14))
        widget.grid(row=row, column=1, sticky="ew", pady=2)
        return widget

    @staticmethod
    def _tree(parent, titles, height):
        holder = ttk.Frame(parent)
        holder.grid(row=0, column=0, sticky="nsew", pady=(2, 5))
        holder.columnconfigure(0, weight=1)
        tree = ttk.Treeview(holder, columns=titles, show="headings", height=height)
        for title in titles:
            tree.heading(title, text=title)
            tree.column(title, width=105, minwidth=60, stretch=True)
        tree.grid(row=0, column=0, sticky="ew")
        scroll = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        xscroll = ttk.Scrollbar(holder, orient="horizontal", command=tree.xview)
        xscroll.grid(row=1, column=0, sticky="ew")
        tree.configure(xscrollcommand=xscroll.set, yscrollcommand=scroll.set)
        # An outer scrollable Tk page also listens for mousewheel events.
        def wheel(event):
            if tree.yview() != (0.0, 1.0) and event.delta:
                tree.yview_scroll(-1 if event.delta > 0 else 1, "units")
                return "break"
        tree.bind("<MouseWheel>", wheel)
        return tree

    def _list_actions(self, parent, kind):
        toolbar = ttk.Frame(parent)
        toolbar.grid(row=1, column=0, sticky="w")
        noun = "栏位" if kind == "fields" else "关联表"
        self._button(toolbar, "添加" + noun, lambda: self._open_editor(kind)).pack(side="left")
        self._button(toolbar, "编辑", lambda: self._edit_selected(kind)).pack(side="left", padx=4)
        self._button(toolbar, "删除", lambda: self._remove_rows(kind)).pack(side="left")
        tree = self._get_tree(kind)
        tree.bind("<Double-1>", lambda event: self._edit_selected(kind) if tree.identify_row(event.y) else None)
        tree.bind("<Return>", lambda _: self._edit_selected(kind))
        tree.bind("<Delete>", lambda _: self._remove_rows(kind))

    @staticmethod
    def _text_box(parent, row, height, editable=False):
        holder = ttk.Frame(parent)
        holder.grid(row=row, column=0, sticky="ew")
        widget = tk.Text(holder, wrap="char", width=12, height=height, font=("Consolas", 10),
                         undo=editable, maxundo=100, bg="#f7fafb", fg="#19323b",
                         relief="flat", padx=6, pady=4, state="disabled")
        bar = ttk.Scrollbar(holder, command=widget.yview)
        widget.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        widget.pack(side="left", expand=True, fill="both")
        return widget

    @staticmethod
    def _write(widget, value):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value)
        widget.configure(state="disabled")

    def _metadata_action(self, action):
        arg = None if action == "tables" else self._task["table"].strip()
        self.on_action(action, arg)

    def _names(self):
        self.task_box.configure(values=[
            f"{i + 1}. {task.get('name', '').strip() or '未命名任务'}"
            for i, task in enumerate(self._tasks)])
        self.task_box.current(self._index)

    def _edit_value(self, key):
        if self._loading:
            return
        value = self.variables[key].get()
        self._task[key] = value
        if key == "name":
            self._names()
        if key == "table":
            self._update_columns()
        if key in ("prefix", "table"):
            self._refresh_tree("fields")
        self._changed()

    def _changed(self):
        self.invalidate_preview()
        self.on_change()

    def _load(self):
        self._loading = True
        try:
            self._names()
            for key, var in self.variables.items():
                var.set(self._task.get(key, ""))
            self._update_columns()
            self._refresh_tree("joins")
            self._refresh_tree("fields")
            self._display_joins(bool(self._task["joins"]))
        finally:
            self._loading = False
        self.invalidate_preview()

    def _select(self, *_):
        index = self.task_box.current()
        if index >= 0 and index != self._index:
            self._index = index
            self._load()
            self.on_change()

    def _add_task(self):
        names = {task["name"] for task in self._tasks}
        number = len(self._tasks) + 1
        while f"任务 {number}" in names:
            number += 1
        self._tasks.append(new_task(f"任务 {number}"))
        self._index = len(self._tasks) - 1
        self._load()
        self.on_change()

    def _remove_task(self):
        if not messagebox.askyesno("删除任务", f"删除「{self._task['name']}」及其所有栏位映射？", parent=self):
            return
        self._tasks.pop(self._index)
        if not self._tasks:
            self._tasks.append(new_task())
        self._index = min(self._index, len(self._tasks) - 1)
        self._load()
        self.on_change()

    def _display_joins(self, opened):
        self._joins_open = opened
        count = len(self._task["joins"])
        self.joins_toggle.configure(text=f"{'收起' if opened else '设置'}关联表（{count}）")
        if opened:
            self.join_panel.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        else:
            self.join_panel.grid_remove()

    def _toggle_joins(self):
        self._display_joins(not self._joins_open)

    def _get_tree(self, kind):
        return self.field_tree if kind == "fields" else self.join_tree

    def _refresh_tree(self, kind, select=None):
        tree = self._get_tree(kind)
        old_selection = tree.selection()
        tree.delete(*tree.get_children())
        for i, item in enumerate(self._task[kind]):
            if kind == "fields":
                values = (item["table"] or self._task["table"] or "主表", item["column"], self._task["prefix"] + item["key"])
            else:
                values = (item["table"], item["main_column"], item["join_column"])
            tree.insert("", "end", iid=str(i), values=values)
        selected = [s for s in old_selection if tree.exists(s)] if select is None else [str(select)]
        if selected:
            tree.selection_set(selected)
            tree.see(selected[0])

    def _edit_selected(self, kind):
        if self._busy:
            return
        selected = self._get_tree(kind).selection()
        if len(selected) == 1:
            self._open_editor(kind, int(selected[0]))

    def _remove_rows(self, kind):
        if self._busy:
            return
        selected = {int(s) for s in self._get_tree(kind).selection()}
        if not selected:
            return
        items = self._task[kind]
        if kind == "joins":
            removed = {items[i]["table"] for i in selected}
            affected = [field for field in self._task["fields"] if field["table"] in removed]
            if affected and not messagebox.askyesno("删除关联表",
                    f"删除这些关联表将同时移除 {len(affected)} 条栏位映射，继续吗？", parent=self):
                return
            self._task["fields"] = [field for field in self._task["fields"] if field["table"] not in removed]
            self._refresh_tree("fields")
        self._task[kind] = [item for i, item in enumerate(items) if i not in selected]
        self._refresh_tree(kind)
        self._display_joins(self._joins_open)
        self._changed()

    def _open_editor(self, kind, index=None):
        if self._busy or self.dialog:
            return
        self.dialog = RowEditor(self, kind, index)

    def _bulk_add(self):
        if not self._busy and self.dialog is None:
            self.dialog = BulkFields(self)

    def _set_row(self, kind, index, row):
        items = self._task[kind]
        if index is None:
            index = len(items)
            items.append(row)
        else:
            old = items[index]
            items[index] = row
            if kind == "joins" and old["table"] != row["table"]:
                for field in self._task["fields"]:
                    if field["table"] == old["table"]:
                        field["table"] = row["table"]
                self._refresh_tree("fields")
        self._refresh_tree(kind, index)
        self._display_joins(self._joins_open)
        self._changed()

    def _update_columns(self):
        names = self.columns.get(self._task.get("table", "").strip(), ())
        self.order_box.configure(values=names)
        self.id_box.configure(values=names)

    def set_tables(self, names):
        self.table_names = tuple(names)
        self.table_box.configure(values=self.table_names)
        if self.dialog:
            self.dialog.update_choices()

    def set_columns(self, table, names):
        self.columns[table] = tuple(names)
        self._update_columns()
        if self.dialog:
            self.dialog.update_choices()

    def clear_metadata(self):
        self.columns.clear()
        self.set_tables(())
        self._update_columns()
        self.invalidate_preview()

    def invalidate_preview(self):
        self.show_preview(None)
        self.show_reply("测试回执", "")

    def show_preview(self, payload):
        self._has_preview = payload is not None
        self._write(self.preview_text, json.dumps(payload, ensure_ascii=False, indent=2)
                    if self._has_preview else "")
        self.preview_text.edit_reset()
        self._preview_state()

    def _preview_state(self):
        enabled = self._has_preview and not self._busy
        self.preview_text.configure(state="normal" if enabled else "disabled")
        self.send_button.state(["!disabled"] if enabled else ["disabled"])

    def show_reply(self, status_text, body):
        self.reply_title.set(status_text)
        self._write(self.reply, body)

    def editor_text(self):
        return self.preview_text.get("1.0", "end-1c")

    def set_busy(self, busy):
        self._busy = busy
        for control in self.controls:
            control.state(["disabled"] if busy else ["!disabled"])
        if self.dialog:
            self.dialog.set_busy(busy)
        self._preview_state()


class RowEditor(tk.Toplevel):
    """One small editor per field or unique lookup; source names may be typed offline."""

    def __init__(self, panel, kind, index):
        super().__init__(panel)
        self.panel, self.kind, self.index = panel, kind, index
        self.columnconfigure(1, weight=1)
        self.transient(panel.winfo_toplevel())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _: self.close())
        self.fields = kind == "fields"
        noun = "栏位" if self.fields else "关联表"
        self.title(("添加" if index is None else "编辑") + noun)
        self.main_table = panel._task["table"].strip()
        self.main_label = "主表" + (f" · {self.main_table}" if self.main_table else "")
        original = panel._task[kind][index] if index is not None else {}
        self.values = {}
        self.widgets = {}
        self.buttons = []

        if self.fields:
            source = original.get("table") or self.main_label
            self._entry("table", "来源表", source, 0, "readonly")
            self._entry("column", "来源栏位", original.get("column", ""), 1)
            self._read_button(1, self._source_table)
            self._entry("key", "JSON 键名", original.get("key", ""), 2, "text")
            self.auto_key = original.get("column", "")
            self.values["column"].trace_add("write", self._suggest_key)
            self.example = tk.StringVar(self)
            ttk.Label(self, textvariable=self.example, wraplength=320).grid(row=3, column=1, columnspan=2, sticky="w")
            self.values["key"].trace_add("write", self._example)
            self._example()
        else:
            self._entry("table", "关联表", original.get("table", ""), 0)
            self._entry("main_column", "主表匹配栏位", original.get("main_column", ""), 1)
            self._read_button(1, lambda: self.main_table)
            self._entry("join_column", "关联表唯一栏位", original.get("join_column", ""), 2)
            self._read_button(2, self._source_table)
            ttk.Label(self, text="以主表为准。未匹配时，关联表的栏位输出 null。", wraplength=340).grid(
                row=3, column=0, columnspan=3, padx=10, sticky="w")
        self.values["table"].trace_add("write", self.update_choices)
        self.update_choices()
        actions = ttk.Frame(self)
        actions.grid(row=4, column=0, columnspan=3, sticky="e", pady=10, padx=8)
        if self.fields and index is None:
            self._action(actions, "添加并继续", lambda: self.save(again=True))
        self._action(actions, "确定", self.save)
        self._action(actions, "取消", self.close)
        self.grab_set()
        self.widgets["column" if self.fields else "table"].focus_set()

    def _entry(self, key, caption, value, row, mode="normal"):
        ttk.Label(self, text=caption).grid(row=row, column=0, sticky="w", padx=10, pady=6)
        var = self.values[key] = tk.StringVar(self, value)
        widget = (ttk.Entry(self, textvariable=var, width=26) if mode == "text"
                  else ttk.Combobox(self, textvariable=var, width=25, state=mode))
        widget.grid(row=row, column=1, sticky="ew", padx=(0, 8), pady=4)
        self.widgets[key] = widget

    def _action(self, parent, caption, callback):
        widget = ttk.Button(parent, text=caption, command=callback)
        self.buttons.append(widget)
        widget.pack(side="left", padx=(5, 0))

    def _read_button(self, row, get_table):
        button = ttk.Button(self, text="读取栏位", command=lambda: self.panel.on_action("columns", get_table()))
        button.grid(row=row, column=2, padx=(0, 8))
        self.buttons.append(button)

    def _source_table(self):
        value = self.values["table"].get().strip()
        return self.main_table if self.fields and value == self.main_label else value

    def _example(self, *_):
        self.example.set("输出键名  " + self.panel._task["prefix"] + self.values["key"].get())

    def _suggest_key(self, *_):
        column = self.values["column"].get()
        if self.values["key"].get() in ("", self.auto_key):
            self.values["key"].set(column)
        self.auto_key = column

    def update_choices(self, *_):
        if self.fields:
            self.widgets["table"].configure(values=[self.main_label] + [j["table"] for j in self.panel._task["joins"]])
            self.widgets["column"].configure(values=self.panel.columns.get(self._source_table(), ()))
        else:
            self.widgets["table"].configure(values=self.panel.table_names)
            self.widgets["main_column"].configure(values=self.panel.columns.get(self.main_table, ()))
            self.widgets["join_column"].configure(values=self.panel.columns.get(self._source_table(), ()))

    def save(self, again=False):
        if self.panel._busy:
            return
        row = {key: var.get().strip() for key, var in self.values.items()}
        if not all(row.values()):
            messagebox.showerror(self.title(), "请填完整本行的表、栏位和对应名称。", parent=self)
            return
        if self.fields:
            if row["table"] == self.main_label:
                row["table"] = ""
            duplicate = any(other["key"] == row["key"] for i, other in enumerate(self.panel._task["fields"]) if i != self.index)
            message = "当前任务已使用这个 JSON 键名。"
        else:
            name = row["table"].casefold()
            duplicate = name == self.main_table.casefold() or any(other["table"].casefold() == name
                for i, other in enumerate(self.panel._task["joins"]) if i != self.index)
            message = "当前任务已使用这个表名。"
        if duplicate:
            messagebox.showerror(self.title(), message, parent=self)
            return
        self.panel._set_row(self.kind, self.index, row)
        if again:
            self.values["column"].set("")
            self.values["key"].set("")
            self.widgets["column"].focus_set()
        else:
            self.close()

    def set_busy(self, busy):
        for widget in (*self.buttons, *self.widgets.values()):
            widget.state(["disabled"] if busy else ["!disabled"])

    def close(self):
        self.panel.dialog = None
        self.destroy()


class BulkFields(tk.Toplevel):
    """Add available columns from one table, with their column names as JSON keys."""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.title("批量添加栏位")
        self.transient(panel.winfo_toplevel())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _: self.close())
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        sources = ttk.Frame(self, padding=(10, 8, 10, 2))
        sources.grid(row=0, column=0, sticky="ew")
        sources.columnconfigure(1, weight=1)
        ttk.Label(sources, text="来源表").grid(row=0, column=0, padx=(0, 6))
        self.tables = [panel._task["table"].strip()] + [j["table"] for j in panel._task["joins"]]
        self.source = ttk.Combobox(sources, width=22, state="readonly",
                                   values=["主表 · " + self.tables[0]] + self.tables[1:])
        self.source.grid(row=0, column=1, sticky="ew")
        self.source.current(0)
        self.source.bind("<<ComboboxSelected>>", self.update_choices)
        self.read = ttk.Button(sources, text="读取栏位",
                               command=lambda: panel.on_action("columns", self.tables[self.source.current()]))
        self.read.grid(row=0, column=2, padx=(6, 0))
        self.tip = tk.StringVar(self)
        ttk.Label(self, textvariable=self.tip, wraplength=360).grid(row=1, column=0, sticky="w", padx=10, pady=5)
        holder = ttk.Frame(self, padding=(10, 0))
        holder.grid(row=2, column=0, sticky="nsew")
        self.listbox = tk.Listbox(holder, height=10, selectmode="extended", exportselection=False)
        scroll = ttk.Scrollbar(holder, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="both", expand=True)
        actions = ttk.Frame(self, padding=8)
        actions.grid(row=3, column=0, sticky="ew")
        self.select_all = ttk.Button(actions, text="全选", command=lambda: self.listbox.selection_set(0, "end"))
        self.select_all.pack(side="left")
        ttk.Button(actions, text="关闭", command=self.close).pack(side="right")
        self.add = ttk.Button(actions, text="添加所选栏位", command=self.save)
        self.add.pack(side="right", padx=4)
        self.update_choices()
        self.grab_set()
        self.listbox.focus_set()

    def update_choices(self, *_):
        columns = self.panel.columns.get(self.tables[self.source.current()])
        taken = {field["key"] for field in self.panel._task["fields"]}
        available = [col for col in (columns or ()) if col not in taken]
        self.listbox.delete(0, "end")
        for col in available:
            self.listbox.insert("end", col)
        if columns is None:
            self.tip.set("点击“读取栏位”以显示这张表的列。")
        elif not available:
            self.tip.set("没有可添加的同名键。使用“添加栏位”可指定其他 JSON 键名。")
        else:
            self.tip.set("按 Ctrl 或 Shift 多选。JSON 键名默认使用栏位名，已占用的键会跳过。")

    def save(self):
        if self.panel._busy:
            return
        selected = self.listbox.curselection()
        if not selected:
            self.tip.set("请先选择要添加的栏位。")
            return
        index = self.source.current()
        table = self.tables[index] if index else ""
        fields = self.panel._task["fields"]
        first = len(fields)
        for item in selected:
            column = self.listbox.get(item)
            fields.append(dict(table=table, column=column, key=column))
        self.panel._refresh_tree("fields", first)
        self.panel._changed()
        self.close()

    def set_busy(self, busy):
        for widget in (self.source, self.read, self.select_all, self.add):
            widget.state(["disabled"] if busy else ["!disabled"])
        self.listbox.configure(state="disabled" if busy else "normal")

    def close(self):
        self.panel.dialog = None
        self.destroy()
