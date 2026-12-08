"""widget 图元的控件变体：字段口径、解析、真实 Qt 控件与占位自绘。

对照 ``Designer/Core/elements.py::widget_element``（约 1257-2063 行）：
旧实现把「变体」做成 ``widgetType`` 一个字符串 → 7 个 Qt 类的一层分发，
本模块追加 ``progressbar`` / ``slider`` 两种变体，顶层字段是这 6 个：

    widgetType / widgetText / widgetFontSize / widgetFontFamily /
    widgetColor / widgetBackground

``widgetFontFamily`` 是本次新增的**可选**字段（缺省空串 = 跟随应用默认字体）：
旧 Core 的 ``to_dict`` / ``from_dict`` 只认自己那 5 个键，多出来的键它读时忽略、
保存时才可能丢掉，因此老设计器打开新页面不会报错；缺字段的老页面也绝不补写，
保证 JSON round-trip 零改动。字体族没有别的字段能承载（``widgetText`` 是内容 /
选项 / 数值范围，combobox 还按行拆选项），所以只能加一个顶层键。

旧 Core 的 ``paint`` 完全不区分变体（只画矩形 + "Widget"），不同外观来自
``EmbeddedWidgetLayer`` 挂载的真实 QWidget。重写版是平铺 QGraphicsItem，
因此这里补齐两件事：

* **变体化自绘**：设计态按每种控件画可辨识的占位外观（下拉三角、微调箭头、
  勾选框、按钮立体边等），不依赖真实控件就能看出变体。
* **运行态真实控件**：``GraphicsScene.set_scene_mode(True)`` 时用
  ``QGraphicsProxyWidget`` 挂载真实 QWidget（独立顶层 item、不进索引、
  不参与 page JSON），设计态不创建，保证 page_1 对拍与渲染确定性。

字段口径与默认値逐字对齐旧 Core，缺字段的老页面按默认值补全但**不回写**，
以保证 JSON round-trip 零改动。
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from typing import NamedTuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QComboBox, QDoubleSpinBox, QLabel,
    QLineEdit, QProgressBar, QPushButton, QSlider, QSpinBox, QTextEdit,
    QWidget,
)

try:
    from .g_binding import control_binding_readonly  # noqa: E402
except ImportError:  # pragma: no cover - 脚本直跑时按顶层模块导入
    from g_binding import control_binding_readonly  # noqa: E402

# 前 7 项顺序与旧 Core ``WIDGET_CONTROL_TYPES`` 一致；后 2 项是 CoreQGraphics
# 扩展（旧 Core 读到未知 widgetType 会安全退化成 QTextEdit，不会崩）。
# ``textedit`` 仍是默认 / 兜底项。
WIDGET_VARIANTS: tuple[str, ...] = (
    "textedit", "lineedit", "checkbox", "combobox",
    "pushbutton", "label", "spinbox", "progressbar", "slider",
)
WIDGET_VARIANT_LABELS: dict[str, str] = {
    "textedit": "多行文本", "lineedit": "输入框", "checkbox": "勾选框",
    "combobox": "下拉框", "pushbutton": "按钮", "label": "标签",
    "spinbox": "数字输入", "progressbar": "进度条", "slider": "滑动条",
}
WIDGET_DEFAULTS: dict[str, object] = {
    "widgetType": "textedit",
    "widgetText": "",
    "widgetFontSize": 12,
    # 空串 = 跟随应用默认字体（旧 Core 与本模块原有行为），存量页面不用补键
    "widgetFontFamily": "",
    "widgetColor": "#000000",
    "widgetBackground": "#ffffff",
}
# 旧 Core ``_apply_text``：这三类空文本时显示默认标题
DEFAULT_TITLES: dict[str, str] = {
    "checkbox": "选项", "pushbutton": "按钮", "label": "标签",
}
WIDGET_FIELD_KEYS = tuple(WIDGET_DEFAULTS)

_VERTICAL_ORIENTATIONS = frozenset(
    ("vertical", "v", "vert", "竖向", "垂直"))
_HORIZONTAL_ORIENTATIONS = frozenset(
    ("horizontal", "h", "horiz", "横向", "水平"))


class RangeConfig(NamedTuple):
    """进度条 / 滑动条共用的 ``widgetText`` 解析结果。"""

    minimum: int
    maximum: int
    value: int
    orientation: str


def normalize_variant(key) -> str:
    """未知 / 缺失的 ``widgetType`` 一律退化成 ``textedit``（旧 Core 兜底）。"""
    k = str(key or "")
    return k if k in WIDGET_VARIANTS else "textedit"


def widget_field(record: dict, key: str):
    """读一个 widget 专属顶层字段；缺字段时返回旧 Core 默认值，但不写回。"""
    return record.get(key, WIDGET_DEFAULTS[key])


def widget_variant(record: dict) -> str:
    return normalize_variant(widget_field(record, "widgetType"))


def widget_text(record: dict) -> str:
    return str(widget_field(record, "widgetText") or "")


def widget_font_family(record: dict) -> str:
    """控件字体族；空串表示「跟随应用默认字体」，调用方不要替换成具体字体。"""
    return str(widget_field(record, "widgetFontFamily") or "").strip()


def _css_font_family(record: dict) -> str:
    """把字体族拼成 ``font-family: "xxx";``；空串时不输出这一项。

    字体名里带引号或分号的极端情况按 CSS 转义，避免把整段样式表打断。
    """
    family = widget_font_family(record)
    if not family:
        return ""
    safe = family.replace("\\", "\\\\").replace('"', '\\"')
    return f'font-family: "{safe}";'


def widget_options(text: str) -> list[str]:
    """combobox：``widgetText`` 按行拆选项，去空白行；空则 ``["选项 1"]``。"""
    items = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    return items or ["选项 1"]


def widget_spin_config(text: str) -> tuple[int, int, int]:
    """spinbox：``widgetText`` 的 ``min=/max=/value=`` 逐行解析。

    缺省取 Qt ``QSpinBox`` 默认 0 / 99，value 缺省取 min；``min > max``
    自动交换，value 被 clamp 到 [min, max]。与旧 Core ``_apply_spinbox`` 一致。
    """
    cfg: dict[str, int] = {}
    for line in str(text or "").splitlines():
        if "=" not in line:
            continue
        key, raw = line.split("=", 1)
        key = key.strip().lower()
        if key not in ("min", "max", "value"):
            continue
        try:
            cfg[key] = int(float(raw.strip()))
        except (TypeError, ValueError):
            continue
    mn, mx = cfg.get("min", 0), cfg.get("max", 99)
    if mn > mx:
        mn, mx = mx, mn
    value = max(mn, min(cfg.get("value", mn), mx))
    return mn, mx, value


# ----------------------------------------------------------------------
# spinbox 数值格式：格式类型 / 小数位 / 字符域长度 / 自动补零
# ----------------------------------------------------------------------
# 这四行与 min/max/value 一样都是 ``widgetText`` 的 key=value 行，不新增顶层
# 字段、不碰几何。缺省值与旧行为逐字一致（十进制 / 0 位小数 / 不补宽 / 不补
# 零），因此存量页面一行不变、round-trip 零改动。见 ``SpinFormat``。
SPIN_NOTATION_DECIMAL = "decimal"
SPIN_NOTATION_SCIENTIFIC = "scientific"
SPIN_NOTATION_KEYS = (SPIN_NOTATION_DECIMAL, SPIN_NOTATION_SCIENTIFIC)
SPIN_NOTATION_LABELS = {
    SPIN_NOTATION_DECIMAL: "十进制",
    SPIN_NOTATION_SCIENTIFIC: "科学计数",
}
_SPIN_TRUE = frozenset(("1", "true", "yes", "on", "是", "补零"))

#: 四个格式键的缺省值（字符串口径，用于「缺省不补键」写回）。
SPIN_FORMAT_DEFAULTS: dict[str, str] = {
    "notation": SPIN_NOTATION_DECIMAL,
    "decimals": "0",
    "width": "0",
    "zeropad": "0",
}
SPIN_FORMAT_KEYS = tuple(SPIN_FORMAT_DEFAULTS)


class SpinFormat(NamedTuple):
    """spinbox 的完整数值格式（``widgetText`` 解析结果）。

    ``minimum`` / ``maximum`` / ``value`` 为浮点：旧页面只有整数行时解析成
    整数值（如 ``62.0``），格式化输出仍按缺省 0 位小数 → ``"62"``，与旧
    ``widget_spin_config`` 完全一致。``min > max`` 交换、``value`` clamp 沿用
    同一口径；``decimals`` 限制 0..6，``width`` 限制 0..40 防病态输入。

    ``capacity_maximum`` 是由字符域长度 / 小数位推导出的容量上限（见
    :func:`derived_spin_maximum`），``None`` 表示未设字符域（沿用旧 99 缺省）。
    有效 ``maximum`` = ``min(手写 max, capacity_maximum)``，所以手写上限永远
    不会撑爆字符域。
    """

    minimum: float
    maximum: float
    value: float
    notation: str
    decimals: int
    width: int
    zeropad: bool
    capacity_maximum: float | None


def derived_spin_maximum(
    width: int, decimals: int, minimum: float = 0.0
) -> float | None:
    """按字符域长度与小数位推导 spinbox 的容量上限。

    ``width`` 是总显示字符数——小数点、小数位、负号都占宽度：

    * 整数位 = ``width - decimals - 1``（小数位 > 0 时再扣 1 个小数点）
    * 若 ``minimum < 0``，再扣 1 位给负号
    * 上限 = ``10 ** 整数位 - 10 ** (-decimals)``

    例如 ``width=7, decimals=1, min>=0`` → 整数 5 位 → ``99999.9``，显示
    ``"99999.9"`` 正好 7 字符。``width <= 0`` 表示未启用字符域，返回
    ``None``（此时沿用旧 99 缺省，存量页面零改动）。
    """
    if width <= 0:
        return None
    int_digits = width - decimals - (1 if decimals > 0 else 0)
    if minimum < 0:
        int_digits -= 1
    int_digits = max(0, int_digits)
    return 10.0 ** int_digits - 10.0 ** (-decimals)


def derived_spin_minimum(width: int, decimals: int) -> float | None:
    """按字符域长度与小数位推导 spinbox 的对称负下限。

    与 :func:`derived_spin_maximum` 严格对称：``width=7, decimals=1`` →
    上限 ``99999.9``、下限 ``-99999.9``。这样 validator 允许输入负数，是
    「字符域联动负下限」的取值来源。``width <= 0`` → ``None``（未启用字符域，
    存量 min 仍 0）。手写负 min 时另由 :func:`derived_spin_maximum` 按负号
    占位收紧上限，避免显示串超出 width。
    """
    cap = derived_spin_maximum(width, decimals, 0.0)
    return None if cap is None else -cap


def widget_spin_format(text: str) -> SpinFormat:
    """从 ``widgetText`` 解析 spinbox 数值格式（缺省与旧行为一致）。

    设了 ``width`` 时有效上限由字符域容量推导并与手写 ``max`` 取较小者；
    未设时 ``max`` 仍缺省 99，存量页面逐字不变。
    """
    cfg: dict[str, str] = {}
    for line in str(text or "").splitlines():
        if "=" not in line:
            continue
        key, raw = line.split("=", 1)
        key = key.strip().lower()
        if key not in ("min", "max", "value", *SPIN_FORMAT_KEYS):
            continue
        cfg[key] = raw.strip()

    def _number(key: str, default: float) -> float:
        try:
            return float(cfg.get(key, default))
        except (TypeError, ValueError):
            return default

    # 只有「手写」的 min/max 才参与决策；缺省 0 / 99 不能把字符域容量压回去，
    # 否则设了 width / decimals 后范围仍是 0..99，正是要修掉的旧行为。
    explicit_max: float | None = None
    if "max" in cfg:
        try:
            explicit_max = float(cfg["max"])
        except (TypeError, ValueError):
            pass
    explicit_min: float | None = None
    if "min" in cfg:
        try:
            explicit_min = float(cfg["min"])
        except (TypeError, ValueError):
            pass

    notation = cfg.get("notation", SPIN_NOTATION_DECIMAL).lower()
    if notation not in SPIN_NOTATION_KEYS:
        notation = SPIN_NOTATION_DECIMAL

    def _int(key: str, default: int, hi: int) -> int:
        try:
            n = int(float(cfg.get(key, default)))
        except (TypeError, ValueError):
            return default
        return max(0, min(n, hi))

    decimals = _int("decimals", 0, 6)
    width = _int("width", 0, 40)
    zeropad = cfg.get("zeropad", "0").strip().lower() in _SPIN_TRUE

    # 字符域是硬容量：未手写 min/max 时上下限取推导值（对称）；手写时取
    # 「手写值与容量边界」中较保守的一个。手写负 min 时上限按负号占位收紧，
    # 避免显示串超出 width；未手写 min 时上下限对称，负数可正常输入。
    floor = derived_spin_minimum(width, decimals)
    if explicit_min is not None:
        mn = explicit_min
        capacity = derived_spin_maximum(width, decimals, mn)  # min<0 扣负号位
        if capacity is not None:
            mn = max(mn, -capacity)   # 手写下限不能低于容量可容纳的最小值
    else:
        mn = floor if floor is not None else 0.0
        capacity = derived_spin_maximum(width, decimals, 0.0)  # 对称上限
    if explicit_max is not None:
        mx = min(explicit_max, capacity) if capacity is not None else explicit_max
    else:
        mx = capacity if capacity is not None else 99.0
    if mn > mx:
        mn, mx = mx, mn
    value = max(mn, min(_number("value", mn), mx))
    return SpinFormat(mn, mx, value, notation, decimals, width, zeropad,
                      capacity)


def format_spin_value(fmt: SpinFormat, value: float | None = None) -> str:
    """按格式把一个数值渲染成显示串（唯一真值，设计态 / 运行态共用）。"""
    v = fmt.value if value is None else float(value)
    if fmt.notation == SPIN_NOTATION_SCIENTIFIC:
        text = f"{v:.{fmt.decimals}e}"
    else:
        text = f"{v:.{fmt.decimals}f}"
    if fmt.width > len(text):
        fill = "0" if fmt.zeropad else " "
        if text.startswith("-"):
            # 负号必须留在最左：rjust 会把 "-5.0" 变成 "000-5.0"，回读时
            # float() 直接抛错。改成对数字部分补位 → "-0005.0"。
            text = "-" + text[1:].rjust(fmt.width - 1, fill)
        else:
            text = text.rjust(fmt.width, fill)
    return text


def set_spin_format(text: str, **changes) -> str:
    """增量改写 ``widgetText`` 的 spin 格式键；缺省值删行（不补键）。

    只动传入的键，其余行（含 min/max/value 与未知行）原样保留，顺序稳定；
    属性能就地编辑某一项而不冲掉用户手填的其它行。
    """
    out: list[str] = []
    for line in str(text or "").splitlines():
        key = line.split("=", 1)[0].strip().lower() if "=" in line else None
        if key in changes:
            continue
        out.append(line)
    for key, value in changes.items():
        normalized = str(value).strip().lower()
        if normalized == SPIN_FORMAT_DEFAULTS.get(key):
            continue   # 回到缺省 → 不写该键，存量不补
        out.append(f"{key}={value}")
    return "\n".join(out).strip()


def widget_range_config(text: str) -> RangeConfig:
    """progressbar / slider：``widgetText`` 的 ``key=value`` 逐行解析。

    与 spinbox 一样复用已有 ``widgetText``，**不新增第 6 个顶层字段**。
    缺省 0 / 100 / 中值 / 横向；``min>max`` 交换、value clamp，等宽范围
    （min == max）也不会除零。方向支持中英文与 ``h`` / ``v`` 简写。
    """
    parsed: dict[str, int] = {}
    orientation = "horizontal"
    for line in str(text or "").splitlines():
        if "=" not in line:
            continue
        key, raw = line.split("=", 1)
        key = key.strip().lower()
        value = raw.strip()
        if key in ("min", "max", "value"):
            try:
                parsed[key] = int(float(value))
            except (TypeError, ValueError):
                continue
        elif key == "orientation":
            normalized = value.lower()
            if normalized in _VERTICAL_ORIENTATIONS:
                orientation = "vertical"
            elif normalized in _HORIZONTAL_ORIENTATIONS:
                orientation = "horizontal"
    mn, mx = parsed.get("min", 0), parsed.get("max", 100)
    if mn > mx:
        mn, mx = mx, mn
    value = parsed.get("value", (mn + mx) // 2)
    return RangeConfig(mn, mx, max(mn, min(value, mx)), orientation)


def widget_range_ratio(cfg: RangeConfig) -> float:
    """当前值在 [min, max] 中的比例；零宽范围返回 0。"""
    span = cfg.maximum - cfg.minimum
    if span <= 0:
        return 0.0
    return max(0.0, min(1.0, (cfg.value - cfg.minimum) / span))


def widget_display_text(variant: str, text: str) -> str:
    """占位自绘 / 真实控件上要显示的文本（按变体解释 ``widgetText``）。"""
    variant = normalize_variant(variant)
    text = str(text or "")
    if variant == "combobox":
        return widget_options(text)[0]
    if variant == "spinbox":
        return format_spin_value(widget_spin_format(text))
    if variant in ("progressbar", "slider"):
        cfg = widget_range_config(text)
        if variant == "slider":
            return str(cfg.value)
        return f"{int(round(widget_range_ratio(cfg) * 100))}%"
    return text or DEFAULT_TITLES.get(variant, "")


def _css_color(record: dict, key: str, fallback: str) -> str:
    raw = str(widget_field(record, key) or "")
    color = QColor(raw)
    return color.name() if color.isValid() else fallback


# ----------------------------------------------------------------------
# 下拉 / 微调箭头 + 勾选框：随包白色模板 PNG → 按 widgetColor 染色
# ----------------------------------------------------------------------
# 历史方案：运行时画 PNG → 调 pyside6-rcc 编 qrc → QResource 注册，样式表用
# ``:/...``。问题：frozen（PyInstaller）后 sys.executable 是 exe，同目录没有
# rcc，图标全部退化成方块 / 实心块。现改为：
#   * 白色模板 PNG 由 tools/gen_widget_icon_templates.py 预生成到
#     ``res/widget_icons``，V6.2 spec 收整个 res 目录 → 随包；
#   * 运行时读模板，QPainter CompositionMode_SourceIn 按 widgetColor 染色
#     （保留 alpha 抗锯齿），写临时 PNG；
#   * QSS ``image: url(绝对路径)`` 引用——实测这套 Qt 认正斜杠绝对路径，
#     不认 ``file://`` 前缀，也不认 QSS border 三角技巧 / SVG。
# 全程纯 Qt，无外部工具依赖，源码态与 frozen 态同一套逻辑。
_ARROW_DIR = os.path.join(tempfile.gettempdir(), "v2_widget_arrows")
_ARROW_URLS: dict[tuple[str, str], str] = {}
_TEMPLATE_KINDS = frozenset(("down", "up", "check"))


def _template_dir() -> str:
    """模板目录：frozen 用 ``_MEIPASS/res``，源码态用项目根 ``res``。"""
    base = getattr(sys, "_MEIPASS", "") or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "res", "widget_icons")


def _tint_template(path: str, color: str) -> QImage:
    """读白色模板并按 ``color`` 染色，alpha（含抗锯齿半透明）原样保留。"""
    source = QImage(path).convertToFormat(QImage.Format_ARGB32)
    image = QImage(source.size(), QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.drawImage(0, 0, source)
    painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
    painter.fillRect(image.rect(), QColor(color))
    painter.end()
    return image


def _icon_resource(color: str, kind: str) -> str:
    """按颜色+形态缓存，返回染色 PNG 的绝对路径 URL；模板缺失返回空串。

    ``down`` / ``up`` 供下拉与微调箭头，``check`` 供勾选框选中态。颜色取
    record 的 ``widgetColor``，与 ``paint_variant`` 设计态自绘同色。
    """
    if kind not in _TEMPLATE_KINDS:
        return ""
    key = (color, kind)
    if key in _ARROW_URLS:
        return _ARROW_URLS[key]
    template = os.path.join(_template_dir(), f"icon_{kind}.png")
    if not os.path.isfile(template):
        return ""
    try:
        os.makedirs(_ARROW_DIR, exist_ok=True)
        tag = hashlib.md5(f"{color}|{kind}".encode("utf-8")).hexdigest()[:10]
        alias = f"icon_{tag}.png"
        png = os.path.join(_ARROW_DIR, alias)
        _tint_template(template, color).save(png)
        # QSS 只认正斜杠绝对路径；file:// 前缀在这套 Qt 上不渲染。
        url = os.path.abspath(png).replace(os.sep, "/")
        _ARROW_URLS[key] = url
        return url
    except (OSError, ValueError):
        return ""


def _arrow_resource(color: str, direction: str) -> str:
    """兼容旧调用名：三角箭头资源。"""
    return _icon_resource(color, direction)


def widget_style_sheet(record: dict, *, readonly: bool = False) -> str:
    """运行态控件样式：逐变体复刻 :func:`paint_variant` 的设计态外观。

    ``readonly=True`` 时 combobox 连右侧下拉按钮 / 三角一起去掉（其余变体
    的样式不受这个参数影响，read-only spinbox 靠 ``setButtonSymbols``）。

    旧实现只有裸属性 ``color / background-color / font-size``：QSS 里裸属性
    优先级低于控件类型的默认样式，于是运行态丢掉了设计态的彩色描边，
    下拉 / 微调按钮、勾选框、进度条文字、滑块配色也全跟着系统主题走。
    这里改为**每个变体一条具体选择器**，至少保证两态在以下方面一致：

    * 边框：设计态用 ``widgetColor`` 画 2px 实框，运行态同色同宽；
    * 底色 / 文字色 / 字号 / 字体族：与设计态同源字段；
    * 变体特征：按钮立体边、下拉三角 + 分隔线、微调上下箭头、
      勾选框方框、进度条百分比文字、滑块轨道 + 方块手柄。

    设计态 ``paint_variant`` 的笔宽随图元尺寸变化（``min(w,h)*0.035``），
    样式表拿不到图元尺寸，统一取 2px —— 常见控件框高 60~80 时误差 < 0.5px。
    """
    try:
        fs = int(float(widget_field(record, "widgetFontSize")))
    except (TypeError, ValueError):
        fs = 12
    fg = _css_color(record, "widgetColor", "#000000")
    bg = _css_color(record, "widgetBackground", "#ffffff")
    light = QColor(bg).lighter(145).name()
    dark = QColor(bg).darker(145).name()
    track = QColor(bg).darker(130).name()
    font = f"font-size: {max(1, fs)}pt;{_css_font_family(record)}"
    base = f"color: {fg}; background-color: {bg}; {font}"
    border = f"border: 2px solid {fg};"
    variant = widget_variant(record)

    if variant == "label":
        return f"QLabel {{ {base} {border} padding: 0 2px; }}"

    if variant == "lineedit":
        return f"QLineEdit {{ {base} {border} padding-left: 6px; }}"

    if variant == "pushbutton":
        # 设计态按钮：上 / 左高亮，下 / 右阴影；QSS 四边独立着色可复刻。
        # 自定义 QSS 会顶掉系统默认按压效果（按下 / 抬起完全一样），
        # 必须自己补 :pressed——立体边反转（高亮 / 阴影互换）+ 底色加深
        # + 内容下移 1px，反馈全部从 widgetBackground 派生，不加新字段。
        hover_bg = QColor(bg).lighter(108).name()
        pressed_bg = QColor(bg).darker(118).name()
        return (
            f"QPushButton {{ {base} border: 2px solid {fg};"
            f" border-top-color: {light}; border-left-color: {light};"
            f" border-bottom-color: {dark}; border-right-color: {dark}; }}"
            f"QPushButton:hover {{ background-color: {hover_bg}; }}"
            f"QPushButton:pressed {{ background-color: {pressed_bg};"
            f" border-top-color: {dark}; border-left-color: {dark};"
            f" border-bottom-color: {light}; border-right-color: {light};"
            f" padding-top: 1px; padding-left: 1px; }}"
        )

    if variant == "checkbox":
        check = _icon_resource(fg, "check")
        # 打勾优先用随包模板染色的 PNG；模板缺失时退回实心块
        checked = (f"image: url({check}); background: {bg};" if check
                   else f"background: {fg};")
        return (
            f"QCheckBox {{ {base} {border} padding-left: 6px; }}"
            f"QCheckBox::indicator {{ width: 14px; height: 14px;"
            f" background: {bg}; border: 2px solid {fg}; }}"
            f"QCheckBox::indicator:checked {{ {checked} }}"
        )

    if variant == "combobox":
        if readonly:
            # 绑定只读：右侧下拉区完全不出现，避免误导用户能展开选项。
            return (
                f"QComboBox {{ {base} {border} padding-left: 6px; }}"
                "QComboBox::drop-down { width: 0px; border: none;"
                " background: transparent; }"
                "QComboBox::down-arrow { image: none; width: 0px; height: 0px;"
                " border: none; }"
            )
        down = _arrow_resource(fg, "down")
        arrow = (f"image: url({down}); width: 16px; height: 12px;"
                 if down else
                 "image: none; border-style: solid; border-width: 0 6px 8px 6px;"
                 f" border-color: transparent transparent {fg} transparent;"
                 " width: 0px; height: 0px;")
        return (
            f"QComboBox {{ {base} {border} padding-left: 6px; }}"
            f"QComboBox::drop-down {{ width: 26px; border: none;"
            f" border-left: 1px solid {light}; background: transparent; }}"
            f"QComboBox::down-arrow {{ {arrow} margin-top: 2px; }}"
        )

    if variant == "spinbox":
        up = _arrow_resource(fg, "up")
        down = _arrow_resource(fg, "down")
        up_arrow = (f"image: url({up}); width: 12px; height: 9px;" if up else
                    "image: none; border-style: solid;"
                    " border-width: 0 5px 7px 5px;"
                    f" border-color: transparent transparent {fg} transparent;"
                    " width: 0px; height: 0px;")
        down_arrow = (f"image: url({down}); width: 12px; height: 9px;"
                      if down else
                      "image: none; border-style: solid;"
                      " border-width: 7px 5px 0 5px;"
                      f" border-color: {fg} transparent transparent transparent;"
                      " width: 0px; height: 0px;")
        # QDoubleSpinBox 不是 QSpinBox 的子类，浮点格式化走它时也要一份样式。
        # 两份选择器各自完整输出（不写成逗号并列）：
        #  1) 既有门禁按精确子串 "QSpinBox {" / "QSpinBox::up-arrow" 断言；
        #  2) 浮点 / 科学计数格式的真实控件不能掉色。
        def _spin_css(sel: str) -> str:
            return (
                f"{sel} {{ {base} {border} padding-left: 6px;"
                " padding-right: 24px; }"
                f"{sel}::up-button, {sel}::down-button {{ width: 22px;"
                f" background: {bg}; border: none; border-left: 1px solid {light}; }}"
                f"{sel}::up-arrow {{ {up_arrow} }}"
                f"{sel}::down-arrow {{ {down_arrow} }}"
            )

        return _spin_css("QSpinBox") + _spin_css("QDoubleSpinBox")

    if variant == "progressbar":
        # 设计态在填充段用底色写百分比、未填充段用前景色写；QSS 做不到分段
        # 着色，优先保住「有百分比文字 + 深蓝填充 + 深蓝描边」的整体观感。
        return (
            f"QProgressBar {{ color: {bg}; background-color: {bg}; {font}"
            f" {border} border-radius: 0; text-align: center; }}"
            f"QProgressBar::chunk {{ background-color: {fg}; }}"
        )

    if variant == "slider":
        return (
            f"QSlider {{ {base} {border} }}"
            f"QSlider::groove:horizontal {{ height: 4px; background: {track};"
            " border: none; margin: 0 6px; }"
            f"QSlider::groove:vertical {{ width: 4px; background: {track};"
            " border: none; margin: 6px 0; }"
            f"QSlider::handle:horizontal {{ background: {fg}; width: 12px;"
            f" height: 12px; margin: -5px 0; border: 1px solid {fg};"
            " border-radius: 0; }"
            f"QSlider::handle:vertical {{ background: {fg}; width: 12px;"
            f" height: 12px; margin: 0 -5px; border: 1px solid {fg};"
            " border-radius: 0; }"
        )

    # textedit（含未知变体退化）
    return (
        f"QTextEdit {{ {base} {border} padding: 4px; }}"
    )


class _FormattedSpinBox(QDoubleSpinBox):
    """按 ``SpinFormat`` 渲染的浮点微调框（仅小数 / 科学计数格式时使用）。

    ``textFromValue`` 用 :func:`format_spin_value` 统一渲染——这就是设计态自绘
    的同一份文本，两态像素级同源。 ``valueFromText`` 负责把用户键入的串读回
    数值（补零 / 前导空格都能解析），去掉 ``QDoubleSpinBox`` 默认按 decimals
    截断的副作用。整数格式（decimals=0 且十进制）不走这个类，仍用原生
    ``QSpinBox``，保证存量行为零改动。
    """

    def __init__(self, fmt: SpinFormat, host: QWidget | None = None) -> None:
        super().__init__(host)
        self._fmt = fmt
        self.setDecimals(fmt.decimals)
        self.setRange(fmt.minimum, fmt.maximum)
        # QDoubleSpinBox 在 Qt C++ / PySide6 没有 setNotation（那是 Designer 的
        # 属性，非运行 API）；科学计数由 format_spin_value 的 e 格式统一渲染，
        # 这里只负责数值范围与精度，显示串全部交给 textFromValue。
        self.setValue(fmt.value)

    def textFromValue(self, value: float) -> str:  # noqa: N802 - Qt 虚函数
        return format_spin_value(self._fmt, value)

    def valueFromText(self, text: str) -> float:  # noqa: N802 - Qt 虚函数
        raw = str(text).strip()
        # 兼容存量页面里负号被挤到中间的旧串（如 "000-5.0"）：
        # 把负号移到最左再解析，避免回读失败被当作输入无效。
        if "-" in raw[1:]:
            i = raw.index("-", 1)
            raw = "-" + raw[:i] + raw[i + 1:]
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return self.value()
        return max(self.minimum(), min(value, self.maximum()))


def create_control(record: dict, host: QWidget | None = None) -> QWidget:
    """按变体创建真实 Qt 控件并灌入 ``widgetText`` / 样式。

    ``host`` 一般留 ``None``：``QGraphicsProxyWidget.addWidget`` 要求控件没有
    parent（旧 Core 那套裸 QWidget overlay 才需要传 viewport）。
    """
    variant = widget_variant(record)
    text = widget_text(record)
    readonly = control_binding_readonly(record)

    if variant == "lineedit":
        w: QWidget = QLineEdit(host) if host is not None else QLineEdit()
        w.setText(text)
    elif variant == "checkbox":
        w = QCheckBox(host) if host is not None else QCheckBox()
        w.setText(text or DEFAULT_TITLES["checkbox"])
    elif variant == "combobox":
        w = QComboBox(host) if host is not None else QComboBox()
        w.addItems(widget_options(text))
        if readonly:
            # 只读绑定：不可展开下拉，也不吃键盘焦点（鼠标由 WidgetHost
            # 的 WA_TransparentForMouseEvents 挡住）；显示值仍可由变量刷新。
            # 记住原焦点（QComboBox 默认含 WheelFocus），切回可写时精确还原。
            w.setProperty("_v2_focus_policy", int(w.focusPolicy()))
            w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    elif variant == "pushbutton":
        w = QPushButton(host) if host is not None else QPushButton()
        w.setText(text or DEFAULT_TITLES["pushbutton"])
    elif variant == "label":
        w = QLabel(host) if host is not None else QLabel()
        w.setText(text or DEFAULT_TITLES["label"])
    elif variant == "spinbox":
        fmt = widget_spin_format(text)
        needs_float = (fmt.decimals > 0
                       or fmt.notation == SPIN_NOTATION_SCIENTIFIC
                       or fmt.width > 0 or fmt.zeropad)
        if needs_float:
            # 小数 / 科学计数 / 补宽 / 补零 → 浮点微调框 + 统一格式化文本
            w = (_FormattedSpinBox(fmt, host) if host is not None
                 else _FormattedSpinBox(fmt))
        else:
            # 整数常规路径：完全沿用旧 QSpinBox，存量行为零改动
            w = QSpinBox(host) if host is not None else QSpinBox()
            mn, mx, value = widget_spin_config(text)
            w.setRange(mn, mx)
            w.setValue(value)
        if readonly:
            # 只读变量绑定：禁止输入，并去掉右侧微调箭头。
            w.setReadOnly(True)
            w.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
    elif variant == "progressbar":
        w = QProgressBar(host) if host is not None else QProgressBar()
        cfg = widget_range_config(text)
        w.setOrientation(
            Qt.Vertical if cfg.orientation == "vertical" else Qt.Horizontal)
        w.setRange(cfg.minimum, cfg.maximum)
        w.setValue(cfg.value)
        # 设计态占位会写百分比；运行态也显示，保持两态观感一致。
        w.setTextVisible(True)
    elif variant == "slider":
        w = QSlider(host) if host is not None else QSlider()
        cfg = widget_range_config(text)
        w.setOrientation(
            Qt.Vertical if cfg.orientation == "vertical" else Qt.Horizontal)
        w.setRange(cfg.minimum, cfg.maximum)
        w.setValue(cfg.value)
        w.setSingleStep(1)
        w.setPageStep(10)
    else:  # textedit（含未知变体退化）
        w = QTextEdit(host) if host is not None else QTextEdit()
        w.setReadOnly(True)
        w.setPlaceholderText("可重载Widget控件")
        w.setPlainText(text)
    # QGraphicsProxyWidget.resize(w,h) 会被控件自身的 minimumSizeHint 撑大
    # （QComboBox 默认 114×22、QLineEdit 20 高），小尺寸图元会连位置一起偏。
    # 与旧 Core EmbeddedWidgetLayer 一致先松绑最小尺寸，尺寸完全由图元决定。
    w.setMinimumSize(1, 1)
    w.setStyleSheet(widget_style_sheet(record, readonly=readonly))
    return w


# ----------------------------------------------------------------------
# 设计态占位自绘：旧 Core 无变体差异，重写版补上，便于不看运行态也能分辨
# ----------------------------------------------------------------------

def _widget_font(record: dict) -> QFont:
    """设计态占位字体：与运行态真实控件**同族同字号**。

    刻意不再按框高缩小：运行态 ``create_control`` 用
    ``font-size: {widgetFontSize}pt`` 原值渲染，设计态若偷偷压到框高的
    42%，两态会差近一倍（实测 12pt 被压到 6.2pt），用户就会看到
    「运行态字体被放大」。字太大属于图元尺寸与字号不匹配，应由用户在
    属性面板调小字号 / 加大控件，设计态如实预览（超框和真实控件一样裁切）。

    字体族同理：``widgetFontFamily`` 为空时用应用默认字体（与运行态真实控件
    继承到的一致），非空时与 ``widget_style_sheet`` 的 ``font-family`` 同族，
    保证设计态占位文字和运行态控件「同族同字号」。
    """
    try:
        fs = float(widget_field(record, "widgetFontSize"))
    except (TypeError, ValueError):
        fs = 12.0
    family = widget_font_family(record)
    font = QFont(family) if family else QFont()   # 空 = 应用默认字体
    font.setPointSizeF(max(4.0, fs))
    return font


def _tri(painter: QPainter, cx: float, cy: float, half: float, up: bool) -> None:
    """画一个实心小三角（combobox 下拉 / spinbox 上下箭头）。"""
    s = 1.0 if up else -1.0
    pts = [
        QPointF(cx - half, cy + s * half * 0.55),
        QPointF(cx + half, cy + s * half * 0.55),
        QPointF(cx, cy - s * half * 0.55),
    ]
    painter.drawPolygon(pts)


def paint_variant(painter: QPainter, r: QRectF, record: dict) -> None:
    """在 ``_local_rect``（view 坐标、中心在原点）里画变体化占位外观。

    只画不改几何，``boundingRect`` / ``page_bounding_rect`` 完全不变，因此对拍
    与 JSON round-trip 不受影响。颜色 / 字号 / 字体族取自 6 个顶层字段。
    """
    if r.width() < 8.0 or r.height() < 8.0:
        return
    variant = widget_variant(record)
    text = widget_display_text(variant, widget_text(record))
    fg = QColor(str(widget_field(record, "widgetColor") or ""))
    if not fg.isValid():
        fg = QColor("#000000")
    bg = QColor(str(widget_field(record, "widgetBackground") or ""))
    if not bg.isValid():
        bg = QColor("#ffffff")

    painter.save()
    painter.setClipRect(r)
    font = _widget_font(record)
    painter.setFont(font)
    pen = QPen(fg, max(1.0, min(r.width(), r.height()) * 0.035))
    painter.setPen(pen)
    inner = r.adjusted(2.0, 2.0, -2.0, -2.0)
    pad = max(3.0, r.height() * 0.16)

    if variant == "label":
        # 标签：无边框（只保留父类描边），铺 widgetBackground、文字左对齐。
        # QLabel 默认几乎没有左右内边距；这里若再按 pad 缩进，短框会把最后
        # 一个字裁掉（运行态却完整），与「设计即所得」冲突。
        painter.fillRect(inner, bg)
        painter.drawText(inner, Qt.AlignLeft | Qt.AlignVCenter
                         | Qt.TextSingleLine, text)
    elif variant == "pushbutton":
        # 按钮：底色 + 上左高亮 / 下右阴影的立体边 + 居中文字
        painter.fillRect(inner, bg)
        painter.setPen(QPen(bg.lighter(145), max(1.0, pen.widthF())))
        painter.drawLine(inner.topLeft(), inner.topRight())
        painter.drawLine(inner.topLeft(), inner.bottomLeft())
        painter.setPen(QPen(bg.darker(145), max(1.0, pen.widthF())))
        painter.drawLine(inner.bottomLeft(), inner.bottomRight())
        painter.drawLine(inner.topRight(), inner.bottomRight())
        painter.setPen(pen)
        painter.drawText(inner.adjusted(pad, 0, -pad, 0),
                         Qt.AlignCenter | Qt.TextSingleLine, text)
    elif variant == "checkbox":
        # 勾选框：铺底色 + 左侧方框 + 勾 + 文本
        painter.fillRect(inner, bg)
        side = min(r.height() * 0.55, r.width() * 0.28, 22.0)
        box = QRectF(inner.left() + pad, r.center().y() - side / 2.0, side, side)
        painter.fillRect(box, bg)
        painter.drawRect(box)
        painter.setPen(QPen(fg, max(1.4, pen.widthF() * 1.3)))
        k = side * 0.22
        painter.drawLine(QPointF(box.left() + k, box.center().y()),
                         QPointF(box.center().x(), box.bottom() - k))
        painter.drawLine(QPointF(box.center().x(), box.bottom() - k),
                         QPointF(box.right() - k, box.top() + k))
        painter.setPen(pen)
        painter.drawText(QRectF(box.right() + pad, inner.top(),
                                max(0.0, inner.right() - box.right() - 2 * pad),
                                inner.height()),
                         Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine, text)
    elif variant == "progressbar":
        # 进度条：底槽 + 已走部分（竖向从下往上）+ 填充区内的百分比文字。
        cfg = widget_range_config(widget_text(record))
        ratio = widget_range_ratio(cfg)
        groove = inner.adjusted(2.0, 2.0, -2.0, -2.0)
        painter.fillRect(inner, bg)
        painter.fillRect(groove, QColor(bg).darker(115))
        painter.drawRect(inner)
        if groove.width() > 0 and groove.height() > 0:
            if cfg.orientation == "vertical":
                fill_h = groove.height() * ratio
                filled = QRectF(groove.left(), groove.bottom() - fill_h,
                                groove.width(), fill_h)
                unfilled = QRectF(groove.left(), groove.top(),
                                  groove.width(), groove.height() - fill_h)
            else:
                fill_w = groove.width() * ratio
                filled = QRectF(groove.left(), groove.top(),
                                fill_w, groove.height())
                unfilled = QRectF(groove.left() + fill_w, groove.top(),
                                  groove.width() - fill_w, groove.height())
            if not filled.isEmpty():
                painter.fillRect(filled, fg)
            # 同一行文字按填充 / 未填充分段着色，不再被 clip 吃掉半边。
            for part, ink in ((filled, bg), (unfilled, fg)):
                if part.isEmpty():
                    continue
                painter.save()
                painter.setClipRect(part)
                painter.setPen(QPen(ink, max(1.0, pen.widthF())))
                painter.drawText(inner,
                                 Qt.AlignCenter | Qt.TextSingleLine, text)
                painter.restore()
    elif variant == "slider":
        # 滑动条：轨道 + 按 value 定位的滑块；竖向同样从下往上。
        cfg = widget_range_config(widget_text(record))
        ratio = widget_range_ratio(cfg)
        painter.fillRect(inner, bg)
        painter.drawRect(inner)
        track = QColor(bg).darker(130)
        if cfg.orientation == "vertical":
            groove_h = max(4.0, inner.height() - 2 * pad)
            groove = QRectF(r.center().x() - 2.0, r.center().y() - groove_h / 2,
                            4.0, groove_h)
            painter.fillRect(groove, track)
            handle_h = min(12.0, groove.height() * 0.25)
            handle_w = min(12.0, inner.width() * 0.5)
            y = (groove.bottom() - handle_h
                 - ratio * (groove.height() - handle_h))
            handle = QRectF(r.center().x() - handle_w / 2, y,
                            handle_w, handle_h)
        else:
            groove_w = max(4.0, inner.width() - 2 * pad)
            groove = QRectF(r.center().x() - groove_w / 2,
                            r.center().y() - 2.0, groove_w, 4.0)
            painter.fillRect(groove, track)
            handle_w = min(12.0, groove.width() * 0.25)
            handle_h = min(12.0, inner.height() * 0.5)
            x = groove.left() + ratio * (groove.width() - handle_w)
            handle = QRectF(x, r.center().y() - handle_h / 2,
                            handle_w, handle_h)
        painter.fillRect(handle, fg)
        painter.drawRect(handle)
    else:
        # 输入类（textedit / lineedit / combobox / spinbox）共用白底输入区
        painter.fillRect(inner, bg)
        painter.drawRect(inner)
        zone = inner.adjusted(pad, 0, -pad, 0)
        if variant == "textedit":
            # 多行：左对齐自动换行 + 右下角 resize grip
            painter.drawText(zone, Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap,
                             text or "只读多行文本…")
            g = min(r.width(), r.height()) * 0.12
            painter.setPen(QPen(fg.lighter(160), 1.0))
            for i in range(3):
                off = i * g * 0.5
                painter.drawLine(
                    QPointF(inner.right() - off, inner.bottom() - g),
                    QPointF(inner.right() - g, inner.bottom() - off))
        elif variant == "lineedit":
            painter.drawText(zone, Qt.AlignLeft | Qt.AlignVCenter
                             | Qt.TextSingleLine, text)
            # 左侧细竖线：输入光标
            painter.setPen(QPen(fg, max(1.0, pen.widthF() * 0.7)))
            painter.drawLine(QPointF(zone.left() + 1, inner.top() + pad),
                             QPointF(zone.left() + 1, inner.bottom() - pad))
        elif variant in ("spinbox", "combobox") \
                and control_binding_readonly(record):
            # 只读 spinbox / combobox：与运行态一致，不画右侧按钮区 / 箭头。
            painter.setPen(pen)
            painter.drawText(zone, Qt.AlignLeft | Qt.AlignVCenter
                             | Qt.TextSingleLine, text)
        else:
            # combobox / spinbox：右侧按钮区 + 文本
            btn_w = min(max(12.0, r.height() * 0.9), r.width() * 0.28)
            split = inner.right() - btn_w
            painter.setPen(QPen(fg.lighter(170), 1.0))
            painter.drawLine(QPointF(split, inner.top()),
                             QPointF(split, inner.bottom()))
            painter.setPen(pen)
            painter.drawText(
                QRectF(zone.left(), inner.top(),
                       max(0.0, split - zone.left() - 2.0), inner.height()),
                Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine, text)
            cx = (split + inner.right()) / 2.0
            cy = r.center().y()
            arrow = min(btn_w * 0.28, r.height() * 0.14)
            painter.setBrush(QBrush(fg))
            if variant == "combobox":
                _tri(painter, cx, cy, arrow, up=False)
            else:
                _tri(painter, cx, cy - arrow * 0.85, arrow * 0.8, up=True)
                _tri(painter, cx, cy + arrow * 0.85, arrow * 0.8, up=False)
    painter.restore()
