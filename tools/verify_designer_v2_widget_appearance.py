"""Designer_V2 运行态控件外观门禁。

运行::

    .venv/Scripts/python.exe tools/verify_designer_v2_widget_appearance.py

红线：运行态真实控件必须与设计态 ``paint_variant`` 用同一份颜色 / 字号 /
字体族，并逐变体复刻可见特征（彩色描边、下拉分隔线与箭头、微调箭头、
勾选框、进度条百分比、滑块轨道与方块手柄）。设计态 paint 本身不改 Geometry，
本门禁只检查样式与控件配置，不触碰 page round-trip。
"""

from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QCoreApplication  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QComboBox, QLabel, QLineEdit, QProgressBar,
    QPushButton, QSlider, QSpinBox, QTextEdit,
)

from Designer_V2.CoreQGraphics.g_widgets import (  # noqa: E402
    WIDGET_VARIANTS, create_control, widget_style_sheet,
)
from Designer_V2.CoreQGraphics.runtime.widgets import (  # noqa: E402
    DefaultControlProvider,
)

FAILURES: list[str] = []


def check(name: str, cond, detail="") -> None:
    ok = bool(cond)
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def record(variant: str, **overrides) -> dict:
    rec = {
        "widgetType": variant,
        "widgetText": "min=0\nmax=100\nvalue=62",
        "widgetFontSize": 14,
        "widgetFontFamily": "Arial",
        "widgetColor": "#1d4ed8",
        "widgetBackground": "#e8f1ff",
    }
    rec.update(overrides)
    return rec


EXPECTED_TYPES = {
    "textedit": QTextEdit, "lineedit": QLineEdit, "checkbox": QCheckBox,
    "combobox": QComboBox, "pushbutton": QPushButton, "label": QLabel,
    "spinbox": QSpinBox, "progressbar": QProgressBar, "slider": QSlider,
}
SELECTORS = {
    "textedit": "QTextEdit", "lineedit": "QLineEdit", "checkbox": "QCheckBox",
    "combobox": "QComboBox", "pushbutton": "QPushButton", "label": "QLabel",
    "spinbox": "QSpinBox", "progressbar": "QProgressBar", "slider": "QSlider",
}


def main() -> int:
    app = QApplication.instance() or QApplication([])

    print("\n[1] 九种变体的样式选择器与控件类型")
    for variant in WIDGET_VARIANTS:
        rec = record(variant)
        ss = widget_style_sheet(rec)
        check(f"{variant} 有具体选择器", SELECTORS[variant] + " {" in ss)
        w = create_control(rec)
        check(f"{variant} 控件类型", isinstance(w, EXPECTED_TYPES[variant]),
              type(w).__name__)
        check(f"{variant} 最小尺寸松绑", w.minimumWidth() == 1
              and w.minimumHeight() == 1)
        w.deleteLater()

    print("\n[2] 颜色 / 字号 / 字体族同源")
    for variant in WIDGET_VARIANTS:
        ss = widget_style_sheet(record(variant))
        check(f"{variant} 前景色 #1d4ed8", "#1d4ed8" in ss)
        check(f"{variant} 底色 #e8f1ff", "#e8f1ff" in ss)
        check(f"{variant} 字号 14pt", "font-size: 14pt" in ss)
        check(f"{variant} 字体族 Arial", 'font-family: "Arial"' in ss)

    print("\n[3] 彩色描边（设计态 2px fg）")
    for variant in ("label", "lineedit", "checkbox", "combobox", "spinbox",
                    "progressbar", "slider"):
        ss = widget_style_sheet(record(variant))
        check(f"{variant} 边框", "border: 2px solid #1d4ed8" in ss)

    print("\n[4] 变体特征")
    combo = widget_style_sheet(record("combobox"))
    check("下拉分隔线与箭头",
          "QComboBox::drop-down" in combo and "QComboBox::down-arrow" in combo)
    spin = widget_style_sheet(record("spinbox"))
    check("微调上下箭头",
          "QSpinBox::up-arrow" in spin and "QSpinBox::down-arrow" in spin)

    print("\n[4b] 随包模板 PNG → widgetColor 染色 → 绝对路径")
    from Designer_V2.CoreQGraphics import g_widgets as _gw

    template_dir = os.path.join(ROOT, "res", "widget_icons")
    for name in ("icon_down.png", "icon_up.png", "icon_check.png"):
        check(f"随包模板 {name}",
              os.path.isfile(os.path.join(template_dir, name)))
    check("源码态模板目录定位", _gw._template_dir() == template_dir,
          _gw._template_dir())
    # frozen 态：sys._MEIPASS 存在时模板必须来自包内 res
    saved_meipass = getattr(sys, "_MEIPASS", None)
    sys._MEIPASS = r"D:\fake\bundle"
    try:
        check("frozen 模板目录定位",
              _gw._template_dir() == os.path.join(r"D:\fake\bundle",
                                                  "res", "widget_icons"),
              _gw._template_dir())
    finally:
        if saved_meipass is None:
            delattr(sys, "_MEIPASS")
        else:
            sys._MEIPASS = saved_meipass

    urls = []
    for variant in ("combobox", "spinbox"):
        ss = widget_style_sheet(record(variant))
        found = [seg.split("url(")[1].split(")")[0]
                 for seg in ss.split(";") if "image: url(" in seg]
        check(f"{variant} 使用绝对路径 PNG", len(found) >= 1
              and all(u.lower().startswith(("c:/", "d:/", "/"))
                      for u in found),
              str(found))
        check(f"{variant} 无 file:// 前缀",
              all("file://" not in u for u in found), str(found))
        urls.extend(found)
    check("PNG 文件确实存在", all(os.path.isfile(u) for u in urls), str(urls))
    check("同色同向命中缓存",
          _gw._arrow_resource("#1d4ed8", "down")
          == _gw._arrow_resource("#1d4ed8", "down"))
    check("不同颜色不同资源",
          _gw._arrow_resource("#1d4ed8", "down")
          != _gw._arrow_resource("#ff0000", "down"))
    blue = QImage(_gw._arrow_resource("#1d4ed8", "down"))
    red = QImage(_gw._arrow_resource("#ff0000", "down"))
    # 通用图标 16×16，下三角在 y=4..12（底边 y=4、尖端 y=12）
    check("蓝色箭头像素正确", blue.pixelColor(8, 6).name() == "#1d4ed8",
          blue.pixelColor(8, 6).name())
    check("红色箭头像素正确", red.pixelColor(8, 6).name() == "#ff0000",
          red.pixelColor(8, 6).name())
    check("染色保留 alpha 抗锯齿",
          0 < blue.pixelColor(0, 4).alpha() < 255,
          str(blue.pixelColor(0, 4).alpha()))
    # 模板缺失时退回 border 三角 / 实心块，不崩且不产生空 image url
    saved_dir = _gw._template_dir
    _gw._template_dir = lambda: os.path.join(ROOT, "__no_such_dir__")
    _gw._ARROW_URLS.clear()
    try:
        fallback_rec = record("combobox", widgetColor="#00ff00")
        fallback_ss = widget_style_sheet(fallback_rec)
        check("模板缺失时回退 border 三角",
              "image: url(" not in fallback_ss
              and "border-color: transparent transparent #00ff00" in fallback_ss)
        cb_fallback = widget_style_sheet(record("checkbox", widgetColor="#00ff00"))
        check("模板缺失时勾选框回退实心块",
              "image: url(" not in cb_fallback
              and "background: #00ff00; }" in cb_fallback)
    finally:
        _gw._template_dir = saved_dir
        _gw._ARROW_URLS.clear()
    check("按钮四边立体着色", all(
        f"border-{side}-color:" in widget_style_sheet(record("pushbutton"))
        for side in ("top", "left", "bottom", "right")))
    # 自定义 QSS 会顶掉系统按压效果，必须自带 :pressed 反馈
    pb_ss = widget_style_sheet(record("pushbutton"))
    from PySide6.QtGui import QColor as _QC
    _pbg = _QC("#e8f1ff")
    _exp_dark = _pbg.darker(145).name()
    _exp_light = _pbg.lighter(145).name()
    _exp_pressed = _pbg.darker(118).name()
    _exp_hover = _pbg.lighter(108).name()
    check("按钮带按压态规则", "QPushButton:pressed {" in pb_ss, pb_ss[-120:])
    pressed_block = pb_ss.split("QPushButton:pressed {")[1].split("}")[0]
    check("按压态立体边反转（上暗下亮）",
          f"border-top-color: {_exp_dark}" in pressed_block
          and f"border-bottom-color: {_exp_light}" in pressed_block)
    check("按压态底色加深",
          f"background-color: {_exp_pressed}" in pressed_block,
          pressed_block)
    check("按压态内容下移", "padding-top: 1px" in pressed_block)
    check("悬停态微亮",
          "QPushButton:hover {" in pb_ss
          and f"background-color: {_exp_hover}" in pb_ss)
    check("常态立体边未被按压态覆盖",
          pb_ss.split("QPushButton {")[1].split("QPushButton")[0]
          .count("border-top-color:") == 1)

    print("\n[4c] 勾选框打勾资源")
    cb_ss = widget_style_sheet(record("checkbox"))
    check("勾选框方框", "QCheckBox::indicator {" in cb_ss)
    check("选中态用 PNG 勾", ":checked { image: url(" in cb_ss,
          cb_ss[-90:])
    check("选中态不画实心块", "background: #1d4ed8; }" not in cb_ss)
    cb_url = cb_ss.split(":checked { image: url(")[1].split(")")[0]
    check("勾 PNG 文件存在", os.path.isfile(cb_url), cb_url)
    check("勾与箭头不同资源", cb_url != _gw._arrow_resource("#1d4ed8", "down"))
    cb_img = QImage(cb_url)
    # 勾线经过 (7,12)；左上角 (1,1) 远离勾线应完全透明，证明是线条非填充块
    check("勾是线条非实心", cb_img.pixelColor(7, 12).name() == "#1d4ed8"
          and cb_img.pixelColor(1, 1).alpha() == 0,
          f"tip={cb_img.pixelColor(7,12).name()} corner_alpha={cb_img.pixelColor(1,1).alpha()}")

    pb = create_control(record("progressbar"))
    pb_ss = widget_style_sheet(record("progressbar"))
    check("进度条 chunk 用前景色", "QProgressBar::chunk" in pb_ss
          and "background-color: #1d4ed8" in pb_ss)
    check("进度条显示百分比文字", pb.isTextVisible() and pb.text() == "62%",
          repr(pb.text()))
    check("进度条文字用底色（深蓝填充上可见）", "color: #e8f1ff" in pb_ss)
    pb.deleteLater()

    slider_ss = widget_style_sheet(record("slider"))
    track = QColor("#e8f1ff").darker(130).name()
    check("滑块轨道色与设计态一致", f"background: {track}" in slider_ss)
    check("滑块手柄直角", "border-radius: 0" in slider_ss)
    check("滑块手柄用前景色", "background: #1d4ed8" in slider_ss)

    print("\n[5] 回退与运行态装配")
    fallback = record("lineedit", widgetColor="not-a-color",
                      widgetBackground="", widgetFontFamily="")
    fb_ss = widget_style_sheet(fallback)
    check("非法前景色回退黑", "color: #000000" in fb_ss)
    check("非法底色回退白", "background-color: #ffffff" in fb_ss)
    check("空字体族不输出 font-family", "font-family" not in fb_ss)
    check("未知变体退化 textedit",
          "QTextEdit {" in widget_style_sheet(record("unknown")))

    class _Element:
        def __init__(self, rec):
            self._rec = rec

        def item(self):
            owner = self

            class _Item:
                def page_record(self):
                    return owner._rec

            return _Item()

    rec = record("combobox")
    sig = DefaultControlProvider().signature(_Element(rec))
    check("签名包含样式表", widget_style_sheet(rec) in sig, str(sig))
    changed = dict(rec, widgetColor="#ff0000")
    check("改色触发重建", DefaultControlProvider().signature(
        _Element(changed)) != sig)

    QCoreApplication.processEvents()
    print("\n" + ("FAILED: %d 项\n" % len(FAILURES) if FAILURES else "ALL PASS\n"))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
