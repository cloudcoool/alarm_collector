"""Poll configured MySQL sources and advance each task only on successful delivery."""

import hashlib
import json
import sqlite3
import time
from collections import deque
from contextlib import closing

import alarm_collector as transport
import mapped_source as source


def validate_config(cfg):
    if not all((cfg.get(key) or "").strip() for key in ("mysql_host", "mysql_database", "mysql_user")):
        raise ValueError("请填写 MySQL 主机、数据库名和用户名。")
    for key, label, minimum, maximum in (
        ("mysql_port", "MySQL 端口", 1, 65535),
        ("mysql_read_timeout", "MySQL 读取超时", 1, 600),
        ("interval", "轮询间隔", 1, None),
        ("send_interval", "最短上报间隔", 0, 3600),
    ):
        try:
            number = int(cfg[key])
            if number < minimum or (maximum is not None and number > maximum):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"请检查{label}的数值范围。") from None
    if cfg.get("start_mode") not in ("latest", "history"):
        raise ValueError("请选择首次采集范围。")
    if not cfg.get("tasks"):
        raise ValueError("请至少添加一个采集任务。")
    identities = set()
    for task in cfg["tasks"]:
        if not isinstance(task.get("name"), str) or not task["name"].strip():
            raise ValueError("请为每个采集任务填写名称。")
        uid = task.get("uid")
        if not uid or uid in identities:
            raise ValueError("任务标识缺失或重复，请重新添加该任务。")
        identities.add(uid)
        try:
            source.validate_task(task)
            transport._check_endpoint(_endpoint(cfg, task))
        except ValueError as exc:
            raise ValueError(f"任务「{task.get('name', '')}」：{exc}") from None


def _endpoint(cfg, task):
    return {"node_url": task.get("node_url") or cfg.get("node_url", ""),
            "node_token": cfg.get("node_token", "")}


def _json(value, *, canonical=False):
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      sort_keys=canonical, separators=(",", ":")).encode("utf-8")


def _stream(cfg, task):
    fields = sorted((item.get("table") or task["table"], item["column"], item["key"])
                    for item in task["fields"])
    joins = sorted((item["table"], item["main_column"], item["join_column"])
                   for item in task.get("joins", ()))
    signature = [task["uid"], cfg["mysql_host"], int(cfg["mysql_port"]), cfg["mysql_database"],
                 task["table"], task.get("id_column", ""), fields, joins, task.get("prefix", ""),
                 _endpoint(cfg, task)["node_url"]]
    return hashlib.sha256(_json(signature)).hexdigest()


def _deliver(endpoint, body):
    status, raw = transport._post_json(endpoint, body)
    if not 200 <= status < 300:
        raise ConnectionError(f"Node-RED 返回 HTTP {status}。")
    if len(raw) > transport._MAX_RECEIPT_BYTES:
        raise ValueError("Node-RED 的回执超过 64 KiB，暂不推进进度。")
    if not raw.strip():
        return
    # Plain text and empty 2xx responses are supported. For JSON object replies,
    # honour the plant flow's explicit application-level success indicator.
    try:
        reply = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        if raw.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{"):
            raise ValueError("Node-RED 的 JSON 回执不完整或无效。") from None
        return
    if isinstance(reply, dict) and "isSuccess" in reply and reply["isSuccess"] is not True:
        raise ValueError("Node-RED 回执 isSuccess 未确认成功。")


def _init_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS mapped_stream (
            stream TEXT PRIMARY KEY, last_id TEXT
        );
        CREATE TABLE IF NOT EXISTS mapped_counts (
            stream TEXT, digest BLOB, n INTEGER NOT NULL,
            PRIMARY KEY (stream, digest)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS mapped_pending (
            seq INTEGER PRIMARY KEY, stream TEXT NOT NULL, body BLOB NOT NULL
        );
        CREATE INDEX IF NOT EXISTS mapped_fifo ON mapped_pending (stream, seq);
        CREATE TEMP TABLE scan_counts (
            digest BLOB PRIMARY KEY, n INTEGER NOT NULL, previous INTEGER NOT NULL
        ) WITHOUT ROWID;
    """)


class _Stopped(Exception):
    pass


def _snapshot(cfg, task, stream, db, stopped):
    # Materialise a scan before sending. Both the old counts and the pending queue
    # survive a failed or interrupted scan. No MySQL cursor is held during HTTP.
    exists = db.execute("SELECT 1 FROM mapped_stream WHERE stream=?", (stream,)).fetchone()
    baseline = not exists and cfg["start_mode"] == "latest"
    db.execute("BEGIN")
    try:
        db.execute("DELETE FROM scan_counts")
        with closing(source.iter_snapshot(cfg, task)) as rows:
            for row in rows:
                if stopped():
                    raise _Stopped
                payload = source.make_payload(task, row)
                digest = hashlib.sha256(_json(payload, canonical=True)).digest()
                counts = db.execute("SELECT n, previous FROM scan_counts WHERE digest=?", (digest,)).fetchone()
                if counts is None:
                    record = db.execute("SELECT n FROM mapped_counts WHERE stream=? AND digest=?",
                                        (stream, digest)).fetchone()
                    n, previous = 1, record[0] if record else 0
                    db.execute("INSERT INTO scan_counts VALUES (?, ?, ?)", (digest, n, previous))
                else:
                    n, previous = counts[0] + 1, counts[1]
                    db.execute("UPDATE scan_counts SET n=? WHERE digest=?", (n, digest))
                if not baseline and n > previous:
                    db.execute("INSERT INTO mapped_pending(stream, body) VALUES (?, ?)",
                               (stream, _json(payload)))
        if stopped():
            raise _Stopped
        db.execute("DELETE FROM mapped_counts WHERE stream=?", (stream,))
        db.execute("INSERT INTO mapped_counts SELECT ?, digest, n FROM scan_counts", (stream,))
        db.execute("INSERT OR IGNORE INTO mapped_stream VALUES (?, NULL)", (stream,))
        db.commit()
    finally:
        if db.in_transaction:
            db.rollback()


class _TaskWorker:
    def __init__(self, cfg, task, db):
        self.cfg = cfg
        self.task = task
        self.db = db
        self.stream = _stream(cfg, task)
        self.endpoint = _endpoint(cfg, task)
        self.by_id = bool(task.get("id_column"))
        self.batch = deque()
        self.validated = False
        self.failures = 0
        self.due = 0
        self.announced = False

    def _read_ids(self):
        record = self.db.execute("SELECT last_id FROM mapped_stream WHERE stream=?", (self.stream,)).fetchone()
        if record is None:
            last = source.latest_id(self.cfg, self.task) if self.cfg["start_mode"] == "latest" else None
            self.db.execute("INSERT INTO mapped_stream VALUES (?, ?)",
                            (self.stream, str(last) if last is not None else None))
        else:
            last = int(record[0]) if record[0] is not None else None
        rows = source.rows_after(self.cfg, self.task, last)
        if not rows and last is not None:
            newest = source.latest_id(self.cfg, self.task)
            if newest is not None and newest < last:
                raise ValueError("最大 ID 小于已保存进度，请检查是否重建了数据表。")
        records = []
        for number, *row in rows:
            if type(number) is not int or (last is not None and number <= last):
                raise ValueError("记录 ID 必须是唯一且递增的整数，请检查关联栏位和索引。")
            records.append((number, row))
            last = number
        self.batch.extend(records)

    def _read_pending(self):
        self.batch.extend(self.db.execute(
            "SELECT seq, body FROM mapped_pending WHERE stream=? ORDER BY seq LIMIT ?",
            (self.stream, source.BATCH_SIZE)))

    def prepare(self, stopped):
        if self.batch:
            return
        if not self.by_id:
            self._read_pending()
            if self.batch:
                return
        if not self.validated:
            source.validate_source(self.cfg, self.task)
            self.validated = True
        if self.by_id:
            self._read_ids()
        else:
            _snapshot(self.cfg, self.task, self.stream, self.db, stopped)
            self._read_pending()

    def send_one(self):
        identifier, data = self.batch[0]
        body = _json(source.make_payload(self.task, data)) if self.by_id else data
        _deliver(self.endpoint, body)
        if self.by_id:
            self.db.execute("UPDATE mapped_stream SET last_id=? WHERE stream=?", (str(identifier), self.stream))
        else:
            self.db.execute("DELETE FROM mapped_pending WHERE stream=? AND seq=?", (self.stream, identifier))
        self.batch.popleft()


def run(cfg, state_path, stop_event, on_log):
    validate_config(cfg)
    interval = int(cfg["interval"])
    spacing = int(cfg["send_interval"])
    next_post = {}
    with transport._single_worker(state_path), closing(sqlite3.connect(state_path, isolation_level=None)) as db:
        _init_db(db)
        workers = deque(_TaskWorker(cfg, task, db) for task in cfg["tasks"])
        while not stop_event.is_set():
            # Resume with the following task after each send, including failures:
            # backlogs sharing one throttled URL alternate instead of monopolising it.
            for _ in range(len(workers)):
                worker = workers[0]
                workers.rotate(-1)
                if stop_event.is_set():
                    return
                if worker.due > time.monotonic():
                    continue
                name = worker.task["name"]
                try:
                    worker.prepare(stop_event.is_set)
                    if stop_event.is_set():
                        return
                    if not worker.announced:
                        on_log(f"「{name}」已读取数据源和采集进度。")
                        worker.announced = True
                    if not worker.batch:
                        worker.due = time.monotonic() + interval
                        worker.failures = 0
                        continue
                    url = worker.endpoint["node_url"]
                    now = time.monotonic()
                    if next_post.get(url, 0) > now:
                        worker.due = next_post[url]
                        continue
                    next_post[url] = now + spacing
                    worker.send_one()
                    worker.failures = 0
                    worker.due = 0
                    on_log(f"「{name}」Node-RED 已接收 1 条记录。")
                    break
                except _Stopped:
                    return
                except (ConnectionError, ValueError, OSError, OverflowError) as exc:
                    delay = min(60, 2 ** min(worker.failures, 6))
                    worker.failures += 1
                    worker.due = time.monotonic() + delay
                    on_log(f"「{name}」{exc} {delay} 秒后重试。")
            else:
                delay = min(worker.due for worker in workers) - time.monotonic()
                stop_event.wait(max(0, min(60, delay)))
