"""
"从 PLC 拉取日志"对话框。

纯代码构建 UI（不依赖 Qt Designer 的 .ui 文件），用 QRunnable 在线程池里
执行 RcdFetchWorker，进度和结果通过信号回主线程显示。
"""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from App_RackConfig_V2.rcd_log_fetcher import (
    FetchResult,
    FetchSignals,
    RcdFetchWorker,
)

from PySide6.QtCore import QThreadPool

_DEFAULT_ARCHIVE_ROOT = str(Path.home() / "RCD_Archive")


class RcdFetchDialog(QDialog):
    """从 S7-1500 Web 服务器拉取 RCD 日志的对话框。"""

    def __init__(
        self,
        plc_ip: str,
        *,
        remote_dir: str = "UserFiles",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("从 PLC 拉取 RCD 日志")
        self.setMinimumWidth(560)
        self.setMinimumHeight(420)

        self._plc_ip = plc_ip
        self._remote_dir = remote_dir
        self._stop_event = threading.Event()
        self._running = False

        # ---- UI ----
        form = QFormLayout()
        self.ip_edit = QLineEdit(plc_ip)
        self.ip_edit.setReadOnly(True)
        form.addRow("PLC IP:", self.ip_edit)

        root_row = QHBoxLayout()
        self.root_edit = QLineEdit(_DEFAULT_ARCHIVE_ROOT)
        browse_btn = QPushButton("选择…")
        browse_btn.clicked.connect(self._browse_archive_root)
        root_row.addWidget(self.root_edit)
        root_row.addWidget(browse_btn)
        form.addRow("归档目录:", root_row)

        self.status_label = QLabel("就绪")
        form.addRow("状态:", self.status_label)

        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("拉取进度会显示在这里…")

        btn_row = QHBoxLayout()
        self.fetch_btn = QPushButton("开始拉取")
        self.fetch_btn.clicked.connect(self._on_fetch)
        self.close_btn = QPushButton("关闭")
        self.close_btn.clicked.connect(self.reject)
        btn_row.addStretch(1)
        btn_row.addWidget(self.fetch_btn)
        btn_row.addWidget(self.close_btn)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.output)
        layout.addLayout(btn_row)

        # ---- 信号 ----
        self._signals = FetchSignals()
        self._signals.progress.connect(self._on_progress)
        self._signals.file_done.connect(self._on_file_done)
        self._signals.finished.connect(self._on_finished)

    def _browse_archive_root(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "选择归档根目录", self.root_edit.text() or _DEFAULT_ARCHIVE_ROOT
        )
        if directory:
            self.root_edit.setText(directory)

    @Slot()
    def _on_fetch(self) -> None:
        if self._running:
            return
        self._stop_event.clear()
        self._running = True
        self.fetch_btn.setEnabled(False)
        self.output.clear()
        self.status_label.setText("正在拉取…")

        worker = RcdFetchWorker(
            self.ip_edit.text().strip(),
            self.root_edit.text().strip() or _DEFAULT_ARCHIVE_ROOT,
            self._signals,
            remote_dir=self._remote_dir,
            cancel_flag=self._stop_event.is_set,
        )
        worker.setAutoDelete(True)
        QThreadPool.globalInstance().start(worker)

    @Slot(str)
    def _on_progress(self, text: str) -> None:
        self.output.appendPlainText(text)

    @Slot(str, int, str)
    def _on_file_done(self, name: str, size: int, status: str) -> None:
        # 进度行已经打印过详细信息，这里只更新状态栏
        label = {"downloaded": "已下载", "skipped": "跳过", "failed": "失败"}.get(
            status, status
        )
        self.status_label.setText(f"{label}: {name}")

    @Slot(object)
    def _on_finished(self, result: FetchResult) -> None:
        self._running = False
        self.fetch_btn.setEnabled(True)
        self.status_label.setText(
            "已取消" if (not result.ok and result.message == "已取消") else "完成"
        )
        self.output.appendPlainText(f"[结果] {result.message}")

    def closeEvent(self, event) -> None:
        # 窗口关闭时置取消标志，避免线程继续往已销毁的界面发信号
        if self._running:
            self._stop_event.set()
        super().closeEvent(event)
