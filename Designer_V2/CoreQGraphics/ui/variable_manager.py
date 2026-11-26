"""变量管理 Dock：变量组树 + 组态软件风格变量表。

界面刻意对齐常见组态软件的「变量管理」：

* 左侧：变量组树（``显示所有变量`` + 各变量组，括号里是当前数量）；
* 右侧：宽表，字段覆盖连接 / 类型 / 地址 / 采集 / 告警 / 线性转换；
* 上方：新增组 / 新增变量 / 删除 / 批量设置 / 导入导出 / 名称过滤。

本 Dock **自己只改内存里的** :class:`VariableStore`，每次改动发
``variablesChanged``；落盘、标脏、撤销由主窗口统一处理（与图层树同样的
「控件只发信号」边界）。因此直接用单元测试构造 Dock 也不会写页面。

页码列 ``序号`` 与 ``引用`` 是派生列：``引用`` 由主窗口扫描图元 bindings
后回填，不在 page JSON 里存副本。
"""

from __future__ import annotations

from collections import Counter

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QDockWidget, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSpinBox, QSplitter,
    QStyledItemDelegate, QTableWidget, QTableWidgetItem, QToolBar, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..variable_model import (
    ACCESS_LABELS, COLUMNS, DEFAULT_VARIABLE, FIELD_LABELS, FLOAT_FIELDS,
    INT_FIELDS, LOG_CHOICES, LOG_MODES, MAX_GROUPS, POLL_CHOICES, POLL_MODES,
    TYPE_CHOICES, VariableStore, display_value,
)

GROUP_ROLE = Qt.UserRole + 1
ALL_GROUP = "__all__"

_VARIABLE_QSS = """
QDockWidget { font-family: 'Microsoft YaHei', '微软雅黑'; font-size: 12px; }
QPushButton { padding: 3px 8px; border: 1px solid #cbd5e1; border-radius: 3px;
              background: #ffffff; color: #1f2937; }
QPushButton:hover { background: #eff6ff; border-color: #93c5fd; }
QTreeWidget, QTableWidget { border: 1px solid #dbe2ea; background: #ffffff;
                           alternate-background-color: #f8fafc;
                           selection-background-color: #cfe2ff;
                           selection-color: #1e3a5f; }
QHeaderView::section { background: #eef2f7; color: #334155; padding: 4px;
                       border: 1px solid #dbe2ea; font-weight: 600; }
QLineEdit { border: 1px solid #cbd5e1; border-radius: 3px; padding: 3px 5px; }
"""


class _ChoiceDelegate(QStyledItemDelegate):
    """下拉委托；选项由 callable 提供，连接列能跟随已有变量动态扩展。"""

    def __init__(self, choices, parent=None) -> None:
        super().__init__(parent)
        self._choices = choices

    def createEditor(self, parent, option, index):
        editor = QComboBox(parent)
        editor.addItems([str(x) for x in self._choices()])
        editor.activated.connect(lambda: self.commitData.emit(editor))
        editor.activated.connect(
            lambda: self.closeEditor.emit(editor, QStyledItemDelegate.EndEditRole))
        return editor

    def setEditorData(self, editor, index) -> None:
        pos = editor.findText(str(index.data() or ""))
        if pos >= 0:
            editor.setCurrentIndex(pos)

    def setModelData(self, editor, model, index) -> None:
        model.setData(index, editor.currentText(), Qt.EditRole)


class _NumberDelegate(QStyledItemDelegate):
    """整数 / 浮点委托；写回的字符串与 :func:`display_value` 同格式。"""

    def __init__(self, integer: bool = True, parent=None) -> None:
        super().__init__(parent)
        self._integer = integer

    def createEditor(self, parent, option, index):
        if self._integer:
            editor = QSpinBox(parent)
            editor.setRange(0, 1000000)
        else:
            editor = QDoubleSpinBox(parent)
            editor.setRange(-1e9, 1e9)
            editor.setDecimals(4)
        return editor

    def setEditorData(self, editor, index) -> None:
        text = str(index.data() or "0").strip()
        try:
            value = int(float(text)) if self._integer else float(text)
        except ValueError:
            value = 0
        editor.setValue(value)

    def setModelData(self, editor, model, index) -> None:
        editor.interpretText()
        value = int(editor.value()) if self._integer else float(editor.value())
        model.setData(index, f"{value:d}" if self._integer else f"{value:g}",
                      Qt.EditRole)


class _BatchDialog(QDialog):
    """只覆盖非空字段，避免「留空」误清空已有配置。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("批量设置变量")
        self.setMinimumWidth(360)
        form = QFormLayout(self)
        self.connection = QComboBox(self)
        self.connection.setEditable(True)
        self.connection.setEditText("")
        self.connection.addItem("")  # 空 = 不改
        self.poll = QComboBox(self)
        self.poll.setEditable(True)
        self.poll.addItem("")
        self.poll.addItems(list(POLL_CHOICES))
        self.poll.setEditText("")
        self.mode = QComboBox(self)
        self.mode.addItem("")
        self.mode.addItems(list(POLL_MODES))
        self.note = QLineEdit(self)
        form.addRow("连接（留空不改）", self.connection)
        form.addRow("采集周期（留空不改）", self.poll)
        form.addRow("采集模式（留空不改）", self.mode)
        form.addRow("备注（留空不改）", self.note)
        form.addWidget(QLabel("只作用于变量表里选中的行。"))
        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addWidget(buttons)

    def values(self) -> dict[str, str]:
        return {
            "connection": self.connection.currentText().strip(),
            "poll_ms": self.poll.currentText().strip(),
            "poll_mode": self.mode.currentText().strip(),
            "note": self.note.text().strip(),
        }


class VariableDock(QDockWidget):
    variablesChanged = Signal()              # 内存模型已改，请主窗口落盘 + 记撤销
    statusMessage = Signal(str, int)         # (text, ms)

    def __init__(self, parent=None) -> None:
        super().__init__("变量管理", parent)
        self.setObjectName("coreQgVariables")
        self.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea
                             | Qt.BottomDockWidgetArea)
        self.store = VariableStore()
        self._row_refs: list[tuple[str, int]] = []
        self._ref_counts: Counter = Counter()
        self._updating = False

        root = QWidget(self)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        layout.addLayout(self._build_toolbar(root))

        splitter = QSplitter(Qt.Horizontal, root)
        self.tree = QTreeWidget(splitter)
        self.tree.setObjectName("varGroupTree")
        self.tree.setColumnCount(1)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.currentItemChanged.connect(self._on_tree_selection)
        self.tree.customContextMenuRequested.connect(self._on_tree_menu)
        splitter.addWidget(self.tree)

        self.table = QTableWidget(splitter)
        self.table.setObjectName("varTable")
        self.table.setColumnCount(len(COLUMNS))
        self.table.setHorizontalHeaderLabels([FIELD_LABELS[k] for k in COLUMNS])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.Interactive)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.cellChanged.connect(self._on_cell_changed)
        self.table.customContextMenuRequested.connect(self._on_table_menu)
        self._install_delegates()
        splitter.addWidget(self.table)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes((240, 900))
        layout.addWidget(splitter, 1)

        self.hint = QLabel("", root)
        layout.addWidget(self.hint)
        self.setWidget(root)
        self.setStyleSheet(_VARIABLE_QSS)
        self.setMinimumHeight(220)
        self._refill()

    # ------------------------------------------------------------------
    # 构造
    # ------------------------------------------------------------------
    def _build_toolbar(self, root: QWidget) -> QHBoxLayout:
        bar = QToolBar(root)
        bar.setMovable(False)
        entries = (
            ("＋变量组", self.add_group, "新建一个变量组"),
            ("＋变量", self.add_variable, "在当前变量组新增一个变量"),
            ("删除", self.delete_selected, "删除选中变量；未选表行时删除当前变量组"),
            ("批量设置…", self.batch_setup, "给选中变量批量设置连接 / 采集参数"),
            ("导入 CSV…", self.import_csv, "从 CSV 导入变量（同名跳过）"),
            ("导入 JSON…", self.import_json,
             "从 OPC UA 节点结构 JSON 导入变量（同名跳过，类型/地址/读写自动映射）"),
            ("导出 CSV…", self.export_csv, "把全部变量导出为 CSV"),
        )
        for label, slot, tip in entries:
            action = bar.addAction(label, slot)
            action.setToolTip(tip)
        row = QHBoxLayout()
        row.addWidget(bar, 1)
        self.filter_edit = QLineEdit(root)
        self.filter_edit.setPlaceholderText("筛选名称 / 地址 / 类型…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._refill)
        row.addWidget(self.filter_edit, 1)
        return row

    def _install_delegates(self) -> None:
        def column(key: str) -> int:
            return COLUMNS.index(key)

        self.table.setItemDelegateForColumn(
            column("connection"), _ChoiceDelegate(self.store.connections))
        for key, choices in (("type", TYPE_CHOICES), ("poll_ms", POLL_CHOICES),
                             ("poll_mode", POLL_MODES), ("log", LOG_CHOICES),
                             ("log_mode", LOG_MODES),
                             ("high_alarm", ("关", "开")),
                             ("low_alarm", ("关", "开")),
                             ("linear", ("关", "开")),
                             ("access", tuple(ACCESS_LABELS.values()))):
            self.table.setItemDelegateForColumn(
                column(key), _ChoiceDelegate(lambda c=tuple(choices): c))
        for key in INT_FIELDS:
            self.table.setItemDelegateForColumn(column(key), _NumberDelegate(True))
        for key in FLOAT_FIELDS:
            self.table.setItemDelegateForColumn(column(key), _NumberDelegate(False))
        tips = {
            "plc_min": "PLC 侧量程下限（线性转换启用时生效）",
            "plc_max": "PLC 侧量程上限（线性转换启用时生效）",
            "hmi_max": "HMI 侧量程上限（下限固定为 0）",
            "refs": "有几个图元把该变量名填进了「属性 → 变量 tag」",
            "address": "设备地址，例如 4x.0 / MW100 / GVL_HMI.speed",
        }
        for key, tip in tips.items():
            item = self.table.horizontalHeaderItem(column(key))
            if item is not None:
                item.setToolTip(tip)

    # ------------------------------------------------------------------
    # 外部入口（主窗口调用）
    # ------------------------------------------------------------------
    def set_variables(self, data: dict | None) -> None:
        """换页 / 撤销后灌入数据；不触发 ``variablesChanged``。"""
        self.store.load(data)
        self._refill()

    def variables_data(self) -> dict:
        return self.store.to_page()

    def variable_names(self) -> list[str]:
        return self.store.variable_names()

    def variable_types(self) -> dict[str, str]:
        return self.store.variable_types()

    def set_reference_counts(self, counts: Counter | dict) -> None:
        self._ref_counts = Counter(counts)
        self._update_ref_column()

    # ------------------------------------------------------------------
    # 树 / 表
    # ------------------------------------------------------------------
    def _refill(self) -> None:
        """按当前过滤条件重建表格，同时刷新分组树的数量标签。"""
        self._updating = True
        keyword = self.filter_edit.text().strip().casefold()
        try:
            rows: list[tuple[str, int, dict]] = []
            for group in self.store.groups:
                for index, var in enumerate(group["variables"]):
                    if keyword and not any(
                            keyword in str(var.get(key, "")).casefold()
                            for key in ("name", "address", "type")):
                        continue
                    rows.append((group["id"], index, var))

            self.table.setRowCount(len(rows))
            self._row_refs.clear()
            for row, (gid, index, var) in enumerate(rows):
                self._row_refs.append((gid, index))
                for col, key in enumerate(COLUMNS):
                    if key == "index":
                        text = str(row + 1)
                    elif key == "refs":
                        text = str(self._ref_counts.get(var["name"], 0))
                    else:
                        text = display_value(key, var.get(key, DEFAULT_VARIABLE.get(key)))
                    item = QTableWidgetItem(text)
                    if key in ("index", "refs"):
                        item.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
                    if key in INT_FIELDS | FLOAT_FIELDS:
                        item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    self.table.setItem(row, col, item)
            self._rebuild_tree()
            n_vars = sum(len(g["variables"]) for g in self.store.groups)
            n_shown = len(rows)
            self.hint.setText(
                f"变量组 {len(self.store.groups)}/{MAX_GROUPS} · "
                f"变量 {n_vars} · 当前显示 {n_shown}"
                + ("（已过滤）" if keyword else ""))
        finally:
            self._updating = False

    def _rebuild_tree(self) -> None:
        current = self._group_id()
        self.tree.blockSignals(True)
        try:
            self.tree.clear()
            root = QTreeWidgetItem([
                f"变量 ({len(self.store.groups)}/{MAX_GROUPS})"])
            root.setData(0, GROUP_ROLE, ALL_GROUP)
            all_node = QTreeWidgetItem(["显示所有变量"])
            all_node.setData(0, GROUP_ROLE, ALL_GROUP)
            root.addChild(all_node)
            for group in self.store.groups:
                node = QTreeWidgetItem(
                    [f"{group['name']} ({len(group['variables'])})"])
                node.setData(0, GROUP_ROLE, group["id"])
                root.addChild(node)
            self.tree.addTopLevelItem(root)
            root.setExpanded(True)
            target = root if current == ALL_GROUP else next(
                (n for n in self._children(root)
                 if n.data(0, GROUP_ROLE) == current), root)
            self.tree.setCurrentItem(target)
        finally:
            self.tree.blockSignals(False)

    @staticmethod
    def _children(node: QTreeWidgetItem) -> list[QTreeWidgetItem]:
        return [node.child(i) for i in range(node.childCount())]

    def _group_id(self) -> str:
        node = self.tree.currentItem()
        if node is None:
            return ALL_GROUP
        gid = node.data(0, GROUP_ROLE)
        return str(gid) if gid is not None else ALL_GROUP

    def _on_tree_selection(self, current, previous) -> None:
        if not self._updating:
            self._refill()

    def _update_ref_column(self) -> None:
        col = COLUMNS.index("refs")
        self._updating = True
        try:
            for row, (gid, index) in enumerate(self._row_refs):
                group = self.store.group(gid)
                if group is None or index >= len(group["variables"]):
                    continue
                item = self.table.item(row, col)
                if item is not None:
                    item.setText(str(
                        self._ref_counts.get(group["variables"][index]["name"], 0)))
        finally:
            self._updating = False

    def _on_cell_changed(self, row: int, col: int) -> None:
        if self._updating or row >= len(self._row_refs):
            return
        key = COLUMNS[col]
        if key in ("index", "refs"):
            return
        gid, index = self._row_refs[row]
        item = self.table.item(row, col)
        text = item.text() if item is not None else ""
        try:
            self.store.set_value(gid, index, key, text)
        except ValueError as exc:
            self._updating = True
            try:
                group = self.store.group(gid)
                if group is not None and index < len(group["variables"]):
                    item.setText(display_value(
                        key, group["variables"][index].get(key)))
            finally:
                self._updating = False
            QMessageBox.warning(self, "变量管理", str(exc))
            return
        # set_value 内部已经 parse；上面传 parse_value 对 bool 之外的键是幂等的
        self.variablesChanged.emit()
        if key == "name":
            self._rebuild_tree()
            self._update_ref_column()

    # ------------------------------------------------------------------
    # 编辑动作
    # ------------------------------------------------------------------
    def add_group(self) -> None:
        name, ok = QInputDialog.getText(
            self, "添加变量组", "变量组名称：",
            text=f"变量组_{len(self.store.groups) + 1}")
        if not ok:
            return
        try:
            self.store.add_group(name)
        except ValueError as exc:
            QMessageBox.warning(self, "添加变量组", str(exc))
            return
        self._refill()
        self.variablesChanged.emit()
        self.statusMessage.emit("已添加变量组", 2500)

    def add_variable(self) -> None:
        gid = self._group_id()
        if gid == ALL_GROUP:
            if not self.store.groups:
                gid = self.store.add_group()["id"]
            else:
                gid = self.store.groups[0]["id"]
        try:
            var = self.store.add_variable(gid)
        except ValueError as exc:
            QMessageBox.warning(self, "添加变量", str(exc))
            return
        self._refill()
        # 让树选中目标组并落到新行，连续添加时不会全挤到「显示所有变量」
        nodes = self._children(self.tree.topLevelItem(0))
        for node in nodes:
            if node.data(0, GROUP_ROLE) == gid:
                self.tree.setCurrentItem(node)
                break
        rows = [i for i, ref in enumerate(self._row_refs) if ref[0] == gid]
        if rows:
            self.table.selectRow(rows[-1])
            self.table.scrollToItem(self.table.item(rows[-1], 1))
        self.variablesChanged.emit()
        self.statusMessage.emit(f"已添加变量「{var['name']}」", 2500)

    def _selected_refs(self) -> list[tuple[str, int]]:
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()})
        return [self._row_refs[row] for row in rows
                if 0 <= row < len(self._row_refs)]

    def delete_selected(self) -> None:
        refs = self._selected_refs()
        if refs:
            by_group: dict[str, list[int]] = {}
            for gid, index in refs:
                by_group.setdefault(gid, []).append(index)
            for gid, indexes in by_group.items():
                self.store.remove_variables(gid, indexes)
            self._refill()
            self.variablesChanged.emit()
            self.statusMessage.emit(f"已删除 {len(refs)} 个变量", 2500)
            return
        gid = self._group_id()
        group = self.store.group(gid)
        if group is None:
            QMessageBox.information(self, "删除", "请先选中要删除的变量或变量组")
            return
        reply = QMessageBox.question(
            self, "删除变量组",
            f"确定删除变量组「{group['name']}」及其 {len(group['variables'])} 个变量吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if reply == QMessageBox.Yes and self.store.remove_group(gid):
            self._refill()
            self.variablesChanged.emit()

    def batch_setup(self) -> None:
        if not self._selected_refs():
            QMessageBox.information(self, "批量设置", "请先在变量表中选中若干行")
            return
        dialog = _BatchDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        by_group: dict[str, list[int]] = {}
        for gid, index in self._selected_refs():
            by_group.setdefault(gid, []).append(index)
        changed = 0
        for gid, indexes in by_group.items():
            changed += self.store.apply_batch(gid, indexes, dialog.values())
        self._refill()
        if changed:
            self.variablesChanged.emit()
        self.statusMessage.emit(f"已批量修改 {changed} 个变量", 2500)

    def import_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "导入变量 CSV", "", "CSV 文件 (*.csv)")
        if not path:
            return
        try:
            added, skipped = self.store.import_csv(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "导入变量", str(exc))
            return
        self._refill()
        if added:
            self.variablesChanged.emit()
        self.statusMessage.emit(
            f"已导入 {added} 个变量，跳过 {skipped} 行（同名或非法）", 4000)

    def import_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "导入变量 JSON", "", "JSON 文件 (*.json)")
        if not path:
            return
        try:
            added, skipped = self.store.import_json(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "导入 JSON", str(exc))
            return
        self._refill()
        if added:
            self.variablesChanged.emit()
        self.statusMessage.emit(
            f"已导入 {added} 个变量，跳过 {skipped} 个（同名或非法）", 4000)

    def export_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出变量 CSV", "variables.csv", "CSV 文件 (*.csv)")
        if not path:
            return
        try:
            rows = self.store.export_csv(path)
        except OSError as exc:
            QMessageBox.warning(self, "导出变量", str(exc))
            return
        self.statusMessage.emit(f"已导出 {rows} 个变量到 {path}", 4000)

    # ------------------------------------------------------------------
    # 右键菜单
    # ------------------------------------------------------------------
    def _on_tree_menu(self, pos) -> None:
        node = self.tree.itemAt(pos)
        menu = QMenu(self)
        add_group = menu.addAction("添加变量组")
        add_group.triggered.connect(self.add_group)
        if node is not None and node.data(0, GROUP_ROLE) not in (None, ALL_GROUP):
            add_var = menu.addAction("在此组添加变量")
            add_var.triggered.connect(self.add_variable)
            rename = menu.addAction("重命名变量组…")
            rename.triggered.connect(lambda: self._rename_group(
                str(node.data(0, GROUP_ROLE))))
            remove = menu.addAction("删除变量组")
            remove.triggered.connect(self.delete_selected)
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _on_table_menu(self, pos) -> None:
        menu = QMenu(self)
        for label, slot in (("添加变量", self.add_variable),
                            ("批量设置…", self.batch_setup),
                            ("删除所选变量", self.delete_selected)):
            menu.addAction(label).triggered.connect(slot)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _rename_group(self, gid: str) -> None:
        group = self.store.group(gid)
        if group is None:
            return
        name, ok = QInputDialog.getText(
            self, "重命名变量组", "变量组名称：", text=group["name"])
        if not ok:
            return
        try:
            self.store.rename_group(gid, name)
        except ValueError as exc:
            QMessageBox.warning(self, "重命名变量组", str(exc))
            return
        self._refill()
        self.variablesChanged.emit()
