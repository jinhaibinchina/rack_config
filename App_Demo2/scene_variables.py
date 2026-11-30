"""读取 ``demo_test.json`` 里的变量树，生成 OPC UA 点位清单。

场景中的变量按 ``variables.groups`` 递归嵌套，完整 tag 由组路径 + 变量名拼成，
与图元 ``bindings[].tag`` 完全同形；``address`` 就是 asyncua 能直接吃的
NodeId 字符串（形如 ``ns=4;s=|var|Inovance-ARM-Linux.Application...``）。

注意：原场景里个别中文变量名在导出时已变成 U+FFFD（显示为 ``?``），这里
原样保留——tag / NodeId 必须逐字节一致才能和绑定、服务端节点对上。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

DEFAULT_SCENE = Path(__file__).resolve().parent / "demo_test.json"
# Windows 上 4840 常被系统保留（bind 报 10013），仿真服务用 4842。
DEFAULT_SIM_ENDPOINT = "opc.tcp://127.0.0.1:4842"


@dataclass(frozen=True)
class VariableSpec:
    """一个 OPC UA 点位。``tag`` 是业务 key，``node_id`` 是 NodeId 字符串。"""

    tag: str
    node_id: str
    type_name: str
    access: str
    name: str
    group: str
    poll_ms: int
    #: 数组闭区间对，如 ((0, 19), (0, 9))；标量为空。
    dims: tuple[tuple[int, int], ...] = ()
    array_count: int = 1

    @property
    def writable(self) -> bool:
        return "w" in self.access.lower()

    @property
    def dim_lengths(self) -> tuple[int, ...]:
        return tuple(hi - lo + 1 for lo, hi in self.dims)

    def flat_index(self, indices: tuple[int, ...]) -> int:
        """多维下标 → 一维数组偏移（行优先，与 Designer_V2 ``iter_indices`` 同口径）。"""
        if not self.dims:
            return 0
        if len(indices) != len(self.dims):
            raise ValueError(f"维度不匹配: {indices} vs {self.dims}")
        flat = 0
        for (lo, hi), idx in zip(self.dims, indices):
            n = hi - lo + 1
            if idx < lo or idx > hi:
                raise IndexError(f"下标 {idx} 越界 [{lo},{hi}]")
            flat = flat * n + (idx - lo)
        return flat

    def _is_nested(self, value: Any) -> bool:
        """服务端给的是 list[list[...]]（真二维）还是扁平 list。"""
        return (bool(self.dims) and isinstance(value, (list, tuple))
                and len(value) == self.dim_lengths[0]
                and bool(value) and isinstance(value[0], (list, tuple)))

    def _offsets(self, indices: tuple[int, ...]) -> tuple[int, ...]:
        if len(indices) != len(self.dims):
            raise ValueError(f"维度不匹配: {indices} vs {self.dims}")
        out: list[int] = []
        for (lo, hi), idx in zip(self.dims, indices):
            if idx < lo or idx > hi:
                raise IndexError(f"下标 {idx} 越界 [{lo},{hi}]")
            out.append(idx - lo)
        return tuple(out)

    def element_value(self, value: Any, indices: tuple[int, ...]) -> Any:
        """从基础数组值里取一个元素，兼容嵌套二维 / 扁平一维两种回传形态。"""
        if not self.dims:
            return value
        offsets = self._offsets(indices)
        if self._is_nested(value):
            cur = value
            for off in offsets:
                if not isinstance(cur, (list, tuple)) or off >= len(cur):
                    return None
                cur = cur[off]
            return cur
        flat = self.flat_index(indices)
        return value[flat] if isinstance(value, (list, tuple)) \
            and 0 <= flat < len(value) else None

    def set_element_value(self, value: Any, indices: tuple[int, ...],
                          new_value: Any) -> Any:
        """写一个元素并返回新容器（形状与读到的值保持一致）。"""
        if not self.dims:
            return new_value
        offsets = self._offsets(indices)
        container = value if isinstance(value, (list, tuple)) else []
        if self._is_nested(container):
            rows = [list(row) if isinstance(row, (list, tuple)) else []
                    for row in container]
            cur = rows
            for off in offsets[:-1]:
                if off >= len(cur):
                    return container
                cur = cur[off]
            if offsets[-1] < len(cur):
                cur[offsets[-1]] = new_value
            return rows
        flat = self.flat_index(indices)
        items = list(container)
        while len(items) <= flat:
            items.append(None)
        items[flat] = new_value
        return items


@dataclass(frozen=True)
class ArrayRef:
    """绑定里的数组元素派生 tag，如 ``GVL.a[0,0]`` → 基础变量 ``GVL.a``。"""

    tag: str
    base_tag: str
    indices: tuple[int, ...]

    @property
    def suffix(self) -> str:
        return ",".join(str(i) for i in self.indices)


@dataclass
class SceneVariables:
    """场景变量清单 + 图元绑定用到的 tag 集合。"""

    page_path: str
    endpoint: str
    specs: list[VariableSpec]
    bound_tags: frozenset[str]
    array_refs: tuple[ArrayRef, ...] = ()

    def by_tag(self, tag: str) -> VariableSpec | None:
        for spec in self.specs:
            if spec.tag == tag:
                return spec
        return None

    def array_ref_of(self, tag: str) -> ArrayRef | None:
        for ref in self.array_refs:
            if ref.tag == tag:
                return ref
        return None

    def resolve_spec(self, tag: str) -> VariableSpec | None:
        """派生 tag 解析到基础数组变量（写入 / 类型收敛用）。"""
        spec = self.by_tag(tag)
        if spec is not None:
            return spec
        ref = self.array_ref_of(tag)
        return self.by_tag(ref.base_tag) if ref else None

    @property
    def node_map(self) -> dict[str, str]:
        """只订阅真实节点：派生 tag 不是独立 OPC UA 节点，不能混进来。"""
        return {spec.tag: spec.node_id for spec in self.specs}

    @property
    def display_specs(self) -> list[VariableSpec]:
        """监视表展示用：真实点位 + 派生数组元素行（NodeId 带下标后缀）。"""
        out = list(self.specs)
        for ref in self.array_refs:
            base = self.by_tag(ref.base_tag)
            if base is None:
                continue
            out.append(VariableSpec(
                tag=ref.tag, node_id=f"{base.node_id}[{ref.suffix}]",
                type_name=base.type_name, access="r", name=ref.suffix,
                group=base.group, poll_ms=base.poll_ms))
        return out


def _poll_ms(raw: Any) -> int:
    text = str(raw or "")
    digits = "".join(ch for ch in text if ch.isdigit())
    if digits:
        return max(50, int(digits))
    return 1000


def _walk_groups(groups: Any, prefix: str = "") -> Iterator[tuple[str, dict]]:
    for group in groups or ():
        if not isinstance(group, dict):
            continue
        name = str(group.get("name") or "")
        path = f"{prefix}.{name}" if prefix else name
        for var in group.get("variables") or ():
            if isinstance(var, dict):
                yield path, var
        yield from _walk_groups(group.get("groups") or (), path)


def _bound_tags(page: dict) -> frozenset[str]:
    tags: set[str] = set()
    for item in page.get("items") or ():
        if not isinstance(item, dict):
            continue
        raw = item.get("bindings") or {}
        if not isinstance(raw, dict):
            continue
        for entry in raw.values():
            if isinstance(entry, dict) and entry.get("tag"):
                tags.add(str(entry["tag"]).strip())
    return frozenset(tags)


_ARRAY_TAG = re.compile(r"^(.+)\[(\d+(?:\s*,\s*\d+)*)\]$")


def _array_refs(tags: frozenset[str], specs: list[VariableSpec]) -> tuple[ArrayRef, ...]:
    """从绑定 tag 里挑出 ``base[i,j]`` 派生项；base 必须是场景里的真实变量。"""
    bases = {spec.tag for spec in specs}
    refs: list[ArrayRef] = []
    for tag in sorted(tags):
        match = _ARRAY_TAG.match(tag)
        if not match:
            continue
        base = match.group(1).strip()
        if base not in bases:
            continue
        indices = tuple(int(part.strip()) for part in match.group(2).split(","))
        refs.append(ArrayRef(tag=tag, base_tag=base, indices=indices))
    return tuple(refs)


def _parse_dims(raw: Any) -> tuple[tuple[int, int], ...]:
    out: list[tuple[int, int]] = []
    for pair in raw or ():
        if isinstance(pair, (list, tuple)) and len(pair) >= 2:
            try:
                lo, hi = int(pair[0]), int(pair[1])
            except (TypeError, ValueError):
                continue
            out.append((lo, hi))
    return tuple(out)


def load_scene_variables(page_path: str | Path | None = None) -> SceneVariables:
    """解析场景变量树；文件路径缺省为本目录下的 ``demo_test.json``。"""
    path = Path(page_path) if page_path else DEFAULT_SCENE
    with open(path, encoding="utf-8") as fh:
        page = json.load(fh)

    specs: list[VariableSpec] = []
    endpoints: list[str] = []
    for group_path, var in _walk_groups((page.get("variables") or {}).get("groups")):
        tag = f"{group_path}.{var.get('name', '')}" if group_path else str(var.get("name", ""))
        node_id = str(var.get("address") or "").strip()
        if not tag.endswith(".") and node_id:
            dims = _parse_dims(var.get("array_dims"))
            count = 1
            for lo, hi in dims:
                count *= max(0, hi - lo + 1)
            specs.append(VariableSpec(
                tag=tag,
                node_id=node_id,
                type_name=str(var.get("type") or "String"),
                access=str(var.get("access") or "r"),
                name=str(var.get("name") or ""),
                group=group_path,
                poll_ms=_poll_ms(var.get("poll_ms")),
                dims=dims,
                array_count=max(count, int(var.get("array_count") or 1)),
            ))
        conn = str(var.get("connection") or "").strip()
        if conn and conn not in endpoints:
            endpoints.append(conn)

    bound_tags = _bound_tags(page)
    return SceneVariables(
        page_path=str(path),
        endpoint=endpoints[0] if endpoints else DEFAULT_SIM_ENDPOINT,
        specs=specs,
        bound_tags=bound_tags,
        array_refs=_array_refs(bound_tags, specs),
    )
