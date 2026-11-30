"""从 ``globalvars_structure_fixed.json`` 重建 App_Demo2/demo_test.json。

场景文件若在编辑器里被意外截断（只剩半行 JSON），可用本脚本恢复一份等价场景：
变量 tag / NodeId / 分组 / 类型来自同一台设备的 OPC UA 浏览结果，
图元与两条 bindings 按 App_Demo2 演示需要写死。

用法：.venv/Scripts/python.exe tools/restore_demo_scene.py
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "globalvars_structure_fixed.json"
DST = ROOT / "App_Demo2" / "demo_test.json"
BACKUP = DST.with_suffix(".json.truncated")

# 原场景把这 5 个结构体节点当作普通变量（不再展开成员），保留该口径。
STRUCT_VARS = {
    "Alarms2HMII", "asManualServo", "asServoStatus",
    "aWorkstationSrcPosition", "boxInfoOnWorkstation",
}
TYPE_MAP = {
    "Boolean": "Bool", "Int16": "Int16", "UInt16": "UInt16",
    "UInt32": "UInt32", "Byte": "UInt8", "Double": "Float64",
    "Float": "Float32", "String": "String", "ST_AlarmShow": "String",
}

ITEMS = [
    {
        "id": 1, "name": "矩形_1", "type": "rect",
        "parent_id": 0, "children_ids": [], "group_id": 0,
        "center_pos": {"x": -455.789, "y": -38.938},
        "origin_pos": {"x": -455.789, "y": -38.938},
        "width": 400.0, "height": 240.0, "rotate": 0.0,
        "style": {"stroke": "#000000", "strokeWidth": 2, "fill": True,
                  "fill_color": "#919191", "opacity": 255,
                  "cornerRadius": 0.0, "font_size": 10},
        "zValue": 1.0,
        "bindings": {"visible": {"tag": "GlobalVars.GVL_HMI.btn_start",
                                 "apply": "bool", "mode": "r"}},
    },
    {
        "id": 2, "name": "控件_2", "type": "widget",
        "parent_id": 0, "children_ids": [], "group_id": 0,
        "center_pos": {"x": 113.54, "y": -122.124},
        "origin_pos": {"x": 113.54, "y": -122.124},
        "width": 676.637168141593, "height": 61.061946902654824,
        "rotate": 0.0,
        "style": {"stroke": "#000000", "strokeWidth": 2, "fill": True,
                  "fill_color": "#919191", "opacity": 255,
                  "cornerRadius": 0.0, "font_size": 10},
        "zValue": 2.0, "widgetType": "label", "widgetText": "",
        "widgetFontSize": 28, "widgetFontFamily": "",
        "widgetColor": "#000000", "widgetBackground": "#ffffff",
        "bindings": {"widgetText": {"tag": "GlobalVars.GVL_HMI.current_task",
                                    "apply": "text", "mode": "r"}},
    },
]


def main() -> int:
    data = json.loads(SRC.read_text(encoding="utf-8"))
    endpoint = data.get("endpoint", "opc.tcp://192.168.1.88:4840")
    counter = {"v": 0, "g": 0}

    def next_id(prefix: str) -> str:
        counter[prefix] += 1
        return f"{prefix}{counter[prefix]}"

    def make_var(node: dict, group_path: str) -> dict:
        dtype = str(node.get("data_type") or "String")
        return {
            "name": node.get("name", ""),
            "connection": endpoint,
            "type": TYPE_MAP.get(dtype, "String"),
            "length": 1,
            "address": node.get("node_id", ""),
            "poll_ms": "100ms",
            "poll_mode": "循环使用",
            "log": "<未定义>", "log_period": "1s", "log_mode": "循环选择",
            "high_limit": "<无限制>", "high_alarm": False,
            "low_limit": "<无限制>", "low_alarm": False,
            "linear": False, "plc_min": 0.0, "plc_max": 0.0,
            "hmi_max": 100.0, "access": "rw" if node.get("writable") else "r",
            "unit": "", "note": node.get("path", ""),
            "array_count": 1, "id": next_id("v"),
        }

    def build_group(node: dict, path: str) -> dict:
        group: dict = {
            "id": next_id("g"), "name": node.get("name", ""),
            "variables": [], "groups": [],
        }
        for child in node.get("children", ()):
            name = child.get("name", "")
            scalar = (child.get("node_class") == "Variable"
                      or name in STRUCT_VARS or bool(child.get("data_type")))
            if scalar:
                group["variables"].append(make_var(child, path))
            else:
                group["groups"].append(
                    build_group(child, f"{path}.{name}" if path else name))
        return group

    root = build_group(data, "")
    root["id"] = "g1"
    scene = {
        "variables": {"groups": [root]},
        "sceneRect": {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0},
        "items": ITEMS,
    }

    if DST.exists():
        try:
            json.loads(DST.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            shutil.copy2(DST, BACKUP)
            print(f"已备份截断文件 → {BACKUP.name}")
    DST.write_text(json.dumps(scene, ensure_ascii=False, indent=4) + "\n",
                   encoding="utf-8")
    print(f"已重建 {DST.name}：变量 {counter['v']} 个，分组 {counter['g']} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
