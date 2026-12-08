"""图元属性 → 变量 tag 的绑定规格（设计态与运行态共用）。

设计取舍
--------
* **绑定表存图元内**：每条 page 记录可选 ``bindings`` 字段，形如
  ``{"context": {"tag": "GVL_HMI.x", "apply": "text"}}``。没有绑定就不写这个
  键，保持「未编辑记录 round-trip 零改动」契约；进 ``_page`` 即自动获得 JSON
  序列化与整页 undo/redo（``PageHistory`` 快照）。
* **属性白名单**：只放开几个关键显示属性（文本 / 勾选 / 可见性 / 填充 /
  字号 / 控件文本 / 控件数值），几何属性（id、name、center_pos、width…）
  一律不绑，避免运行态数据推着画面乱跳。线宽 / 描边色 / 不透明度 / 圆角
  刻意**不开放**绑定——它们是设计期定稿的外观细节，不参与运行态变量驱动。
  存量页面里已存在的这四类绑定在运行态不再被应用（``iter_page_bindings``
  按白名单过滤），属性面板也不再显示对应行；其余绑定行为不变。
* **双向**：缺省 ``mode="r"``（只读，外部推值 → 画面刷新，向后兼容存量页面）；
  ``mode="rw"`` / ``"w"`` 额外打开反向写——用户在运行态操作 widget 控件或点击
  checkbox 图元时，把新值作为写请求发到 ``TagBus.writeRequested``，由外部业务
  / PLC 订阅后真正写设备。Designer_V2 自身不碰 PLC。
* **显示写不污染**：读方向把值写进实时显示字段，不写设计数据（见
  :meth:`runtime.elements.RuntimeElement.apply_binding`）。
* **tag 手填字符串**：DesignerV2 刻意不含 PLC / 点位表，tag 是自由字符串，
  外部按同名 key 推给 ``TagBus.update`` / 订阅 ``TagBus.writeRequested`` 即可。
* **类型约束**：每个可绑定属性声明兼容的变量数据类型
  （:data:`COMPATIBLE_TYPES`），属性面板的变量下拉只列出兼容类型的变量；
  手填 tag 仍放行（外部 tag 约定自由），运行态按 apply 兜底转换。
* **数值缩放**：``offsetX`` / ``offsetY`` 的绑定条目可带
  ``"scale": {"gain": 1.0, "bias": 0.0}``，运行态按
  ``偏移 = 变量值 × 增益 + 偏移量`` 换算后才落到场景坐标（工程量 mm → 像素
  这类线性换算）。缺省增益 1 / 偏移量 0 即恒等，此时**不写这个键**，
  存量记录保持零改动。
* **外观变化（颜色动画）**：``appearance`` 绑定不吃外部推的颜色值，而是
  图元自带「值域 → 前景色(描边) / 背景色(填充)」区间表（存量在绑定条目的
  ``ranges`` 里，对齐组态软件的「外观变化」动画）。运行态每推一个数值，
  命中第一个 ``min <= v <= max`` 的区间就套用它两行颜色，不命中保持设计态
  颜色。Bool 变量退化为 0 / 1 两段区间。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from PySide6.QtGui import QColor


@dataclass(frozen=True)
class BindableProperty:
    """一个可绑定的图元属性。"""

    key: str            # page 记录里的字段名（style.* 用不带前缀的短名）
    label: str          # 属性面板显示名
    apply: str          # 缺省 coercion 种类
    target: str         # "element"（写 RuntimeElement 显示字段）或 "control"（写 QWidget）
    types: tuple[str, ...] | None = None  # 适用图元类型；None 表示全部


# 顺序即属性面板的展示顺序。几何属性刻意不在表内；
# 线宽 / 描边色 / 不透明度 / 圆角也不开放绑定（见模块 docstring）。
# fill_color / fill 合并成 appearance「外观变化」：颜色不再由外部直接推值，
# 改由图元自带的值域区间表驱动（组态软件「外观变化」动画口径）。
BINDABLE_PROPERTIES: tuple[BindableProperty, ...] = (
    BindableProperty("context", "文本内容", "text", "element", ("text",)),
    BindableProperty("checked", "勾选状态", "bool", "element", ("checkbox",)),
    BindableProperty("visible", "可见性", "bool", "element"),
    BindableProperty("appearance", "外观变化", "color_anim", "element"),
    # 位置偏移：相对设计态初始中心的场景坐标增量（X / Y 分开绑定）。
    BindableProperty("offsetX", "X 偏移（场景）", "number", "element"),
    BindableProperty("offsetY", "Y 偏移（场景）", "number", "element"),
    BindableProperty("font_size", "字号", "number", "element", ("text",)),
    BindableProperty("widgetText", "控件文本", "text", "control", ("widget",)),
    BindableProperty("widgetValue", "控件数值", "number", "control", ("widget",)),
    # 按钮事件：只写 Bool 变量，三行在属性面板里靠 EVENT_FIELDS 限定到 pushbutton。
    BindableProperty("pressed", "按下时", "bool", "control", ("widget",)),
    BindableProperty("released", "释放时", "bool", "control", ("widget",)),
    BindableProperty("clicked", "单击时", "bool", "control", ("widget",)),
)

BY_KEY: dict[str, BindableProperty] = {p.key: p for p in BINDABLE_PROPERTIES}

# ---------------------------------------------------------------------------
# 变量数据类型约束：属性 → 兼容类型（变量模型 TYPE_CHOICES 口径）
# ---------------------------------------------------------------------------
BOOL_TYPES: tuple[str, ...] = ("Bool",)
NUMERIC_TYPES: tuple[str, ...] = (
    "Int8", "UInt8", "Int16", "UInt16", "Int32", "UInt32",
    "Int64", "UInt64", "Float32", "Float64",
)
TEXTUAL_TYPES: tuple[str, ...] = BOOL_TYPES + NUMERIC_TYPES + ("String",)

COMPATIBLE_TYPES: dict[str, frozenset[str]] = {
    "context": frozenset(TEXTUAL_TYPES),
    "checked": frozenset(BOOL_TYPES),
    "visible": frozenset(BOOL_TYPES),
    "appearance": frozenset(BOOL_TYPES + NUMERIC_TYPES),
    "font_size": frozenset(NUMERIC_TYPES),
    "offsetX": frozenset(NUMERIC_TYPES),
    "offsetY": frozenset(NUMERIC_TYPES),
    "widgetText": frozenset(TEXTUAL_TYPES),
    "widgetValue": frozenset(NUMERIC_TYPES),
    # 按钮事件只接受 Bool 变量：下拉/选择器都按这个口径过滤。
    "pressed": frozenset(BOOL_TYPES),
    "released": frozenset(BOOL_TYPES),
    "clicked": frozenset(BOOL_TYPES),
}


def compatible_types(key: str) -> frozenset[str] | None:
    """某属性兼容的变量类型；不在表内（理论上是几何属性）返回 None。"""
    return COMPATIBLE_TYPES.get(str(key))


# apply 下拉：(内部值, 中文标签)
APPLY_KINDS: tuple[tuple[str, str], ...] = (
    ("text", "文本"),
    ("bool", "布尔"),
    ("number", "数值"),
    ("color", "颜色"),
    ("color_anim", "外观变化"),
    ("raw", "原值"),
)
APPLY_LABELS: dict[str, str] = dict(APPLY_KINDS)

# 读写方向下拉：(内部值, 中文标签)。缺省 "r" 保持存量页面只读语义。
MODE_KINDS: tuple[tuple[str, str], ...] = (
    ("r", "只读（画面显示）"),
    ("rw", "读写（可回写）"),
    ("w", "只写（仅回写）"),
)
MODE_LABELS: dict[str, str] = dict(MODE_KINDS)
DEFAULT_MODE = "r"

# 按钮事件：按下 / 释放 / 单击 → 按 action 置位 / 复位 / 翻转 Bool 变量。
EVENT_FIELDS: tuple[str, ...] = ("pressed", "released", "clicked")
ACTION_KINDS: tuple[tuple[str, str], ...] = (
    ("set", "置位（True）"),
    ("reset", "复位（False）"),
    ("toggle", "翻转"),
)
ACTION_LABELS: dict[str, str] = dict(ACTION_KINDS)
DEFAULT_ACTION = "toggle"

# 只有这些属性在运行时有"用户交互产出值"的入口，可打开反向写：
#   checked → checkbox 图元点击切换；widgetText/widgetValue → 真实控件编辑；
#   pressed/released/clicked → 按钮事件按 action 写 Bool 变量。
# 其余属性即使设成 rw 也不会有写事件（纯显示），面板对它们隐藏方向下拉。
WRITABLE_FIELDS: frozenset[str] = frozenset(
    {"checked", "widgetText", "widgetValue", *EVENT_FIELDS})


def bindables_for(type_name: str) -> list[BindableProperty]:
    """某图元类型可绑定的属性列表。"""
    return [p for p in BINDABLE_PROPERTIES
            if p.types is None or type_name in p.types]


#: 位置偏移可做线性换算的字段（偏移 = 变量值 × 增益 + 偏移量）。
SCALE_FIELDS: tuple[str, ...] = ("offsetX", "offsetY")

#: 缩放缺省值：增益 1 / 偏移量 0 = 恒等换算（不写进 page，存量记录零改动）。
DEFAULT_SCALE: dict[str, float] = {"gain": 1.0, "bias": 0.0}


def normalize_scale(raw: Any) -> dict[str, float] | None:
    """把 ``{"gain", "bias"}`` 规范成浮点字典；完全非法返回 ``None``。

    缺项按缺省补（增益 1 / 偏移量 0），能转数值的项才收；增益为 0 会让
    映射退化成常量，但那是用户的显式选择，这里不拦。
    """
    if not isinstance(raw, dict):
        return None
    out = dict(DEFAULT_SCALE)
    seen = False
    for key in ("gain", "bias"):
        if key not in raw:
            continue
        try:
            out[key] = float(raw.get(key))
        except (TypeError, ValueError):
            continue
        seen = True
    return out if seen else None


def is_identity_scale(scale: Any) -> bool:
    """缩放是否恒等（增益 1 / 偏移量 0）；恒等不写进 page。"""
    norm = normalize_scale(scale)
    if norm is None:
        return True
    return abs(norm["gain"] - 1.0) < 1e-12 and abs(norm["bias"]) < 1e-12


def scaled_value(value: Any, scale: Any) -> float:
    """``变量值 × 增益 + 偏移量``；非法入参按 0 / 恒等兜底。"""
    try:
        num = float(value)
    except (TypeError, ValueError):
        num = 0.0
    norm = normalize_scale(scale) or dict(DEFAULT_SCALE)
    return num * norm["gain"] + norm["bias"]


def normalize_binding(entry: Any, default_apply: str = "text") -> dict:
    """把一条绑定规格规范成 ``{"tag", "apply", "mode"}``（+ 可选 ``ranges`` / ``action``）。

    ``mode`` 缺省 ``"r"``（只读），因此存量页面里没有这个键的绑定行为不变。
    ``appearance`` 绑定的 ``ranges`` 列表原样规范化后透传；按钮事件的
    ``action``（set/reset/toggle）仅在显式给出时保留。位置偏移的 ``scale``
    （增益 / 偏移量）同样只在记录里本来就有且能解析时透传。其余绑定不带这些
    键，保持存量记录逐字段 round-trip。
    """
    if isinstance(entry, str):
        return {"tag": entry, "apply": default_apply, "mode": DEFAULT_MODE}
    if isinstance(entry, dict):
        tag = str(entry.get("tag") or "").strip()
        apply = str(entry.get("apply") or "").strip() or default_apply
        if apply not in APPLY_LABELS:
            apply = default_apply
        mode = str(entry.get("mode") or "").strip().lower() or DEFAULT_MODE
        if mode not in MODE_LABELS:
            mode = DEFAULT_MODE
        out: dict = {"tag": tag, "apply": apply, "mode": mode}
        if "ranges" in entry:
            out["ranges"] = normalize_ranges(entry.get("ranges"))
        scale = normalize_scale(entry.get("scale"))
        if scale is not None:
            out["scale"] = scale
        action = str(entry.get("action") or "").strip().lower()
        if action in ACTION_LABELS:
            out["action"] = action
        return out
    return {"tag": "", "apply": default_apply, "mode": DEFAULT_MODE}


def control_binding_readonly(record: Any) -> bool:
    """控件的值绑定是否全部为只读（设计态 / 运行态共用口径）。

    ``widgetValue`` / ``widgetText`` 是真实控件能回写的两个字段：只要其中
    有一条是 ``rw`` / ``w``，控件就保持可编辑；全部为 ``r`` 才算只读。
    没有值绑定时返回 ``False``（存量行为：控件本来就可编辑）。
    """
    if not isinstance(record, dict):
        return False
    raw = record.get("bindings")
    if not isinstance(raw, dict) or not raw:
        return False
    modes = []
    for key in ("widgetValue", "widgetText"):
        entry = raw.get(key)
        if entry is None:
            continue
        modes.append(normalize_binding(entry, BY_KEY[key].apply)["mode"])
    if not modes:
        return False
    return all(mode == "r" for mode in modes)


#: 外观变化区间表的字段（值域 → 前景色=描边 / 背景色=填充）。
RANGE_FIELDS: tuple[str, ...] = ("min", "max", "stroke", "fill_color")

#: 新 appearance 绑定的缺省区间：Bool 变量直接用 0 / 1 两段；
#: 数值变量把它当起点再改。颜色对齐组态软件常用档（白常态 / 绿告警）。
DEFAULT_APPEARANCE_RANGES: tuple[dict, ...] = (
    {"min": 0.0, "max": 0.0, "stroke": "#000000", "fill_color": "#ffffff"},
    {"min": 1.0, "max": 1.0, "stroke": "#000000", "fill_color": "#339966"},
)


def normalize_ranges(raw: Any) -> list[dict]:
    """把任意来源的区间表规范成 ``[{min, max, stroke, fill_color}, ...]``。

    非法行（缺数值端点 / 颜色无法识别）直接丢弃，不让脏数据进模型；
    ``min > max`` 的行交换成闭区间。颜色统一 ``#rrggbb``。
    """
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            lo = float(item.get("min"))
            hi = float(item.get("max"))
        except (TypeError, ValueError):
            continue
        if lo > hi:
            lo, hi = hi, lo
        out.append({
            "min": lo,
            "max": hi,
            "stroke": _color_text(item.get("stroke")),
            "fill_color": _color_text(item.get("fill_color")),
        })
    return out


def match_range(ranges: Any, value: Any) -> dict | None:
    """取命中值域的第一行（``min <= value <= max``，按表顺序）。

    Bool 先转 0 / 1 再比；无法转数值返回 None。都不命中返回 None，
    调用方保持现状外观。
    """
    if isinstance(value, bool):
        num = 1.0 if value else 0.0
    else:
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
    for row in normalize_ranges(ranges):
        if row["min"] <= num <= row["max"]:
            return row
    return None


def is_readable(norm: dict[str, str]) -> bool:
    """该绑定是否需要"外部推值 → 画面刷新"。"""
    return norm.get("mode", DEFAULT_MODE) in ("r", "rw")


def is_writable(norm: dict[str, str]) -> bool:
    """该绑定是否需要"用户操作 → 回写 tag"；字段本身还须在 WRITABLE_FIELDS。"""
    return norm.get("mode", DEFAULT_MODE) in ("w", "rw")


def coerce(value: Any, apply: str) -> Any:
    """按 apply 种类把外部值转成图元 / 控件能吃的值。

    * ``bool``：'1' / 'true' / 'on' / 'yes' 及非零数值为真；
    * ``number``：转 float（整数值保持 int 观感由消费方决定）；
    * ``color``：'#rrggbb' / 颜色名 / 0xRRGGBB 数值统一成 '#rrggbb'；
    * 其余按原值 / 字符串透传。
    """
    if apply == "bool":
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "on", "yes")
        return bool(value)
    if apply == "number":
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0
    if apply == "color_anim":
        # 外观变化：入参是要进值域表比大小的数值（Bool 转 0/1 由 match_range 管）
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0
    if apply == "color":
        return _color_text(value)
    if apply == "raw":
        return value
    return "" if value is None else str(value)


def _color_text(value: Any) -> str:
    """把数值 / 字符串颜色统一成 ``#rrggbb``；无法识别退回黑。"""
    if isinstance(value, bool):
        return "#ffffff" if value else "#000000"
    if isinstance(value, int):
        return "#{:06x}".format(value & 0xFFFFFF)
    if isinstance(value, (tuple, list)) and len(value) >= 3:
        try:
            c = QColor(int(value[0]), int(value[1]), int(value[2]))
            return c.name() if c.isValid() else "#000000"
        except (TypeError, ValueError):
            return "#000000"
    c = QColor(str(value))
    return c.name() if c.isValid() else "#000000"


def iter_page_bindings(page_record: dict) -> Iterable[tuple[str, dict[str, str]]]:
    """遍历一条 page 记录里所有"属性 → 有效绑定"对，跳过空 tag 与非法属性。"""
    raw = page_record.get("bindings")
    if not isinstance(raw, dict):
        return
    for field, entry in raw.items():
        spec = BY_KEY.get(str(field))
        if spec is None:
            continue
        norm = normalize_binding(entry, spec.apply)
        if norm["tag"]:
            yield field, norm
