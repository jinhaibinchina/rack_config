"""变量管理的数据模型：变量组 / 变量表，存 page JSON 顶层 ``variables``。

设计边界（与 ``g_binding.py`` 一致）：

* 这里是**设计数据**：变量名、连接、地址、数据类型、采集参数、告警上下限。
  不采集实时值、不碰 PLC，也不写任何图元字段。
* 图元绑定仍然只存自由字符串 tag；变量名与 tag 同名时形成闭环——属性面板
  自动补全、变量表「引用」列显示被几个图元绑定。
* 未编辑过的页面**不写** ``variables`` 键。``GraphicsScene.page_data()`` 会
  原样带出 ``_header``，因此只要面板不提交，page JSON 逐字段 round-trip 不变。

落盘形态::

    "variables": {
        "groups": [
            {"id": "g1", "name": "变量组_1", "variables": [
                {"id": "v1", "name": "4x 0", "connection": "连接_1",
                 "type": "Int16", "address": "4x.0", "poll_ms": "100ms", ...}
            ]}
        ]
    }

字段缺失时读成默认值只用于显示；只有用户真正编辑后才把完整记录写回页面。
"""

from __future__ import annotations

import copy
import csv
import json
import os
from collections import Counter
from typing import Iterator

# ---------------------------------------------------------------------------
# 字段 / 选项定义（与组态软件变量表对齐）
# ---------------------------------------------------------------------------
FIELD_LABELS: dict[str, str] = {
    "index": "序号",
    "name": "名称",
    "connection": "连接",
    "type": "数据类型",
    "length": "长度",
    "array_count": "数组数量",
    "address": "地址",
    "poll_ms": "采集周期",
    "poll_mode": "采集模式",
    "log": "数据记录",
    "log_period": "记录周期",
    "log_mode": "记录方式",
    "high_limit": "上限",
    "high_alarm": "上限报警",
    "low_limit": "下限",
    "low_alarm": "下限报警",
    "linear": "线性转换",
    "plc_min": "PLC线性下限",
    "plc_max": "PLC线性上限",
    "hmi_max": "HMI线性上限",
    "access": "读写",
    "unit": "单位",
    "refs": "引用",
    "note": "备注",
}

#: 表格列顺序；``index`` / ``refs`` 是派生列，不落盘。
COLUMNS: tuple[str, ...] = tuple(FIELD_LABELS)
STORED_FIELDS: tuple[str, ...] = tuple(
    key for key in COLUMNS if key not in ("index", "refs"))

TYPE_CHOICES: tuple[str, ...] = (
    "Bool", "Int8", "UInt8", "Int16", "UInt16", "Int32", "UInt32",
    "Int64", "UInt64", "Float32", "Float64", "String",
)
POLL_CHOICES: tuple[str, ...] = (
    "100ms", "200ms", "500ms", "1s", "2s", "5s", "10s", "60s", "<不采集>",
)
POLL_MODES: tuple[str, ...] = ("循环使用", "变化上报", "按需采集")
LOG_CHOICES: tuple[str, ...] = ("<未定义>", "启用", "禁用")
LOG_MODES: tuple[str, ...] = ("循环选择", "变化记录", "不记录")
BOOL_FIELDS: frozenset[str] = frozenset(
    ("high_alarm", "low_alarm", "linear"))
ACCESS_LABELS: dict[str, str] = {"r": "只读", "w": "只写", "rw": "读写"}
ACCESS_VALUES: dict[str, str] = {v: k for k, v in ACCESS_LABELS.items()}
INT_FIELDS: frozenset[str] = frozenset(("length", "array_count"))
FLOAT_FIELDS: frozenset[str] = frozenset(("plc_min", "plc_max", "hmi_max"))
UNLIMITED = "<无限制>"
UNDEFINED = "<未定义>"

DEFAULT_CONNECTIONS: tuple[str, ...] = ("连接_1", "连接_2", "本地")
DEFAULT_VARIABLE: dict = {
    "name": "",
    "connection": "连接_1",
    "type": "Int16",
    "length": 2,
    "array_count": 1,
    "address": "",
    "poll_ms": "100ms",
    "poll_mode": "循环使用",
    "log": UNDEFINED,
    "log_period": "1s",
    "log_mode": "循环选择",
    "high_limit": UNLIMITED,
    "high_alarm": False,
    "low_limit": UNLIMITED,
    "low_alarm": False,
    "linear": False,
    "plc_min": 0.0,
    "plc_max": 0.0,
    "hmi_max": 100.0,
    "access": "rw",
    "unit": "",
    "note": "",
}

MAX_GROUPS = 128
MAX_VARIABLES_PER_GROUP = 512

#: OPC UA 内建类型名（VariantType.name）→ 变量模型数据类型。
#: Float 是 32 位、Double 是 64 位；SByte/Byte 对应 Int8/UInt8。
#: 不在表内的类型（DateTime / Guid / 自定义 UDT…）原样传给 normalize，
#: 由它回退到缺省 Int16，不让脏数据进模型。
OPCUA_TYPE_MAP: dict[str, str] = {
    "Boolean": "Bool",
    "SByte": "Int8",
    "Byte": "UInt8",
    "Int16": "Int16",
    "UInt16": "UInt16",
    "Int32": "Int32",
    "UInt32": "UInt32",
    "Int64": "Int64",
    "UInt64": "UInt64",
    "Float": "Float32",
    "Double": "Float64",
    "String": "String",
}

# CSV 用英文字段键做表头，同时兼容中文表头导入。
CSV_FIELDS: tuple[str, ...] = ("group",) + STORED_FIELDS
_CSV_ALIASES: dict[str, str] = {v: k for k, v in FIELD_LABELS.items()}
_CSV_ALIASES["变量组"] = "group"


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on", "开", "是")


def _as_int(value, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(float(str(value).strip())))
    except (TypeError, ValueError):
        return default


def _as_float(value, default: float = 0.0) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def normalize_variable(raw: dict | None) -> dict:
    """把任意来源的变量记录补成完整字段；不产生 ``id``（由 store 分配）。"""
    raw = raw if isinstance(raw, dict) else {}
    out: dict = {}
    for key in STORED_FIELDS:
        value = raw.get(key, DEFAULT_VARIABLE[key])
        if key in BOOL_FIELDS:
            out[key] = _as_bool(value)
        elif key in INT_FIELDS:
            out[key] = _as_int(value, int(DEFAULT_VARIABLE[key]), 1 if key == "array_count" else 0)
        elif key in FLOAT_FIELDS:
            out[key] = _as_float(value, float(DEFAULT_VARIABLE[key]))
        elif key == "type":
            text = str(value or "").strip()
            out[key] = text if text in TYPE_CHOICES else DEFAULT_VARIABLE[key]
        elif key == "access":
            text = str(value or "rw").strip().lower()
            out[key] = text if text in ACCESS_LABELS else "rw"
        elif key == "poll_ms":
            out[key] = canonical_poll(str(value or "").strip())
        else:
            out[key] = str(value) if value is not None else ""
    out["name"] = out["name"].strip()
    return out


def canonical_poll(text: str) -> str:
    """``1000ms`` / ``1`` / ``1s`` 统一成下拉项写法；无法识别时原样保留。"""
    value = (text or "").strip()
    if not value:
        return DEFAULT_VARIABLE["poll_ms"]
    if value in POLL_CHOICES or value.startswith("<"):
        return value
    lower = value.lower()
    if lower.endswith("ms"):
        try:
            n = int(float(lower[:-2]))
        except ValueError:
            return value
        if n % 1000 == 0 and n >= 1000:
            return f"{n // 1000}s"
        return f"{n}ms"
    if lower.endswith("s"):
        try:
            n = int(float(lower[:-1]))
        except ValueError:
            return value
        return f"{n}s" if f"{n}s" in POLL_CHOICES else value
    return value


def display_value(key: str, value) -> str:
    """存储值 → 表格显示文本。"""
    if key in BOOL_FIELDS:
        return "开" if value else "关"
    if key == "access":
        return ACCESS_LABELS.get(str(value), str(value))
    if key in FLOAT_FIELDS:
        return f"{float(value):g}"
    if key in INT_FIELDS:
        return str(int(value))
    return str(value) if value is not None else ""


def parse_value(key: str, text: str):
    """表格显示文本 → 存储值；不合法的输入退回缺省值，不让脏数据进模型。"""
    value = str(text).strip()
    if key in BOOL_FIELDS:
        return _as_bool(value)
    if key == "access":
        return ACCESS_VALUES.get(value, "rw")
    if key in INT_FIELDS:
        return _as_int(value, int(DEFAULT_VARIABLE[key]),
                       1 if key == "array_count" else 0)
    if key in FLOAT_FIELDS:
        return _as_float(value, float(DEFAULT_VARIABLE[key]))
    if key == "poll_ms":
        return canonical_poll(value)
    return value


class VariableStore:
    """纯 Python 模型：只管结构、命名唯一性与 CSV；不依赖 Qt。"""

    def __init__(self) -> None:
        self.groups: list[dict] = []

    # ------------------------------------------------------------------
    # 装载 / 导出
    # ------------------------------------------------------------------
    def load(self, data: dict | None) -> None:
        raw = data or {}
        groups = raw.get("groups") if isinstance(raw, dict) else raw
        self.groups = []
        if not isinstance(groups, list):
            return
        for pos, item in enumerate(groups):
            if not isinstance(item, dict):
                continue
            variables = item.get("variables")
            variables = variables if isinstance(variables, list) else []
            norm_vars = []
            for raw_var in variables:
                var = normalize_variable(raw_var)
                var["id"] = str(raw_var.get("id") or f"v{len(norm_vars) + 1}")
                norm_vars.append(var)
            self.groups.append({
                "id": str(item.get("id") or f"g{pos + 1}"),
                "name": str(item.get("name") or f"变量组_{pos + 1}"),
                "variables": norm_vars,
            })

    def to_page(self) -> dict:
        """生成写入 ``_header['variables']`` 的数据（深拷贝，面板不再持有）。"""
        return {"groups": copy.deepcopy(self.groups)}

    def is_empty(self) -> bool:
        return not self.groups or all(not g["variables"] for g in self.groups)

    def variable_names(self) -> list[str]:
        return [v["name"] for _, _, v in self.iter_variables() if v["name"]]

    def variable_types(self) -> dict[str, str]:
        """变量名 → 数据类型；供属性面板按属性过滤绑定候选。"""
        return {v["name"]: str(v.get("type") or "")
                for _, _, v in self.iter_variables() if v["name"]}

    def iter_variables(self) -> Iterator[tuple[dict, int, dict]]:
        for group in self.groups:
            for index, var in enumerate(group["variables"]):
                yield group, index, var

    def connections(self) -> list[str]:
        values = list(DEFAULT_CONNECTIONS)
        for _, _, var in self.iter_variables():
            name = var["connection"]
            if name and name not in values:
                values.append(name)
        return values

    # ------------------------------------------------------------------
    # 结构编辑
    # ------------------------------------------------------------------
    def group(self, group_id: str) -> dict | None:
        return next((g for g in self.groups if g["id"] == group_id), None)

    def _next_id(self, prefix: str) -> str:
        used = {str(g["id"]) for g in self.groups}
        for _, _, var in self.iter_variables():
            used.add(str(var["id"]))
        n = 1
        while f"{prefix}{n}" in used:
            n += 1
        return f"{prefix}{n}"

    def unique_name(self, name: str, exclude_id: str = "") -> bool:
        key = (name or "").strip().casefold()
        if not key:
            return False
        return not any(
            v["name"].strip().casefold() == key and str(v["id"]) != exclude_id
            for _, _, v in self.iter_variables())

    def suggest_name(self, base: str = "变量") -> str:
        n = 1
        while not self.unique_name(f"{base}_{n}"):
            n += 1
        return f"{base}_{n}"

    def add_group(self, name: str = "") -> dict:
        if len(self.groups) >= MAX_GROUPS:
            raise ValueError(f"变量组数量已达上限 {MAX_GROUPS}")
        candidate = (name or "").strip() or f"变量组_{len(self.groups) + 1}"
        n = 1
        while any(g["name"].strip().casefold() == candidate.casefold()
                  for g in self.groups):
            n += 1
            candidate = f"变量组_{len(self.groups) + n}"
        group = {"id": self._next_id("g"), "name": candidate, "variables": []}
        self.groups.append(group)
        return group

    def rename_group(self, group_id: str, name: str) -> str:
        group = self.group(group_id)
        if group is None:
            raise ValueError("变量组不存在")
        candidate = (name or "").strip()
        if not candidate:
            raise ValueError("变量组名不能为空")
        if any(g["name"].strip().casefold() == candidate.casefold()
               and g["id"] != group_id for g in self.groups):
            raise ValueError(f"变量组「{candidate}」已存在")
        group["name"] = candidate
        return candidate

    def remove_group(self, group_id: str) -> bool:
        group = self.group(group_id)
        if group is None:
            return False
        self.groups.remove(group)
        return True

    def add_variable(self, group_id: str, name: str = "") -> dict:
        group = self.group(group_id)
        if group is None:
            raise ValueError("请先选择一个变量组")
        if len(group["variables"]) >= MAX_VARIABLES_PER_GROUP:
            raise ValueError(f"单个变量组最多 {MAX_VARIABLES_PER_GROUP} 个变量")
        candidate = (name or "").strip() or self.suggest_name()
        if not self.unique_name(candidate):
            candidate = self.suggest_name(candidate.rstrip("_0123456789") or "变量")
        var = normalize_variable(DEFAULT_VARIABLE)
        var["id"] = self._next_id("v")
        var["name"] = candidate
        group["variables"].append(var)
        return var

    def remove_variables(self, group_id: str, indexes: list[int]) -> int:
        group = self.group(group_id)
        if group is None:
            return 0
        for index in sorted(set(int(i) for i in indexes), reverse=True):
            if 0 <= index < len(group["variables"]):
                group["variables"].pop(index)
        return len(set(int(i) for i in indexes))

    def set_value(self, group_id: str, index: int, key: str, value) -> None:
        group = self.group(group_id)
        if group is None or not (0 <= index < len(group["variables"])):
            raise ValueError("变量不存在")
        if key not in STORED_FIELDS:
            raise ValueError(f"未知字段：{key}")
        if key == "name":
            candidate = parse_value(key, str(value))
            if not candidate:
                raise ValueError("变量名不能为空")
            var_id = str(group["variables"][index]["id"])
            if not self.unique_name(candidate, var_id):
                raise ValueError(f"变量名「{candidate}」已存在")
            group["variables"][index][key] = candidate
            return
        group["variables"][index][key] = parse_value(key, str(value))

    def apply_batch(self, group_id: str, indexes: list[int],
                    values: dict[str, str]) -> int:
        """批量设置：只写非空字段，返回真正改动的变量数。"""
        changed = 0
        for index in indexes:
            touched = False
            for key, text in values.items():
                if key not in STORED_FIELDS or not str(text).strip():
                    continue
                group = self.group(group_id)
                if group is None or not (0 <= int(index) < len(group["variables"])):
                    continue
                new_value = parse_value(key, str(text))
                if group["variables"][int(index)].get(key) != new_value:
                    group["variables"][int(index)][key] = new_value
                    touched = True
            changed += int(touched)
        return changed

    # ------------------------------------------------------------------
    # CSV
    # ------------------------------------------------------------------
    def export_csv(self, path: str) -> int:
        rows = 0
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
            writer.writeheader()
            for group in self.groups:
                for var in group["variables"]:
                    row = {"group": group["name"]}
                    row.update({key: display_value(key, var.get(key))
                                for key in STORED_FIELDS})
                    writer.writerow(row)
                    rows += 1
        return rows

    def import_csv(self, path: str, group_name: str = "") -> tuple[int, int]:
        """返回 ``(新增数, 跳过数)``；同名变量自动跳过，不破坏已有数据。"""
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        added = skipped = 0
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                values = {(_CSV_ALIASES.get(k.strip(), k.strip()) or k.strip()): v
                          for k, v in row.items() if k is not None}
                target = (values.get("group") or group_name or "").strip()
                group = next((g for g in self.groups
                              if g["name"].strip().casefold() == target.casefold()),
                             None)
                if group is None:
                    if len(self.groups) >= MAX_GROUPS:
                        skipped += 1
                        continue
                    group = self.add_group(target or "导入变量")
                name = (values.get("name") or "").strip()
                if not name or not self.unique_name(name):
                    skipped += 1
                    continue
                var = normalize_variable(values)
                var["name"] = name
                var["id"] = self._next_id("v")
                group["variables"].append(var)
                added += 1
        return added, skipped

    # ------------------------------------------------------------------
    # JSON（OPC UA 节点结构）
    # ------------------------------------------------------------------
    def import_json(self, path: str, group_name: str = "") -> tuple[int, int]:
        """从 OPC UA 节点结构 JSON 导入变量；返回 ``(新增数, 跳过数)``。

        兼容 ``opcua_browser_gui``「导出节点结构」的产物：优先用扁平的
        ``variables`` 列表，没有就从 ``children`` 树递归收 Variable 节点。
        字段映射：name←name、type←data_type（经 :data:`OPCUA_TYPE_MAP`）、
        address←node_id、connection←endpoint、access←writable（True→rw，
        False→r）、note←path（可追溯来源）。组名取 ``group_name`` 参数，
        缺省用 JSON 根的 ``name``（如 ``gTest``），已存在同名组则并入。
        同名变量跳过，不破坏已有数据——与 CSV 导入同一语义。
        """
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        with open(path, "r", encoding="utf-8-sig") as f:
            payload = json.load(f)
        if not isinstance(payload, dict):
            raise ValueError("不是有效的节点结构 JSON（顶层不是对象）")
        entries = payload.get("variables")
        if not isinstance(entries, list) or not entries:
            entries = []

            def _walk(node: dict) -> None:
                if not isinstance(node, dict):
                    return
                if node.get("node_class") == "Variable" \
                        and str(node.get("name") or "").strip():
                    entries.append(node)
                for child in node.get("children") or []:
                    _walk(child)

            _walk(payload)
        target = (group_name or "").strip() \
            or str(payload.get("name") or "").strip() or "导入变量"
        endpoint = str(payload.get("endpoint") or "").strip() \
            or DEFAULT_CONNECTIONS[0]
        group = next(
            (g for g in self.groups
             if g["name"].strip().casefold() == target.casefold()), None)
        if group is None:
            if len(self.groups) >= MAX_GROUPS:
                raise ValueError(f"变量组数量已达上限 {MAX_GROUPS}")
            group = self.add_group(target)
        added = skipped = 0
        for entry in entries:
            name = str(entry.get("name") or "").strip()
            if not name or not self.unique_name(name):
                skipped += 1
                continue
            opc_type = str(entry.get("data_type") or "").strip()
            var = normalize_variable({
                "name": name,
                "type": OPCUA_TYPE_MAP.get(opc_type, opc_type),
                "address": str(entry.get("node_id") or "").strip(),
                "connection": endpoint,
                "access": "rw" if entry.get("writable") else "r",
                "note": str(entry.get("path") or "").strip(),
            })
            var["name"] = name
            var["id"] = self._next_id("v")
            group["variables"].append(var)
            added += 1
        return added, skipped


def count_binding_refs(items) -> Counter:
    """统计每个 tag 被几个图元绑定；供变量表「引用」列显示。"""
    counts: Counter = Counter()
    for item in items:
        try:
            bindings = item.bindings()
        except (AttributeError, TypeError):
            continue
        for entry in bindings.values():
            if isinstance(entry, dict):
                tag = str(entry.get("tag") or "").strip()
                if tag:
                    counts[tag] += 1
    return counts
