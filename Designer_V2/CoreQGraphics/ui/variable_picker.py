"""绑定变量选择器：变量组树 + 数组元素明细，参考组态软件的「标签变量」弹窗。

布局对齐常见组态软件（见需求截图）：

* 左侧：变量组树（支持嵌套组），数组变量显示成 ``aQueue[0..3]`` 形式，
  结构体变量带成员子节点（可递归嵌套）；
* 右侧：选中变量的明细——标量一行，数组变量逐行列出 ``name[i]`` 元素，
  双击元素行（或选中后点确定）把 ``path[i]`` 作为绑定 tag 返回；
* 上方：搜索框按名称 / 路径过滤；类型过滤由 ``allowed_types`` 控制（与
  绑定页下拉同一套 COMPATIBLE_TYPES 语义，不兼容的变量不列出）。

**tag 是全路径**：``组路径.变量名``，数组元素 ``path[i]`` / 多维
``path[i,j]``，结构体成员 ``path.member``（嵌套成员 ``path.a.b``）——填进
绑定的就是完整路径。

数据来自 :meth:`VariableStore.tree_snapshot` 的纯 dict 快照，对话框
只读它、不持有 store 引用，关掉就扔。
"""

from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QSplitter, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

GROUP_ROLE = Qt.UserRole + 1     # 组 dict（快照内）
VAR_ROLE = Qt.UserRole + 2       # {"var": 变量 dict, "path": 全路径}
TAG_ROLE = Qt.UserRole + 3       # 明细行存好的完整 tag（含多维下标）

try:  # 复用模型口径；脚本直跑时退回同语义的本地实现
    from ..variable_model import (
        DIMS_FIELD, MAX_ARRAY_ELEMENTS, dims_count, element_tag,
        iter_indices, normalize_dims,
    )
except ImportError:  # pragma: no cover
    DIMS_FIELD = "array_dims"
    MAX_ARRAY_ELEMENTS = 10000

    def normalize_dims(raw):
        return raw or []

    def dims_count(dims):
        n = 1
        for lo, hi in dims or []:
            n *= int(hi) - int(lo) + 1
        return max(1, n)

    def iter_indices(dims):
        import itertools
        return itertools.product(
            *(range(int(lo), int(hi) + 1) for lo, hi in dims or [])) \
            if dims else iter(((),))

    def element_tag(path, indices):
        return f"{path}[{','.join(str(i) for i in indices)}]"


def _dims_of(var: dict) -> list:
    """快照里的维度（老快照只有 array_count，按 1D 0 基退化为兼容路径）。"""
    dims = normalize_dims(var.get(DIMS_FIELD))
    if dims:
        return dims
    legacy = max(1, int(var.get("array_count") or 1))
    return [[0, legacy - 1]] if legacy > 1 else []


_MEMBER_ADDRESS_INDEX = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def _member_path(var_path: str, member: dict, *, indexed: bool) -> str:
    """拼成员 tag；数组结构体的成员要带地址里的下标（如 ``[1]``）。

    CODESYS 浏览结果里结构体数组的成员节点地址是
    ``...asManualServo[1].acknowErr``；父节点本身是 Object，没有独立元素节点。
    只拼 ``base.member`` 会漏掉下标，写 / 订阅都落不到真实节点。
    嵌套成员沿用父路径已有的下标，不再重复追加。
    """
    name = str(member.get("name") or "")
    if not indexed:
        return f"{var_path}.{name}" if var_path else name
    # tree_snapshot 的成员字典不带 address（只留 name/type/array_* /note），
    # 老导出的 note 是 CODESYS 浏览路径，里面就有 ``asManualServo[1]``。
    source = f"{member.get('address') or ''}\n{member.get('note') or ''}"
    match = _MEMBER_ADDRESS_INDEX.search(source)
    if not match:
        return f"{var_path}.{name}" if var_path else name
    indices = ",".join(part.strip() for part in match.group(1).split(","))
    return f"{var_path}[{indices}].{name}"


class VariablePickerDialog(QDialog):
    """模态选择变量，确定后 :meth:`selected_tag` 返回选中的全路径 tag。"""

    def __init__(self, tree: dict | None = None,
                 allowed_types: frozenset | set | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("选择变量")
        self.resize(680, 440)
        self._snapshot = tree or {"name": "变量", "groups": [], "variables": []}
        self._allowed = frozenset(allowed_types) if allowed_types else None
        self._tag = ""

        layout = QVBoxLayout(self)
        self.search = QLineEdit(self)
        self.search.setObjectName("pickerSearch")
        self.search.setPlaceholderText("搜索变量名 / 路径…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _t: self._rebuild_tree())
        layout.addWidget(self.search)

        splitter = QSplitter(Qt.Horizontal, self)
        self.tree = QTreeWidget(splitter)
        self.tree.setObjectName("pickerTree")
        self.tree.setHeaderHidden(True)
        self.tree.currentItemChanged.connect(
            lambda cur, _prev: self._on_tree_selection(cur))
        self.tree.itemDoubleClicked.connect(
            lambda item, _col: self._accept_item(item))
        splitter.addWidget(self.tree)

        right = QWidget(splitter)
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.detail_label = QLabel("选中变量的元素：", right)
        right_layout.addWidget(self.detail_label)
        self.detail = QTableWidget(right)
        self.detail.setObjectName("pickerDetail")
        self.detail.setColumnCount(3)
        self.detail.setHorizontalHeaderLabels(["名称", "数据类型", "注释"])
        self.detail.verticalHeader().setVisible(False)
        self.detail.setSelectionBehavior(QTableWidget.SelectRows)
        self.detail.setSelectionMode(QTableWidget.SingleSelection)
        self.detail.setEditTriggers(QTableWidget.NoEditTriggers)
        self.detail.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeToContents)
        self.detail.currentCellChanged.connect(
            lambda row, _c, _pr, _pc: self._on_detail_selection(row))
        self.detail.itemDoubleClicked.connect(lambda _i: self._accept_detail())
        right_layout.addWidget(self.detail)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes((320, 340))
        layout.addWidget(splitter, 1)

        row = QHBoxLayout()
        self.selection_label = QLabel("未选择变量", self)
        row.addWidget(self.selection_label, 1)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(False)
        self.buttons.button(QDialogButtonBox.Ok).setText("确定")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        row.addWidget(self.buttons)
        layout.addLayout(row)

        self._rebuild_tree()

    # ------------------------------------------------------------------
    # 结果
    # ------------------------------------------------------------------
    def selected_tag(self) -> str:
        return self._tag

    def _set_tag(self, tag: str) -> None:
        self._tag = tag
        self.selection_label.setText(f"绑定：{tag}" if tag else "未选择变量")
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(bool(tag))

    # ------------------------------------------------------------------
    # 树
    # ------------------------------------------------------------------
    def _type_ok(self, type_name: str) -> bool:
        return self._allowed is None or str(type_name or "") in self._allowed

    def _has_compatible_member(self, members, prefix: str,
                               keyword: str, ancestor_hit: bool,
                               *, indexed: bool = False) -> bool:
        """后代里是否存在类型兼容（且命中搜索）的成员。

        父变量类型不兼容时不能直接丢掉整棵子树：结构体变量的成员往往才是
        目标类型（如 asManualServo 是 Int16 数组，enable/jogPositive 是 Bool）。
        """
        for member in members or ():
            if not isinstance(member, dict):
                continue
            name = str(member.get("name") or "")
            path = _member_path(prefix, member, indexed=indexed)
            hit = (ancestor_hit or not keyword
                   or keyword in name.casefold() or keyword in path.casefold())
            if hit and self._type_ok(member.get("type")):
                return True
            if self._has_compatible_member(
                    member.get("members") or [], path, keyword, hit):
                return True
        return False

    def _group_node(self, group: dict, prefix: str,
                    keyword: str) -> QTreeWidgetItem | None:
        """递归建组节点；关键字过滤后无变量且无子组的组直接消失。"""
        path_prefix = f"{prefix}{group['name']}"
        node = QTreeWidgetItem([group["name"]])
        node.setData(0, GROUP_ROLE, group)
        node.setToolTip(0, f"变量组路径：{path_prefix}")
        kept_any = False
        for var in group.get("variables") or []:
            var_name = str(var.get("name") or "")
            var_path = f"{path_prefix}.{var['name']}"
            ancestor_hit = (not keyword or keyword in var_name.casefold()
                            or keyword in var_path.casefold())
            parent_ok = self._type_ok(var.get("type"))
            members_ok = self._has_compatible_member(
                var.get("members") or [], var_path, keyword, ancestor_hit,
                indexed=True)
            if not parent_ok and not members_ok:
                continue
            if keyword and not ancestor_hit and not members_ok:
                continue
            kept_any = True
            dims = _dims_of(var)
            count = dims_count(dims)
            text = var_name
            if count > 1:
                # [0..19,0..9] 这种写法与表格「数组计数」同口径
                text = f"{text}[{','.join(f'{lo}..{hi}' for lo, hi in dims)}]"
            item = QTreeWidgetItem([text])
            if parent_ok:
                # 父类型不兼容时只当展开节点，不能返回父 tag（如 Int16 数组）。
                item.setData(0, VAR_ROLE, {"var": var, "path": var_path})
                item.setToolTip(0, f"{var_path} : {var.get('type') or ''}")
            else:
                item.setToolTip(0, f"{var_path}：类型不兼容，请选择下方兼容成员")
            node.addChild(item)
            self._add_member_nodes(item, var, var_path, keyword, ancestor_hit,
                                   indexed=True)
        for sub in group.get("groups") or []:
            sub_node = self._group_node(sub, f"{path_prefix}.", keyword)
            if sub_node is not None:
                kept_any = True
                node.addChild(sub_node)
        if keyword and not kept_any \
                and keyword not in str(group.get("name") or "").casefold():
            return None
        return node

    def _add_member_nodes(self, parent_item: QTreeWidgetItem, var: dict,
                          var_path: str, keyword: str = "",
                          ancestor_hit: bool = True,
                          *, indexed: bool = False) -> None:
        """结构体成员挂成树子节点（递归），选中返回 path.member tag。

        父变量类型不兼容时也保留这里：只挑类型兼容的后代成员，搜索关键字
        命中父节点时其兼容成员全部显示。
        """
        for member in var.get("members") or []:
            if not isinstance(member, dict):
                continue
            name = str(member.get("name") or "")
            member_path = _member_path(var_path, member, indexed=indexed)
            hit = (ancestor_hit or not keyword
                   or keyword in name.casefold()
                   or keyword in member_path.casefold())
            member_ok = self._type_ok(member.get("type"))
            nested_ok = self._has_compatible_member(
                member.get("members") or [], member_path, keyword, hit)
            if not member_ok and not nested_ok:
                continue
            if keyword and not hit and not nested_ok:
                continue
            item = QTreeWidgetItem([name])
            if member_ok:
                item.setData(0, VAR_ROLE, {"var": member, "path": member_path})
                item.setToolTip(0, f"结构体成员：{member_path}")
            else:
                item.setToolTip(0, f"{member_path}：请选择下方兼容成员")
            parent_item.addChild(item)
            self._add_member_nodes(item, member, member_path, keyword, hit)

    def _rebuild_tree(self) -> None:
        keyword = self.search.text().strip().casefold()
        self.tree.blockSignals(True)
        try:
            self.tree.clear()
            root = QTreeWidgetItem([str(self._snapshot.get("name") or "变量")])
            for group in self._snapshot.get("groups") or []:
                node = self._group_node(group, "", keyword)
                if node is not None:
                    root.addChild(node)
            self.tree.addTopLevelItem(root)
            root.setExpanded(True)
        finally:
            self.tree.blockSignals(False)
        self._clear_detail()

    def _clear_detail(self) -> None:
        self.detail.setRowCount(0)
        self.detail_label.setText("选中变量的元素：")
        self._set_tag("")

    def _current_var(self):
        item = self.tree.currentItem()
        if item is None:
            return None
        return item.data(0, VAR_ROLE)

    def _on_tree_selection(self, item) -> None:
        payload = item.data(0, VAR_ROLE) if item is not None else None
        if payload is None:
            self._clear_detail()
            return
        var = payload["var"]
        path = payload["path"]
        dims = _dims_of(var)
        count = dims_count(dims)
        tags = ([element_tag(path, idx) for idx in iter_indices(dims)]
                if count > 1 and count <= MAX_ARRAY_ELEMENTS else [path])
        rows = [(tag if count > 1 else path,
                 str(var.get("type") or ""), str(var.get("note") or ""))
                for tag in tags]
        self.detail_label.setText(
            f"{path} 的元素（共 {count} 个）：" if count > 1
            else f"变量 {path}：")
        self.detail.blockSignals(True)
        try:
            self.detail.setRowCount(len(rows))
            for row, cells in enumerate(rows):
                for col, text in enumerate(cells):
                    cell = QTableWidgetItem(text)
                    if col == 0:
                        cell.setData(TAG_ROLE, cells[0])  # 完整 tag（含多维下标）
                    self.detail.setItem(row, col, cell)
        finally:
            self.detail.blockSignals(False)
        if count == 1:
            self.detail.selectRow(0)
            self._set_tag(path)
        else:
            self.detail.clearSelection()
            self._set_tag("")   # 数组必须显式选一个元素

    def _on_detail_selection(self, row: int) -> None:
        if row < 0:
            return
        cell = self.detail.item(row, 0)
        if cell is None:
            return
        tag = str(cell.data(TAG_ROLE) or cell.text() or "").strip()
        if tag:
            self._set_tag(tag)

    def _accept_item(self, item: QTreeWidgetItem) -> None:
        # 数组 / 结构体节点本身不是合法 tag（数组要显式选元素），标量可直接双击确定
        if item is not None and item.data(0, VAR_ROLE) is not None and self._tag:
            self.accept()

    def _accept_detail(self) -> None:
        if self._tag:
            self.accept()
