"""变量管理的数据模型：变量组 / 变量表，存 page JSON 顶层 ``variables``。

设计边界（与 ``g_binding.py`` 一致）：

* 这里是**设计数据**：变量名、连接、地址、数据类型、采集参数、告警上下限。
  不采集实时值、不碰 PLC，也不写任何图元字段。
* 图元绑定仍然只存自由字符串 tag；变量名与 tag 同名时形成闭环——属性面板
  自动补全、变量表「引用」列显示被几个图元绑定。
* 变量身份是**全路径**（``组路径.变量名``，嵌套组用 ``.`` 连接）：
  不同组下允许同名变量，绑定页填入 / 引用统计都按全路径走。数组元素
  （``path[i]`` / 多维 ``path[i,j]``）与结构体成员（``path.member``）是
  视图展开出来的派生行，不是独立变量。
* 多维数组真值在 ``array_dims``：闭区间对 ``[[lo, hi], ...]``（OPC UA
  ``ArrayDimensions=[20,10]`` → ``[[0,19],[0,9]]``），表格显示成
  ``[0,19,0,9]``（照组态软件截图）。``array_count`` 是派生的元素总数，
  只为存量 1D 页面兼容；「长度」= 类型字节数 × 元素总数。

未编辑过的页面**不写** ``variables`` 键。``GraphicsScene.page_data()`` 会
原样带出 ``_header``，因此只要面板不提交，page JSON 逐字段 round-trip 不变。

落盘形态::

    "variables": {
        "groups": [
            {"id": "g1", "name": "变量组_1", "variables": [
                {"id": "v1", "name": "4x 0", "connection": "连接_1",
                 "type": "Int16", "address": "4x.0", "poll_ms": "100ms", ...}
            ]},
            {"id": "g2", "name": "GVL_HMI", "variables": [...],
             "groups": [   # 嵌套组：JSON 导入保留 OPC UA Object 树层级
                 {"id": "g3", "name": "子组", "variables": [...]}
             ]}
        ]
    }

变量组支持**嵌套**（``groups`` 键只在有子组时出现，空组不加键，避免给存量
页面制造噪音）。组 id 全树唯一，所有查找 / 计数都递归遍历。

字段缺失时读成默认值只用于显示；只有用户真正编辑后才把完整记录写回页面。
"""

from __future__ import annotations

import copy
import csv
import json
import os
from collections import Counter
from typing import Iterator

from common.struct_type_hints import infer_struct_type


def sanitize_surrogates(value):
    """把 JSON 里的孤立代理字符换成 U+FFFD（递归处理 str / list / dict）。

    部分 OPC UA 浏览导出用 surrogateescape 兜住了 GBK 字节，``json.load``
    后字符串里会留 ``\\ud800``~``\\udfff``；这种字符串在 ``ensure_ascii=False``
    写 UTF-8 时会抛 ``UnicodeEncodeError``，导致存盘半途失败。导入时先归一化，
    不让脏字符进页面数据。
    """
    if isinstance(value, str):
        return "".join(ch if not 0xD800 <= ord(ch) <= 0xDFFF else "\ufffd"
                       for ch in value)
    if isinstance(value, list):
        return [sanitize_surrogates(v) for v in value]
    if isinstance(value, dict):
        return {sanitize_surrogates(k): sanitize_surrogates(v)
                for k, v in value.items()}
    return value


# ---------------------------------------------------------------------------
# 字段 / 选项定义（与组态软件变量表对齐）
# ---------------------------------------------------------------------------
FIELD_LABELS: dict[str, str] = {
    "index": "序号",
    "name": "名称",
    "connection": "连接",
    "type": "数据类型",
    "length": "长度",
    "array_dims": "数组计数",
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
#: ``array_dims`` 是多维数组真值（``[[lo, hi], ...]``，如 ``[[0,19],[0,9]]``
#: 显示为 ``[0,19,0,9]``）；``array_count`` 是兼容派生字段（元素总数），
#: 不在表格列里，但随页面 / CSV 落盘，旧页的 1D 数组靠它升级。
COLUMNS: tuple[str, ...] = tuple(FIELD_LABELS)
STORED_FIELDS: tuple[str, ...] = tuple(
    key for key in COLUMNS if key not in ("index", "refs", "array_dims")
) + ("array_count",)
DIMS_FIELD = "array_dims"

#: 内置类型下拉候选；**不是白名单**——OPC UA 自定义结构体（如
#: 「标签通讯.ST_AlarmShow」）按原名保留，下拉里也能手填，见
#: :func:`normalize_variable` / `_ChoiceDelegate`。
TYPE_CHOICES: tuple[str, ...] = (
    "Bool", "Int8", "UInt8", "Int16", "UInt16", "Int32", "UInt32",
    "Int64", "UInt64", "Float32", "Float64", "String",
)
TYPE_NAME_MAX = 80              # 自定义类型名上限，防 JSON 脏数据撑爆界面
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

MAX_GROUPS = 128            # 全树变量组总数（含嵌套组）
MAX_VARIABLES_PER_GROUP = 512

#: OPC UA 内建类型名（VariantType.name）→ 变量模型数据类型。
#: Float 是 32 位、Double 是 64 位；SByte/Byte 对应 Int8/UInt8。
#: 不在表内的类型 DateTime / Guid / 自定义 UDT… 原样传给 normalize 保留，
#: 只有空值才回退缺省 Int16（结构体长度无可靠字节数，保留页面手填值）。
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

#: 内建类型的字节长度：表格「长度」列 = 单元素字节数 × 元素总数。
#: 未知类型（结构体）按成员长度汇总；仍可手工改长度。
TYPE_SIZES: dict[str, int] = {
    "Bool": 1, "Int8": 1, "UInt8": 1, "Int16": 2, "UInt16": 2,
    "Int32": 4, "UInt32": 4, "Int64": 8, "UInt64": 8,
    "Float32": 4, "Float64": 8, "String": 1, "WString": 2,
}

#: CODESYS / S7 把数组的声明信息也暴露成子节点，它们不是结构体成员。
ARRAY_META_NAMES: frozenset[str] = frozenset(
    ("dimensions", "indexmin", "indexmax", "dimension"))


def map_opc_type(raw) -> str:
    """OPC UA DataType 名 → 变量表类型名。

    * 内建类型走 :data:`OPCUA_TYPE_MAP`；
    * 短前缀限定名（``标签通讯.ST_AlarmShow``）原样保留；
    * 长命名空间 URI（``CODESYSPV3/3S/IecVarAccess.E_AlarmCode``）只取末段；
    * 枚举（``E_xxx`` / 名字含 Enum）按 HMI 侧底层整数 ``Int16`` 显示；
    * WString / String 按名字识别，避免变成自定义类型名。
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    if text in OPCUA_TYPE_MAP:
        return OPCUA_TYPE_MAP[text]
    if "." in text and ("/" in text or "://" in text):
        text = text.rsplit(".", 1)[-1]
    if text.startswith("E_") or "enum" in text.lower():
        return "Int16"
    if "wstring" in text.lower():
        return "WString"
    if "string" in text.lower():
        return "String"
    return text


def element_indices(name: str, var_name: str) -> list[int] | None:
    """``name[i]`` / ``name[i,j]`` 形态的子节点 → 下标列表；否则 None。"""
    prefix = f"{var_name}["
    if not name.startswith(prefix) or not name.endswith("]"):
        return None
    try:
        indices = [int(p.strip()) for p in name[len(prefix):-1].split(",")]
    except ValueError:
        return None
    return indices if indices and all(i >= 0 for i in indices) else None


def dims_from_elements(entry: dict, var_name: str) -> list[list[int]] | None:
    """数组元素以真子节点暴露时，从最大下标推 ``[[0, hi], ...]``。

    CODESYS 的 ``ArrayDimensions`` 属性常常为空，但会把 ``name[0]``…
    ``name[9]`` 作为真 Variable 子节点暴露出来；这里按出现过的下标推断，
    推不出（没有元素节点）时返回 None。
    """
    maxima: list[int] = []
    for child in entry.get("children") or []:
        if not isinstance(child, dict):
            continue
        indices = element_indices(str(child.get("name") or "").strip(), var_name)
        if indices is None:
            continue
        if len(indices) > len(maxima):
            maxima.extend([0] * (len(indices) - len(maxima)))
        for axis, value in enumerate(indices):
            maxima[axis] = max(maxima[axis], value)
    return [[0, hi] for hi in maxima] if maxima else None


def _meta_int(node: dict | None) -> int | None:
    """从 CODESYS ``IndexMin`` / ``IndexMax`` 元数据节点取整数值。"""
    if not isinstance(node, dict):
        return None
    raw = node.get("value")
    if isinstance(raw, (list, tuple)) and raw:
        raw = raw[0]
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def collapse_array_nodes(node):
    """把 CODESYS 数组在 OPC UA 里的「文件夹包装」还原成一个变量节点。

    现场实测：PLC 里只有一个 ``Alarms2HMI: ARRAY[0..9] OF ST_AlarmShow``，
    但 OPC UA 服务端会额外暴露 ``Dimensions`` / ``IndexMin`` / ``IndexMax``
    三个声明信息节点和 ``Alarms2HMI[0..9]`` 十个元素节点。若数组被浏览成
    Object 文件夹，导入器会把这 13 个子节点当成 13 个真实变量，表格就比
    PLC 多出三项元数据 + 十个元素行。这里在导入前统一归一化：

    * 元数据节点直接丢掉；
    * ``<name>[i...]`` 元素节点只用来推 ``array_dims`` / ``array_dimensions``；
    * 结构体成员取自第一个元素节点，挂到合并后的数组变量上；
    * Object 文件夹本身降级成一个 Variable 节点，走正常变量导入路径。

    已经是 Variable 的数组节点同样会清掉元数据/元素子节点，避免重复展开。
    """
    if not isinstance(node, dict):
        return node
    out = dict(node)
    raw_children = node.get("children")
    # 即使没有子节点也要继续走维度归一化：新导出会把数组元素过滤掉，
    # 只留下 array_dims 在 Object 节点上，早退会把它当成空组行。
    children = [collapse_array_nodes(c) for c in raw_children
                if isinstance(c, dict)] \
        if isinstance(raw_children, list) else []
    name = str(node.get("name") or "").strip()
    children = [c for c in children
                if str(c.get("name") or "").strip().casefold()
                not in ARRAY_META_NAMES]
    elems = [
        c for c in children
        if c.get("node_class") == "Variable"
        and element_indices(str(c.get("name") or "").strip(), name) is not None
    ]
    dims = normalize_dims(out.get("array_dims")) \
        or dims_from_lengths(out.get("array_dimensions")) \
        or dims_from_elements({"children": elems}, name)
    if not dims:
        metas = {str(c.get("name") or "").strip().casefold(): c
                 for c in children}
        lo = _meta_int(metas.get("indexmin"))
        hi = _meta_int(metas.get("indexmax"))
        if lo is not None and hi is not None and hi >= lo:
            dims = [[lo, hi]]
    lengths = [hi - lo + 1 for lo, hi in dims] if dims else []

    if node.get("node_class") == "Variable":
        # 元素节点不是成员；把第一个元素下的合成成员提上来当结构定义。
        if elems:
            out["children"] = list(elems[0].get("children") or [])
        else:
            out["children"] = children
        if not out.get("data_type"):
            out["data_type"] = infer_struct_type(out["children"])
        if dims:
            out["array_dims"] = dims
            out["array_dimensions"] = lengths
            out["value_rank"] = len(dims)
        return out

    if not elems and not dims:
        out["children"] = children
        return out

    first = elems[0] if elems else {}
    return {
        "name": name,
        "path": str(node.get("path") or first.get("path") or ""),
        "node_id": str(node.get("node_id") or ""),
        "node_class": "Variable",
        "data_type": str(first.get("data_type")
                         or node.get("data_type")
                         or infer_struct_type(children)),
        "data_type_node_id": str(first.get("data_type_node_id")
                                 or node.get("data_type_node_id") or ""),
        "value": first.get("value") if first.get("value") is not None
                 else node.get("value"),
        "writable": bool(first.get("writable") or node.get("writable")),
        "synthetic": False,
        "value_rank": len(dims),
        "array_dimensions": lengths,
        "array_dims": dims,
        # 新导出把元素节点过滤掉、直接带上从元素提取的结构成员；
        # 旧导出则把成员挂在元素节点里。两种形态都要保留。
        "children": list(elems[0].get("children") or []) \
            if elems else children,
    }


def infer_length(type_name: str, value=None, members=None,
                 dims=None) -> int:
    """成员 / 变量的长度：类型字节数 × 元素数；字符串取快照字符数。

    有结构体成员时优先按成员汇总：CODESYS 把 UDT 数组元素建成 Object
    文件夹，browse 层拿不到元素 DataType，类型列会回退成 Int16；若仍按
    Int16 算，整个数组长度会从 1850 错成 20。
    """
    count = dims_count(dims)
    if members:
        total = sum(int(m.get("length") or 0) for m in members)
        if total > 0:
            return total * count
    size = TYPE_SIZES.get(str(type_name or ""))
    if size is not None:
        if type_name in ("String", "WString") and isinstance(value, str) and value:
            return max(1, len(value)) * size * count
        return size * count
    return 0
MAX_DIMS = 8              # 多维数组最多 8 维
MAX_DIM_SPAN = 4096       # 单维长度上限
MAX_ARRAY_ELEMENTS = 10000  # 元素总数上限：树形展开不能把界面拖死

# CSV 用英文字段键做表头，同时兼容中文表头导入。
CSV_FIELDS: tuple[str, ...] = ("group",) + STORED_FIELDS + (DIMS_FIELD,)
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


def normalize_dims(raw) -> list[list[int]]:
    """把维度输入统一成 ``[[lo, hi], ...]``（闭区间，两端都是 0 基）。

    接受：``[[0,19],[0,9]]``、扁平 ``[0,19,0,9]``（截图「数组计数」的
    写法）、字符串 ``[0,19,0,9]``，以及 OPC UA 的各维长度 ``[20, 10]``
    ——但长度列表有歧义（``[20,10]`` 也可能是 ``lo=20,hi=10``），所以
    :func:`dims_from_lengths` 单独处理 OPC UA 导出，这里只认成对上下界。
    非法 / 超限输入退回空（标量）；上下界颠倒的自动交换。
    """
    if isinstance(raw, str):
        text = raw.strip().strip("[]() ")
        if not text:
            return []
        parts = [p.strip() for p in text.replace(";", ",").split(",")]
        try:
            numbers = [int(float(p)) for p in parts if p]
        except ValueError:
            return []
    elif isinstance(raw, (list, tuple)):
        numbers: list[int] = []
        try:
            for item in raw:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    numbers.extend(int(float(x)) for x in item)
                else:
                    numbers.append(int(float(item)))
        except (TypeError, ValueError):
            return []
    else:
        return []
    if not numbers or len(numbers) % 2 or len(numbers) > MAX_DIMS * 2:
        return []
    dims = []
    for lo, hi in zip(numbers[::2], numbers[1::2]):
        lo, hi = min(lo, hi), max(lo, hi)
        if lo < 0 or hi - lo + 1 > MAX_DIM_SPAN:
            return []
        dims.append([lo, hi])
    if dims_count(dims) > MAX_ARRAY_ELEMENTS:
        return []
    return dims


def dims_from_lengths(lengths) -> list[list[int]]:
    """OPC UA ``ArrayDimensions``（各维长度）→ ``[[0, n-1], ...]``。"""
    out: list[list[int]] = []
    for raw in lengths or []:
        try:
            n = int(raw)
        except (TypeError, ValueError):
            return []
        if n < 1 or n > MAX_DIM_SPAN or len(out) >= MAX_DIMS:
            return []
        out.append([0, n - 1])
    return out if dims_count(out) <= MAX_ARRAY_ELEMENTS else []


def dims_count(dims) -> int:
    """数组元素总数；标量为 1。"""
    count = 1
    for lo, hi in dims or []:
        count *= max(0, int(hi) - int(lo) + 1)
    return max(1, count)


def dims_text(dims) -> str:
    """维度 → 表格显示文本 ``[0,19,0,9]``（标量为空）。"""
    return "[" + ",".join(str(v) for pair in dims or [] for v in pair) + "]" \
        if dims else ""


def element_tag(path: str, indices) -> str:
    """变量全路径 + 多维下标 → 绑定 tag，如 ``GVL.aQueue[2,3]``。"""
    return f"{path}[{','.join(str(i) for i in indices)}]"


def element_address(address: str, indices) -> str:
    """设备地址 + 多维下标（只显示，不参与采集）。"""
    suffix = ",".join(str(i) for i in indices)
    return f"{address}[{suffix}]" if address else f"[{suffix}]"


def iter_indices(dims) -> Iterator[tuple[int, ...]]:
    """按行优先顺序枚举多维下标；标量 yields ``()``。"""
    import itertools
    ranges = [range(int(lo), int(hi) + 1) for lo, hi in dims or []]
    return itertools.product(*ranges) if ranges else iter(((),))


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
            # 自定义结构体 / 枚举类型名按原样保留（含命名空间前缀），
            # 不再强制回退 Int16；只挡空串和异常长的脏数据。
            text = str(value or "").strip()[:TYPE_NAME_MAX]
            out[key] = text or DEFAULT_VARIABLE[key]
        elif key == "access":
            text = str(value or "rw").strip().lower()
            out[key] = text if text in ACCESS_LABELS else "rw"
        elif key == "poll_ms":
            out[key] = canonical_poll(str(value or "").strip())
        else:
            out[key] = str(value) if value is not None else ""
    out["name"] = out["name"].strip()
    dims = normalize_dims(raw.get(DIMS_FIELD))
    if dims:
        out[DIMS_FIELD] = dims
        out["array_count"] = dims_count(dims)
    elif out["array_count"] > 1:
        # 存量 1D array_count（0 基）升级成维度闭区间
        out[DIMS_FIELD] = [[0, out["array_count"] - 1]]
    return out


def normalize_members(raw) -> list:
    """规范化结构体成员列表（递归）；成员的 ``members`` 只在非空时保留。

    成员是**派生数据**：OPC UA 合成节点（无独立 NodeId，订阅不了也写不了），
    只用于变量表里展开显示和绑定路径（``path.member``）填写。
    """
    out: list = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        mtype = str(item.get("type") or "").strip()
        dims = normalize_dims(item.get(DIMS_FIELD)) \
            or dims_from_lengths(item.get("array_dimensions"))
        entry = {
            "name": name,
            "type": mtype[:TYPE_NAME_MAX] or DEFAULT_VARIABLE["type"],
            "length": _as_int(item.get("length"), 0, 0),
            "array_count": dims_count(dims) if dims else _as_int(
                item.get("array_count"), 1, 1),
            "address": str(item.get("address") or ""),
            "note": str(item.get("note") or ""),
            "writable": _as_bool(item.get("writable")),
        }
        if dims:
            entry[DIMS_FIELD] = dims
        subs = normalize_members(item.get("members"))
        if subs:
            entry["members"] = subs
            if entry["length"] <= 0:
                entry["length"] = sum(int(m.get("length") or 0) for m in subs)
        out.append(entry)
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
    if key == DIMS_FIELD:
        return dims_text(normalize_dims(value))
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
    if key == DIMS_FIELD:
        dims = normalize_dims(value)
        if value and not dims:
            raise ValueError("数组计数须为成对上下界，如 [0,19,0,9]；"
                             f"每维不超过 {MAX_DIM_SPAN}，总元素不超过 {MAX_ARRAY_ELEMENTS}")
        return dims
    if key in INT_FIELDS:
        return _as_int(value, int(DEFAULT_VARIABLE[key]),
                       1 if key == "array_count" else 0)
    if key in FLOAT_FIELDS:
        return _as_float(value, float(DEFAULT_VARIABLE[key]))
    if key == "poll_ms":
        return canonical_poll(value)
    if key == "type":
        # 内置类型只是下拉候选；用户自定义结构体名同样合法。
        return value[:TYPE_NAME_MAX] or DEFAULT_VARIABLE["type"]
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
        seq = 0  # 缺省 id 的全局序号：嵌套组之间也不能撞 id

        def norm_group(item: dict) -> dict:
            nonlocal seq
            seq += 1
            variables = item.get("variables")
            variables = variables if isinstance(variables, list) else []
            norm_vars = []
            for raw_var in variables:
                if not isinstance(raw_var, dict):
                    continue
                seq += 1
                var = normalize_variable(raw_var)
                var["id"] = str(raw_var.get("id") or f"v{seq}")
                members = normalize_members(raw_var.get("members"))
                if members:
                    var["members"] = members
                norm_vars.append(var)
            group = {
                "id": str(item.get("id") or f"g{seq}"),
                "name": str(item.get("name") or f"变量组_{seq}"),
                "variables": norm_vars,
            }
            subs = item.get("groups")
            if isinstance(subs, list) and subs:
                group["groups"] = [norm_group(s) for s in subs
                                   if isinstance(s, dict)]
            return group

        self.groups = [norm_group(i) for i in groups if isinstance(i, dict)]

    def to_page(self) -> dict:
        """生成写入 ``_header['variables']`` 的数据（深拷贝，面板不再持有）。"""
        return {"groups": sanitize_surrogates(copy.deepcopy(self.groups))}

    def is_empty(self) -> bool:
        return not self.groups or all(
            not g["variables"] and not (g.get("groups") or [])
            for g in self.iter_groups())

    def variable_names(self) -> list[str]:
        """全部变量的**全路径**（组路径.变量名），给绑定候选 / 引用统计用。"""
        return [self.path_of(g, v) for g, _, v in self.iter_variables()
                if v["name"]]

    def variable_types(self) -> dict[str, str]:
        """变量全路径 → 数据类型；供属性面板按属性过滤绑定候选。"""
        return {self.path_of(g, v): str(v.get("type") or "")
                for g, _, v in self.iter_variables() if v["name"]}

    # ------------------------------------------------------------------
    # 路径：变量身份 = 组路径.变量名（允许不同组同名）
    # ------------------------------------------------------------------
    def _group_chain(self, group_id: str) -> tuple:
        def find(groups, trail) -> tuple | None:
            for g in groups:
                if g["id"] == group_id:
                    return trail + (g,)
                got = find(g.get("groups") or [], trail + (g,))
                if got is not None:
                    return got
            return None
        return find(self.groups, ()) or ()

    def group_path(self, group: dict) -> str:
        chain = self._group_chain(group["id"])
        return ".".join(str(g["name"]) for g in chain) if chain \
            else str(group["name"])

    def path_of(self, group: dict, var: dict) -> str:
        return f"{self.group_path(group)}.{var['name']}"

    def unique_path(self, path: str, exclude_id: str = "") -> bool:
        key = (path or "").strip().casefold()
        if not key:
            return False
        return not any(
            self.path_of(g, v).strip().casefold() == key
            and str(v["id"]) != exclude_id
            for g, _, v in self.iter_variables())

    def iter_groups(self) -> Iterator[dict]:
        """递归遍历全部变量组（含任意深度的嵌套组）。"""
        stack = list(self.groups)
        while stack:
            group = stack.pop(0)
            yield group
            stack[0:0] = list(group.get("groups") or [])

    def iter_variables(self) -> Iterator[tuple[dict, int, dict]]:
        for group in self.iter_groups():
            for index, var in enumerate(group["variables"]):
                yield group, index, var

    def tree_snapshot(self) -> dict:
        """层级快照（深拷贝）：给绑定变量选择器用，只含它关心的字段。"""

        def member_snap(members) -> list:
            out = []
            for m in members or []:
                entry = {
                    "name": m["name"],
                    "type": str(m.get("type") or ""),
                    "array_count": max(1, int(m.get("array_count") or 1)),
                    DIMS_FIELD: normalize_dims(m.get(DIMS_FIELD)),
                    "note": str(m.get("note") or ""),
                }
                subs = member_snap(m.get("members"))
                if subs:
                    entry["members"] = subs
                out.append(entry)
            return out

        def snap(group: dict) -> dict:
            variables = []
            for v in group["variables"]:
                entry = {
                    "name": v["name"],
                    "type": str(v.get("type") or ""),
                    "array_count": max(1, int(v.get("array_count") or 1)),
                    DIMS_FIELD: normalize_dims(v.get(DIMS_FIELD)),
                    "note": str(v.get("note") or ""),
                }
                members = member_snap(v.get("members"))
                if members:
                    entry["members"] = members
                variables.append(entry)
            return {
                "id": group["id"],
                "name": group["name"],
                "variables": variables,
                "groups": [snap(g) for g in group.get("groups") or []],
            }
        return {"name": "变量",
                "groups": [snap(g) for g in self.groups], "variables": []}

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
        for group in self.iter_groups():
            if group["id"] == group_id:
                return group
        return None

    def _next_id(self, prefix: str) -> str:
        used = {str(g["id"]) for g in self.iter_groups()}
        for _, _, var in self.iter_variables():
            used.add(str(var["id"]))
        n = 1
        while f"{prefix}{n}" in used:
            n += 1
        return f"{prefix}{n}"

    def suggest_name(self, base: str = "变量", group_id: str = "") -> str:
        group = self.group(group_id) if group_id else None
        prefix = f"{self.group_path(group)}." if group is not None else ""
        n = 1
        while not self.unique_path(f"{prefix}{base}_{n}"):
            n += 1
        return f"{base}_{n}"

    def _unique_group_name(self, candidate: str) -> str:
        existing = {g["name"].strip().casefold() for g in self.iter_groups()}
        name = candidate
        n = 1
        while name.strip().casefold() in existing:
            n += 1
            name = f"{candidate}_{n}"
        return name

    def _subgroups(self, group: dict) -> list:
        """取 / 建一个组的嵌套组列表（只有真有子组时才落 ``groups`` 键）。"""
        return group.setdefault("groups", [])

    def add_group(self, name: str = "", parent_id: str = "") -> dict:
        if sum(1 for _ in self.iter_groups()) >= MAX_GROUPS:
            raise ValueError(f"变量组数量已达上限 {MAX_GROUPS}")
        candidate = (name or "").strip() or "变量组"
        target_list = self.groups
        if parent_id:
            parent = self.group(parent_id)
            if parent is None:
                raise ValueError("父变量组不存在")
            target_list = self._subgroups(parent)
        group = {"id": self._next_id("g"),
                 "name": self._unique_group_name(candidate), "variables": []}
        target_list.append(group)
        return group

    def rename_group(self, group_id: str, name: str) -> str:
        group = self.group(group_id)
        if group is None:
            raise ValueError("变量组不存在")
        candidate = (name or "").strip()
        if not candidate:
            raise ValueError("变量组名不能为空")
        if any(g["name"].strip().casefold() == candidate.casefold()
               and g["id"] != group_id for g in self.iter_groups()):
            raise ValueError(f"变量组「{candidate}」已存在")
        group["name"] = candidate
        return candidate

    def remove_group(self, group_id: str) -> bool:
        def remove_from(groups: list) -> bool:
            for item in groups:
                if item["id"] == group_id:
                    groups.remove(item)
                    return True
                if remove_from(item.get("groups") or []):
                    return True
            return False
        return remove_from(self.groups)

    def add_variable(self, group_id: str, name: str = "") -> dict:
        group = self.group(group_id)
        if group is None:
            raise ValueError("请先选择一个变量组")
        if len(group["variables"]) >= MAX_VARIABLES_PER_GROUP:
            raise ValueError(f"单个变量组最多 {MAX_VARIABLES_PER_GROUP} 个变量")
        candidate = (name or "").strip() or self.suggest_name(group_id=group_id)
        if not self.unique_path(f"{self.group_path(group)}.{candidate}"):
            candidate = self.suggest_name(
                candidate.rstrip("_0123456789") or "变量", group_id)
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
        if key not in STORED_FIELDS and key != DIMS_FIELD:
            raise ValueError(f"未知字段：{key}")
        var = group["variables"][index]
        if key == "name":
            candidate = parse_value(key, str(value))
            if not candidate:
                raise ValueError("变量名不能为空")
            var_id = str(var["id"])
            new_path = f"{self.group_path(group)}.{candidate}"
            if not self.unique_path(new_path, var_id):
                raise ValueError(f"变量路径「{new_path}」已存在")
            var[key] = candidate
            return
        parsed = parse_value(key, str(value))
        if key == DIMS_FIELD:
            dims = parsed
            if dims:
                var[DIMS_FIELD] = dims
                var["array_count"] = dims_count(dims)
            else:
                var.pop(DIMS_FIELD, None)
                var["array_count"] = 1
            self._refresh_length(var)
            return
        if key == "array_count":
            # 兼容旧入口：1D 元素数 → [[0, n-1]]；无法手填「[0,19,...]」
            n = int(parsed)
            if n > 1:
                var[DIMS_FIELD] = [[0, n - 1]]
            else:
                var.pop(DIMS_FIELD, None)
            var["array_count"] = n
            self._refresh_length(var)
            return
        if key == "type":
            var["type"] = parsed
            self._refresh_length(var)
            return
        var[key] = parsed

    @staticmethod
    def _refresh_length(var: dict) -> None:
        """按类型字节数 × 元素数更新；未知类型（UDT）按成员长度汇总。"""
        size = TYPE_SIZES.get(str(var.get("type") or ""))
        if size is not None:
            var["length"] = size * dims_count(var.get(DIMS_FIELD))
        else:
            members = var.get("members") or []
            total = sum(int(m.get("length") or 0) for m in members)
            if total > 0:
                var["length"] = total * dims_count(var.get(DIMS_FIELD))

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
                var = group["variables"][int(index)]
                if key == DIMS_FIELD:
                    if new_value:
                        var[DIMS_FIELD] = new_value
                        var["array_count"] = dims_count(new_value)
                    else:
                        var.pop(DIMS_FIELD, None)
                        var["array_count"] = 1
                    self._refresh_length(var)
                    touched = True
                    continue
                if var.get(key) != new_value:
                    var[key] = new_value
                    touched = True
            changed += int(touched)
        return changed

    # ------------------------------------------------------------------
    # CSV
    # ------------------------------------------------------------------
    def _find_group_path(self, parts: list[str]) -> dict | None:
        groups = self.groups
        found = None
        for part in parts:
            found = next(
                (g for g in groups
                 if g["name"].strip().casefold() == part.casefold()), None)
            if found is None:
                return None
            groups = found.get("groups") or []
        return found

    def _find_or_create_group_path(self, parts: list[str]) -> dict | None:
        """按 ``A.B.C`` 段找嵌套组，缺的层级自动建；超上限时退到当前层级。"""
        groups = self.groups
        current = None
        for pos, part in enumerate(parts):
            found = next(
                (g for g in groups
                 if g["name"].strip().casefold() == part.casefold()), None)
            if found is None:
                if sum(1 for _ in self.iter_groups()) >= MAX_GROUPS:
                    return current
                found = {"id": self._next_id("g"), "name": part,
                         "variables": []}
                groups.append(found)
            current = found
            if pos < len(parts) - 1:
                groups = found.setdefault("groups", [])
        return current

    def export_csv(self, path: str) -> int:
        rows = 0
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
            writer.writeheader()
            for group in self.iter_groups():
                for var in group["variables"]:
                    row = {"group": self.group_path(group)}
                    row.update({key: display_value(key, var.get(key))
                                for key in CSV_FIELDS if key != "group"})
                    writer.writerow(row)
                    rows += 1
        return rows

    def import_csv(self, path: str, group_name: str = "") -> tuple[int, int]:
        """返回 ``(新增数, 跳过数)``；同名路径自动跳过，不破坏已有数据。

        ``group`` 列支持 ``A.B.C`` 嵌套组路径（与导出格式一致）。
        """
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        added = skipped = 0
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                values = {(_CSV_ALIASES.get(k.strip(), k.strip()) or k.strip()): v
                          for k, v in row.items() if k is not None}
                target = (values.get("group") or group_name or "").strip()
                parts = [p.strip() for p in target.split(".") if p.strip()]
                group = self._find_or_create_group_path(parts) if parts else None
                if group is None:
                    skipped += 1
                    continue
                name = (values.get("name") or "").strip()
                var_path = f"{self.group_path(group)}.{name}" if name else ""
                if not name or not self.unique_path(var_path):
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

        兼容 ``opcua_browser_gui``「导出节点结构」的产物。**树形保留**：
        JSON 根 Object 成一个变量组，内部 Object 节点递归成嵌套组，
        Variable 节点落进所属组——导入后分组树和浏览器里看到的层级一致。
        没有 ``children``（或为空）的旧文件退回扁平 ``variables`` 列表。

        字段映射：name←name、type←data_type（经 :func:`map_opc_type`，
        枚举→Int16、长命名空间 URI 取末段）、address←node_id、
        connection←endpoint、access←writable（True→rw，False→r）、
        note←path（可追溯来源）。合成结构体成员（无独立 NodeId 的子
        Variable 节点）挂到所属变量的 ``members`` 上，在表里展开成派生行，
        绑定路径为 ``path.member``。服务端把数组元素暴露成 ``name[i]``
        真子节点且没给 ArrayDimensions 时，从下标推断维度；元素节点与
        Dimensions/IndexMin/IndexMax 元数据节点都不当独立变量或成员。
        长度：内置类型按字节数×元素数、字符串取快照字符数、UDT 按成员
        长度汇总×元素数。根组名取 ``group_name``
        参数，缺省用 JSON 根的 ``name``（如 ``gTest``）；各层级同名组并入、
        同路径变量跳过，不破坏已有数据——与 CSV 导入同一语义。
        """
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        with open(path, "r", encoding="utf-8-sig") as f:
            payload = json.load(f)
        if not isinstance(payload, dict):
            raise ValueError("不是有效的节点结构 JSON（顶层不是对象）")
        # 浏览导出里可能夹带 surrogateescape 留下的孤立代理字符，先归一化，
        # 否则这些变量一旦进页面，存盘时 UTF-8 编码会半途失败。
        payload = sanitize_surrogates(payload)
        # CODESYS 数组常被浏览成 Object 文件夹 + 元数据/元素子节点，
        # 先归一成一个数组变量，表格才不会比 PLC 多出 Dimensions 等项。
        payload = collapse_array_nodes(payload)
        target = (group_name or "").strip() \
            or str(payload.get("name") or "").strip() or "导入变量"
        endpoint = str(payload.get("endpoint") or "").strip() \
            or DEFAULT_CONNECTIONS[0]

        def find_or_add_subgroup(parent: dict, name: str) -> dict | None:
            for sub in parent.get("groups") or []:
                if sub["name"].strip().casefold() == name.casefold():
                    return sub
            if sum(1 for _ in self.iter_groups()) >= MAX_GROUPS:
                return None   # 组名额满了：变量并入当前组，不丢数据
            group = {"id": self._next_id("g"),
                     "name": self._unique_group_name(name), "variables": []}
            self._subgroups(parent).append(group)
            return group

        root = next(
            (g for g in self.groups
             if g["name"].strip().casefold() == target.casefold()), None)
        if root is None:
            if sum(1 for _ in self.iter_groups()) >= MAX_GROUPS:
                raise ValueError(f"变量组数量已达上限 {MAX_GROUPS}")
            root = {"id": self._next_id("g"),
                    "name": self._unique_group_name(target), "variables": []}
            self.groups.append(root)

        added = skipped = 0

        def collect_members(node: dict, parent_name: str = "") -> list:
            """合成结构体成员：挂到变量上，不当独立变量。

            CODESYS 把数组的 ``Dimensions`` / ``IndexMin`` / ``IndexMax`` 也
            暴露成 Variable 子节点——它们不是结构体成员；``name[i]`` 形态的
            元素节点同样跳过，改由父变量展开成派生元素行。
            """
            out = []
            for child in node.get("children") or []:
                if not isinstance(child, dict) \
                        or child.get("node_class") != "Variable":
                    continue
                m_name = str(child.get("name") or "").strip()
                if not m_name or m_name.casefold() in ARRAY_META_NAMES:
                    continue
                if parent_name and element_indices(m_name, parent_name) is not None:
                    continue
                opc = str(child.get("data_type") or child.get("type") or "").strip()
                dims = dims_from_lengths(child.get("array_dimensions")) \
                    or normalize_dims(child.get("array_dims"))
                subs = collect_members(child, m_name)
                entry = {
                    "name": m_name,
                    "type": map_opc_type(opc)[:TYPE_NAME_MAX]
                    or DEFAULT_VARIABLE["type"],
                    "address": str(child.get("node_id") or "").strip(),
                    "note": str(child.get("path") or "").strip(),
                    "writable": bool(child.get("writable")),
                }
                if dims:
                    entry[DIMS_FIELD] = dims
                entry["length"] = infer_length(
                    entry["type"], child.get("value"), subs, dims) or 1
                if subs:
                    entry["members"] = subs
                out.append(entry)
            return normalize_members(out)

        def members_for(entry: dict, name: str) -> list:
            members = collect_members(entry, name)
            if members:
                return members
            # 数组元素以真子节点暴露时（CODESYS），结构体成员挂在第一个
            # 元素节点下；把它取出来当父变量的结构定义。
            for child in entry.get("children") or []:
                if not isinstance(child, dict):
                    continue
                cname = str(child.get("name") or "").strip()
                if element_indices(cname, name) is None:
                    continue
                members = collect_members(child, cname)
                if members:
                    return members
            return []

        def make_var(entry: dict, group: dict) -> dict | None:
            name = str(entry.get("name") or "").strip()
            var_path = f"{self.group_path(group)}.{name}" if name else ""
            if not name or not self.unique_path(var_path):
                return None
            opc_type = str(entry.get("data_type") or "").strip()
            # ArrayDimensions = 各维长度 → [[0, n-1], ...]；旧导出没有该属性
            # 时按暴露出来的 name[i] 子节点下标推断（CODESYS 常见）。
            dims = dims_from_lengths(entry.get("array_dimensions")) \
                or normalize_dims(entry.get("array_dims")) \
                or dims_from_elements(entry, name)
            var = normalize_variable({
                "name": name,
                "type": map_opc_type(opc_type)[:TYPE_NAME_MAX],
                "address": str(entry.get("node_id") or "").strip(),
                "connection": endpoint,
                "access": "rw" if entry.get("writable") else "r",
                "note": str(entry.get("path") or "").strip(),
                DIMS_FIELD: dims,
            })
            var["name"] = name
            var["id"] = self._next_id("v")
            self._refresh_length(var)
            members = members_for(entry, name)
            if members:
                var["members"] = members
            inferred = infer_length(
                var["type"], entry.get("value"), members or None, dims)
            if inferred:
                var["length"] = inferred
            return var

        def append_var(group: dict, entry: dict) -> None:
            nonlocal added, skipped
            if len(group["variables"]) >= MAX_VARIABLES_PER_GROUP:
                skipped += 1
                return
            var = make_var(entry, group)
            if var is None:
                skipped += 1
                return
            group["variables"].append(var)
            added += 1

        def walk(node, group: dict) -> None:
            """Object 节点下钻建嵌套组；Variable 节点落成变量。"""
            if not isinstance(node, dict):
                return
            if node.get("node_class") == "Variable":
                append_var(group, node)
                return
            node_name = str(node.get("name") or "").strip()
            here = group
            if node_name and node is not payload:
                here = find_or_add_subgroup(group, node_name) or group
            for child in node.get("children") or []:
                walk(child, here)

        children = payload.get("children")
        if isinstance(children, list) and children:
            for child in children:
                walk(child, root)
        else:
            # 旧导出：只有扁平 variables 列表（和树是同一份数据的两种形态）
            entries = payload.get("variables")
            if not isinstance(entries, list):
                entries = []
            for entry in entries:
                if isinstance(entry, dict):
                    append_var(root, entry)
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
