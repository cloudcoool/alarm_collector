"""Shared settings for the Windows alarm collector and the device-ID utility."""

import base64
import ctypes
import json
import os
import sys
import tempfile
from ctypes import wintypes
from pathlib import Path


APP_DIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
SETTINGS_FILE = APP_DIR / "collector_v2.json"
STATE_FILE = APP_DIR / "collector_v2.sqlite3"
DEFAULTS = {
    "device_id": "", "node_url": "", "node_token": "",
    "mysql_host": "", "mysql_port": 3306, "mysql_read_timeout": 30, "mysql_database": "scadadata",
    "mysql_user": "", "mysql_password": "", "table": "", "id_column": "",
    "code_column": "", "description_column": "", "active_column": "", "inactive_column": "",
    "interval": 5, "send_interval": 3, "start_mode": "latest",
    "mode": "mapped", "tasks": [],
}
_SECRETS = ("mysql_password", "node_token")


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _protect(data, decrypt=False):
    """Use Windows DPAPI for the current Windows user."""
    if os.name != "nt":
        raise ValueError("保存或读取连接密码需要 Windows 用户凭据保护。")
    buf = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.cast(buf, ctypes.c_void_p))
    result = _Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    call = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    call.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                     ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    call.restype = wintypes.BOOL
    if not call(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ValueError("当前 Windows 账户无法处理配置中的凭据。")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(result.data)


def load_settings():
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return DEFAULTS.copy()
    if not isinstance(data, dict):
        raise ValueError("配置文件格式错误。")
    cfg = DEFAULTS.copy()
    for key in cfg:
        value = data.get("strEqpId" if key == "device_id" else key, DEFAULTS[key])
        if key in _SECRETS and value:
            if not isinstance(value, str) or not value.startswith("dpapi:"):
                raise ValueError("配置中的凭据格式错误。")
            value = _protect(base64.b64decode(value[6:], validate=True), decrypt=True).decode("utf-8")
        cfg[key] = value
    if cfg["mode"] not in ("mapped", "alarm") or not isinstance(cfg["tasks"], list):
        raise ValueError("配置中的采集模式或任务列表无效。")
    return cfg


def save_settings(cfg):
    data = {key: cfg.get(key, default) for key, default in DEFAULTS.items()}
    data["strEqpId"] = (data.pop("device_id") or "").strip()
    for key in _SECRETS:
        if data[key]:
            encrypted = _protect(data[key].encode("utf-8"))
            data[key] = "dpapi:" + base64.b64encode(encrypted).decode("ascii")
    pending = tempfile.NamedTemporaryFile(dir=SETTINGS_FILE.parent, delete=False, mode="w", encoding="utf-8")
    try:
        with pending:
            json.dump(data, pending, ensure_ascii=False, indent=2)
            pending.write("\n")
            pending.flush()
            os.fsync(pending.fileno())
        os.replace(pending.name, SETTINGS_FILE)
    finally:
        Path(pending.name).unlink(missing_ok=True)
