"""Read a configurable projection from a MySQL main table and optional lookup tables."""

import base64
import math
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from alarm_collector import BATCH_SIZE, _query, open_mysql, quote_identifier


def validate_task(task):
    """Validate a mapping without connecting to MySQL or requiring a destination URL."""
    main = task.get("table")
    quote_identifier(main)
    for option in ("id_column", "order_column"):
        if task.get(option):
            quote_identifier(task[option])
    tables = {main}
    for join in task.get("joins", []):
        table = join["table"]
        quote_identifier(table)
        if table.casefold() in {name.casefold() for name in tables}:
            raise ValueError(f"关联表「{table}」重复；一个任务内每个表只能使用一次。")
        quote_identifier(join["main_column"])
        quote_identifier(join["join_column"])
        tables.add(table)

    if not task.get("fields"):
        raise ValueError("请至少添加一个要上报的栏位。")
    prefix = task.get("prefix", "")
    if not isinstance(prefix, str):
        raise ValueError("JSON 键名前缀须为文本。")
    names = set()
    for index, field in enumerate(task["fields"], 1):
        table = field.get("table") or main
        if table not in tables:
            raise ValueError(f"第 {index} 个栏位引用了未配置的表「{table}」。")
        quote_identifier(field.get("column"))
        key = field.get("key")
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"请填写第 {index} 个栏位的 JSON 键名。")
        name = prefix + key
        if name in names:
            raise ValueError(f"JSON 键名「{name}」重复，请为不同栏位指定不同键名。")
        names.add(name)


def _column(table, column):
    return f"{quote_identifier(table)}.{quote_identifier(column)}"


def _source_sql(task):
    main = task["table"]
    parts = [quote_identifier(main)]
    for join in task.get("joins", []):
        table = join["table"]
        left = _column(main, join["main_column"])
        right = _column(table, join["join_column"])
        parts.append(f"LEFT JOIN {quote_identifier(table)} ON {left} = {right}")
    return " ".join(parts)


def _projection(task):
    return ", ".join(_column(f.get("table") or task["table"], f["column"])
                     for f in task["fields"])


def _order(task, direction):
    names = dict.fromkeys((task.get("order_column"), task.get("id_column")))
    terms = [f"{_column(task['table'], name)} {direction}" for name in names if name]
    return " ORDER BY " + ", ".join(terms) if terms else ""


_INTEGERS = {"tinyint", "smallint", "mediumint", "int", "bigint"}


def _key_info(cursor, database, table, column):
    cursor.execute("SELECT DATA_TYPE, IS_NULLABLE, COLLATION_NAME "
                   "FROM information_schema.COLUMNS "
                   "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND COLUMN_NAME = %s",
                   (database, table, column))
    row = cursor.fetchone()
    if not row:
        raise ValueError(f"找不到关联或进度使用的栏位「{table}.{column}」，请核对名称和读取权限。")
    return row


def _check_unique(cursor, database, table, column):
    # Count all parts of each unique index, including the parts other than 'column'.
    cursor.execute("SELECT INDEX_NAME FROM information_schema.STATISTICS "
                   "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND NON_UNIQUE = 0 "
                   "GROUP BY INDEX_NAME HAVING COUNT(*) = 1 AND MAX(COLUMN_NAME) = %s LIMIT 1",
                   (database, table, column))
    if cursor.fetchone() is None:
        raise ValueError(f"「{table}.{column}」需要单栏主键或唯一索引，请检查选用的栏位。")


def _check_keys(cursor, database, task):
    main = task["table"]
    record_id = task.get("id_column")
    if record_id:
        dtype, nullable, _ = _key_info(cursor, database, main, record_id)
        if dtype.lower() not in _INTEGERS or nullable != "NO":
            raise ValueError(f"递增 ID「{main}.{record_id}」需要是不可为空的整数栏位。")
        _check_unique(cursor, database, main, record_id)
    for join in task.get("joins", []):
        table = join["table"]
        left_type, _, left_collation = _key_info(cursor, database, main, join["main_column"])
        right_type, _, right_collation = _key_info(cursor, database, table, join["join_column"])
        # A numeric-to-text comparison can match several distinct unique strings
        # (e.g. '1' and '01'). Prevent implicit conversions that invalidate uniqueness.
        types = {left_type.lower(), right_type.lower()}
        compatible = len(types) == 1 or types <= _INTEGERS or types <= {"char", "varchar"}
        if not compatible or left_collation != right_collation:
            raise ValueError(f"「{main}.{join['main_column']}」和「{table}.{join['join_column']}」"
                             "需要使用相容的类型和相同的排序规则，以保证每条主记录至多匹配一行。")
        _check_unique(cursor, database, table, join["join_column"])


def validate_source(cfg, task):
    validate_task(task)
    with open_mysql(cfg, "验证采集栏位和关联条件") as conn, conn.cursor() as cursor:
        _check_keys(cursor, cfg["mysql_database"], task)
        cursor.execute(f"SELECT {_projection(task)} FROM {_source_sql(task)}"
                       f"{_order(task, 'ASC')} LIMIT 0", ())


def _json_value(value):
    if value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("栏位中有 JSON 无法表示的非有限数值。")
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        # MySQL TIME includes signed intervals and hours beyond 23.
        micros = value // timedelta(microseconds=1)
        seconds, fraction = divmod(abs(micros), 1000000)
        hours, seconds = divmod(seconds, 3600)
        minutes, seconds = divmod(seconds, 60)
        sign = "-" if micros < 0 else ""
        suffix = f".{fraction:06d}" if fraction else ""
        return f"{sign}{hours:02}:{minutes:02}:{seconds:02}{suffix}"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(value).decode("ascii")
    raise ValueError(f"不支持将栏位类型 {type(value).__name__} 转换为 JSON。")


def _keys(task):
    return [task.get("prefix", "") + field["key"] for field in task["fields"]]


def make_payload(task, row):
    names = _keys(task)
    if len(row) != len(names):
        raise ValueError("读取到的栏位数与映射不符。")
    return {name: _json_value(value) for name, value in zip(names, row)}


def _preview(cfg, task, limit):
    validate_task(task)
    sql = f"SELECT {_projection(task)} FROM {_source_sql(task)}{_order(task, 'DESC')} LIMIT {limit}"
    with open_mysql(cfg, "预览采集数据") as conn, conn.cursor() as cursor:
        _check_keys(cursor, cfg["mysql_database"], task)
        cursor.execute(sql, ())
        return [make_payload(task, row) for row in cursor.fetchall()]


def preview(cfg, task):
    rows = _preview(cfg, task, 1)
    return rows[0] if rows else None


def preview_rows(cfg, task):
    payloads = _preview(cfg, task, 20)
    return _keys(task), [tuple(payload.values()) for payload in payloads]


def latest_id(cfg, task):
    core = f"SELECT MAX({quote_identifier(task['id_column'])}) FROM {quote_identifier(task['table'])}"
    return _query(cfg, core, operation="读取主表最大 ID")[0][0]


def rows_after(cfg, task, last):
    record_id = _column(task["table"], task["id_column"])
    sql = f"SELECT {record_id}, {_projection(task)} FROM {_source_sql(task)}"
    params = ()
    if last is not None:
        sql += f" WHERE {record_id} > %s"
        params = (last,)
    sql += f" ORDER BY {record_id} ASC LIMIT {BATCH_SIZE}"
    return _query(cfg, sql, params, operation="读取新增采集数据")


def iter_snapshot(cfg, task):
    from pymysql.cursors import SSCursor

    sql = f"SELECT {_projection(task)} FROM {_source_sql(task)}{_order(task, 'ASC')}"
    with open_mysql(cfg, "扫描采集数据") as conn, conn.cursor(SSCursor) as cursor:
        cursor.execute(sql, ())
        try:
            yield from cursor
        finally:
            # This connection is dedicated to the scan. Avoid draining the full result on stop.
            if cursor._result is not None:
                cursor._result.unbuffered_active = False
