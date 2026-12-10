"""查看或修改当前采集程序上报到 Node-RED 的设备编号。"""

import sys
from alarm_settings import SETTINGS_FILE, load_settings, save_settings


def load_device_id():
    return load_settings()["device_id"] or None


def save_device_id(device_id):
    device_id = device_id.strip()
    cfg = load_settings()
    cfg["device_id"] = device_id
    save_settings(cfg)


def main():
    current = load_device_id()
    print("当前设备编号：{}".format(current or "尚未设置"))
    prompt = "输入新编号（直接回车保留当前编号）：" if current else "输入设备编号（可留空）："
    device_id = input(prompt).strip()
    if device_id:
        save_device_id(device_id)
        print("已保存设备编号：{}".format(device_id))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit("无法读取或保存设备编号（{}）：{}".format(SETTINGS_FILE, error))
    except (EOFError, KeyboardInterrupt):
        sys.exit(1)
