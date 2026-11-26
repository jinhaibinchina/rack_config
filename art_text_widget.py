# -*- coding: utf-8 -*-
"""基于本地 art 库的 PySide6 ASCII 艺术字显示控件。

用法：
    from art_text_widget import ArtTextWidget
    w = ArtTextWidget()
    w.setText("Hello")
    w.setArtFont("standard")
    w.show()

直接运行本文件可打开带属性面板的演示窗口：
    .venv/Scripts/python.exe art_text_widget.py
"""
from __future__ import annotations

import os
import sys

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QColorDialog, QComboBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox,
    QVBoxLayout, QWidget,
)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from art import FONT_NAMES, text2art  # noqa: E402


def ensure_glyph_fonts():
    """离屏/精简环境可能没有字体库，手动加载 Windows 自带等宽字体。"""
    if "Consolas" not in QFontDatabase.families():
        for path in ("C:/Windows/Fonts/consola.ttf", "C:/Windows/Fonts/consolab.ttf"):
            if os.path.isfile(path):
                QFontDatabase.addApplicationFont(path)
                break


class ArtTextWidget(QWidget):
    """把字符串渲染成 ASCII 艺术字的 QWidget。

    - setText / setArtFont 决定内容（来自 art.text2art）
    - setGlyphFontFamily / setFontSize 决定绘制用的等宽字体
    - autoFit=True 时自动缩放字号填满控件；False 时按 sizeHint() 原始尺寸绘制
    """

    artChanged = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self._art_font = "standard"
        self._glyph_family = "Consolas"
        self._font_size = 10
        self._foreground = QColor("#7CFC00")
        self._background = QColor("#101419")
        self._alignment = Qt.AlignCenter
        self._auto_fit = False
        self._padding = 8
        self._lines: list[str] = []
        self._error = ""
        ensure_glyph_fonts()
        self.set_text("No:XXXXX")

    # ------------------------------------------------------------------ 内容
    def set_text(self, text: str):
        text = "" if text is None else str(text)
        if text == self._text:
            return
        self._text = text
        self._rebuild()
        self.artChanged.emit(self.to_plain_art())

    def text(self) -> str:
        return self._text

    def set_art_font(self, font_name: str):
        font_name = str(font_name or "standard")
        if font_name == self._art_font:
            return
        self._art_font = font_name
        self._rebuild()
        self.artChanged.emit(self.to_plain_art())

    def art_font(self) -> str:
        return self._art_font

    def to_plain_art(self) -> str:
        """当前渲染出的纯文本艺术字（可直接打印/存 txt）。"""
        return "\n".join(self._lines)

    def error(self) -> str:
        return self._error

    def _rebuild(self):
        try:
            if self._art_font not in FONT_NAMES:
                raise ValueError(f"未知 art 字体: {self._art_font}")
            art_text = text2art(self._text, font=self._art_font, chr_ignore=True) if self._text else ""
            self._lines = art_text.splitlines() if art_text else []
            while self._lines and not self._lines[-1].strip():
                self._lines.pop()
            self._error = ""
        except Exception as exc:  # art 对部分字符/字体组合可能抛错，降级为空而不是让窗口崩掉
            self._lines = []
            self._error = str(exc)
        self.updateGeometry()
        self.update()

    # ------------------------------------------------------------------ 外观
    def set_glyph_font_family(self, family: str):
        family = str(family or "Consolas")
        if family != self._glyph_family:
            self._glyph_family = family
            self.updateGeometry()
            self.update()

    def glyph_font_family(self) -> str:
        return self._glyph_family

    def set_font_size(self, size: int):
        size = max(4, int(size))
        if size != self._font_size:
            self._font_size = size
            self.updateGeometry()
            self.update()

    def font_size(self) -> int:
        return self._font_size

    def set_foreground(self, color):
        self._foreground = QColor(color)
        self.update()

    def foreground(self) -> QColor:
        return QColor(self._foreground)

    def set_background(self, color):
        self._background = QColor(color)
        self.update()

    def background(self) -> QColor:
        return QColor(self._background)

    def set_alignment(self, alignment: Qt.AlignmentFlag):
        self._alignment = Qt.AlignmentFlag(alignment)
        self.update()

    def alignment(self) -> Qt.AlignmentFlag:
        return self._alignment

    def set_auto_fit(self, enabled: bool):
        enabled = bool(enabled)
        if enabled != self._auto_fit:
            self._auto_fit = enabled
            self.updateGeometry()
            self.update()

    def auto_fit(self) -> bool:
        return self._auto_fit

    def set_padding(self, padding: int):
        self._padding = max(0, int(padding))
        self.updateGeometry()
        self.update()

    def padding(self) -> int:
        return self._padding

    # ------------------------------------------------------------------ 绘制
    def _make_font(self, size: int) -> QFont:
        font = QFont(self._glyph_family, max(4, int(size)))
        font.setStyleHint(QFont.Monospace)
        font.setFixedPitch(True)
        return font

    def _metrics(self, size: int):
        font = self._make_font(size)
        fm = QFontMetrics(font)
        width = max(fm.horizontalAdvance("M"), 1)
        height = max(fm.lineSpacing(), 1)
        return font, fm, width, height

    def _natural_size(self):
        if not self._lines:
            return 0, 0
        cols = max(len(line) for line in self._lines)
        _, _, cw, ch = self._metrics(self._font_size)
        return cols * cw, len(self._lines) * ch

    def sizeHint(self):
        w, h = self._natural_size()
        return QRect(0, 0, w + 2 * self._padding, h + 2 * self._padding).size()

    def minimumSizeHint(self):
        return self.sizeHint() if not self._auto_fit else super().minimumSizeHint()

    def _draw(self, painter: QPainter, area: QRect, fit: bool):
        painter.fillRect(area, self._background)
        if not self._lines:
            return

        size = self._font_size
        if fit and area.width() > 0 and area.height() > 0:
            nat_w, nat_h = self._natural_size()
            if nat_w > 0 and nat_h > 0:
                size = max(4, min(size,
                                  int(size * area.width() / nat_w),
                                  int(size * area.height() / nat_h)))

        font, fm, cw, ch = self._metrics(size)
        painter.setFont(font)
        painter.setPen(self._foreground)

        text_w = max(len(line) for line in self._lines) * cw
        text_h = len(self._lines) * ch
        x = area.left()
        y = area.top()
        if self._alignment & Qt.AlignHCenter:
            x += max(0, (area.width() - text_w) // 2)
        elif self._alignment & Qt.AlignRight:
            x += max(0, area.width() - text_w)
        if self._alignment & Qt.AlignVCenter:
            y += max(0, (area.height() - text_h) // 2)
        elif self._alignment & Qt.AlignBottom:
            y += max(0, area.height() - text_h)

        baseline = fm.ascent()
        for row, line in enumerate(self._lines):
            if line:
                painter.drawText(int(x), int(y + row * ch + baseline), line)

    def paintEvent(self, _event):
        painter = QPainter(self)
        self._draw(painter, self.rect(), self._auto_fit)
        painter.end()

    # ------------------------------------------------------------------ 输出
    def render_pixmap(self) -> QPixmap:
        """按内容原始尺寸离屏渲染一张图，不依赖窗口是否已 show。"""
        w, h = self._natural_size()
        pix = QPixmap(max(1, w + 2 * self._padding), max(1, h + 2 * self._padding))
        pix.fill(self._background)
        if self._lines:
            painter = QPainter(pix)
            self._draw(painter, pix.rect(), False)
            painter.end()
        return pix

    def save_png(self, path: str) -> bool:
        """按内容原始尺寸导出 PNG。"""
        if not self._lines:
            return False
        return self.render_pixmap().save(path, "PNG")

    # Qt 风格别名（便于从其他 Qt 代码接入）
    setText = set_text
    setArtFont = set_art_font
    setGlyphFontFamily = set_glyph_font_family
    setFontSize = set_font_size
    setForeground = set_foreground
    setBackground = set_background
    setAlignment = set_alignment
    setAutoFit = set_auto_fit
    setPadding = set_padding


# ---------------------------------------------------------------------- 演示
def _color_button(text: str, color: QColor, callback):
    button = QPushButton(text)
    swatch = QColor(color)

    def choose():
        picked = QColorDialog.getColor(swatch, button, text)
        if picked.isValid():
            swatch.setNamedColor(picked.name())
            button.setStyleSheet(f"background:{swatch.name()};color:{'#000' if swatch.lightness() > 128 else '#fff'}")
            callback(swatch)

    button.setStyleSheet(f"background:{swatch.name()};color:{'#000' if swatch.lightness() > 128 else '#fff'}")
    button.clicked.connect(choose)
    return button


def main():
    app = QApplication(sys.argv)
    ensure_glyph_fonts()
    app.setFont(QFont("Microsoft YaHei UI", 9))

    preview = ArtTextWidget()
    preview.setMinimumSize(520, 240)

    edit = QLineEdit("Hi")
    fonts = QComboBox()
    fonts.setEditable(True)
    fonts.setInsertPolicy(QComboBox.NoInsert)
    fonts.addItems(sorted(FONT_NAMES))
    fonts.setCurrentText("standard")
    size_spin = QSpinBox()
    size_spin.setRange(4, 120)
    size_spin.setValue(12)
    align = QComboBox()
    align.addItems(["居中", "左对齐", "右对齐"])
    fit = QCheckBox("自动缩放填满控件")
    status = QLabel("")

    def apply_text():
        preview.setText(edit.text())
        status.setText(preview.error() or f"{len(preview.to_plain_art().splitlines())} 行")

    edit.textChanged.connect(apply_text)
    fonts.currentTextChanged.connect(preview.set_art_font)
    size_spin.valueChanged.connect(preview.set_font_size)
    fit.toggled.connect(preview.set_auto_fit)

    def apply_align(index):
        preview.set_alignment([Qt.AlignCenter, Qt.AlignLeft, Qt.AlignRight][index] | Qt.AlignVCenter)

    align.currentIndexChanged.connect(apply_align)

    form = QFormLayout()
    form.addRow("艺术字内容", edit)
    form.addRow("art 字体", fonts)
    form.addRow("字号", size_spin)
    form.addRow("水平对齐", align)
    form.addRow("缩放", fit)
    form.addRow("前景色", _color_button("选择前景色", preview.foreground(), preview.set_foreground))
    form.addRow("背景色", _color_button("选择背景色", preview.background(), preview.set_background))

    actions = QHBoxLayout()
    copy_btn = QPushButton("复制纯文本")
    save_btn = QPushButton("导出 PNG")

    def copy_art():
        QApplication.clipboard().setText(preview.to_plain_art())
        status.setText("已复制到剪贴板")

    def save_art():
        path, _ = QFileDialog.getSaveFileName(preview, "导出 PNG", "art_text.png", "PNG (*.png)")
        if path and not preview.save_png(path):
            QMessageBox.warning(preview, "导出失败", "当前没有可导出的艺术字")

    copy_btn.clicked.connect(copy_art)
    save_btn.clicked.connect(save_art)
    actions.addWidget(copy_btn)
    actions.addWidget(save_btn)
    actions.addStretch(1)

    right = QWidget()
    layout = QVBoxLayout(right)
    layout.addLayout(form)
    layout.addLayout(actions)
    layout.addWidget(status)
    layout.addStretch(1)

    root = QWidget()
    main_layout = QHBoxLayout(root)
    main_layout.addWidget(preview, 1)
    main_layout.addWidget(right)
    root.setWindowTitle("ASCII 艺术字显示控件")
    root.resize(1000, 520)
    root.show()
    apply_text()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
