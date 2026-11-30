"""CODESYS 数组结构体类型的兜底推断表（无 Qt / asyncua 依赖）。

CODESYS 的 ``ARRAY[0..9] OF ST_AlarmShow`` 在 OPC UA 里不是 Variable，
而是 **Object 文件夹**：节点本身没有 DataType 属性，客户端 browse 只能
读到 ``Alarms2HMII[0]`` 下的成员。服务端不会把 ``ST_AlarmShow`` 这个
PLC 声明类型告诉客户端，所以导出 JSON 的类型列会空着，导入变量表后
回退成默认 ``Int16``。

这里按「成员名集合」做精确匹配，命中时把 PLC 侧真实类型名写回导出节点。
表是可插值的：现场遇到新的 UDT 用 :func:`register_struct_type` 注册，
或者把名字加进 :data:`STRUCT_TYPE_SIGNATURES`。
"""
from __future__ import annotations

from typing import Iterable

#: 成员名集合（大小写不敏感）→ PLC 声明类型名。
STRUCT_TYPE_SIGNATURES: dict[frozenset[str], str] = {
    frozenset((
        "alarmcode", "timestamp", "category", "wstext", "bvisible",
    )): "ST_AlarmShow",
}


def register_struct_type(members: Iterable[str], type_name: str) -> None:
    """运行时注册一种 UDT 的成员签名 → 类型名映射。"""
    key = frozenset(str(m).strip().casefold() for m in members if str(m).strip())
    if key:
        STRUCT_TYPE_SIGNATURES[key] = str(type_name).strip()


def infer_struct_type(members: Iterable[dict] | None, default: str = "") -> str:
    """按结构成员签名推断 PLC 的 UDT 名；推不出返回 ``default``。

    ``members`` 是导出 JSON 里 ``children`` 形态的成员字典列表。成员顺序
    在 OPC UA browse 里不保证稳定，所以用集合做键。
    """
    names = set()
    for item in members or []:
        name = str(item.get("name") if isinstance(item, dict) else item).strip()
        if name:
            names.add(name.casefold())
    if not names:
        return default
    return STRUCT_TYPE_SIGNATURES.get(frozenset(names), default)
