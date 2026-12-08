# -*- coding: utf-8 -*-
"""Designer_V2 spinbox 绑定只读门禁：设计态不画箭头 + 运行态真只读。

    .venv/Scripts/python.exe tools/verify_designer_v2_spinbox_readonly.py

变量绑定方向 ``mode="r"`` 时，spinbox 必须：
* 真实控件 ``setReadOnly(True)`` 且 ``setButtonSymbols(NoButtons)``；
* 设计态占位也不再画右侧分隔线和上下微调三角；
* ``rw`` / 无绑定的存量 spinbox 行为零改动。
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
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractSpinBox, QApplication, QSpinBox,
)

from Designer_V2.CoreQGraphics.g_binding import control_binding_readonly  # noqa: E402
from Designer_V2.CoreQGraphics.g_widgets import paint_variant  # noqa: E402
from Designer_V2.CoreQGraphics.runtime import RuntimeStage  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def spin_record(iid: int, name: str, mode: str | None) -> dict:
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
        "widgetType": "spinbox",
        "widgetText": "min=0\nmax=10\nvalue=5",
        "widgetFontSize": 12, "widgetFontFamily": "",
        "widgetColor": "#000000", "widgetBackground": "#ffffff",
    }
    if mode is not None:
        rec["bindings"] = {"widgetValue": {"tag": f"tag_{iid}",
                                           "apply": "number", "mode": mode}}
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


def main() -> int:
    app = QApplication.instance() or QApplication([])  # noqa: F841
    ro = spin_record(1, "只读数值", "r")
    rw = spin_record(2, "可写数值", "rw")
    plain = spin_record(3, "无绑定数值", None)

    print("=== 1. 绑定方向判定 ===")
    check("mode=r 判为只读", control_binding_readonly(ro))
    check("mode=rw 保持可写", not control_binding_readonly(rw))
    check("无绑定的存量 spinbox 不受影响", not control_binding_readonly(plain))

    print("\n=== 2. 设计态占位 ===")
    img_ro, img_rw = render(ro), render(rw)
    # 右侧按钮区（扣掉内外边框），只读时应该是纯白底，无分隔线/三角。
    n_ro = dark_pixels(img_ro, 193, 227, 15, 65)
    n_rw = dark_pixels(img_rw, 193, 227, 15, 65)
    check("只读 spinbox 不画右侧三角", n_ro == 0 and n_rw > 0,
          f"只读暗像素={n_ro}, 可写暗像素={n_rw}")

    print("\n=== 3. 运行态真实控件 ===")
    page = {"sceneRect": {"x": 0.0, "y": 0.0, "width": 1000.0, "height": 300.0},
            "backgroundColor": "#ffffff", "items": [ro, rw, plain]}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "page.json"
        path.write_text(json.dumps(page, ensure_ascii=False), encoding="utf-8")
        stage = RuntimeStage(page_path=str(path), widget_mode="host",
                             fit_mode="none")
        try:
            check("场景装载", stage.load() == 3, stage.report())
            w_ro = stage.widget("只读数值")
            w_rw = stage.widget("可写数值")
            w_plain = stage.widget("无绑定数值")
            check("只读 spinbox 真是 QSpinBox", isinstance(w_ro, QSpinBox))
            check("只读 spinbox 禁止输入",
                  isinstance(w_ro, QSpinBox) and w_ro.isReadOnly())
            check("只读 spinbox 去掉微调箭头",
                  isinstance(w_ro, QSpinBox)
                  and w_ro.buttonSymbols() == QAbstractSpinBox.ButtonSymbols.NoButtons)
            check("rw spinbox 保持可编辑且有箭头",
                  isinstance(w_rw, QSpinBox) and not w_rw.isReadOnly()
                  and w_rw.buttonSymbols()
                  == QAbstractSpinBox.ButtonSymbols.UpDownArrows)
            check("无绑定 spinbox 保持存量行为",
                  isinstance(w_plain, QSpinBox) and not w_plain.isReadOnly()
                  and w_plain.buttonSymbols()
                  == QAbstractSpinBox.ButtonSymbols.UpDownArrows)
            check("只读状态记账", stage.widgets.readonly(1)
                  and not stage.widgets.readonly(2))
            check("运行态零污染", stage.scene.page_data() == page)
        finally:
            stage.release()

    print(f"\n{len(FAILURES)} 项失败" if FAILURES else "\n全部通过")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
