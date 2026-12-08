# -*- coding: utf-8 -*-
"""Designer_V2 combobox 绑定只读门禁：设计态不画三角 + 运行态真只读。

    .venv/Scripts/python.exe tools/verify_designer_v2_combobox_readonly.py

变量绑定方向 ``mode="r"`` 时，下拉框必须：
* 真实控件不可展开 / 不吃键盘焦点，右侧下拉按钮与三角一并去掉；
* 运行态动态切只读时样式与焦点同步切换；
* 设计态占位也不再画右侧分隔线和三角；
* ``rw`` / ``w`` / 无绑定的存量 combobox 行为零改动。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QRectF, Qt  # noqa: E402
from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox  # noqa: E402

from Designer_V2.CoreQGraphics.g_binding import control_binding_readonly  # noqa: E402
from Designer_V2.CoreQGraphics.g_widgets import (  # noqa: E402
    create_control, paint_variant, widget_style_sheet,
)
from Designer_V2.CoreQGraphics.runtime import RuntimeStage  # noqa: E402

FAILURES: list[str] = []
# QComboBox 出厂默认含 WheelFocus；切回可写必须精确还原，不能只给 StrongFocus。
WRITABLE_FOCUS = Qt.FocusPolicy.StrongFocus | Qt.FocusPolicy.WheelFocus


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def combo_record(iid: int, name: str, mode: str | None) -> dict:
    rec = {
        "id": iid, "name": name, "type": "widget", "parent_id": 0,
        "children_ids": [], "group_id": 0,
        "center_pos": {"x": 120.0 * iid, "y": 100.0},
        "origin_pos": {"x": 120.0 * iid, "y": 100.0},
        "width": 200.0, "height": 60.0, "rotate": 0.0,
        "style": {"stroke": "#000000", "strokeWidth": 2, "fill": True,
                  "fill_color": "#919191", "opacity": 255,
                  "cornerRadius": 0.0, "font_size": 10},
        "zValue": float(iid),
        "widgetType": "combobox",
        "widgetText": "选项A\n选项B\n选项C",
        "widgetFontSize": 12, "widgetFontFamily": "",
        "widgetColor": "#000000", "widgetBackground": "#ffffff",
    }
    if mode is not None:
        rec["bindings"] = {"widgetText": {"tag": f"tag_{iid}",
                                          "apply": "text", "mode": mode}}
    return rec


def dark_pixels(image: QImage, x0: int, x1: int, y0: int, y1: int) -> int:
    return sum(1 for y in range(y0, y1)
               for x in range(x0, x1)
               if image.pixelColor(x, y).lightness() < 180)


def render(record: dict) -> QImage:
    image = QImage(240, 80, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.white)
    painter = QPainter(image)
    paint_variant(painter, QRectF(10.0, 10.0, 220.0, 60.0), record)
    painter.end()
    return image


def arrow_hidden_sheet(sheet: str) -> bool:
    return ("QComboBox::drop-down { width: 0px" in sheet
            and "QComboBox::down-arrow { image: none" in sheet)


def main() -> int:
    app = QApplication.instance() or QApplication([])  # noqa: F841
    ro = combo_record(1, "只读下拉", "r")
    rw = combo_record(2, "可写下拉", "rw")
    wo = combo_record(3, "只写下拉", "w")
    plain = combo_record(4, "无绑定下拉", None)
    mixed = combo_record(5, "混合下拉", "r")
    mixed["bindings"]["widgetValue"] = {
        "tag": "tag_mixed", "apply": "number", "mode": "rw"}

    print("=== 1. 绑定方向判定 ===")
    check("mode=r 判为只读", control_binding_readonly(ro))
    check("mode=rw 保持可写", not control_binding_readonly(rw))
    check("mode=w 不算只读", not control_binding_readonly(wo))
    check("无绑定保持可写", not control_binding_readonly(plain))
    check("混合方向有一条可写即非只读", not control_binding_readonly(mixed))

    print("\n=== 2. 设计态占位 ===")
    img_ro, img_rw = render(ro), render(rw)
    # 右侧按钮区（扣掉内外边框），只读时应为纯白底，无分隔线/三角。
    n_ro = dark_pixels(img_ro, 193, 227, 15, 65)
    n_rw = dark_pixels(img_rw, 193, 227, 15, 65)
    check("只读下拉不画右侧三角", n_ro == 0 and n_rw > 0,
          f"只读暗像素={n_ro}, 可写暗像素={n_rw}")
    check("只读样式表隐藏下拉箭头", arrow_hidden_sheet(
        widget_style_sheet(ro, readonly=True)))
    check("默认样式表仍画下拉箭头",
          "QComboBox::drop-down { width: 26px" in widget_style_sheet(rw))

    print("\n=== 3. 真实控件创建 ===")
    w_ro, w_rw = create_control(ro), create_control(rw)
    check("只读控件仍是 QComboBox", isinstance(w_ro, QComboBox))
    check("只读控件不吃键盘焦点",
          w_ro.focusPolicy() == Qt.FocusPolicy.NoFocus)
    check("只读控件鼠标透明",
          w_ro.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
    check("只读控件箭头已去掉", arrow_hidden_sheet(w_ro.styleSheet()))
    check("可写控件保持存量交互",
          isinstance(w_rw, QComboBox)
          and w_rw.focusPolicy() == WRITABLE_FOCUS
          and not w_rw.testAttribute(
              Qt.WidgetAttribute.WA_TransparentForMouseEvents)
          and "QComboBox::drop-down { width: 26px" in w_rw.styleSheet())
    # 真控件截图：只读侧下拉区应无像素，可写侧仍有三角（防 CSS 写了不生效）
    w_ro.resize(220, 60)
    w_rw.resize(220, 60)
    pix_ro = dark_pixels(w_ro.grab().toImage(), 190, 216, 5, 55)
    pix_rw = dark_pixels(w_rw.grab().toImage(), 190, 216, 5, 55)
    check("真实控件右侧三角已消失", pix_ro == 0 and pix_rw > 0,
          f"只读暗像素={pix_ro}, 可写暗像素={pix_rw}")

    print("\n=== 4. 运行态真实控件 ===")
    page = {"sceneRect": {"x": 0.0, "y": 0.0, "width": 1000.0, "height": 300.0},
            "backgroundColor": "#ffffff", "items": [ro, rw, wo, plain]}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "page.json"
        path.write_text(json.dumps(page, ensure_ascii=False), encoding="utf-8")
        stage = RuntimeStage(page_path=str(path), widget_mode="host",
                             fit_mode="none")
        try:
            check("场景装载", stage.load() == 4, stage.report())
            run_ro = stage.widget("只读下拉")
            run_rw = stage.widget("可写下拉")
            check("运行态只读下拉禁交互",
                  isinstance(run_ro, QComboBox)
                  and run_ro.focusPolicy() == Qt.FocusPolicy.NoFocus
                  and run_ro.testAttribute(
                      Qt.WidgetAttribute.WA_TransparentForMouseEvents))
            check("运行态只读下拉无箭头",
                  isinstance(run_ro, QComboBox)
                  and arrow_hidden_sheet(run_ro.styleSheet()))
            check("运行态可写下拉未受影响",
                  isinstance(run_rw, QComboBox)
                  and run_rw.focusPolicy() == WRITABLE_FOCUS
                  and "QComboBox::drop-down { width: 26px"
                  in run_rw.styleSheet())
            check("只读状态记账", stage.widgets.readonly(1)
                  and not stage.widgets.readonly(2)
                  and not stage.widgets.readonly(3)
                  and not stage.widgets.readonly(4))

            print("\n=== 5. 动态切换只读 ===")
            stage.widgets.set_readonly(1, False)
            check("切回可写恢复焦点与箭头",
                  run_ro.focusPolicy() == WRITABLE_FOCUS
                  and "QComboBox::drop-down { width: 26px"
                  in run_ro.styleSheet()
                  and not run_ro.testAttribute(
                      Qt.WidgetAttribute.WA_TransparentForMouseEvents))
            stage.widgets.set_readonly(1, True)
            check("再切只读重新隐藏",
                  run_ro.focusPolicy() == Qt.FocusPolicy.NoFocus
                  and arrow_hidden_sheet(run_ro.styleSheet()))
            check("运行态零污染", stage.scene.page_data() == page)
        finally:
            stage.release()

    print(f"\n{len(FAILURES)} 项失败" if FAILURES else "\n全部通过")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
