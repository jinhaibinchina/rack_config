"""生成 Designer_V2 运行态控件的白色图标模板 PNG（随包发布）。

运行::

    .venv/Scripts/python.exe tools/gen_widget_icon_templates.py

用途：Designer_V2 运行态的下拉三角 / 微调上下箭头 / 勾选框打勾，样式表只认
PNG 图片（QSS 的 SVG、transparent-border 三角技巧在这套 Qt 上都不渲染）。
模板用白色绘制，运行时由 ``g_widgets._icon_resource`` 按 ``widgetColor``
逐像素染色（保留 alpha 抗锯齿），写到临时目录后用绝对路径给 QSS 引用。

模板随 ``res/widget_icons`` 一起被 PyInstaller 收集（V6.2 spec 收整个 res），
因此打包后不再需要外部的 ``pyside6-rcc.exe``。
"""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "res", "widget_icons")

ICON_NAMES = ("icon_down.png", "icon_up.png", "icon_check.png")


def render_icon(kind: str) -> QImage:
    """画一张 16×16 白色模板（透明底，alpha 保留抗锯齿）。"""
    image = QImage(16, 16, QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    white = QColor("#ffffff")
    if kind == "check":
        painter.setPen(QPen(white, 2.2, Qt.SolidLine, Qt.RoundCap,
                            Qt.RoundJoin))
        painter.drawLine(QPointF(3, 8), QPointF(7, 12))
        painter.drawLine(QPointF(7, 12), QPointF(13, 4))
    else:
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(white))
        if kind == "up":
            points = [QPointF(0, 12), QPointF(16, 12), QPointF(8, 2)]
        else:
            points = [QPointF(0, 4), QPointF(16, 4), QPointF(8, 14)]
        painter.drawPolygon(points)
    painter.end()
    return image


def main() -> int:
    os.makedirs(OUT_DIR, exist_ok=True)
    for kind in ("down", "up", "check"):
        path = os.path.join(OUT_DIR, f"icon_{kind}.png")
        ok = render_icon(kind).save(path)
        print(("OK  " if ok else "FAIL") + " " + path)
        if not ok:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
