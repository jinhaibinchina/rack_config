"""App_Demo2 可运行入口：场景 + OPC UA 订阅/写入。

.. code-block:: bash

    .venv/Scripts/python.exe -m App_Demo2                       # 内置仿真服务
    .venv/Scripts/python.exe -m App_Demo2 --mode device         # 连场景里的 PLC
    .venv/Scripts/python.exe -m App_Demo2 --endpoint opc.tcp://127.0.0.1:4842
    .venv/Scripts/python.exe -m App_Demo2 --seconds 5           # 自测自动退出

界面左半边是 ``demo_test.json`` 的运行态画面；右半边列出场景里 162 个
OPC UA 点位，可筛选、查看实时值、手工写入。底部日志区分订阅(读)/写入/连接。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import QDateTime, Qt, QTimer
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMainWindow, QPushButton, QSplitter, QTableWidget,
    QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from Designer_V2.CoreQGraphics.runtime import RuntimeStage  # noqa: E402

from .opcua_bridge import OpcUaTagBridge, coerce_for_type  # noqa: E402
from .opcua_sim_server import DemoOpcUaServer  # noqa: E402
from .scene_variables import (  # noqa: E402
    DEFAULT_SCENE, DEFAULT_SIM_ENDPOINT, SceneVariables,
    load_scene_variables,
)

PAGE_PATH = str(DEFAULT_SCENE)
_TAG_ROLE = Qt.ItemDataRole.UserRole


def ensure_cjk_fonts() -> int:
    """离屏 QPA 下手动补中文字体，避免截图/自测里全是方块。"""
    if QFontDatabase.families():
        return 0
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    loaded = 0
    for name in ("msyh.ttc", "simhei.ttf"):
        path = fonts / name
        if path.is_file() and QFontDatabase.addApplicationFont(str(path)) >= 0:
            loaded += 1
    return loaded


def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


class DemoWindow(QMainWindow):
    """一层薄壳：状态栏 + stage.view + 变量监视表 + 日志。"""

    def __init__(self, stage: RuntimeStage, bridge: OpcUaTagBridge,
                 variables: SceneVariables,
                 server: DemoOpcUaServer | None = None,
                 *, endpoint: str = "", auto_step: bool = True,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.stage = stage
        self.bridge = bridge
        self.variables = variables
        self.server = server
        self.endpoint = endpoint or bridge.endpoint
        self._rows: dict[str, int] = {}
        self._selected_tag = ""
        self._released = False
        self._timer = QTimer(self)
        self._timer.setInterval(1200)
        self._timer.timeout.connect(self._simulate_once)

        self.setWindowTitle("App_Demo2 — OPC UA 场景运行态")
        self.resize(1500, 860)
        self._build_ui()
        # fit_mode='none' 下不会随 resize 反复取景；布局跑完后再铺一次，
        # 之后滚轮缩放的结果就不会被窗口尺寸变化冲掉。
        QTimer.singleShot(0, self._initial_fit)

        bridge.valueChanged.connect(self._on_value_changed)
        bridge.connectionChanged.connect(self._on_connection)
        # bridge.logMessage.connect(self.log)
        self.log(f"场景：{Path(variables.page_path).name}，变量 {len(variables.specs)} 个，"
                 f"绑定 {len(variables.bound_tags)} 个（数组元素 "
                 f"{len(variables.array_refs)} 个）", "ok")
        self.log("画面绑定：" + ", ".join(sorted(variables.bound_tags)), "info")
        if auto_step and server is not None:
            self._auto_box.setChecked(True)
            self._timer.start()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        bar = QGroupBox("OPC UA 连接")
        bar_layout = QHBoxLayout(bar)
        bar_layout.addWidget(QLabel("Endpoint:"))
        endpoint_edit = QLineEdit(self.endpoint)
        endpoint_edit.setReadOnly(True)
        endpoint_edit.setMinimumWidth(300)
        bar_layout.addWidget(endpoint_edit, 1)
        self.status_label = QLabel("连接中…")
        bar_layout.addWidget(self.status_label)
        root.addWidget(bar)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        root.addWidget(splitter, 1)

        left = QWidget(splitter)
        left_layout = QVBoxLayout(left)
        caption = QLabel("运行态画面（demo_test.json）· 滚轮缩放 / 中键或空格拖动平移")
        caption.setFont(QFont("", 11, QFont.Bold))
        left_layout.addWidget(caption)
        self.stage.attach(left_layout)
        splitter.addWidget(left)

        right = QWidget(splitter)
        right_layout = QVBoxLayout(right)

        watch = QGroupBox("变量监视（场景 variables，双击/单击行选中可写入）")
        watch_layout = QVBoxLayout(watch)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("筛选变量名 / NodeId…")
        self.filter_edit.textChanged.connect(self._filter_vars)
        watch_layout.addWidget(self.filter_edit)
        self.table = QTableWidget(len(self.variables.display_specs), 4)
        self.table.setHorizontalHeaderLabels(["变量", "类型", "值", "NodeId"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._on_select)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        # 值列高频刷新（真实设备订阅 ~100Hz）。ResizeToContents 会在每次
        # setText 时重算整列宽度，367 行 × 高频推送足以拖垮 GUI 线程；
        # 固定宽度 + 省略号，把每次刷新压回 O(1)。
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(2, 150)
        self.table.setWordWrap(False)
        for row, spec in enumerate(self.variables.display_specs):
            self._rows[spec.tag] = row
            tag_item = QTableWidgetItem(spec.tag)
            tag_item.setData(_TAG_ROLE, spec.tag)
            self.table.setItem(row, 0, tag_item)
            self.table.setItem(row, 1, QTableWidgetItem(spec.type_name))
            self.table.setItem(row, 2, QTableWidgetItem("—"))
            self.table.setItem(row, 3, QTableWidgetItem(spec.node_id))
        watch_layout.addWidget(self.table)
        right_layout.addWidget(watch, 3)

        write_box = QGroupBox("手工写入 / 模拟推值")
        write_layout = QHBoxLayout(write_box)
        self.selected_label = QLabel("选中变量：—")
        write_layout.addWidget(self.selected_label, 2)
        self.value_edit = QLineEdit()
        self.value_edit.setPlaceholderText("写入值（true / false / 文本 / 数字）")
        write_layout.addWidget(self.value_edit, 1)
        btn_write = QPushButton("写入 OPC UA")
        btn_write.clicked.connect(self._write_selected)
        write_layout.addWidget(btn_write)
        if self.server is not None:
            btn_step = QPushButton("模拟推值一次")
            btn_step.clicked.connect(self._simulate_once)
            write_layout.addWidget(btn_step)
            self._auto_box = QCheckBox("自动推值")
            write_layout.addWidget(self._auto_box)
        else:
            self._auto_box = QCheckBox("自动推值")
            self._auto_box.setEnabled(False)
            write_layout.addWidget(self._auto_box)
        btn_verify = QPushButton("验证零污染")
        btn_verify.clicked.connect(self._verify)
        write_layout.addWidget(btn_verify)
        right_layout.addWidget(write_box)

        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.document().setMaximumBlockCount(600)
        right_layout.addWidget(QLabel("通信日志"))
        right_layout.addWidget(self.log_view, 2)
        splitter.setSizes([720, 0])

    # ------------------------------------------------------------------
    # 槽
    # ------------------------------------------------------------------
    def _initial_fit(self) -> None:
        if not self._released:
            self.stage.view.fit_scene()

    def _on_connection(self, connected: bool, endpoint: str) -> None:
        self.status_label.setText(
            f"{'● 已连接' if connected else '○ 未连接'}  {endpoint}")

    def _on_value_changed(self, tag: str, value) -> None:
        # return
        try:
            row = self._rows.get(tag)
            if row is None:
                return
            item = self.table.item(row, 2)
            if item is not None:
                item.setText(_fmt(value))
            if tag == self._selected_tag and not self.value_edit.hasFocus():
                self.value_edit.setText(_fmt(value))
        except Exception as ex:
            self.log(f"更新表格值失败：{ex}", "error")

    def _on_select(self) -> None:
        items = self.table.selectedItems()
        if not items:
            return
        tag = items[0].data(_TAG_ROLE)
        if not tag:
            return
        self._selected_tag = str(tag)
        spec = self.variables.resolve_spec(self._selected_tag)
        self.selected_label.setText(
            f"选中：{self._selected_tag}  [{spec.type_name if spec else '?'}]")
        self.value_edit.setText(_fmt(self.bridge.value(self._selected_tag)))

    def _filter_vars(self, text: str) -> None:
        needle = text.strip().lower()
        for row, spec in enumerate(self.variables.display_specs):
            visible = not needle or needle in spec.tag.lower() \
                or needle in spec.node_id.lower()
            self.table.setRowHidden(row, not visible)

    def _write_selected(self) -> None:
        if not self._selected_tag:
            self.log("先选中一个变量", "warn")
            return
        spec = self.variables.resolve_spec(self._selected_tag)
        if spec is not None and not spec.writable:
            self.log(f"{self._selected_tag} 在场景里是只读变量", "warn")
            return
        raw = self.value_edit.text()
        value = coerce_for_type(raw, spec)
        self.bridge.write(self._selected_tag, value)

    def _simulate_once(self) -> None:
        if self.server is not None:
            self.server.step()

    def _verify(self) -> None:
        with open(self.variables.page_path, encoding="utf-8") as fh:
            disk = json.load(fh)
        same = self.stage.scene.page_data() == disk
        self.log("设计数据一致性：" + ("一致 ✓ 运行态零污染" if same else "不一致 ✗"),
                 "ok" if same else "error")

    def log(self, text: str, level: str = "info") -> None:
        colors = {
            "ok": "#2e7d32", "read": "#1565c0", "write": "#8e24aa",
            "warn": "#ef6c00", "error": "#c62828", "info": "#37474f",
        }
        ts = QDateTime.currentDateTime().toString("hh:mm:ss")
        self.log_view.append(
            f'<span style="color:{colors.get(level, "#37474f")}">'
            f'[{ts}] {self._escape(text)}</span>')

    @staticmethod
    def _escape(text: str) -> str:
        return (str(text).replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._timer.stop()
        self.bridge.stop()
        if self.server is not None:
            self.server.stop()
        self.stage.release()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.release()
        super().closeEvent(event)


def build(mode: str = "sim", endpoint: str | None = None,
          page_path: str | None = None, *, auto_step: bool = True,
          publish_ms: int = 200) -> tuple[DemoWindow, OpcUaTagBridge,
                                          DemoOpcUaServer | None]:
    """造一个完整可跑的 demo，返回 (window, bridge, server)，调用方持有引用。"""
    ensure_cjk_fonts()
    variables = load_scene_variables(page_path)
    ep = endpoint or (DEFAULT_SIM_ENDPOINT if mode == "sim" else variables.endpoint)
    variables.endpoint = ep

    # navigation=True 打开滚轮缩放 + 中键/空格平移；fit_mode='none' 避免
    # resize 时自动 fit 冲掉用户缩放，启动时由 DemoWindow 铺一次画布。
    stage = RuntimeStage(page_path=variables.page_path, widget_mode="host",
                         fit_mode="none", navigation=True)
    count = stage.load()
    if not count:
        raise RuntimeError(f"场景装载失败：{stage.load_error}")

    early_logs: list[tuple[str, str]] = []
    server = None
    if mode == "sim":
        server = DemoOpcUaServer(
            ep, [*variables.specs, *variables.member_specs],
            message=lambda text: early_logs.append((text, "ok")))
        server.start()

    bridge = OpcUaTagBridge(stage, variables, publish_ms=publish_ms)
    window = DemoWindow(stage, bridge, variables, server,
                        endpoint=ep, auto_step=auto_step)
    for text, level in early_logs:
        window.log(text, level)
    bridge.start()
    return window, bridge, server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="App_Demo2 OPC UA 场景 Demo")
    parser.add_argument("--mode", default="sim", choices=("sim", "device"),
                        help="sim=内置 OPC UA 仿真服务；device=连真实设备")
    parser.add_argument("--endpoint", default=None,
                        help="覆盖 OPC UA endpoint（仿真默认 127.0.0.1:4842）")
    parser.add_argument("--page", default=None, help="覆盖场景 JSON 路径")
    parser.add_argument("--publish-ms", type=int, default=200,
                        help="订阅发布周期（毫秒）")
    parser.add_argument("--no-auto-step", action="store_true",
                        help="不自动模拟推值")
    parser.add_argument("--seconds", type=float, default=0.0,
                        help="大于 0 时自动退出（自测用）")
    args = parser.parse_args(argv)

    app = QApplication.instance() or QApplication(sys.argv)
    window, _bridge, _server = build(
        args.mode, args.endpoint, args.page,
        auto_step=not args.no_auto_step, publish_ms=args.publish_ms)
    window.show()
    if args.seconds > 0:
        QTimer.singleShot(int(args.seconds * 1000), app.quit)
    rc = app.exec()
    window.release()
    return rc
