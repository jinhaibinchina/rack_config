#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Robot Teach Pendant v2.6 - 机械臂离线编程工具 (PySide6)
兼容汇川 AM521 PLC 解释器协议 (PopPick V1.6.8)

更新：
1. 移植 xyz_gantry_desktop7_v6 的 Modbus 实时坐标读取线程架构
2. 3D 视图支持 PLC 实时 TCP 坐标驱动
3. 点位表增加"点位示教"按钮，可将当前 PLC 坐标写入选中点位
4. 增加位置寄存器 PR 与向量运算指令
5. 支持 P[n] = PR[m] 反向写入点位表
6. v2.6: CodeSys 风格代码提示 —— 带说明的补全列表 / 代码片段(IF/WHILE/FOR 一键成框) /
   参数签名提示(输入括号后实时高亮当前参数) / 悬停文档 / 注释中不补全
"""

import sys
import os
import re

import csv
import time


from typing import List, Optional, Dict, Tuple


from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QSizePolicy,
    QTreeWidget, QTreeWidgetItem, QLabel, QLineEdit, QGroupBox,
    QPushButton, QMessageBox, QDialog, QFormLayout, QDialogButtonBox,
    QSplitter, QPlainTextEdit, QTextEdit, QInputDialog, QFileDialog,
    QComboBox, QMenu, QProgressDialog,
    QCompleter, QToolTip
)
from PySide6.QtCore import Qt, QTimer, QRect, QSize, Signal, QThread, QObject, QUrl, QStringListModel, QEvent
from PySide6.QtGui import (
    QColor, QBrush, QFont, QFontMetrics, QPainter, QTextFormat, QTextCharFormat,
    QSyntaxHighlighter, QKeyEvent, QAction, QTextCursor
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from .robot3D import *
from .complier import *
from .com import SignalBridge,TcpPositionWorker,ModbusClient

# 若 3D 视图仍频繁黑屏/崩溃（GPU 驱动问题），可强制 WebEngine 走软件渲染（SwiftShader，
# 速度较慢但极稳）。注意必须在 QApplication 创建之前设置：
# os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")

from .code_editor import CodeEditor  # noqa: E402  (共享实现，避免复制)

class PointEditorDialog(QDialog):
    def __init__(self, parent=None, idx=0, data=None):
        super().__init__(parent)
        self.setWindowTitle(f"编辑点位 P[{idx}]")
        self.resize(300, 220)
        layout = QFormLayout(self)
        self.edits = {}
        for key in ["x", "y", "z", "j1", "j2", "j3"]:
            edit = QLineEdit(str(data.get(key, 0.0) if data else 0.0))
            self.edits[key] = edit
            layout.addRow(f"{key.upper()}:", edit)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addRow(btns)

    def get_data(self):
        return {k: float(v.text() or 0) for k, v in self.edits.items()}


class PREditorDialog(QDialog):
    def __init__(self, parent=None, idx=0, data=None):
        super().__init__(parent)
        self.setWindowTitle(f"编辑位置寄存器 PR[{idx}]")
        self.resize(300, 220)
        layout = QFormLayout(self)
        self.edits = {}
        for key in ["x", "y", "z", "j1", "j2", "j3"]:
            edit = QLineEdit(str(data.get(key, 0.0) if data else 0.0))
            self.edits[key] = edit
            layout.addRow(f"{key.upper()}:", edit)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addRow(btns)

    def get_data(self):
        return {k: float(v.text() or 0) for k, v in self.edits.items()}


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("AM521 PopPick 示教器 v2.6")
        self.resize(1500, 1000)
        self.modbus = ModbusClient()
        self.points = {i: {"x": 0.0, "y": 0.0, "z": 0.0, "j1": 0.0, "j2": 0.0, "j3": 0.0}
                       for i in range(32)}
        self._current_file = None

        self.program = None
        self._online_mode = False   # 在线模式：仅在点击「在线 🔄」后指示运行行，再点退出
        self._var_poll_timer = None   # 在线变量值轮询定时器
        self._warned_read_vars = False
        # 实时坐标读取相关
        self.bridge = SignalBridge()
        self.tcp_worker = None
        self._last_plc_pos = (0.0, 0.0, 0.0)

        self._build_ui()
        self._build_menubar()
        self._build_toolbar()
        self._build_statusbar()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_poll)
        self._timer.start(500)
        self.btn_clear_trail.clicked.connect(self._on_clear_trail)
        self.btn_clear_spheres.clicked.connect(self._on_clear_spheres)

        # 3D 视图看门狗：WebEngine 渲染进程崩溃/页面丢失时自动重建场景
        self._3d_miss = 0
        self._3d_cooldown_until = 0.0
        self._3d_watchdog = QTimer(self)
        self._3d_watchdog.timeout.connect(self._check_3d_alive)
        self._3d_watchdog.start(2000)

    def _make_action(self, text, slot, shortcut=None):
        act = QAction(text, self)
        if shortcut:
            act.setShortcut(shortcut)
        act.triggered.connect(slot)
        return act

    def _build_ui(self):
        cw = QWidget()
        self.setCentralWidget(cw)
        hbox = QHBoxLayout(cw)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        hbox.addWidget(splitter)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(4, 4, 4, 4)
        self.editor = CodeEditor()
        self.editor.setPlainText(
           
            "MOVJ(P[0],V50,FINE,50,50);\n"
            "MOVL(P[1],V30,C100,80,80);\n"
            "PR[0] = CURPOS();\n"
            "PR[1] = P[0];\n"
            "PR[2] = PR[0] + PR[1];\n"
            "PR[2].Z = 100;\n"
            "PR[3] = PR[2] * 0.5;\n"
            "P[2] = PR[2];\n"
            "V[2] = IS_MOVING();\n"
            "DELAY(500);\n"
            "SET_DO(0);\n"
            "IF V[1] == 1 AND V[2] == 2 THEN\n"
            "    MOVL(P[2],V30,C100,80,80);\n"
            "END_IF;\n"
            "WHILE V[0] < 10 DO\n"
            "    V[0] = V[0] + 1;\n"
            "    DELAY(100);\n"
            "END_WHILE;\n"
            "STOP;\n"
        )
        # lv.addWidget(QLabel("程序编辑器 (支持 MOVJ/MOVL/MOVC/DELAY/SET_DO/WAIT_DI/IF/WHILE/PR/STOP)"))

        # 快捷模板按钮区
        template_box = QWidget()
        template_h = QHBoxLayout(template_box)
        template_h.setContentsMargins(0, 0, 0, 4)
        template_h.setSpacing(4)
        self._template_map = {
            
            "MOVJ":"MOVJ(P[0],V50,FINE,50,50);\n",
            "MOVL":"MOVL(P[0],V50,FINE,50,50);\n",
            "MOVC":"MOVC(P[0],P[1],V50,FINE,50,50);\n",
            "STOPON": "STOPON DI[0];\n",
            "IF": "IF V[0] == 1 THEN\n    SET_DO(0);\nELSE\n    RESET_DO(0);\nEND_IF;\n",
            "WHILE": "V[0] = 0;\nWHILE V[0] < 10 DO\n    V[0] = V[0] + 1;\n    DELAY(100);\nEND_WHILE;\n",
            "FOR": "FOR V[0] = 0 TO 5 DO\n    SET_DO(0);\n    DELAY(200);\n    RESET_DO(0);\n    DELAY(200);\nEND_FOR;\n",
            "PR": "PR[0] = CURPOS();\nPR[1] = P[0];\nPR[2] = PR[0] + PR[1];\nPR[2].Z = 100;\nPR[3] = PR[2] * 0.5;\n",
            "IS_MOVING": "V[0] = IS_MOVING();\nIF V[0] == 1 THEN\n    DELAY(100);\nEND_IF;\n",
            "WAIT": "WAIT_MOTION_DONE;\nIF V[0] == 1 THEN\n    SET_DO(1);\nEND_IF;\n",
            "DELAY": "DELAY(500);\n",
            "SET_DO": "SET_DO(0);\n",
            "GET_DI": "GET_DI(0);\n",
            "RESET_DO": "RESET_DO(0);\n",
            "STOP": "STOP;\n",
            "SERVO ON": "SERVO ON;\n",
            "SERVO OFF": "SERVO OFF;\n",
        }
        for name, tmpl in self._template_map.items():
            btn = QPushButton(name)
            btn.setStyleSheet("QPushButton { background: #FFFFFF; color: #2B2B2B; border: 1px solid #C0C0C0; border-radius: 3px; padding: 2px 10px; font-size: 11px; } QPushButton:hover { background: #3875D6; color: white; border: 1px solid #3875D6; }")
            btn.setFixedHeight(22)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda checked, t=tmpl: self.editor.insertPlainText(t))
            template_h.addWidget(btn)
        template_h.addStretch()
        lv.addWidget(template_box)

        lv.addWidget(self.editor)

        splitter.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(4, 4, 4, 4)
        rv.setSpacing(4)

        grp_3d = QGroupBox("3D 机械臂可视化")
        grp_3d.setStyleSheet("QGroupBox { color: #0B7285; border: 1px solid #9CC4D8; border-radius: 6px; margin-top: 8px; padding-top: 6px; font-weight: bold; } QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; }")
        v3d = QVBoxLayout(grp_3d)
        v3d.setContentsMargins(2, 2, 2, 2)
        self.webview_3d = QWebEngineView()
        self.webview_3d.setMinimumHeight(280)
        self.webview_3d.setStyleSheet("background: #050510; border-radius: 4px;")
        self.webview_3d.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        v3d.addWidget(self.webview_3d)
        h3d = QHBoxLayout()
        self.btn_clear_trail = QPushButton("清除轨迹")
        self.btn_clear_trail.setStyleSheet("background: #6c5ce7; color: white; border: none; border-radius: 4px; padding: 4px 12px; font-size: 11px;")
        self.btn_clear_spheres = QPushButton("清除标记")
        self.btn_clear_spheres.setStyleSheet("background: #636e72; color: white; border: none; border-radius: 4px; padding: 4px 12px; font-size: 11px;")
        self.lbl_3d_pos = QLabel("末端: —")
        self.lbl_3d_pos.setStyleSheet("color: #2B2B2B; font-family: monospace; font-size: 11px;")
        self.lbl_tcp_pos = QLabel("PLC TCP: —")
        self.lbl_tcp_pos.setStyleSheet("color: #0B7285; font-family: monospace; font-size: 11px;")
        h3d.addWidget(self.btn_clear_trail)
        h3d.addWidget(self.btn_clear_spheres)
        h3d.addStretch()
        h3d.addWidget(self.lbl_3d_pos)
        h3d.addWidget(self.lbl_tcp_pos)
        v3d.addLayout(h3d)
        rv.addWidget(grp_3d, 2)

        grp_point = QGroupBox("点位表 (POS_REF) — 双击编辑，支持 CSV 导入导出")
        pv = QVBoxLayout(grp_point)
        self.tree_points = QTreeWidget()
        self.tree_points.setHeaderLabels(["点位", "X", "Y", "Z", "J1", "J2", "J3"])
        self.tree_points.setColumnWidth(0, 50)
        self.tree_points.doubleClicked.connect(self._on_edit_point)
        self.tree_points.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree_points.customContextMenuRequested.connect(self._on_point_context_menu)
        self._refresh_point_table()
        pv.addWidget(self.tree_points)
        btn_h = QHBoxLayout()
        btn_read_points = QPushButton("从 PLC 读取")
        btn_write_points = QPushButton("写入 PLC")
        btn_import_csv = QPushButton("导入 CSV")
        btn_export_csv = QPushButton("导出 CSV")
        self.btn_teach_point = QPushButton("🎯 点位示教")
        self.btn_teach_point.setStyleSheet("background: linear-gradient(135deg, #0CA678, #00cec9); color: #001515; border: none; border-radius: 4px; padding: 4px 12px; font-size: 11px; font-weight: bold;")
        btn_read_points.clicked.connect(self._on_read_points)
        btn_write_points.clicked.connect(self._on_write_points)
        btn_import_csv.clicked.connect(self._on_import_csv)
        btn_export_csv.clicked.connect(self._on_export_csv)
        self.btn_teach_point.clicked.connect(self._on_teach_point)
        btn_h.addWidget(btn_read_points)
        btn_h.addWidget(btn_write_points)
        btn_h.addWidget(self.btn_teach_point)
        btn_h.addWidget(btn_import_csv)
        btn_h.addWidget(btn_export_csv)
        pv.addLayout(btn_h)
        rv.addWidget(grp_point)

        # ══════════════════════════════════════════════════════════
        # 手动示教区（Jog）— 替换原 PR 位置寄存器表
        # ══════════════════════════════════════════════════════════
        grp_teach = QGroupBox("手动示教 (Jog)")
        grp_teach.setStyleSheet(
            "QGroupBox { color: #0B7285; border: 1px solid #9CC4D8; border-radius: 6px; "
            "margin-top: 8px; padding-top: 6px; font-weight: bold; } "
            "QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; }"
        )
        teach_v = QVBoxLayout(grp_teach)
        teach_v.setContentsMargins(6, 6, 6, 6)
        teach_v.setSpacing(6)

        # 1. 系统状态指示灯
        status_h = QHBoxLayout()
        self.lbl_sys_ready = QLabel("● 就绪")
        self.lbl_sys_ready.setStyleSheet("color: #0CA678; font-size: 12px;")
        self.lbl_sys_run = QLabel("● 运行")
        self.lbl_sys_run.setStyleSheet("color: #9E9E9E; font-size: 12px;")
        self.lbl_sys_err = QLabel("● 报警")
        self.lbl_sys_err.setStyleSheet("color: #9E9E9E; font-size: 12px;")
        status_h.addWidget(QLabel("系统状态:"))
        status_h.addWidget(self.lbl_sys_ready)
        status_h.addWidget(self.lbl_sys_run)
        status_h.addWidget(self.lbl_sys_err)
        status_h.addStretch()
        teach_v.addLayout(status_h)

        # 2. 坐标系与速度
        cfg_h = QHBoxLayout()
        cfg_h.addWidget(QLabel("坐标系:"))
        self.cbox_coord = QComboBox()
        self.cbox_coord.addItems(["关节坐标系", "直角坐标系"])
        self.cbox_coord.setStyleSheet("QComboBox { background: #FFFFFF; color: #2B2B2B; border: 1px solid #C0C0C0; border-radius: 3px; padding: 2px 6px; }")
        self.cbox_coord.currentIndexChanged.connect(self._on_coord_changed)
        cfg_h.addWidget(self.cbox_coord)

        cfg_h.addWidget(QLabel("速度:"))
        self.cbox_jog_speed = QComboBox()
        self.cbox_jog_speed.addItems(["1%", "5%", "10%", "20%", "50%", "100%"])
        self.cbox_jog_speed.setCurrentIndex(2)
        self.cbox_jog_speed.setStyleSheet("QComboBox { background: #FFFFFF; color: #2B2B2B; border: 1px solid #C0C0C0; border-radius: 3px; padding: 2px 6px; }")
        cfg_h.addWidget(self.cbox_jog_speed)
        cfg_h.addStretch()
        teach_v.addLayout(cfg_h)

        # 3. Jog 按钮网格
        jog_grid = QGridLayout()
        jog_grid.setSpacing(6)
        self.jog_buttons = {}

        axes_joint = ["J1", "J2", "J3"]
        for i in range(3):
            # 负按钮
            btn_neg = QPushButton(f"{axes_joint[i]}-")
            btn_neg.setFixedSize(70, 36)
            btn_neg.setStyleSheet(
                "QPushButton { background: #FFFFFF; color: #2B2B2B; border: 1px solid #C0C0C0; "
                "border-radius: 4px; font-weight: bold; } "
                "QPushButton:pressed { background: #3875D6; color: white; }"
            )
            btn_neg.setAutoRepeat(True)
            btn_neg.setAutoRepeatDelay(400)
            btn_neg.setAutoRepeatInterval(80)
            btn_neg.pressed.connect(lambda axis=i, dir=-1: self._on_jog_pressed(axis, dir))
            btn_neg.released.connect(lambda axis=i, dir=-1: self._on_jog_released(axis, dir))
            jog_grid.addWidget(btn_neg, i, 0)
            self.jog_buttons[f"{i}_neg"] = btn_neg

            # 标签
            lbl = QLabel(axes_joint[i])
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("font-weight: bold; color: #0B7285; font-size: 13px;")
            jog_grid.addWidget(lbl, i, 1)
            self.jog_buttons[f"{i}_label"] = lbl

            # 正按钮
            btn_pos = QPushButton(f"{axes_joint[i]}+")
            btn_pos.setFixedSize(70, 36)
            btn_pos.setStyleSheet(
                "QPushButton { background: #FFFFFF; color: #2B2B2B; border: 1px solid #C0C0C0; "
                "border-radius: 4px; font-weight: bold; } "
                "QPushButton:pressed { background: #3875D6; color: white; }"
            )
            btn_pos.setAutoRepeat(True)
            btn_pos.setAutoRepeatDelay(400)
            btn_pos.setAutoRepeatInterval(80)
            btn_pos.pressed.connect(lambda axis=i, dir=1: self._on_jog_pressed(axis, dir))
            btn_pos.released.connect(lambda axis=i, dir=1: self._on_jog_released(axis, dir))
            jog_grid.addWidget(btn_pos, i, 2)
            self.jog_buttons[f"{i}_pos"] = btn_pos

        jog_grid.setColumnStretch(0, 1)
        jog_grid.setColumnStretch(1, 1)
        jog_grid.setColumnStretch(2, 1)
        teach_v.addLayout(jog_grid)

        # 4. 当前位置显示（预留接口）
        pos_h = QHBoxLayout()
        pos_h.addWidget(QLabel("当前位置:"))
        self.lbl_teach_pos = QLabel("J1: 0.00  J2: 0.00  J3: 0.00")
        self.lbl_teach_pos.setStyleSheet("color: #0B7285; font-family: Consolas, monospace; font-size: 12px;")
        pos_h.addWidget(self.lbl_teach_pos)
        pos_h.addStretch()
        teach_v.addLayout(pos_h)

        # 5. 功能按钮
        func_h = QHBoxLayout()
        btn_home = QPushButton("🏠 回零")
        btn_home.setStyleSheet("QPushButton { background: #1971C2; color: white; border: none; border-radius: 4px; padding: 4px 12px; }")
        btn_home.clicked.connect(self._on_teach_home)

        btn_stop_jog = QPushButton("⏹ 停止")
        btn_stop_jog.setStyleSheet("QPushButton { background: #E03131; color: white; border: none; border-radius: 4px; padding: 4px 12px; }")
        btn_stop_jog.clicked.connect(self._on_teach_stop)

        btn_record = QPushButton("📝 记录点")
        btn_record.setStyleSheet("QPushButton { background: #0CA678; color: white; border: none; border-radius: 4px; padding: 4px 12px; }")
        btn_record.clicked.connect(self._on_teach_record)

        func_h.addWidget(btn_home)
        func_h.addWidget(btn_stop_jog)
        func_h.addWidget(btn_record)
        teach_v.addLayout(func_h)

        rv.addWidget(grp_teach)
        # ══════════════════════════════════════════════════════════

        grp_log = QGroupBox("操作日志")
        lg = QVBoxLayout(grp_log)
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(120)
        lg.addWidget(self.log)
        rv.addWidget(grp_log)

        splitter.addWidget(right)
        splitter.setSizes([900, 600])
        base_dir = os.path.dirname(os.path.abspath(__file__))
        self.webview_3d.setHtml(HTML_3D, QUrl.fromLocalFile(os.path.join(base_dir, "") + os.sep))

    def _build_menubar(self):
        mb = self.menuBar()
        fm = mb.addMenu("文件(&F)")
        fm.addAction(self._make_action("新建", self._on_new, "Ctrl+N"))
        fm.addAction(self._make_action("打开...", self._on_open, "Ctrl+O"))
        fm.addAction(self._make_action("保存", self._on_save, "Ctrl+S"))
        fm.addAction(self._make_action("另存为...", self._on_save_as))
        fm.addSeparator()
        fm.addAction(self._make_action("退出", self.close, "Ctrl+Q"))

        em = mb.addMenu("编辑(&E)")
        em.addAction(self._make_action("撤销", self.editor.undo, "Ctrl+Z"))
        em.addAction(self._make_action("重做", self.editor.redo, "Ctrl+Y"))
        em.addSeparator()
        em.addAction(self._make_action("编译检查", self._on_compile, "F5"))
        em.addAction(self._make_action("插入模板...", self._on_insert_template))

        cm = mb.addMenu("PLC(&P)")
        cm.addAction(self._make_action("下载程序到 PLC", self._on_download, "F6"))
        cm.addAction(self._make_action("从 PLC 上载程序", self._on_upload, "F7"))
        cm.addSeparator()
        cm.addAction(self._make_action("连接/断开 PLC", self._on_toolbar_connect))
        cm.addSeparator()
        cm.addAction(self._make_action("启动任务 (47100=1)", self._on_cmd_start))
        cm.addAction(self._make_action("停止任务 (47100=2)", self._on_cmd_stop))
        cm.addAction(self._make_action("复位报警 (47100=3)", self._on_cmd_reset))


        hm = mb.addMenu("帮助(&H)")
        hm.addAction(self._make_action("指令手册", self._on_help))

    def _build_toolbar(self):
        tb = self.addToolBar("工具")
        tb.addAction(self._make_action("新建", self._on_new))
        tb.addAction(self._make_action("打开", self._on_open))
        tb.addAction(self._make_action("保存", self._on_save))
        tb.addSeparator()
        tb.addAction(self._make_action("编译", self._on_compile))
        tb.addAction(self._make_action("格式化", self._on_format))
        tb.addSeparator()
        tb.addAction(self._make_action("下载 ▼", self._on_download))
        tb.addAction(self._make_action("上载 ▲", self._on_upload))
        tb.addSeparator()
        self._act_connect = self._make_action("连接 PLC", self._on_toolbar_connect)
        self._act_connect.setCheckable(True)
        tb.addAction(self._act_connect)
        tb.addSeparator()
        tb.addAction(self._make_action("启动 ▶", self._on_cmd_start))
        tb.addAction(self._make_action("停止 ⏹", self._on_cmd_stop))
        tb.addAction(self._make_action("暂停 ⏸", self._on_cmd_halt))

        # 在线模式按钮：点击进入在线监视（指示运行行），再次点击退出在线模式
        self._act_online = self._make_action("在线 🔄", self._on_online_toggled)
        self._act_online.setCheckable(True)
        tb.addAction(self._act_online)

    def _build_statusbar(self):
        self.status = self.statusBar()
        self.status.showMessage("就绪 | 未连接 PLC | 模拟器: 空闲")

    def log_msg(self, msg):
        from datetime import datetime
        t = datetime.now().strftime("%H:%M:%S")
        self.log.append(f"[{t}] {msg}")
        couser = self.log.textCursor()
        couser.movePosition(QTextCursor.MoveOperation.End)
        self.log.setTextCursor(couser)

    def _refresh_point_table(self):
        self.tree_points.clear()
        for i in range(32):
            d = self.points[i]
            item = QTreeWidgetItem([
                f"P[{i}]",
                f"{d['x']:.3f}", f"{d['y']:.3f}", f"{d['z']:.3f}",
                f"{d['j1']:.3f}", f"{d['j2']:.3f}", f"{d['j3']:.3f}"
            ])
            item.setData(0, Qt.ItemDataRole.UserRole, i)
            self.tree_points.addTopLevelItem(item)

    def _on_point_context_menu(self, position):
        item = self.tree_points.itemAt(position)
        if not item:
            return
        idx = item.data(0, Qt.ItemDataRole.UserRole)
        menu = QMenu(self)
        act_edit = menu.addAction(f"编辑 P[{idx}]")
        act_mark = menu.addAction(f"在 3D 视图中标记 P[{idx}]")
        act_teach = menu.addAction(f"🎯 示教 P[{idx}] (获取当前PLC坐标)")
        act = menu.exec(self.tree_points.viewport().mapToGlobal(position))
        if act == act_edit:
            self._on_edit_point_by_index(idx)
        elif act == act_mark:
            self._add_3d_sphere(idx)
            self.log_msg(f"[3D] 已标记 P[{idx}]: {self.points[idx]}")
        elif act == act_teach:
            self._teach_point_by_index(idx)

    def _on_edit_point_by_index(self, idx: int):
        dlg = PointEditorDialog(self, idx, self.points[idx])
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.points[idx] = dlg.get_data()
            self._refresh_point_table()
            self.log_msg(f"P[{idx}] 已更新: {self.points[idx]}")

    def _on_edit_point(self, index):
        item = self.tree_points.currentItem()
        if not item:
            return
        idx = item.data(0, Qt.ItemDataRole.UserRole)
        dlg = PointEditorDialog(self, idx, self.points[idx])
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.points[idx] = dlg.get_data()
            self._refresh_point_table()
            self.log_msg(f"P[{idx}] 已更新: {self.points[idx]}")

    def _on_read_points(self):
        if not self.modbus.is_connected():
            QMessageBox.warning(self, "警告", "请先连接 PLC")
            return
        ok = 0
        for i in range(32):
            data = self.modbus.read_point(i)
            if data:
                self.points[i] = data
                ok += 1
        self._refresh_point_table()
        self.log_msg(f"已从 PLC 读取点位: {ok}/32 成功")

    def _on_write_points(self):
        if not self.modbus.is_connected():
            QMessageBox.warning(self, "警告", "请先连接 PLC")
            return
        ok = 0
        for i in range(32):
            if self.modbus.write_point(i, self.points[i]):
                ok += 1
        self.log_msg(f"点位写入完成: {ok}/32 成功")

    def _on_import_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入点位 CSV", "", "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    idx = int(row.get("index", -1))
                    if 0 <= idx < 32:
                        self.points[idx] = {
                            "x": float(row.get("x", 0)), "y": float(row.get("y", 0)),
                            "z": float(row.get("z", 0)), "j1": float(row.get("j1", 0)),
                            "j2": float(row.get("j2", 0)), "j3": float(row.get("j3", 0))
                        }
            self._refresh_point_table()
            self.log_msg(f"已导入点位: {path}")
        except Exception as e:
            QMessageBox.critical(self, "导入失败", str(e))

    def _on_export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出点位 CSV", "", "CSV (*.csv)")
        if not path:
            return
        if not path.endswith(".csv"):
            path += ".csv"
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=["index", "x", "y", "z", "j1", "j2", "j3"])
                writer.writeheader()
                for i in range(32):
                    d = self.points[i]
                    writer.writerow({"index": i, **d})
            self.log_msg(f"已导出点位: {path}")
        except Exception as e:
            QMessageBox.critical(self, "导出失败", str(e))

    def _on_teach_point(self):
        item = self.tree_points.currentItem()
        if not item:
            QMessageBox.information(self, "提示", "请先在点位表中选中一个点位")
            return
        idx = item.data(0, Qt.ItemDataRole.UserRole)
        self._teach_point_by_index(idx)

    def _teach_point_by_index(self, idx: int):
        if not self.modbus.is_connected():
            QMessageBox.warning(self, "警告", "请先连接 PLC")
            return
        if self.tcp_worker is None:
            QMessageBox.warning(self, "警告", "TCP坐标读取线程未运行")
            return

        x, y, z = self.tcp_worker.get_last_pos()
        self.points[idx]["x"] = x
        self.points[idx]["y"] = y
        self.points[idx]["z"] = z
        self._refresh_point_table()
        self.log_msg(f"[示教] P[{idx}] <- TCP坐标 X={x:.3f} Y={y:.3f} Z={z:.3f}")

        if self.modbus.write_point(idx, self.points[idx]):
            self.log_msg(f"[示教] P[{idx}] 已同步写入 PLC")
        else:
            self.log_msg(f"[示教] P[{idx}] 写入 PLC 失败")

        self._add_3d_sphere(idx)

    def _on_new(self):
        self.editor.setPlainText("// 新程序\n")
        self._current_file = None
        self.setWindowTitle("AM521 PopPick 示教器 v2.6 - 未命名")
        self.editor.set_error_line(-1)

    def _on_open(self):
        path, _ = QFileDialog.getOpenFileName(self, "打开程序", "", "Robot 程序 (*.robot *.txt)")
        if path:
            with open(path, "r", encoding="utf-8") as f:
                self.editor.setPlainText(f.read())
            self._current_file = path
            self.setWindowTitle(f"AM521 PopPick 示教器 v2.6 - {path}")
            self.editor.set_error_line(-1)
            # ★ 新增：加载调试映射表
            map_path = path.replace(".robot", ".map").replace(".txt", ".map")
            if os.path.exists(map_path):
                try:
                    import json
                    from complier import SourceMap, VarSymbol
                    with open(map_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    self._source_map = SourceMap(
                        addr_to_line={int(k): v for k, v in data["addr_to_line"].items()},
                        sub_entries=data["sub_entries"],
                        symbols=[VarSymbol(**s) for s in data["symbols"]]
                    )
                    self.log_msg(f"已加载调试映射表: {map_path}")
                except Exception as e:
                    self.log_msg(f"加载调试映射表失败: {e}")
                    self._source_map = None
            else:
                self._source_map = None

            self.log_msg(f"打开文件: {path}")

    def _on_save(self):
        if self._current_file:
            with open(self._current_file, "w", encoding="utf-8") as f:
                f.write(self.editor.toPlainText())
            self.log_msg(f"已保存: {self._current_file}")
        else:
            self._on_save_as()

    def _on_save_as(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存程序", "", "Robot 程序 (*.robot)")
        if path:
            if not path.endswith(".robot"):
                path += ".robot"
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.editor.toPlainText())
            self._current_file = path
            self.setWindowTitle(f"AM521 PopPick 示教器 v2.6 - {path}")
            self.log_msg(f"另存为: {path}")

    def _on_compile(self):
        text = self.editor.toPlainText()
        self.editor.set_error_line(-1)
        self.editor.set_exec_line(-1)
        try:
            # prog = RobotParser.parse(text)
            prog, symbols, src_map = RobotParser.parse_full(text)
            self.log_msg(f"编译成功: 共 {len(prog)} 条指令")
            self.program = prog
            self._source_map = src_map   # ★ 缓存调试映射表

            self.modbus.trans_program_texts(self.editor.get_lines())

            print('#'*100)
            print(self.editor.get_lines())
            for a in prog:
                print(a)
            return prog
        except ParseError as e:
            self.editor.set_error_line(e.line_no)
            QMessageBox.critical(self, "编译错误", str(e))
            self.log_msg(f"编译失败: {e}")
            return None
        except Exception as e:
            QMessageBox.critical(self, "编译错误", str(e))
            self.log_msg(f"编译失败: {e}")
            return None

    def _on_format(self):
        """格式化代码: 自动缩进、关键字大写、操作符规范化"""
        text = self.editor.toPlainText()
        formatted = RobotSourceFormatter.format(text)
        cursor = self.editor.textCursor()
        old_pos = cursor.position()
        self.editor.setPlainText(formatted)
        cursor.setPosition(min(old_pos, len(formatted)))
        self.editor.setTextCursor(cursor)
        self.log_msg("代码已格式化: 自动缩进、关键字大写、操作符规范化")

    def _on_insert_template(self):
        templates = {
            "简单搬运": "SET_ACCE(50,50);\nMOVJ(P[0],V50,FINE);\nMOVL(P[1],V30,C100);\nSET_DO(0);\nDELAY(500);\nRESET_DO(0);\nMOVL(P[0],V30,C100);\nSTOP;\n",
            "IF 条件分支": "IF V[0] == 1 THEN\n    SET_DO(0);\nELSE\n    RESET_DO(0);\nEND_IF;\n",
            "WHILE 循环": "V[0] = 0;\nWHILE V[0] < 10 DO\n    V[0] = V[0] + 1;\n    DELAY(100);\nEND_WHILE;\n",
            "等待输入": "WAIT_DI(0,5000);\nIF V[0] == 1 THEN\n    SET_DO(1);\nEND_IF;\n",
            "等待运动完成": "MOVJ(P[0],V50,FINE);\nWAIT_MOTION_DONE;\nSET_DO(0);\n",
            "AND 复合条件": "IF V[1] == 1 AND V[2] == 2 THEN\n    MOVL(P[3],V30,FINE);\nEND_IF;\n",
            "OR 复合条件": "IF V[1] == 1 OR V[2] == 2 THEN\n    SET_DO(3);\nEND_IF;\n",
            "ELSIF 多分支": "IF V[0] == 1 THEN\n    SET_DO(0);\nELSIF V[0] == 2 THEN\n    SET_DO(1);\nELSE\n    RESET_DO(0);\nEND_IF;\n",
            "GET_DI 读取输入": "V[0] = GET_DI(0);\nIF V[0] == 1 THEN\n    SET_DO(0);\nEND_IF;\n",
            "NOT 条件": "IF NOT V[0] == 1 THEN\n    SET_DO(0);\nEND_IF;\n",
            "FOR 循环": "FOR V[0] = 0 TO 5 DO\n    SET_DO(0);\n    DELAY(200);\n    RESET_DO(0);\n    DELAY(200);\nEND_FOR;\n",
            "FOR 递减": "FOR V[0] = 10 TO 0 STEP -2 DO\n    V[1] = V[0] * 2;\n    DELAY(100);\nEND_FOR;\n",
            "BREAK 中断循环": "V[0] = 0;\nWHILE V[0] < 10 DO\n    V[0] = V[0] + 1;\n    IF V[0] == 5 THEN\n        BREAK;\n    END_IF;\n    DELAY(100);\nEND_WHILE;\n",
            "CONTINUE 跳过迭代": "FOR V[0] = 0 TO 5 DO\n    IF V[0] == 2 THEN\n        CONTINUE;\n    END_IF;\n    SET_DO(0);\n    DELAY(200);\n    RESET_DO(0);\nEND_FOR;\n",
            "PR 获取当前位置": "PR[0] = CURPOS();\nPR[1] = P[0];\nPR[2] = PR[0] + PR[1];\nPR[2].Z = 100;\n",
            "PR 标量乘法": "PR[0] = P[0];\nPR[1] = PR[0] * 0.5;\n// PR[1] 各分量为 PR[0] 的一半\n",
            "IS_MOVING 状态检测": "V[0] = IS_MOVING();\nIF V[0] == 1 THEN\n    DELAY(50);\nEND_IF;\n",
            "PR 偏移计算": "PR[0] = P[0];\nPR[1] = P[1];\nPR[2] = PR[1] - PR[0];\nP[2] = PR[2];\n// PR[2] 现在是从P0指向P1的向量，并写回P[2]\n",
            "MOVJ_DO 运动+DO": "SET_ACCE(50,50);\nMOVJ_DO(P[0],V50,FINE,100.0,DO[0],1);\nDELAY(200);\nRESET_DO(0);\n",
            "MOVL_DO 运动+DO": "SET_ACCE(80,80);\nMOVL_DO(P[1],V30,C100,50.0,DO[1],1);\nDELAY(200);\nRESET_DO(1);\n",
        }
        items = list(templates.keys())
        item, ok = QInputDialog.getItem(self, "插入模板", "选择模板:", items, 0, False)
        if ok and item in templates:
            cursor = self.editor.textCursor()
            cursor.insertText(templates[item])
            self.log_msg(f"已插入模板: {item}")

    def _on_download(self):
        prog = self._on_compile()
        if prog is None:
            return
        if not self.modbus.is_connected():
            QMessageBox.warning(self, "警告", "请先连接 PLC")
            return
        if self.modbus.write_program(prog):
            self.log_msg(f"程序下载成功: {len(prog)} 条指令 -> 保持寄存器 {self.modbus.REG_PROGRAM_BASE}")
            QMessageBox.information(self, "完成", f"已下载 {len(prog)} 条指令到 PLC")
            # ★ 新增：保存源码调试映射表
            if self._current_file:
                src_map = self._source_map
                import json
                map_path = self._current_file.replace(".robot", ".map")
                try:
                    with open(map_path, "w", encoding="utf-8") as f:
                        json.dump({
                            "addr_to_line": {str(k): v for k, v in src_map.addr_to_line.items()},
                            "sub_entries": src_map.sub_entries,
                            "symbols": [
                                {"name": s.name, "index": s.index, "is_const": s.is_const,
                                 "const_val": s.const_val, "type_name": s.type_name,
                                 "is_map": s.is_map, "src_line": s.src_line}
                                for s in src_map.symbols
                            ]
                        }, f, ensure_ascii=False, indent=2)
                    self.log_msg(f"调试映射表已保存: {map_path}")
                except Exception as e:
                    self.log_msg(f"保存调试映射表失败: {e}")
            # self._on_write_points()

        else:
            QMessageBox.critical(self, "失败", "程序下载失败，请检查通信")

    def _on_upload(self):
        if not self.modbus.is_connected():
            QMessageBox.warning(self, "警告", "请先连接 PLC")
            return
        count, ok = QInputDialog.getInt(self, "上载程序", "读取指令条数:", 20, 1, MAX_PROGRAM_LEN)
        if not ok:
            return
        prog = self.modbus.read_program(count)
        if prog:
            text = RobotFormatter.format(prog)
            self.editor.setPlainText(text)
            self.log_msg(f"程序上载成功: {len(prog)} 条指令")
        else:
            QMessageBox.critical(self, "失败", "程序上载失败")

    def _on_cmd_start(self):
        if not self.modbus.is_connected():
            return
        if self.modbus.write_system_out(0, [1]):
            self.log_msg("发送启动命令 (47100=1)")

    def _on_cmd_stop(self):
        if not self.modbus.is_connected():
            return
        if self.modbus.write_system_out(0, [2]):
            self.log_msg("发送停止命令 (47100=2)")
    def _on_cmd_halt(self):
            if not self.modbus.is_connected():
                return
            if self.modbus.write_system_out(1, [1]):
                self.log_msg("发送停止命令 (47101=1)")

    def _on_cmd_reset(self):
        if not self.modbus.is_connected():
            return
        if self.modbus.write_system_out(0, [3]):
            self.log_msg("发送复位命令 (47100=3)")

    def _update_ui(self,sys_status,ipc):
      
        if sys_status & 0x0001:
            state = "running"
        elif sys_status & 0x0002:
            state = "done"
        elif sys_status & 0x0004:
            state = "done"
        else:
            state = "idle"

        state_map = {"idle": "空闲", "running": "运行中", "paused": "暂停",
                             "wait_motion": "等待运动", "wait_delay": "等待延时",
                             "wait_di": "等待输入", "done": "完成", "error": f"错误: {"???"}"}
        
        self.status.showMessage(f"PLC: {state_map.get(state, state)} | PC={ipc} | ")
        if self.program is None:
            return
        if state in ("running",) and 0 <= ipc < len(self.program):
            # 优先使用 SourceMap 做精确源码级映射
            src_line = -1
            if hasattr(self, '_source_map') and self._source_map:
                src_line = self._source_map.lookup_line(ipc) or -1
            # 回退到指令内嵌行号
            if src_line <= 0:
                src_line = self.program[ipc].src_line
            if src_line > 0:
                self.editor.set_exec_line(src_line, scroll=False)
            else:
                self.editor.set_exec_line(-1)

        elif state in ("idle", "done", "error"):
            self.editor.set_exec_line(-1)

        # 同步刷新示教面板状态灯
        self._update_teach_panel(sys_status)

    def _on_poll(self):
        pass

    def _on_toolbar_connect(self):
        if self._act_connect.isChecked():
            host, port, unit = "192.168.1.88", 502, 1
            if self.modbus.connect(host, port, unit):
                self.status.showMessage(f"已连接 {host}:{port} 站号{unit}")
                self.log_msg(f"Modbus 连接成功: {host}:{port}")
                self._act_connect.setText("断开 PLC")
                cfg = {"interval": 200, "use_float32": True}
                self.tcp_worker = TcpPositionWorker(self.bridge, self.modbus, cfg)
                self.bridge.position_updated.connect(self._on_position)
                # self.bridge.robot_sys_status_ipc_updated.connect(self._update_ui)
                self.bridge.log_message.connect(self.log_msg)
                self.tcp_worker.start()
            else:
                self._act_connect.setChecked(False)
                QMessageBox.critical(self, "连接失败", f"无法连接到 {host}:{port}")
                self.log_msg("Modbus 连接失败")
        else:
            if self._online_mode:
                self._exit_online_mode()
            self._act_online.setChecked(False)
            self._act_online.setText("在线 🔄")
            if self.tcp_worker:
                self.tcp_worker.stop()
                self.tcp_worker = None
            self.modbus.disconnect()
            self.status.showMessage("未连接 PLC")
            self.log_msg("Modbus 已断开")
            self._act_connect.setText("连接 PLC")

    def _on_position(self, x: float, y: float, z: float):
        self._last_plc_pos = (x, y, z)
        self.lbl_tcp_pos.setText(f"TCP: X={x:.1f} Y={y:.1f} Z={z:.1f}")
        js = f"updatePosition({x:.2f}, {y:.2f}, {z:.2f})"
        self.webview_3d.page().runJavaScript(js)

    # ══════════════════════════════════════════════════════════
    # 示教区 (Jog) 接口 —— 预留 Modbus/PLC 对接点
    # ══════════════════════════════════════════════════════════
    def _on_coord_changed(self, index: int):
        """坐标系切换：更新 Jog 按钮标签"""
        is_joint = (index == 0)
        names = ["J1", "J2", "J3"] if is_joint else ["X", "Y", "Z"]
        for i, n in enumerate(names):
            self.jog_buttons[f"{i}_neg"].setText(f"{n}-")
            self.jog_buttons[f"{i}_label"].setText(n)
            self.jog_buttons[f"{i}_pos"].setText(f"{n}+")
        self.log_msg(f"[示教] 切换到 {'关节' if is_joint else '直角'} 坐标系")

    def _on_jog_pressed(self, axis: int, direction: int):
        """Jog 按钮按下（支持长按连发）"""
        coord = self.cbox_coord.currentText()
        speed = self.cbox_jog_speed.currentText()
        self.log_msg(f"[Jog] 按下 {coord} 轴{axis} 方向{direction:+d} 速度{speed}")
        # TODO: 调用 PLC 点动接口，例如
        # self.modbus.jog_start(axis=axis, direction=direction, speed=speed, coord_type=coord)

    def _on_jog_released(self, axis: int, direction: int):
        """Jog 按钮释放"""
        self.log_msg(f"[Jog] 释放 轴{axis}")
        # TODO: 调用 PLC 停止点动接口
        # self.modbus.jog_stop(axis=axis)

    def _on_teach_home(self):
        """回零按钮"""
        self.log_msg("[示教] 发送回零命令")
        # TODO: self.modbus.go_home()

    def _on_teach_stop(self):
        """急停/停止按钮"""
        self.log_msg("[示教] 发送急停命令")
        # TODO: self.modbus.emergency_stop() 或 self._on_cmd_stop()

    def _on_teach_record(self):
        """记录当前点按钮"""
        self.log_msg("[示教] 记录当前位置（预留接口）")
        # TODO: 读取当前坐标并填入点位表选中项，或弹出新建点位对话框

    def _update_teach_panel(self, sys_status: int):
        """根据 PLC 系统状态更新示教面板状态灯"""
        is_run = bool(sys_status & 0x0001)
        is_err = bool(sys_status & 0x0004)
        is_ready = not is_run and not is_err

        self.lbl_sys_ready.setStyleSheet(
            f"color: {'#0CA678' if is_ready else '#9E9E9E'}; font-size: 12px;")
        self.lbl_sys_run.setStyleSheet(
            f"color: {'#0B7285' if is_run else '#9E9E9E'}; font-size: 12px;")
        self.lbl_sys_err.setStyleSheet(
            f"color: {'#E03131' if is_err else '#9E9E9E'}; font-size: 12px;")

    def _update_teach_position(self, j1: float, j2: float, j3: float):
        """预留接口：外部线程收到坐标后更新示教区位置显示"""
        if self.cbox_coord.currentIndex() == 0:
            self.lbl_teach_pos.setText(
                f"J1: {j1:+.2f}  J2: {j2:+.2f}  J3: {j3:+.2f}")
        else:
            # 直角坐标系显示（需正解转换）
            self.lbl_teach_pos.setText(
                f"X: {j1:+.2f}  Y: {j2:+.2f}  Z: {j3:+.2f}")
    # ══════════════════════════════════════════════════════════

    def _on_online_toggled(self, checked: bool):
        """在线模式开关：点击 -> 进入在线监视并指示运行行；再次点击 -> 退出"""
        if checked:
            self._enter_online_mode()
        else:
            self._exit_online_mode()

    def _enter_online_mode(self):
        """进入在线模式：先做一致性对比，再连接状态信号以指示运行行"""
        if not self.modbus.is_connected():
            QMessageBox.warning(self, "在线模式", "请先连接 PLC")
            self._act_online.setChecked(False)
            return

        # 1) 编译本地程序（同时取回 SourceMap，供运行行精确映射）
        text = self.editor.toPlainText()
        try:
            local_prog, _symbols, src_map = RobotParser.parse_full(text)
            self.program = local_prog   # ★ 关键：_update_ui 依赖 self.program 非 None
            self._source_map = src_map
            # 注入符号表，供编辑器内联显示变量当前值
            self.editor.set_var_symbols([
                {"name": s.name, "index": s.index, "is_const": s.is_const,
                 "const_val": s.const_val, "type_name": s.type_name}
                for s in src_map.symbols])
        except ParseError as e:
            QMessageBox.critical(
                self, "在线模式",
                f"当前程序编译失败，无法进入在线模式。\n\n错误: {e}")
            self._act_online.setChecked(False)
            return
        except Exception as e:
            QMessageBox.critical(self, "在线模式", f"编译异常: {e}")
            self._act_online.setChecked(False)
            return

        if not local_prog:
            QMessageBox.information(self, "在线模式", "当前编辑器为空程序")
            self._act_online.setChecked(False)
            return

        # 2) 与 PLC 在线对比
        self.log_msg(f"[在线] 正在读取 PLC 程序 ({len(local_prog)} 条)...")
        plc_prog = self.modbus.read_program(len(local_prog))
        if plc_prog is None:
            QMessageBox.critical(self, "在线模式", "从 PLC 读取程序失败")
            self._act_online.setChecked(False)
            return
        self._compare_and_report(local_prog, plc_prog)

        # 3) 连接状态信号，开始指示运行行（重复进入时避免重复连接）
        if not self._online_mode:
            self._online_mode = True
            self.bridge.robot_sys_status_ipc_updated.connect(self._update_ui)
        # 启动变量当前值轮询（300ms）
        self._warned_read_vars = False
        if self._var_poll_timer is None:
            self._var_poll_timer = QTimer(self)
            self._var_poll_timer.timeout.connect(self._poll_online_vars)
        self._var_poll_timer.start(300)
        self.editor.setReadOnly(True)   # 在线监视期间锁定代码，退出在线后恢复
        self._act_online.setText("退出在线 🔄")
        self.log_msg("[在线] 已进入在线模式：实时指示运行行；再次点击「在线」退出")

    def _exit_online_mode(self):
        """退出在线模式：断开状态信号、清除运行行高亮"""
        if not self._online_mode:
            return
        self._online_mode = False
        try:
            self.bridge.robot_sys_status_ipc_updated.disconnect(self._update_ui)
        except TypeError:
            pass
        self.editor.set_exec_line(-1)
        if self._var_poll_timer is not None:
            self._var_poll_timer.stop()
        self.editor.set_var_values(None)      # 清除数值框
        self.editor.set_io_values()           # 清除 DI/DO 色块
        self.editor.set_var_symbols([])
        self.editor.setReadOnly(False)        # 恢复可编辑
        self._act_online.setText("在线 🔄")
        # 去掉标题栏的在线状态标记
        base_title = self.windowTitle().split(" | ")[0]
        self.setWindowTitle(base_title)
        self.log_msg("[在线] 已退出在线模式")

    def _poll_online_vars(self):
        """在线模式下周期读取 V 寄存器当前值，刷新编辑器内联数值框。
        依赖 com.py 中 ModbusClient.read_vars(n) -> list[float]（V[0..n-1]）。"""
        if not self._online_mode or not self.modbus.is_connected():
            return
        try:
            values = self.modbus.read_vars(MAX_VAR_INDEX + 1)
           
            
        except AttributeError:
            if not self._warned_read_vars:
                self._warned_read_vars = True
                self.log_msg("[在线] ModbusClient 缺少 read_vars(n) 方法，"
                             "请在 com.py 中补充（读取 V 寄存器区，返回 list）后重新进入在线模式")
            return
        except Exception:
            return
        if values is None:
            return
        if isinstance(values, dict):
            self.editor.set_var_values(values)
        else:
            self.editor.set_var_values({i: v for i, v in enumerate(values)})
       
        # DI/DO 当前值（com.py 需提供 read_dis(n) / read_dos(n) -> list[int]，缺失时静默跳过）
        di = do = None
        for meth, key in (("read_dis", "di"), ("read_dos", "do")):
            if not hasattr(self.modbus, meth):
                if not self._warned_read_vars:
                    self._warned_read_vars = True
                    self.log_msg(f"[在线] ModbusClient 缺少 {meth}(n) 方法，"
                                 f"请在 com.py 中补充（读取 {'DI' if key=='di' else 'DO'} 区）"
                                 f"后重新进入在线模式")
                continue
            try:
                vals = getattr(self.modbus, meth)(MAX_IO_INDEX + 1)
            except Exception:
                continue
            if vals is not None:
                if isinstance(vals, dict):
                    pass
                else:
                    vals = {i: v for i, v in enumerate(vals)}
                if key == "di":
                    di = vals
                else:
                    do = vals
        self.editor.set_io_values(di, do)

    def _compare_and_report(self, local_prog, plc_prog):
        """逐条对比指令序列，并弹出详细报告"""
        diffs = []
        max_show = 8   # 最多显示 8 条差异

        # 长度对比
        if len(local_prog) != len(plc_prog):
            diffs.append(
                f"▸ 长度不一致: 本地 {len(local_prog)} 条, PLC {len(plc_prog)} 条"
            )

        # 逐条对比（取两者最小长度）
        n = min(len(local_prog), len(plc_prog))
        for i in range(n):
            a = local_prog[i]
            b = plc_prog[i]
            # 对比核心字段：op + 所有寄存器参数（忽略 src_line，因为上载后行号会丢失）
            a_regs = a.to_regs()[:8]   # 前 8 个为指令寄存器，第 9 个是 src_line
            b_regs = b.to_regs()[:8]
            if a_regs != b_regs:
                # 反汇编单行文本用于展示
                a_fmt = RobotFormatter._fmt(a, i, len(local_prog))
                b_fmt = RobotFormatter._fmt(b, i, len(plc_prog))
                diffs.append(
                    f"▸ 指令 {i:04d} 不一致\n"
                    f"   本地: {a_fmt}\n"
                    f"   PLC : {b_fmt}"
                )
                if len(diffs) >= max_show:
                    diffs.append("▸ ... （更多差异已省略）")
                    break

        # PLC 比本地长的情况（本地已读完，PLC 还有剩余）
        if len(plc_prog) > len(local_prog):
            remain = len(plc_prog) - len(local_prog)
            diffs.append(f"▸ PLC 比本地多 {remain} 条指令（地址 {len(local_prog)} 起）")

        # 生成报告
        if not diffs:
            QMessageBox.information(
                self, "在线对比 ✅",
                f"程序完全一致！\n\n"
                f"本地与 PLC 均为 {len(local_prog)} 条指令，"
                f"所有操作码与参数完全匹配。"
            )
            self.log_msg("[在线对比] 程序一致")
            self._set_online_status(True)
        else:
            detail = "\n\n".join(diffs)
            msg = (
                f"程序不一致！共发现 {len(diffs)} 处差异。\n\n"
                f"{detail}\n\n"
                f"建议操作：\n"
                f"• 若本地为最新版本，请点击「下载 ▼」同步到 PLC\n"
                f"• 若 PLC 为最新版本，请点击「上载 ▲」覆盖本地"
            )
            QMessageBox.warning(self, "在线对比 ❌", msg)
            self.log_msg(f"[在线对比] 发现 {len(diffs)} 处差异")
            self._set_online_status(False)

    def _set_online_status(self, consistent: bool):
        """仅在标题栏显示在线一致性状态（视觉反馈，不再连接运行行指示；
        运行行指示由「在线 🔄」按钮的在线模式控制）"""
        title = self.windowTitle()
        # 去掉旧标记
        if " | " in title:
            title = title.split(" | ")[0]
        if consistent:
            self.setWindowTitle(title + " | 🟢 在线一致")
        else:
            self.setWindowTitle(title + " | 🔴 在线不一致")


    def _on_help(self):
        QMessageBox.information(self, "指令手册 (ST风格 + PR)",
            "<b>运动指令</b><br>"
            "MOVJ(P[pr],Vxx,Cxx/FINE);<br>"
            "MOVL(P[pr],Vxx,Cxx/FINE);<br>"
            "MOVC(P[end],P[mid],Vxx,Cxx/FINE);<br><br>"
            "<b>运动+DO输出指令</b><br>"
            "MOVJ_DO(P[pr],Vxx,Cxx/FINE,do_delay|V[n],DO[idx],do_val);<br>"
            "MOVL_DO(P[pr],Vxx,Cxx/FINE,do_delay|V[n],DO[idx],do_val);<br>"
            "MOVC_DO(P[end],P[mid],Vxx,Cxx/FINE,do_delay|V[n],DO[idx],do_val);<br>"
            "<i>do_delay: 常量(ms)或V[n]变量; DO[idx]: DO索引; do_val: 输出值(0/1)</i><br><br>"
            "<b>加速度设置</b><br>"
            "SET_ACCE(acc, dec);  <i>设置全局加速度和减速度</i><br><br>"
            "<b>全局倍率</b><br>"
            "SET_OVERALL(50);  <i>设置全局速度倍率 0~100%（常量模式）</i><br>"
            "SET_OVERALL(V[2]);  <i>通过变量动态设置倍率（变量模式）</i><br>"
            "V[n] = GET_OVERALL();  <i>读取当前全局倍率到变量</i><br><br>"
            "<b>位置寄存器 PR</b><br>"
            "PR[n] = CURPOS();  <i>获取当前TCP位置到PR[n]</i><br>"
            "PR[n] = P[m];      <i>将点位P[m]复制到PR[n]</i><br>"
            "PR[n] = PR[a] + PR[b];  <i>向量相加（偏移计算）</i><br>"
            "PR[n] = PR[a] - PR[b];  <i>向量相减</i><br>"
            "PR[n].X = 100;     <i>直接修改PR[n]的X分量</i><br>"
            "P[n] = PR[m];      <i>将PR[m]写回点位表P[n]</i><br>"
            "<i>支持分量: X, Y, Z, J1, J2, J3</i><br><br>"
            "<b>IO/流程控制</b><br>"
            "IF V[n] == value THEN<br>"
            "IF V[n] == value AND V[m] == value2 THEN<br>"
            "IF V[n] == value OR V[m] == value2 THEN<br>"
            "IF NOT V[n] == value THEN<br>"
            "IF 1 THEN  <i>纯常量真条件</i><br>"
            "IF NOT 0 THEN  <i>纯常量假取反</i><br>"
            "ELSIF V[n] == value THEN<br>"
            "ELSE;<br>END_IF;<br><br>"
            "WHILE V[n] == value DO<br>"
            "WHILE V[n] == value AND V[m] == value2 DO<br>"
            "WHILE 1 DO  <i>无限循环</i><br>"
            "WHILE NOT 0 DO  <i>等价 WHILE 1</i><br>"
            "END_WHILE;<br><br>"
            "WAIT_MOTION_DONE;  <i>阻塞等待当前运动指令执行完成</i><br>"
            "DELAY(ms); SET_DO(idx); RESET_DO(idx); WAIT_DI(idx,timeout);<br>"
            "STOPON DI[n];  <i>运动中断条件：当DI[n]为高时中断当前运动</i><br>"
            "V[n] = GET_DI(idx);  <i>读取数字输入到变量</i><br>"
            "V[n] = GET_DO(idx);  <i>读取数字输出到变量</i><br>"
            "V[n] = DISTANCE_TO(P[m]);  <i>计算当前TCP到P[m]的欧氏距离，存入V[n]</i><br>"
            "ISIGNAL_DI(DI[idx],val);  <i>设置DI中断信号，val=1启用/0禁用</i><br>"
            "JUMP addr; STOP;<br>"
            "BREAK; CONTINUE;<br><br>"
            "<b>变量运算</b><br>"
            "V[n] = value;<br>"
            "V[n] = V[a] + V[b];  (支持 + - * /)<br>"
            "V[n] = V[a] + 1;     (支持变量与常数混合)<br><br>"
            "<b>3D 可视化</b><br>"
            "连接 PLC 后自动读取实时 TCP 坐标驱动 3D 末端。<br>"
            "右键点位表可'在 3D 视图中标记'或'点位示教'。<br><br>"
            "<b>FOR 循环</b><br>"
            "FOR V[n] = start TO end [STEP step] DO<br>"
            "    ...<br>"
            "END_FOR;<br><br>"
            "<b>点位示教</b><br>"
            "选中点位后点击'🎯 点位示教'，可将当前 PLC 实时坐标写入该点位。<br><br>"
            "<b>限制</b><br>"
            f"变量: V[0..{MAX_VAR_INDEX}] | 点位: P[0..{MAX_POINT_INDEX}] | PR: PR[0..{MAX_PR_INDEX}]<br>"
            f"程序: 最多 {MAX_PROGRAM_LEN} 条指令"
        )

    def _on_clear_trail(self):
        self.webview_3d.page().runJavaScript("clearTrail()")
        self.log_msg("[3D] 轨迹已清除")

    def _on_clear_spheres(self):
        self.webview_3d.page().runJavaScript("clearSpheres()")
        self.log_msg("[3D] 标记已清除")

    def _check_3d_alive(self):
        """3D 看门狗：页面脚本丢失（渲染进程崩溃）时自动重建场景"""
        if time.time() < self._3d_cooldown_until:
            return
        page = self.webview_3d.page()
        if page is None:
            return
        page.runJavaScript("!!(window.updatePosition && window.addSphere)",
                           self._on_3d_alive_result)

    def _on_3d_alive_result(self, ok):
        if ok:
            self._3d_miss = 0
            return
        self._3d_miss += 1
        if self._3d_miss < 2:          # 连续 2 次探测失败才重建，避免页面加载期误触发
            return
        self._3d_miss = 0
        self._3d_cooldown_until = time.time() + 5
        base_dir = os.path.dirname(os.path.abspath(__file__))
        self.webview_3d.setHtml(HTML_3D, QUrl.fromLocalFile(base_dir + os.sep))
        # 重建后恢复点位标记与当前 TCP 位置
        for i in range(32):
            d = self.points[i]
            if any(abs(d[k]) > 1e-9 for k in ("x", "y", "z")):
                self._add_3d_sphere(i)
        x, y, z = self._last_plc_pos
        self.webview_3d.page().runJavaScript(f"updatePosition({x:.2f}, {y:.2f}, {z:.2f})")
        self.log_msg("[3D] 视图丢失（渲染进程崩溃），已自动重建场景")

    def _add_3d_sphere(self, p_idx: int):
        if p_idx not in self.points:
            return
        pt = self.points[p_idx]
        x, y, z = pt.get("x", 0.0), pt.get("y", 0.0), pt.get("z", 0.0)
        px = (x / abs(X_MAX_3D)) * VISUAL_SCALE_X
        py = (y / abs(Y_MAX_3D)) * VISUAL_SCALE_Y
        pz = (z / abs(Z_MAX_3D)) * VISUAL_SCALE_Z
        Y_HEIGHT = 800 + 155
        Y_BEAM_CENTER_Z = (1500 - 100) / 2
        zSlideOffset = 90
        zColumnH = 1000
        wx = px + 30 + zSlideOffset
        wy = Y_HEIGHT + (-pz) + (-zColumnH / 2) + (-92)
        wz = Y_BEAM_CENTER_Z + py
        js = f"addSphere({wx:.2f}, {wy:.2f}, {wz:.2f})"
        self.webview_3d.page().runJavaScript(js, lambda result: None)

   

    def closeEvent(self, event):
        if self.tcp_worker:
            self.tcp_worker.stop()
            self.tcp_worker = None
        self.modbus.disconnect()
        event.accept()

def main() -> int:
    app = QApplication(sys.argv)

    app.setStyle("Fusion")
    palette = app.palette()
    palette.setColor(palette.ColorRole.Window, QColor("#F0F0F0"))
    palette.setColor(palette.ColorRole.WindowText, QColor("#2B2B2B"))
    palette.setColor(palette.ColorRole.Base, QColor("#FFFFFF"))
    palette.setColor(palette.ColorRole.AlternateBase, QColor("#F5F5F5"))
    palette.setColor(palette.ColorRole.ToolTipBase, QColor("#F5F5F5"))
    palette.setColor(palette.ColorRole.ToolTipText, QColor("#2B2B2B"))
    palette.setColor(palette.ColorRole.Text, QColor("#2B2B2B"))
    palette.setColor(palette.ColorRole.Button, QColor("#F5F5F5"))
    palette.setColor(palette.ColorRole.ButtonText, QColor("#2B2B2B"))
    palette.setColor(palette.ColorRole.BrightText, QColor("#FF0000"))
    palette.setColor(palette.ColorRole.Highlight, QColor("#3875D6"))
    palette.setColor(palette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    # app.setApplicationName("Safety Car Config - Design")
    # app.setApplicationDisplayName("组态 · 设计模式")

    window = MainWindow()
    window.show()
    return app.exec()



# if __name__ == "__main__":
#     app = QApplication(sys.argv)
#     app.setStyle("Fusion")
#     palette = app.palette()
#     palette.setColor(palette.ColorRole.Window, QColor("#F0F0F0"))
#     palette.setColor(palette.ColorRole.WindowText, QColor("#2B2B2B"))
#     palette.setColor(palette.ColorRole.Base, QColor("#FFFFFF"))
#     palette.setColor(palette.ColorRole.AlternateBase, QColor("#F5F5F5"))
#     palette.setColor(palette.ColorRole.ToolTipBase, QColor("#F5F5F5"))
#     palette.setColor(palette.ColorRole.ToolTipText, QColor("#2B2B2B"))
#     palette.setColor(palette.ColorRole.Text, QColor("#2B2B2B"))
#     palette.setColor(palette.ColorRole.Button, QColor("#F5F5F5"))
#     palette.setColor(palette.ColorRole.ButtonText, QColor("#2B2B2B"))
#     palette.setColor(palette.ColorRole.BrightText, QColor("#FF0000"))
#     palette.setColor(palette.ColorRole.Highlight, QColor("#3875D6"))
#     palette.setColor(palette.ColorRole.HighlightedText, QColor("#FFFFFF"))
#     app.setPalette(palette)

#     win = MainWindow()
#     win.show()
#     sys.exit(app.exec())