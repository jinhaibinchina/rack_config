from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QWidget, QMainWindow, QDialog
from .uic_compat import loadUi as uic_loadUi



import os
import re
import sys


def _read_style_sheet(qss_file: str) -> str:
    """读取 qss，并把相对 url(...) 解析为相对 qss 文件所在目录的绝对路径。

    Qt 对 ``setStyleSheet(字符串)`` 里的相对 URL 是按进程 CWD 解析的，
    从别的工作目录启动时图标加载失败（如 QSpinBox 箭头变占位小方框）。
    绝对路径、qrc（:/...）保持原样。
    """
    with open(qss_file, 'r', encoding='utf-8') as f:
        qss = f.read()
    base_dir = os.path.dirname(os.path.abspath(qss_file)).replace('\\', '/')

    def _absolute(match):
        value = match.group(1).strip().strip('\'"')
        if not value or value.startswith((':', '/')) or re.match(r'^[A-Za-z]+:', value):
            return match.group(0)
        path = os.path.normpath(os.path.join(base_dir, value)).replace('\\', '/')
        return 'url(' + path + ')'

    return re.sub(r'url\(([^)]*)\)', _absolute, qss)


class LoadWidget(QWidget):
    def __init__(self, ui_file, qss_file=None, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # 加载UI文件
        try:
           

            self.ui = uic_loadUi(ui_file, self)
        except Exception as e:
            print(f"Failed to load UI file: {str(e)}")
            print(f"  ui_file = {ui_file} (exists={__import__('os').path.isfile(ui_file)})")
            sys.exit(1)
        # return
        # 设置QSS样式
        if qss_file:
            try:
                self.setStyleSheet(_read_style_sheet(qss_file))
            except Exception as e:
                print(f"Failed to load QSS file: {str(e)}")
                sys.exit(1)

    def keyPressEvent(self, a0: QKeyEvent | None) -> None:
        return super().keyPressEvent(a0)
    
    def keyReleaseEvent(self, a0: QKeyEvent | None) -> None:
        return super().keyReleaseEvent(a0)
    
    
class LoadDialog(QDialog):
    def __init__(self, ui_file, qss_file=None, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # 加载UI文件
        try:
            self.ui = uic_loadUi(ui_file, self)
        except Exception as e:
            print(f"Failed to load UI file: {str(e)}")
            print(f"  ui_file = {ui_file} (exists={__import__('os').path.isfile(ui_file)})")
            sys.exit(1)

        # 设置QSS样式
        if qss_file:
            try:
                self.setStyleSheet(_read_style_sheet(qss_file))
            except Exception as e:
                print(f"Failed to load QSS file: {str(e)}")
                sys.exit(1)


class LoadMainWindow(QMainWindow):
    def __init__(self, ui_file, qss_file=None, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # 加载UI文件
        try:
            self.ui = uic_loadUi(ui_file, self)
        except Exception as e:
            print(f"Failed to load UI file: {str(e)}")
            print(f"  ui_file = {ui_file} (exists={__import__('os').path.isfile(ui_file)})")
            sys.exit(1)
        # return
        # 设置QSS样式
        if qss_file:
            try:
                self.setStyleSheet(_read_style_sheet(qss_file))
            except Exception as e:
                print(f"Failed to load QSS file: {str(e)}")
                sys.exit(1)