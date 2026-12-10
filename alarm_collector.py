"""Read append-only MySQL alarm records and send them to the factory Node-RED flow."""

import hashlib
import http.client
import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from urllib import error, parse, request

from alarm_settings import DEFAULTS

BATCH_SIZE = 100
COLUMNS = ("code_column", "description_column", "active_column", "inactive_column")


def quote_identifier(name):
    # PyMySQL applies %-formatting whenever execute is passed a parameter tuple.
    if not isinstance(name, str) or not name.strip() or "\0" in name or len(name) > 64:
        raise ValueError("请填写有效的 MySQL 表名和栏位名（单个名称最多 64 个字符）。")
    return "`" + name.replace("`", "``").replace("%", "%%") + "`"


@contextmanager
def open_mysql(cfg, operation="读取数据"):
    try:
        import pymysql
        from alarm_mysql import LegacyAwareConnection
    except ImportError:
        raise ValueError("缺少 MySQL 驱动，请安装项目依赖后重试。") from None
    if not all(cfg.get(k) for k in ("mysql_host", "mysql_user", "mysql_database")):
        raise ValueError("请填写 MySQL 主机、用户名和数据库名。")
    port = int(cfg["mysql_port"])
    if not 1 <= port <= 65535:
        raise ValueError("MySQL 端口必须在 1 到 65535 之间。")
    read_timeout = int(cfg.get("mysql_read_timeout", DEFAULTS["mysql_read_timeout"]))
    if not 1 <= read_timeout <= 600:
        raise ValueError("MySQL 读取超时必须为 1 至 600 秒。")
    stage = "建立会话（握手、登录和初始化）"
    try:
        conn = LegacyAwareConnection(
            host=cfg["mysql_host"], port=port, database=cfg["mysql_database"],
            user=cfg["mysql_user"], password=cfg.get("mysql_password", ""),
            charset="utf8mb4", autocommit=True, connect_timeout=5,
            read_timeout=read_timeout, write_timeout=10,
        )
        with closing(conn):
            stage = operation
            yield conn
    except pymysql.MySQLError as exc:
        number = exc.args[0] if exc.args and isinstance(exc.args[0], int) else 0
        message = f"MySQL {stage}失败（{number}）。"
        if number in (1040, 1053, 1205, 1213, 2002, 2003, 2006, 2013, 2055):
            detail = str(exc).lower()
            if "timed out" in detail or "10060" in detail:
                message += "等待服务器响应超时。"
                if stage in ("读取表名", "查找匹配表名"):
                    message += f"会话已建立，表名查询未在读取时限内返回完整结果（{read_timeout} 秒）。"
            elif "10054" in detail or "connection reset" in detail:
                message += "连接被对端重置。"
            elif number == 2013:
                message += "收到完整响应前连接中断，请结合机台 MySQL 日志排查。"
            raise ConnectionError(message) from None
        hints = {1044: "请核对账号对该数据库的访问权限。", 1045: "请核对密码以及账号允许登录的来源主机。",
                 1049: "数据库名不存在，请确认填写的是 MySQL 库名。", 1130: "MySQL 未授权此来源主机登录。"}
        raise ValueError(message + hints.get(number, "请检查连接信息、权限和表栏位配置。")) from None


def _query(cfg, sql, params=(), *, operation="读取数据"):
    with open_mysql(cfg, operation) as conn, conn.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def test_connection(cfg):
    rows = _query(cfg, "SELECT DATABASE()", operation="确认当前数据库")
    if not rows or not rows[0][0]:
        raise ValueError("MySQL 会话未选择数据库，请核对数据库名称。")
    return rows[0][0]


def list_tables(cfg):
    return [r[0] for r in _query(cfg, "SHOW TABLES", operation="读取表名")]


def search_tables(cfg, keyword):
    keyword = keyword.strip()
    if not keyword:
        raise ValueError("请输入表名关键字，例如 alarm。")
    # LIKE treats backslash, percent and underscore specially in its pattern.
    # Escape them as literal table name characters; the driver quotes the SQL value.
    literal = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = _query(cfg, "SHOW TABLES LIKE %s", ("%" + literal + "%",),
                  operation="查找匹配表名")
    return [row[0] for row in rows]


def list_columns(cfg):
    table = quote_identifier(cfg["table"])
    return [r[0] for r in _query(cfg, f"SHOW COLUMNS FROM {table}", operation="读取指定表的栏位")]


def _preview_order(cfg):
    active = cfg.get("active_column")
    if not active:
        raise ValueError("请选择发生时间栏位，再预览最近的警报。")
    order = f"{quote_identifier(active)} DESC"
    record_id = cfg.get("id_column")
    if record_id and record_id != active:
        order += f", {quote_identifier(record_id)} DESC"
    return order


def preview_table(cfg):
    table = quote_identifier(cfg["table"])
    order = _preview_order(cfg)
    with open_mysql(cfg, "预览原始表数据") as conn, conn.cursor() as cursor:
        cursor.execute(f"SELECT * FROM {table} ORDER BY {order} LIMIT 20", ())
        columns = [column[0] for column in cursor.description]
        return columns, list(cursor.fetchall())


def validate_id_column(cfg):
    name = cfg["id_column"]
    args = (cfg["mysql_database"], cfg["table"])
    column = _query(cfg, "SELECT DATA_TYPE, IS_NULLABLE FROM information_schema.COLUMNS "
                         "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND COLUMN_NAME = %s",
                    args + (name,))
    if not column or column[0][0].lower() not in ("tinyint", "smallint", "mediumint", "int", "bigint") or column[0][1] != "NO":
        raise ValueError("递增 ID 栏位需要是不可为空的整数栏位。也可以留空，使用四栏比对。")
    indexes = _query(cfg, "SELECT INDEX_NAME FROM information_schema.STATISTICS "
                          "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND NON_UNIQUE = 0 "
                          "GROUP BY INDEX_NAME HAVING COUNT(*) = 1 AND MAX(COLUMN_NAME) = %s",
                     args + (name,))
    if not indexes:
        raise ValueError("递增 ID 栏位需要单栏唯一索引或主键。也可以留空，使用四栏比对。")


def _columns(cfg):
    return ", ".join(quote_identifier(cfg[k]) for k in COLUMNS)


def latest_id(cfg):
    col, table = quote_identifier(cfg["id_column"]), quote_identifier(cfg["table"])
    return _query(cfg, f"SELECT MAX({col}) FROM {table}")[0][0]


def rows_after(cfg, last_id):
    col, table = quote_identifier(cfg["id_column"]), quote_identifier(cfg["table"])
    where = "" if last_id is None else f"WHERE {col} > %s"
    params = () if last_id is None else (last_id,)
    return _query(cfg, f"SELECT {col}, {_columns(cfg)} FROM {table} {where} "
                       f"ORDER BY {col} LIMIT {BATCH_SIZE}", params)


def rows_without_id(cfg):
    # An unbuffered cursor keeps a large alarm history out of application memory.
    with open_mysql(cfg) as conn:
        from pymysql.cursors import SSCursor
        active, inactive = (quote_identifier(cfg[k]) for k in COLUMNS[2:])
        table = quote_identifier(cfg["table"])
        sql = (f"SELECT {_columns(cfg)} FROM {table} ORDER BY {active}, "
               f"CASE WHEN {inactive} IS NULL OR CAST({inactive} AS CHAR) = '' "
               f"THEN 0 ELSE 1 END, {inactive}")
        with conn.cursor(SSCursor) as cursor:
            cursor.execute(sql, ())
            try:
                for row in cursor:
                    yield row
            finally:
                # SSCursor.close drains unread packets. This connection is dedicated
                # to one SELECT and is closed next, so discard unread packets on stop.
                if cursor._result is not None:
                    cursor._result.unbuffered_active = False


def _digest(parts):
    data = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def stream_key(cfg):
    # Credential rotation, interval changes and first-start policy do not rewind a stream.
    keys = ("mysql_host", "mysql_port", "mysql_database", "table", "id_column", *COLUMNS)
    source = [str(cfg.get(k, "")) for k in keys]
    return _digest(source + [(cfg.get("device_id") or "").strip(), str(cfg.get("node_url", ""))])


def _timestamp(value, required):
    s = "" if value is None else str(value).strip()
    if not s or s in ("0000-00-00", "0000-00-00 00:00:00", "0000-00-00 00:00:00.000000"):
        if required:
            raise ValueError("记录缺少原始发生时间，请检查发生栏位及解除记录。")
        return ""
    try:
        if len(s) < 16 or s[10] not in ("T", " "):
            raise ValueError
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise ValueError("记录中的时间无法解析，请提供含日期和时分秒的 MySQL 时间。") from None
    return dt.isoformat(sep=" ", timespec="microseconds" if dt.microsecond else "seconds")


def make_payload(cfg, row, record_id=None):
    code, description, active, inactive = row
    if code is None or not str(code).strip():
        raise ValueError("记录缺少警报码，请检查警报码栏位。")
    code = str(code).strip()
    active, inactive = _timestamp(active, required=True), _timestamp(inactive, required=False)
    identity = [str(record_id)] if record_id is not None else [code, active, inactive]
    return {
        "strRandomKey": _digest([stream_key(cfg), *identity])[:32],
        "strEqpId": (cfg.get("device_id") or "").strip(), "strAlarmId": code,
        "strAlarmDes": "" if description is None else str(description),
        "strActiveTime": active, "strInactiveTime": inactive,
        "dtCallTime": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def preview(cfg):
    table = quote_identifier(cfg["table"])
    order = _preview_order(cfg)
    fields = f"{quote_identifier(cfg['id_column'])}, " if cfg.get("id_column") else ""
    rows = _query(cfg, f"SELECT {fields}{_columns(cfg)} FROM {table} ORDER BY {order} LIMIT 1")
    if not rows:
        return None
    row = rows[0]
    if cfg.get("id_column"):
        return make_payload(cfg, row[1:], row[0])
    return make_payload(cfg, row)


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _check_endpoint(cfg):
    url = cfg.get("node_url", "")
    try:
        parts = parse.urlsplit(url)
        valid = (parts.scheme in ("http", "https") and parts.hostname and
                 parts.username is None and parts.password is None and not parts.fragment and
                 parts.port != 0 and not any(c.isspace() or ord(c) < 32 for c in url))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("请输入完整的 HTTP 或 HTTPS 接口地址，勿在 URL 中填写用户名或密码。")
    token = cfg.get("node_token", "")
    if token and (not token.isascii() or any(not 33 <= ord(c) < 127 for c in token)):
        raise ValueError("接口令牌含无效字符。")


_MAX_RECEIPT_BYTES = 65536


def _post_json(cfg, body, *, read_error_body=False):
    _check_endpoint(cfg)
    headers = {"Content-Type": "application/json; charset=utf-8", "Accept": "application/json"}
    if cfg.get("node_token"):
        headers["Authorization"] = "Bearer " + cfg["node_token"]
    req = request.Request(cfg["node_url"], data=body, headers=headers, method="POST")
    opener = request.build_opener(request.ProxyHandler({}), _NoRedirect)
    try:
        try:
            response = opener.open(req, timeout=10)
        except error.HTTPError as exc:
            response = exc
        with response:
            status = response.code
            if not read_error_body and not 200 <= status < 300:
                return status, b""
            return status, response.read(_MAX_RECEIPT_BYTES + 1)
    except (OSError, http.client.HTTPException):
        raise ConnectionError("Node-RED 连接失败或接收超时。") from None


def send_preview(cfg, editor_text):
    """Send the exact UTF-8 editor contents once, without affecting collection state."""
    def reject_constant(token):
        raise ValueError(f"JSON 中的 {token} 不是有效的数值。")

    try:
        value = json.loads(editor_text, parse_constant=reject_constant)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 格式错误，第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}") from None
    if not isinstance(value, dict):
        raise ValueError("请在预览框中输入一个 JSON 对象。")
    status, raw = _post_json(cfg, editor_text.encode("utf-8"), read_error_body=True)
    reply = raw[:_MAX_RECEIPT_BYTES].decode("utf-8-sig", errors="replace")
    if len(raw) > _MAX_RECEIPT_BYTES:
        reply += "\n（回执超过 64 KiB，仅显示开头部分。）"
    return status, reply


def deliver(cfg, payload):
    status, raw = _post_json(cfg, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    if not 200 <= status < 300:
        if status >= 500 or status in (408, 429):
            raise ConnectionError(f"Node-RED 暂时未确认（HTTP {status}）。") from None
        raise ValueError(f"Node-RED 请求失败（HTTP {status}），请检查接口和授权。") from None
    try:
        if len(raw) > _MAX_RECEIPT_BYTES:
            raise ValueError
        receipt = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        raise ValueError("Node-RED 回执不是有效的 JSON，当前记录未推进。") from None
    if not isinstance(receipt, dict) or receipt.get("isSuccess") is not True or receipt.get("strRandomKey") != payload["strRandomKey"]:
        raise ValueError("Node-RED 未返回匹配的成功回执（isSuccess 和 strRandomKey），当前记录未推进。")


def poll_ids(cfg, db, stream, stop_event, on_log, send=None):
    db.execute("CREATE TABLE IF NOT EXISTS id_progress (stream TEXT PRIMARY KEY, last_id TEXT)")
    current = db.execute("SELECT last_id FROM id_progress WHERE stream = ?", (stream,)).fetchone()
    if current is None:
        last = latest_id(cfg) if cfg["start_mode"] == "latest" else None
        db.execute("INSERT INTO id_progress VALUES (?, ?)", (stream, None if last is None else str(last)))
    else:
        last = None if current[0] is None else int(current[0])
    rows = rows_after(cfg, last)
    if not rows and last is not None:
        newest = latest_id(cfg)
        if newest is not None and newest < last:
            raise ValueError("表中的最大 ID 小于已保存进度，请检查表是否重建或编号是否重置。")
    sent = 0
    for number, *row in rows:
        if stop_event.is_set():
            break
        if not isinstance(number, int) or (last is not None and number <= last):
            raise ValueError("源记录的 ID 应为唯一且持续递增的整数。")
        try:
            payload = make_payload(cfg, row, number)
        except ValueError as exc:
            raise ValueError(f"源记录 ID {number}：{exc}") from None
        if send is None:
            deliver(cfg, payload)
        else:
            send(payload)
        db.execute("UPDATE id_progress SET last_id = ? WHERE stream = ?", (str(number), stream))
        sent += 1
        last = number
    return sent


@contextmanager
def _single_worker(state_path):
    lock_path = Path(str(state_path) + ".lock")
    with lock_path.open("a+b") as guard:
        if os.name == "nt":
            import msvcrt
            guard.seek(0)
            try:
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise ValueError("已有采集程序正在使用此进度文件。") from None
        else:
            import fcntl
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("已有采集程序正在使用此进度文件。") from None
        yield  # Closing the file also releases the OS lock after a process exit.


class _StopCollection(Exception):
    pass


def run(cfg, state_path, stop_event, on_log):
    from alarm_snapshot import poll_snapshot
    _check_endpoint(cfg)
    interval = int(cfg["interval"])
    if interval < 1 or cfg["start_mode"] not in ("history", "latest"):
        raise ValueError("轮询间隔必须为正整数，并需选择有效的首次采集范围。")
    spacing = int(cfg.get("send_interval", 0))
    if not 0 <= spacing <= 3600:
        raise ValueError("发送间隔应为 0 至 3600 秒。")
    _columns(cfg)
    quote_identifier(cfg["table"])
    stream = stream_key(cfg)
    with _single_worker(state_path), closing(sqlite3.connect(state_path, isolation_level=None)) as db:
        checked = False
        attempts = 0
        first_pass = True
        next_post = 0.0

        def send(payload):
            nonlocal next_post
            if stop_event.wait(max(0.0, next_post - time.monotonic())):
                raise _StopCollection
            next_post = time.monotonic() + spacing
            deliver(cfg, payload)

        while not stop_event.is_set():
            try:
                if cfg["id_column"]:
                    if not checked:
                        validate_id_column(cfg)
                        checked = True
                    sent = poll_ids(cfg, db, stream, stop_event, on_log, send)
                else:
                    with closing(rows_without_id(cfg)) as rows:
                        sent = poll_snapshot(db, stream, rows, cfg["start_mode"],
                                             lambda row: make_payload(cfg, row),
                                             send, stop_event.is_set)
                if sent:
                    on_log(f"Node-RED 已确认接收 {sent} 条警报记录。")
                elif first_pass and not stop_event.is_set():
                    on_log("已读取机台警报表并载入采集进度，正在等待新记录。")
                first_pass = False
                attempts = 0
                delay = 0 if cfg["id_column"] and sent == BATCH_SIZE else interval
            except _StopCollection:
                break
            except ConnectionError as exc:
                delay = min(60, 2 ** min(attempts, 6))
                attempts += 1
                on_log(f"{exc} {delay} 秒后重试。")
            stop_event.wait(delay)
