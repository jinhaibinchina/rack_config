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
    QCheckBox, QComboBox, QLabel, QLineEdit, QProgressBar, QPushButton,
    QSlider, QSpinBox, QTextEdit, QWidget,
)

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
        return str(widget_spin_config(text)[2])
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


def widget_style_sheet(record: dict) -> str:
    """运行态控件样式：逐变体复刻 :func:`paint_variant` 的设计态外观。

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
        return (
            f"QPushButton {{ {base} border: 2px solid {fg};"
            f" border-top-color: {light}; border-left-color: {light};"
            f" border-bottom-color: {dark}; border-right-color: {dark}; }}"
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
        return (
            f"QSpinBox {{ {base} {border} padding-left: 6px;"
            " padding-right: 24px; }"
            f"QSpinBox::up-button, QSpinBox::down-button {{ width: 22px;"
            f" background: {bg}; border: none; border-left: 1px solid {light}; }}"
            f"QSpinBox::up-arrow {{ {up_arrow} }}"
            f"QSpinBox::down-arrow {{ {down_arrow} }}"
        )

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


def create_control(record: dict, host: QWidget | None = None) -> QWidget:
    """按变体创建真实 Qt 控件并灌入 ``widgetText`` / 样式。

    ``host`` 一般留 ``None``：``QGraphicsProxyWidget.addWidget`` 要求控件没有
    parent（旧 Core 那套裸 QWidget overlay 才需要传 viewport）。
    """
    variant = widget_variant(record)
    text = widget_text(record)

    if variant == "lineedit":
        w: QWidget = QLineEdit(host) if host is not None else QLineEdit()
        w.setText(text)
    elif variant == "checkbox":
        w = QCheckBox(host) if host is not None else QCheckBox()
        w.setText(text or DEFAULT_TITLES["checkbox"])
    elif variant == "combobox":
        w = QComboBox(host) if host is not None else QComboBox()

        
        w.addItems(widget_options(text))

    elif variant == "pushbutton":
        w = QPushButton(host) if host is not None else QPushButton()
        w.setText(text or DEFAULT_TITLES["pushbutton"])
    elif variant == "label":
        w = QLabel(host) if host is not None else QLabel()
        w.setText(text or DEFAULT_TITLES["label"])
    elif variant == "spinbox":
        w = QSpinBox(host) if host is not None else QSpinBox()
        mn, mx, value = widget_spin_config(text)
        w.setRange(mn, mx)
        w.setValue(value)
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
    w.setStyleSheet(widget_style_sheet(record))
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
