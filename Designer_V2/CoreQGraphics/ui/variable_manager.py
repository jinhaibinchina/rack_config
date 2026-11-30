"""变量管理 Dock：单张树形表格（组态软件风格）。

对齐常见组态软件的「标签变量」表（见需求截图）：

* **整张表格**就是全部内容，没有左树：第一列「名称」自带树形展开——
  变量组行可展开看组内变量，数组变量行展开成 ``name[i]`` 元素，
  结构体变量行展开成成员（``members``，OPC UA 合成节点）；
* 其余列与宽表一致：连接 / 类型 / 长度 / 数组数量 / 地址 / 采集 / 告警
  / 线性转换 / 读写 / 引用 / 备注；变量行可就地编辑（下拉 / 数字委托）；
* 上方工具栏：新增组 / 新增变量 / 删除 / 批量设置 / 导入导出 / 名称过滤；
* 变量身份是**全路径**（``组路径.变量名``）：不同组允许同名变量，
  「引用」列按全路径统计绑定 tag（兼容旧页面的裸名 tag）。

本 Dock **自己只改内存里的** :class:`VariableStore`，每次改动发
``variablesChanged``；落盘、标脏、撤销由主窗口统一处理。数组元素行与
结构体成员行是**派生行**（只读，不进模型、不落盘），删除 / 批量设置只
作用真实变量行。

页码列 ``序号`` 与 ``引用`` 是派生列：``引用`` 由主窗口扫描图元 bindings
后回填，不在 page JSON 里存副本。
"""

from __future__ import annotations

from collections import Counter

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QDockWidget, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSpinBox,
    QStyledItemDelegate, QTreeWidget, QTreeWidgetItem, QToolBar, QVBoxLayout,
    QWidget,
)

from ..variable_model import (
    ACCESS_LABELS, COLUMNS, DEFAULT_VARIABLE, DIMS_FIELD, FIELD_LABELS,
    FLOAT_FIELDS, INT_FIELDS, LOG_CHOICES, LOG_MODES, MAX_ARRAY_ELEMENTS,
    MAX_GROUPS, POLL_CHOICES, POLL_MODES, TYPE_CHOICES, VariableStore,
    dims_count, display_value, element_address, element_tag, iter_indices,
    normalize_dims,
)

GROUP_ROLE = Qt.UserRole + 1    # 组行：组 id
REF_ROLE = Qt.UserRole + 2      # 真实变量行：(gid, index)；元素/成员行存父变量
PATH_ROLE = Qt.UserRole + 3     # 变量 / 元素 / 成员行的绑定全路径
KIND_ROLE = Qt.UserRole + 4     # "group" / "var" / "element" / "member"
ALL_GROUP = "__all__"

#: 视图表列：名称列排最前（树形展开列），其余保持 COLUMNS 顺序。
VIEW_COLUMNS: tuple = ("name",) + tuple(c for c in COLUMNS if c != "name")

_VARIABLE_QSS = """
QDockWidget { font-family: 'Microsoft YaHei', '微软雅黑'; font-size: 12px; }
QPushButton { padding: 3px 8px; border: 1px solid #cbd5e1; border-radius: 3px;
              background: #ffffff; color: #1f2937; }
QPushButton:hover { background: #eff6ff; border-color: #93c5fd; }
QTreeWidget { border: 1px solid #dbe2ea; background: #ffffff;
              alternate-background-color: #f8fafc;
              selection-background-color: #cfe2ff;
              selection-color: #1e3a5f; }
QHeaderView::section { background: #eef2f7; color: #334155; padding: 4px;
                       border: 1px solid #dbe2ea; font-weight: 600; }
QLineEdit { border: 1px solid #cbd5e1; border-radius: 3px; padding: 3px 5px; }
"""


class _ChoiceDelegate(QStyledItemDelegate):
    """下拉委托；选项由 callable 提供，连接列能跟随已有变量动态扩展。"""

    def __init__(self, choices, parent=None, editable: bool = False) -> None:
        super().__init__(parent)
        self._choices = choices
        self._editable = editable

    def createEditor(self, parent, option, index):
        editor = QComboBox(parent)
        editor.setEditable(self._editable)
        editor.addItems([str(x) for x in self._choices()])
        editor.activated.connect(lambda: self.commitData.emit(editor))
        editor.activated.connect(
            lambda: self.closeEditor.emit(editor, QStyledItemDelegate.EndEditRole))
        return editor

    def setEditorData(self, editor, index) -> None:
        text = str(index.data() or "")
        pos = editor.findText(text)
        if pos >= 0:
            editor.setCurrentIndex(pos)
        elif self._editable and text:
            # 自定义结构体类型（如「标签通讯.ST_AlarmShow」）不在候选里，
            # 必须回填编辑框，否则一编辑别的列就把它冲成第一项 Int16。
            editor.setEditText(text)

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
        form.addWidget(QLabel("只作用于表格里选中的变量行。"))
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
        self._ref_counts: Counter = Counter()
        self._updating = False

        root = QWidget(self)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        layout.addLayout(self._build_toolbar(root))

        # 单张树形表格：第一列名称即树形展开列
        self.table = QTreeWidget(root)
        self.table.setObjectName("varTable")
        self.table.setColumnCount(len(VIEW_COLUMNS))
        self.table.setHeaderLabels([FIELD_LABELS[k] for k in VIEW_COLUMNS])
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.table.setAlternatingRowColors(True)
        self.table.setUniformRowHeights(True)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        header = self.table.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Interactive)
        self.table.setColumnWidth(0, 240)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.customContextMenuRequested.connect(self._on_table_menu)
        self._install_delegates()
        layout.addWidget(self.table, 1)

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
            ("＋变量", self.add_variable, "在选中的变量组（或变量所在组）新增"),
            ("删除", self.delete_selected, "删除选中变量；只选了组行时删除该变量组"),
            ("批量设置…", self.batch_setup, "给选中变量批量设置连接 / 采集参数"),
            ("导入 CSV…", self.import_csv, "从 CSV 导入变量（组列支持 A.B 嵌套路径，同路径跳过）"),
            ("导入 JSON…", self.import_json,
             "从 OPC UA 节点结构 JSON 导入变量（同路径跳过，类型/地址/读写自动映射，树层级保留）"),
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

    def _custom_types(self) -> tuple[str, ...]:
        """表里已有的自定义类型名（UDT / 枚举），补进类型下拉候选。"""
        found: set[str] = set()

        def walk(entry: dict) -> None:
            text = str(entry.get("type") or "").strip()
            if text and text not in TYPE_CHOICES:
                found.add(text)
            for sub in entry.get("members") or []:
                walk(sub)

        for group in self.store.iter_groups():
            for var in group["variables"]:
                walk(var)
        return tuple(sorted(found))

    def _install_delegates(self) -> None:
        def column(key: str) -> int:
            return VIEW_COLUMNS.index(key)

        self.table.setItemDelegateForColumn(
            column("connection"), _ChoiceDelegate(self.store.connections))
        # 类型列可手填：下拉候选是内置类型 + 当前表里已有的自定义结构体类型。
        self.table.setItemDelegateForColumn(
            column("type"), _ChoiceDelegate(
                lambda: tuple(TYPE_CHOICES) + self._custom_types(), editable=True))
        for key, choices in (("poll_ms", POLL_CHOICES),
                             ("poll_mode", POLL_MODES), ("log", LOG_CHOICES),
                             ("log_mode", LOG_MODES),
                             ("high_alarm", ("关", "开")),
                             ("low_alarm", ("关", "开")),
                             ("linear", ("关", "开")),
                             ("access", tuple(ACCESS_LABELS.values()))):
            self.table.setItemDelegateForColumn(
                column(key), _ChoiceDelegate(lambda c=tuple(choices): c))
        for key in INT_FIELDS:
            if key in VIEW_COLUMNS:
                self.table.setItemDelegateForColumn(
                    column(key), _NumberDelegate(True))
        for key in FLOAT_FIELDS:
            if key in VIEW_COLUMNS:
                self.table.setItemDelegateForColumn(
                    column(key), _NumberDelegate(False))
        tips = {
            "name": "变量名；绑定全路径 = 组路径.变量名（元素为 path[i] 或多维 path[i,j]，成员为 path.member）",
            "type": "类型：内置类型可下拉；OPC UA 自定义结构体（如 标签通讯.ST_AlarmShow）可手填或随 JSON 导入保留",
            DIMS_FIELD: "数组计数：成对上下界，如 [0,19,0,9] 表示两维 0..19 × 0..9（共 200 元素）；留空为标量",
            "length": "长度：单元素字节数 × 元素总数；改数组计数 / 类型会自动重算",
            "plc_min": "PLC 侧量程下限（线性转换启用时生效）",
            "plc_max": "PLC 侧量程上限（线性转换启用时生效）",
            "hmi_max": "HMI 侧量程上限（下限固定为 0）",
            "refs": "有几个图元把该路径填进了「属性 → 变量 tag」",
            "address": "设备地址，例如 4x.0 / MW100 / ns=2;s=GVL_HMI.speed",
        }
        header = self.table.headerItem()
        if header is not None:
            for key, tip in tips.items():
                header.setToolTip(column(key), tip)

    @staticmethod
    def _col(key: str) -> int:
        return VIEW_COLUMNS.index(key)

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
    # 行构建：组 / 变量 / 数组元素 / 结构体成员
    # ------------------------------------------------------------------
    def _refill(self) -> None:
        """按当前过滤条件重建整张树形表格。"""
        self._updating = True
        keyword = self.filter_edit.text().strip().casefold()
        try:
            self.table.clear()
            for group in self.store.groups:
                node = self._build_group_row(group, keyword)
                if node is not None:
                    self.table.addTopLevelItem(node)
                    node.setExpanded(True)
            if keyword:   # 过滤时展开全部，命中项一眼可见
                for item in self._walk_items():
                    item.setExpanded(True)
            # 序号：按可见顺序给真实变量行编号
            seq = 0
            for item in self._walk_items():
                if item.data(0, KIND_ROLE) == "var":
                    seq += 1
                    item.setText(self._col("index"), str(seq))
            n_groups = sum(1 for _ in self.store.iter_groups())
            n_vars = sum(1 for _ in self.store.iter_variables())
            self.hint.setText(
                f"变量组 {n_groups}/{MAX_GROUPS} · 变量 {n_vars}"
                + ("（已过滤）" if keyword else ""))
        finally:
            self._updating = False

    def _build_group_row(self, group: dict,
                         keyword: str) -> QTreeWidgetItem | None:
        node = QTreeWidgetItem([""] * len(VIEW_COLUMNS))
        node.setText(0, group["name"])
        node.setData(0, KIND_ROLE, "group")
        node.setData(0, GROUP_ROLE, group["id"])
        node.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
        node.setToolTip(0, f"变量组「{self.store.group_path(group)}」："
                           "双击名称可重命名，右键可删组")
        kept = False
        for index, var in enumerate(group["variables"]):
            if keyword and not self._var_matches(group, var, keyword):
                continue
            node.addChild(self._build_var_row(group, index, var))
            kept = True
        for sub in group.get("groups") or []:
            sub_node = self._build_group_row(sub, keyword)
            if sub_node is not None:
                node.addChild(sub_node)
                kept = True
        if keyword and not kept \
                and keyword not in str(group["name"]).casefold():
            return None
        return node

    def _var_matches(self, group: dict, var: dict, keyword: str) -> bool:
        path = self.store.path_of(group, var)
        haystack = (str(var.get("name", "")), str(var.get("address", "")),
                    str(var.get("type", "")), path)
        return any(keyword in text.casefold() for text in haystack)

    def _build_var_row(self, group: dict, index: int,
                       var: dict) -> QTreeWidgetItem:
        path = self.store.path_of(group, var)
        row = QTreeWidgetItem([""] * len(VIEW_COLUMNS))
        row.setData(0, KIND_ROLE, "var")
        row.setData(0, REF_ROLE, (group["id"], index))
        row.setData(0, PATH_ROLE, path)
        row.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
        row.setToolTip(0, f"绑定全路径：{path}")
        for key in VIEW_COLUMNS:
            if key == "name":
                text = var["name"]
            elif key in ("index", "refs"):
                text = str(self._ref_counts.get(path, 0)) if key == "refs" else ""
            else:
                text = display_value(key, var.get(key, DEFAULT_VARIABLE.get(key)))
            row.setText(self._col(key), text)
        display = dict(var)
        display["_path"] = path
        display["_ref"] = (group["id"], index)
        dims = normalize_dims(var.get(DIMS_FIELD))
        count = dims_count(dims)
        members = var.get("members") or []
        if count > 1 and count <= MAX_ARRAY_ELEMENTS:
            address = str(var.get("address") or "")
            for indices in iter_indices(dims):
                element_row = self._build_element_row(display, indices, address)
                # 结构体数组：每个元素都是同构 UDT，成员挂在元素行下面，
                # 绑定路径是 path[i].member（与参考图一致）。
                if members:
                    sub = dict(display)
                    sub["_path"] = str(element_row.data(0, PATH_ROLE) or "")
                    sub["name"] = element_row.text(0)
                    for member in members:
                        element_row.addChild(self._build_member_row(sub, member))
                row.addChild(element_row)
        elif count > MAX_ARRAY_ELEMENTS:
            note = QTreeWidgetItem([""] * len(VIEW_COLUMNS))
            note.setText(0, f"…共 {count} 个元素，超过 {MAX_ARRAY_ELEMENTS}，未展开")
            note.setFlags(Qt.ItemIsEnabled)
            row.addChild(note)
        else:
            for member in members:
                row.addChild(self._build_member_row(display, member))
        return row

    def _build_element_row(self, display: dict, indices,
                           address: str) -> QTreeWidgetItem:
        """数组元素派生行：只读，不进模型、不落盘；下标多维用逗号连接。"""
        var_name = str(display.get("name") or "")
        path = str(display.get("_path") or "")
        tag = element_tag(path, indices)
        row = QTreeWidgetItem([""] * len(VIEW_COLUMNS))
        row.setText(0, element_tag(var_name, indices))
        row.setData(0, KIND_ROLE, "element")
        row.setData(0, REF_ROLE, display.get("_ref"))
        row.setData(0, PATH_ROLE, tag)
        row.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        row.setText(self._col("type"), str(display.get("type") or ""))
        row.setText(self._col(DIMS_FIELD), "")
        # 父变量 length 是整数组（单元素 × 元素数），元素行显示单元素长度。
        length = display.get("length")
        count = dims_count(normalize_dims(display.get(DIMS_FIELD)))
        if count > 1 and isinstance(length, int):
            length = max(1, length // count)
        row.setText(self._col("length"), display_value("length", length))
        row.setText(self._col("address"), element_address(address, indices))
        for key in ("connection", "poll_ms", "poll_mode", "note"):
            row.setText(self._col(key), str(display.get(key) or ""))
        row.setToolTip(0, f"数组元素：绑定路径 {tag}")
        return row

    def _build_member_row(self, display: dict, member: dict,
                          prefix: str = "") -> QTreeWidgetItem:
        """结构体成员派生行：只读，绑定路径 path.member（递归嵌套）。"""
        base_path = str(display.get("_path") or "")
        address = str(display.get("address") or "")
        member_path = f"{prefix}.{member['name']}" if prefix \
            else f"{base_path}.{member['name']}"
        member_addr = f"{address}.{member['name']}" if address else member_path
        row = QTreeWidgetItem([""] * len(VIEW_COLUMNS))
        row.setText(0, member["name"])
        row.setData(0, KIND_ROLE, "member")
        row.setData(0, REF_ROLE, display.get("_ref"))
        row.setData(0, PATH_ROLE, member_path)
        row.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        row.setText(self._col("type"), str(member.get("type") or ""))
        row.setText(self._col("length"),
                    display_value("length", member.get("length")))
        row.setText(self._col("address"), member_addr)
        row.setText(self._col("note"), str(member.get("note") or ""))
        for key in ("connection", "poll_ms", "poll_mode"):
            row.setText(self._col(key), str(display.get(key) or ""))
        row.setToolTip(0, f"结构体成员（无独立 NodeId，订阅 / 写走父变量）："
                          f"{member_path}")
        sub_display = dict(display)
        sub_display["address"] = member_addr
        mem_dims = normalize_dims(member.get(DIMS_FIELD))
        if dims_count(mem_dims) > 1 and dims_count(mem_dims) <= MAX_ARRAY_ELEMENTS:
            sub_display["_path"] = member_path
            sub_display["name"] = member["name"]
            for indices in iter_indices(mem_dims):
                row.addChild(self._build_element_row(
                    sub_display, indices, member_addr))
        for sub in member.get("members") or []:
            row.addChild(self._build_member_row(sub_display, sub, member_path))
        return row

    def _walk_items(self) -> list:
        out: list = []

        def walk(item) -> None:
            out.append(item)
            for i in range(item.childCount()):
                walk(item.child(i))

        for i in range(self.table.topLevelItemCount()):
            walk(self.table.topLevelItem(i))
        return out

    def _update_ref_column(self) -> None:
        if not hasattr(self, "table"):
            return
        self._updating = True
        try:
            for item in self._walk_items():
                path = item.data(0, PATH_ROLE)
                if path:
                    item.setText(self._col("refs"),
                                 str(self._ref_counts.get(path, 0)))
        finally:
            self._updating = False

    # ------------------------------------------------------------------
    # 编辑
    # ------------------------------------------------------------------
    def _on_item_changed(self, item, column: int) -> None:
        if self._updating:
            return
        kind = item.data(0, KIND_ROLE)
        key = VIEW_COLUMNS[column]
        if kind == "group":
            if key != "name":
                self._revert_cell(item, column)
                return
            gid = str(item.data(0, GROUP_ROLE))
            try:
                new_name = self.store.rename_group(gid, item.text(column).strip())
            except ValueError as exc:
                self._revert_cell(item, column)
                QMessageBox.warning(self, "重命名变量组", str(exc))
                return
            item.setText(column, new_name)
            self._refill()          # 组路径变了，变量全路径 / 引用列都要刷新
            self.variablesChanged.emit()
            return
        if kind != "var":
            self._revert_cell(item, column)   # 派生行只读，保险起见回滚
            return
        if key in ("index", "refs"):
            self._revert_cell(item, column)
            return
        gid, index = item.data(0, REF_ROLE)
        text = item.text(column)
        try:
            self.store.set_value(gid, int(index), key, text)
        except ValueError as exc:
            self._revert_cell(item, column)
            QMessageBox.warning(self, "变量管理", str(exc))
            return
        self.variablesChanged.emit()
        if key == "name":
            self._refill()          # 变量路径变了，树标签 / 引用列要刷新

    def _revert_cell(self, item, column: int) -> None:
        key = VIEW_COLUMNS[column]
        kind = item.data(0, KIND_ROLE)
        self._updating = True
        try:
            if kind == "var":
                gid, index = item.data(0, REF_ROLE)
                group = self.store.group(gid)
                if group is not None and 0 <= int(index) < len(group["variables"]):
                    var = group["variables"][int(index)]
                    if key == "name":
                        item.setText(column, var["name"])
                    elif key == "refs":
                        item.setText(column, str(self._ref_counts.get(
                            self.store.path_of(group, var), 0)))
                    else:
                        item.setText(column, display_value(
                            key, var.get(key, DEFAULT_VARIABLE.get(key))))
            elif kind == "group" and key == "name":
                group = self.store.group(str(item.data(0, GROUP_ROLE)))
                if group is not None:
                    item.setText(column, group["name"])
        finally:
            self._updating = False

    # ------------------------------------------------------------------
    # 选择 / 目标组
    # ------------------------------------------------------------------
    def _selected_items(self) -> list:
        seen: set = set()
        out: list = []
        for item in self.table.selectedItems():
            marker = id(item)
            if marker in seen:
                continue
            seen.add(marker)
            out.append(item)
        return out

    def _selected_refs(self) -> list[tuple[str, int]]:
        refs: list[tuple[str, int]] = []
        for item in self._selected_items():
            if item.data(0, KIND_ROLE) != "var":
                continue
            ref = item.data(0, REF_ROLE)
            if ref and ref not in refs:
                refs.append(ref)
        return refs

    def _target_group_id(self, preferred: str = "") -> str:
        """新增变量落点：显式组 > 选中的组行 > 选中变量所在组 > 第一组。"""
        if preferred:
            return preferred
        for item in self._selected_items():
            kind = item.data(0, KIND_ROLE)
            if kind == "group":
                return str(item.data(0, GROUP_ROLE))
            if kind in ("var", "element", "member"):
                ref = item.data(0, REF_ROLE)
                if ref:
                    return str(ref[0])
        return ALL_GROUP

    def _group_id(self) -> str:
        return self._target_group_id()

    # ------------------------------------------------------------------
    # 编辑动作
    # ------------------------------------------------------------------
    def add_group(self) -> None:
        name, ok = QInputDialog.getText(
            self, "添加变量组", "变量组名称：",
            text=f"变量组_{sum(1 for _ in self.store.iter_groups()) + 1}")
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

    def add_variable(self, preferred_group: str = "") -> None:
        gid = self._target_group_id(preferred_group)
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
        index = len(self.store.group(gid)["variables"]) - 1
        self._refill()
        # 选中新建的变量行，连续添加时始终落在目标组
        for item in self._walk_items():
            if item.data(0, KIND_ROLE) == "var" \
                    and item.data(0, REF_ROLE) == (gid, index):
                self.table.setCurrentItem(item)
                self.table.scrollToItem(item)
                break
        self.variablesChanged.emit()
        self.statusMessage.emit(f"已添加变量「{var['name']}」", 2500)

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
        # 只选了组行：删组
        gid = ""
        for item in self._selected_items():
            if item.data(0, KIND_ROLE) == "group":
                gid = str(item.data(0, GROUP_ROLE))
                break
        group = self.store.group(gid) if gid else None
        if group is None:
            QMessageBox.information(self, "删除", "请先选中要删除的变量或变量组")
            return
        reply = QMessageBox.question(
            self, "删除变量组",
            f"确定删除变量组「{self.store.group_path(group)}」及其 "
            f"{len(group['variables'])} 个变量吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if reply == QMessageBox.Yes and self.store.remove_group(gid):
            self._refill()
            self.variablesChanged.emit()

    def batch_setup(self) -> None:
        if not self._selected_refs():
            QMessageBox.information(self, "批量设置", "请先选中若干变量行")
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
            f"已导入 {added} 个变量，跳过 {skipped} 行（同路径或非法）", 4000)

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
            f"已导入 {added} 个变量，跳过 {skipped} 个（同路径或非法）", 4000)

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
    def _on_table_menu(self, pos) -> None:
        item = self.table.itemAt(pos)
        menu = QMenu(self)
        menu.addAction("添加变量组").triggered.connect(self.add_group)
        add_var = menu.addAction("添加变量")
        add_var.triggered.connect(self.add_variable)
        if item is not None and item.data(0, KIND_ROLE) == "group":
            gid = str(item.data(0, GROUP_ROLE))
            in_group = menu.addAction("在此组添加变量")
            in_group.triggered.connect(
                lambda _checked=False, g=gid: self.add_variable(g))
            rename = menu.addAction("重命名变量组…")
            rename.triggered.connect(lambda _checked=False, g=gid:
                                     self._rename_group(g))
        menu.addSeparator()
        menu.addAction("批量设置…").triggered.connect(self.batch_setup)
        menu.addAction("删除所选").triggered.connect(self.delete_selected)
        menu.exec(self.table.viewport().mapToGlobal(pos))
