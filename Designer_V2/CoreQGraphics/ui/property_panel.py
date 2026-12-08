"""属性面板：复用 ``Designer/Core/property_widgets.py`` 的纯 Qt 控件层。

那个模块零业务耦合（只 import PySide6），导入它不会给本包带来旧图元依赖；
包初始化本来就会经 ``Designer/__init__.py`` 加载旧设计器，复用控件层还能
保证新旧属性面板外观一致。字段绑定这一层全部按 ``BaseItem`` 重写。

对齐旧 ``NavigationContentWidget`` 的交互：左侧分页树 + 右侧 QStackedWidget，
单选显示「常规 / 外观 / 布局」+ 类型特有页；空选中显示只读页面属性页。
多选显示「共同属性」+「选择概要」两页：前者把所有选中图元共有的属性摆成
可编辑字段，取值不一致的字段标 ＊ 并用三态复选框 / 占位下拉提示，一次编辑
写入全部选中图元；后者只给统计概要，不逐项罗列图元清单（具体图元交给画布 /
图层树）。两种模式的编辑信号都直写图元（无「应用」按钮），改完统一调
``scene.notify_edit()``，多选显式带 ids，一次编辑只产生一个撤销点。
"""

from __future__ import annotations

from PySide6.QtCore import QFileInfo, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QListWidget, QListWidgetItem, QPushButton, QSplitter, QStackedWidget,
    QTableWidget, QTableWidgetItem, QToolButton, QToolTip, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

# 纯控件层：与旧属性面板共用，零业务依赖
from Designer.Core.property_widgets import (
    PROPERTY_PANEL_QSS, ColorField, EmptyState, ObjectHeader, OpacityField,
    PropertyPage, SectionCard, make_check, make_double, make_int, make_line,
    make_textarea, make_value_label,
)

from ..g_scene import TYPE_LABELS
from ..g_style import (
    BRUSH_STYLE_KEYS, BRUSH_STYLE_LABELS, FONT_FAMILY_DEFAULT,
    TEXT_ALIGN_KEYS, TEXT_ALIGN_LABELS, available_font_families,
    brush_style_value, color_str, is_scalable_font_family,
    normalize_brush_style, normalize_font_family, normalize_text_align,
    parse_color,
)
from ..g_widgets import (
    SPIN_NOTATION_KEYS, SPIN_NOTATION_LABELS, WIDGET_DEFAULTS, WIDGET_VARIANTS,
    WIDGET_VARIANT_LABELS, normalize_variant, set_spin_format, widget_options,
    widget_spin_format, widget_variant,
)
from ..g_binding import (
    ACTION_KINDS, APPLY_KINDS, DEFAULT_ACTION, DEFAULT_APPEARANCE_RANGES,
    DEFAULT_SCALE,
    EVENT_FIELDS,
    MODE_KINDS, WRITABLE_FIELDS, bindables_for, compatible_types,
    normalize_ranges, normalize_scale,
)
from .variable_picker import VariablePickerDialog

PAGE_ROLE = Qt.UserRole

#: 外观变化区间表的列（前两项是数值端点，后两项是颜色列）。
_RANGE_HEADERS: tuple[str, ...] = ("下限", "上限", "前景色(描边)", "背景色(填充)")


def _brush_style_icon(key: str, size: int = 16) -> QIcon:
    """给「填充样式」下拉画一个 pattern 预览，贴近 Qt 属性编辑器的观感。

    每项一个白底小方块，用对应 ``Qt.BrushStyle`` 的绿色画刷填充；「无填充」
    自然显示为空心方块，实心 / 密集点 / 网格一眼可分。
    """
    pix = QPixmap(size, size)
    pix.fill(QColor("#ffffff"))
    painter = QPainter(pix)
    try:
        painter.setPen(QColor("#5a5a5a"))
        painter.setBrush(QBrush(QColor("#1f8a3c"), brush_style_value(key)))
        painter.drawRect(0, 0, size - 1, size - 1)
    finally:
        painter.end()
    return QIcon(pix)


class ComboOptionsEditor(QWidget):
    """combobox 选项的可视化编辑器：逐项增删改 + 上下排序。

    选项在 page JSON 里没有独立字段，仍存 ``widgetText``、按行拆分（唯一真值
    是 ``g_widgets.widget_options``）。这里只做「列表 ↔ 多行文本」的双向视图：
    每次编辑都把当前选项按行 join 写回 ``widgetText``，与运行态自绘 / 真实
    QComboBox 共用同一份解析口径，不新增字段、不碰几何。

    * 双击条目就地改文字；回车 / 失焦后触发 ``itemChanged`` 自动提交。
    * 「新增 / 删除 / 上移 / 下移」按钮维护顺序；空白行在写回时保留原样，
      由 ``widget_options`` 统一去空白（所见即运行态所得）。
    * 读回时若文本为空，按 ``widget_options`` 的缺省显示单项「选项 1」。
    """

    optionsChanged = Signal(str)

    def __init__(self, text: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("comboOptionsEditor")
        self._updating = False
        self._options = widget_options(text)   # 空文本 → ["选项 1"]

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        self.list = QListWidget(self)
        self.list.setObjectName("comboOptionsList")
        self.list.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.list.setFixedHeight(112)
        self.list.setToolTip("双击选项可直接改文字")
        self._fill_list()
        self.list.itemChanged.connect(self._on_item_changed)
        outer.addWidget(self.list)

        tools = QWidget(self)
        tools.setObjectName("comboOptionsTools")
        row = QHBoxLayout(tools)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.btn_add = QToolButton(tools)
        self.btn_add.setObjectName("comboOptionsAdd")
        self.btn_add.setText("＋ 新增")
        self.btn_del = QToolButton(tools)
        self.btn_del.setObjectName("comboOptionsDelete")
        self.btn_del.setText("－ 删除")
        self.btn_up = QToolButton(tools)
        self.btn_up.setObjectName("comboOptionsUp")
        self.btn_up.setText("↑ 上移")
        self.btn_down = QToolButton(tools)
        self.btn_down.setObjectName("comboOptionsDown")
        self.btn_down.setText("↓ 下移")
        for b in (self.btn_add, self.btn_del, self.btn_up, self.btn_down):
            b.setToolButtonStyle(Qt.ToolButtonTextOnly)
            row.addWidget(b)
        row.addStretch(1)
        self.btn_add.clicked.connect(self.add_option)
        self.btn_del.clicked.connect(self.delete_selected)
        self.btn_up.clicked.connect(lambda: self.move_selected(-1))
        self.btn_down.clicked.connect(lambda: self.move_selected(1))
        outer.addWidget(tools)

    # -- 列表 ↔ 文本 ---------------------------------------------------
    def _fill_list(self) -> None:
        self._updating = True
        try:
            self.list.clear()
            for option in self._options:
                item = QListWidgetItem(option)
                item.setFlags(item.flags() | Qt.ItemIsEditable)
                self.list.addItem(item)
            if self.list.count():
                self.list.setCurrentRow(0)
        finally:
            self._updating = False

    def _commit_list(self) -> None:
        """把列表当前内容写回真值文本并发信号（去重由 set_page_field 兜底）。"""
        self._options = [self.list.item(i).text() for i in range(self.list.count())]
        self.optionsChanged.emit("\n".join(self._options))

    def _on_item_changed(self, _item) -> None:
        if not self._updating:
            self._commit_list()

    # -- 编辑动作 ------------------------------------------------------
    def add_option(self) -> None:
        item = QListWidgetItem(f"选项 {self.list.count() + 1}")
        item.setFlags(item.flags() | Qt.ItemIsEditable)
        self.list.addItem(item)
        self.list.setCurrentItem(item)
        self._commit_list()
        # 新增即进入编辑态，用户可直接改文字
        self.list.editItem(item)

    def delete_selected(self) -> None:
        row = self.list.currentRow()
        if row < 0:
            return
        self.list.takeItem(row)
        self.list.setCurrentRow(min(row, self.list.count() - 1))
        self._commit_list()

    def move_selected(self, delta: int) -> None:
        row = self.list.currentRow()
        target = row + delta
        if row < 0 or target < 0 or target >= self.list.count():
            return
        self._updating = True
        try:
            item = self.list.takeItem(row)
            self.list.insertItem(target, item)
            self.list.setCurrentRow(target)
        finally:
            self._updating = False
        self._commit_list()

    def text(self) -> str:
        """当前选项按行 join（供外部读回，不触发信号）。"""
        return "\n".join(self.list.item(i).text()
                         for i in range(self.list.count()))


class PropertyPanel(QWidget):
    itemEdited = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("coreQgPropertyPanel")
        self.scene = None
        self._target = None
        self._updating = False
        self._geo_bindings: list[tuple[object, object]] = []
        # 位姿输入框 + 「未锁定时是否可用」的快照：勾选锁定后立刻置灰，
        # 解锁时按原状态还原（parented 的 X/Y、零宽高的 W/H 本来就是灰的）。
        self._pose_widgets: list[tuple[object, bool]] = []
        # 字号在「文本内容」页和「外观」页各有一个输入，跨页保持同步
        self._font_boxes: list = []
        # 字体族同理：文本的「文本内容」/「外观」两页各一个下拉，跨页同步
        self._family_boxes: list = []
        self._last_page: dict[str, str] = {}
        # 变量管理 Dock 灌进来的变量名 / 名→类型表。下拉按属性兼容类型
        # （COMPATIBLE_TYPES）过滤候选；下拉是可编辑的，手填自由 tag 仍可用，
        # 存量页面里的自由字符串 tag 也不会被过滤误伤。
        self._variable_names: list[str] = []
        self._variable_types: dict[str, str] = {}
        # 变量组层级快照（tree_snapshot）：给「…」变量选择器建树的纯数据，
        # 不传就没有树可选（外部直接调 set_variable_names 的场景）。
        self._variable_tree: dict | None = None
        # 最近一次灌入是否带类型信息；带才启用候选过滤（主窗口总会带，
        # 外部直接调 set_variable_names(names) 不传类型时不过滤）
        self._type_filter_active = False
        # 当前绑定页里存活的 (tag 下拉, 属性字段)；变量表改动时由
        # set_variable_names 原地刷新候选，不必重建整页。
        self._bind_tag_combos: list = []
        # 父对象下拉候选缓存：(id, 显示名)。选中时重建整块面板，候选要列出
        # 全部图元；图元上千时很贵，只在图元集合 / 名字变化时失效。
        self._parent_cached: list[tuple[int, str]] | None = None
        self._bound: list[tuple] = []
        # 单选分页按需构建：选中时只建当前可见页，其余切到时才建。
        self._pending_pages: dict[str, tuple[str, object]] = {}
        self._built_pages: set[str] = set()
        # 值域表回填 / 增删行时的重入守卫
        self._updating_ranges = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)
        self.header = ObjectHeader(self)
        outer.addWidget(self.header)

        splitter = QSplitter(Qt.Horizontal, self)
        self.nav = QTreeWidget(splitter)
        self.nav.setObjectName("propNavTree")
        self.nav.setHeaderHidden(True)
        self.nav.setColumnCount(1)
        self.nav.setIndentation(8)
        self.nav.setRootIsDecorated(False)
        self.nav.setUniformRowHeights(True)
        self.nav.setFixedWidth(120)
        self.nav.currentItemChanged.connect(self._on_nav_changed)
        self.stack = QStackedWidget(splitter)
        splitter.addWidget(self.nav)
        splitter.addWidget(self.stack)
        splitter.setStretchFactor(1, 1)
        outer.addWidget(splitter, 1)
        self.setStyleSheet(PROPERTY_PANEL_QSS)
        self.show_empty("未选择图元", "在画布或图层树里选择一个图元即可编辑属性")

    # ------------------------------------------------------------------
    # 外部入口
    # ------------------------------------------------------------------
    def set_scene(self, scene) -> None:
        # 换场景先解绑旧信号，避免旧场景回调串到新场景。
        for sig, slot in self._bound:
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._bound = []
        self._parent_cached = None
        self.scene = scene
        if scene is not None:
            pairs = [
                (scene.geometryChanged, self.refresh_geometry),
                # 父对象下拉显示 get_name()：改名走 itemChanged，增删 / 层级
                # 走 structureChanged；contentChanged 兜底（单击选中不发它）。
                (scene.itemChanged, self._invalidate_parent_options),
                (scene.structureChanged, self._invalidate_parent_options),
                (scene.contentChanged, self._invalidate_parent_options),
            ]
            for sig, slot in pairs:
                sig.connect(slot)
                self._bound.append((sig, slot))
        self.update_for_selected(None)

    def _invalidate_parent_options(self, *_args) -> None:
        self._parent_cached = None

    def _parent_options(self) -> list[tuple[int, str]]:
        """父对象下拉候选（id, 显示名），按 all_items() 顺序缓存。"""
        if self._parent_cached is None:
            scene = self.scene
            items = scene.all_items() if scene is not None and hasattr(
                scene, "all_items") else ()
            self._parent_cached = [
                (int(it.item_id), f"{it.get_name()}  #{it.item_id}")
                for it in items
            ]
        return self._parent_cached

    def set_variable_names(self, names, types=None, tree: dict | None = None) -> None:
        """更新「属性 → 变量 tag」下拉的候选（名 + 类型 + 组树），原地刷新。

        刷新时保留每个下拉当前文本：正在输入的 tag、以及不在变量表里的
        存量自由字符串 tag 都不会丢。``types`` 是 {变量名: 数据类型}，
        供各属性按兼容类型过滤候选（手填路径不拦）。``tree`` 是
        ``VariableStore.tree_snapshot()`` 的层级快照，给变量选择器用。
        """
        self._variable_names = sorted({str(n) for n in (names or ()) if str(n)})
        self._type_filter_active = types is not None
        if types is not None:
            self._variable_types = {str(k): str(v) for k, v in types.items()}
        if tree is not None:
            self._variable_tree = tree
        for combo, field in self._bind_tag_combos:
            self._fill_tag_combo(combo, combo.currentText().strip(), field)

    def update_for_selected(self, target) -> None:
        namespace = ("scene" if target is None else
                     "multi" if isinstance(target, (list, tuple)) else "element")
        self._target = target
        self._clear()
        self._geo_bindings.clear()
        self._pose_widgets.clear()
        self._font_boxes.clear()
        self._family_boxes.clear()
        self._bind_tag_combos.clear()
        self._pending_pages.clear()
        self._built_pages.clear()
        if isinstance(target, (list, tuple)):
            self._build_multi(target)
            self.header.set_object("多", f"{len(target)} 个图元", "多选 · 可批量编辑共有属性")
        elif target is None:
            self._build_scene()
            n = len(self.scene.all_items()) if self.scene is not None else 0
            self.header.set_object("页", "页面属性", f"{n} 个图元 · 未选中")
        else:
            self._build_item(target)
            self.header.set_object(
                TYPE_LABELS.get(target.TYPE, target.TYPE)[:1],
                target.get_name(),
                f"{TYPE_LABELS.get(target.TYPE, target.TYPE)} · ID {target.item_id}",
            )
        self._select_page(self._last_page.get(namespace, ""))

    def _select_page(self, key: str) -> None:
        if not self.stack.count():
            return
        if not key:
            key = self.stack.widget(0).objectName()
        self._ensure_page(key)
        # 记住这次选中的页：面板重建（改绑定 / 换选中）后回到同一页，
        # 自动化直接调本方法切页也能被记住。
        namespace = ("scene" if self._target is None else
                     "multi" if isinstance(self._target, (list, tuple))
                     else "element")
        self._last_page[namespace] = key
        for i in range(self.stack.count()):
            widget = self.stack.widget(i)
            if widget.objectName() == key:
                self.stack.setCurrentIndex(i)
                self._sync_nav(key)
                return
        self.stack.setCurrentIndex(0)
        self._sync_nav(self.stack.widget(0).objectName())

    def _sync_nav(self, key: str) -> None:
        self.nav.blockSignals(True)
        for i in range(self.nav.topLevelItemCount()):
            node = self.nav.topLevelItem(i)
            if node.data(0, PAGE_ROLE) == key:
                self.nav.setCurrentItem(node)
                break
        self.nav.blockSignals(False)

    def _on_nav_changed(self, current, _previous) -> None:
        if current is None:
            return
        key = str(current.data(0, PAGE_ROLE) or "")
        self._ensure_page(key)
        for i in range(self.stack.count()):
            if self.stack.widget(i).objectName() == key:
                self.stack.setCurrentIndex(i)
                namespace = ("scene" if self._target is None else
                             "multi" if isinstance(self._target, (list, tuple))
                             else "element")
                self._last_page[namespace] = key
                return

    def _clear(self) -> None:
        self.nav.blockSignals(True)
        self.nav.clear()
        self.nav.blockSignals(False)
        while self.stack.count():
            widget = self.stack.widget(0)
            self.stack.removeWidget(widget)
            # 必须脱离对象树：deleteLater() 是延迟删除，旧页控件会继续被
            # findChildren() 命中，导致自动化拿到错误的输入框。
            widget.setParent(None)
            widget.deleteLater()

    def _add_page(self, key: str, title: str, widget: QWidget) -> None:
        widget.setObjectName(key)
        self.stack.addWidget(widget)
        node = QTreeWidgetItem([title])
        node.setData(0, PAGE_ROLE, key)
        self.nav.addTopLevelItem(node)

    def show_empty(self, title: str, hint: str) -> None:
        self._clear()
        placeholder = QWidget(self.stack)
        placeholder.setObjectName("empty")
        lay = QVBoxLayout(placeholder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(EmptyState(title, hint, placeholder))
        self.stack.addWidget(placeholder)

    # ------------------------------------------------------------------
    # 编辑提交
    # ------------------------------------------------------------------
    def _commit(self, action) -> None:
        """所有字段的 signal 都走这里：直写图元 + 广播 + 通知撤销栈。"""
        if self._updating or self._target is None:
            return
        action()
        if self.scene is not None:
            self.scene.notify_edit(self._target)
        self.itemEdited.emit(self._target)

    def _pose_readonly(self, it) -> bool:
        """布局页是否该置灰：本图元锁定，或组里有锁定的成员。"""
        if self.scene is not None and hasattr(self.scene, "pose_blocked"):
            return bool(self.scene.pose_blocked(it))
        return bool(it.is_locked())

    def _sync_pose_widgets(self, readonly: bool) -> None:
        """同步位姿输入框的可用状态，不重建面板（避免销毁正在发信号的控件）。"""
        for widget, enabled in self._pose_widgets:
            widget.setEnabled((not readonly) and enabled)

    def _toggle_lock(self, it, value: bool) -> None:
        self._commit(lambda: it.set_locked(bool(value)))
        self._sync_pose_widgets(self._pose_readonly(it))

    def refresh_geometry(self, _item=None) -> None:
        """画布上移动/缩放后，把 X/Y/W/H 显示同步回来（不发信号）。"""
        if self._target is not None and hasattr(self._target, "page_center"):
            self._updating = True
            try:
                for widget, getter in self._geo_bindings:
                    widget.blockSignals(True)
                    widget.setValue(float(getter()))
                    widget.blockSignals(False)
                # 改 W/H、拖角、组缩放会由 TextItem 反算字号；两处字号输入也要
                # 跟着回显，否则面板显示的字号和图元里的 style.font_size 不一致。
                if self._font_boxes and hasattr(self._target, "style_value"):
                    fs = int(float(self._target.style_value("font_size", 10)))
                    for box in self._font_boxes:
                        if box.value() == fs:
                            continue
                        box.blockSignals(True)
                        box.setValue(fs)
                        box.blockSignals(False)
            finally:
                self._updating = False

    @staticmethod
    def _card(page: PropertyPage, title: str) -> SectionCard:
        card = SectionCard(title, page)
        page.add_card(card)
        return card

    def _make_parent_combo(self, it) -> QComboBox:
        """父对象选择框：列出其它图元，选「（无）」即清除父对象。"""
        combo = QComboBox()
        # 一次 addItems 灌完，比循环 addItem 快数倍；userData 改用并行 ids
        # 列表按行号取（局部闭包捕获）。
        options = [(oid, label) for oid, label in self._parent_options()
                   if oid != it.item_id]
        ids = [0] + [oid for oid, _ in options]
        combo.addItems(["（无）"] + [label for _, label in options])
        cur = int(getattr(it, "parent_id", 0) or 0)
        combo.setCurrentIndex(ids.index(cur) if cur in ids else 0)
        combo.currentIndexChanged.connect(
            lambda i: self._set_parent(it, ids[i]) if 0 <= i < len(ids) else None
        )
        return combo

    def _set_parent(self, it, pid: int) -> None:
        """改父对象；成功与否都要重建分页（坐标口径会在场景 / 父坐标系间切换）。"""
        done = {"ok": False}

        def apply() -> None:
            done["ok"] = bool(it.set_page_parent(pid))

        self._commit(apply)
        # 延后重建：此刻正在 combo 自己的信号里，立刻删控件会崩
        QTimer.singleShot(0, lambda: self.update_for_selected(it))

    def _font_size_box(self, it):
        """字体大小输入：文本内容页与外观页各放一个，两处保持同步。"""
        box = make_int(int(float(it.style_value("font_size", 10))), 4, 200, 1,
                       tooltip="字体大小（pt）；改完边框背景按文字重新计算")
        box.valueChanged.connect(
            lambda v: self._set_font_size(it, box, int(v)))
        self._font_boxes.append(box)
        return box

    def _set_font_size(self, it, source, value: int) -> None:
        self._commit(lambda: it.set_style_value("font_size", value))
        for box in self._font_boxes:
            if box is source:
                continue
            box.blockSignals(True)
            box.setValue(value)
            box.blockSignals(False)

    # ------------------------------------------------------------------
    # 字体族：文本图元存 style.font_family，widget 存顶层 widgetFontFamily
    # ------------------------------------------------------------------
    def _make_family_combo(self, current: str, allow_default: bool) -> QComboBox:
        """系统字体下拉，每行用该字体自绘预览（所见即所得）。

        ``allow_default`` 给 widget 用：第一项是空串「（默认字体）」，对应
        存量页面「不写这个字段、跟随应用默认」的语义；文本图元的默认字体是
        具体族名（旧 Core 恒用 Arial），所以不放这一项。
        当前字体不在系统字体库里（换机器 / 字体被删）时把它插到列表最前，
        便于用户看出真实值并改掉，而不是被悄悄换成第一项。

        列表来自 ``available_font_families()``，**已剔除 GDI 位图字体**
        （Terminal / Fixedsys / System 这类）：DirectWrite 没有它们的字体
        文件，一旦给它们设 ``Qt.FontRole`` 预览就会刷
        ``CreateFontFaceFromHDC() failed`` 告警。存量 page 若真存了这类族名，
        仍会插到最前（保持所见即真值），但不给预览字体。
        """
        combo = QComboBox()
        combo.setObjectName("propFontFamily")
        combo.setMaxVisibleItems(18)
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(8)
        if allow_default:
            combo.addItem("（默认字体）", "")
        families = available_font_families()
        if current and current not in families:
            families.insert(0, current)
        for family in families:
            combo.addItem(family, family)
            if is_scalable_font_family(family):
                combo.setItemData(combo.count() - 1, QFont(family), Qt.FontRole)
        index = combo.findData(current)
        combo.setCurrentIndex(index if index >= 0 else 0)
        return combo

    def _font_family_combo(self, it) -> QComboBox:
        """文本图元的字体下拉：「文本内容」页与「外观」页各一个，跨页同步。"""
        current = normalize_font_family(
            it.style_value("font_family", FONT_FAMILY_DEFAULT))
        combo = self._make_family_combo(current, allow_default=False)
        combo.currentIndexChanged.connect(
            lambda _i, box=combo: self._set_font_family(
                it, box, str(box.currentData() or "")))
        self._family_boxes.append(combo)
        return combo

    def _set_font_family(self, it, source, value: str) -> None:
        """写 ``style.font_family``；换字体后文字宽高会变，边框由 TextItem 重算。"""
        family = normalize_font_family(value)
        current = normalize_font_family(
            it.style_value("font_family", FONT_FAMILY_DEFAULT))
        if family != current:
            self._commit(lambda: it.set_style_value("font_family", family))
        for box in self._family_boxes:
            if box is source or str(box.currentData() or "") == family:
                continue
            box.blockSignals(True)
            index = box.findData(family)
            if index < 0:
                # 两个下拉各自在面板重建时取的字体快照可能不同（字体中途安装 /
                # 当前字体不在库里）：补一项而不是把选择置成 -1 空值。
                box.addItem(family, family)
                index = box.count() - 1
                if is_scalable_font_family(family):
                    box.setItemData(index, QFont(family), Qt.FontRole)
            box.setCurrentIndex(index)
            box.blockSignals(False)

    def _widget_family_combo(self, it) -> QComboBox:
        """widget 的字体下拉：写顶层 ``widgetFontFamily``（空串 = 默认字体）。"""
        current = str(it.page_record().get(
            "widgetFontFamily", WIDGET_DEFAULTS["widgetFontFamily"]) or "")
        combo = self._make_family_combo(current, allow_default=True)
        combo.currentIndexChanged.connect(
            lambda _i, box=combo: self._set_widget_family(
                it, str(box.currentData() or "")))
        return combo

    def _set_widget_family(self, it, value: str) -> None:
        current = str(it.page_record().get("widgetFontFamily", "") or "")
        if value == current:
            return
        # 设计态占位文字从记录里现读字体，运行预览按样式表签名自动重建控件
        self._commit(lambda: it.set_page_field("widgetFontFamily", value))

    def _rename_item(self, it, edit) -> None:
        """改名：重名 / 空名**拒绝**并把输入框回滚，用气泡说明原因。

        拒绝时**不调 ``_commit``**——一次被拒的编辑不该产生撤销快照 / 脏标记
        （与宽高同时为 0 的拒绝口径一致）。名字是否合法由场景
        ``rename_problem()`` 判定，文案与 F2 / 右键重命名共用。
        """
        text = edit.text().strip()
        scene = it.scene()
        problem = ""
        if scene is not None and hasattr(scene, "rename_problem"):
            problem = scene.rename_problem(text, it.item_id)
        if not problem and text == str(it.get_name() or "").strip():
            # 没真的改（只是失焦）不提交，避免凭空多一个撤销点
            edit.setText(it.get_name())
            return
        if problem:
            edit.blockSignals(True)
            edit.setText(it.get_name())
            edit.blockSignals(False)
            QToolTip.showText(
                edit.mapToGlobal(QPoint(0, edit.height())), problem, edit)
            return
        self._commit(lambda: it.set_name(text))
        # 组改名只动组名 + 成员前缀，组名本身即 text；这里统一回显真值
        edit.setText(it.get_name())

    def _set_size_field(self, it, source, is_width: bool, value: float) -> None:
        """提交 W/H；直线不允许两轴同时为 0（线段会退化成一个点）。

        拒绝时把输入框回滚到图元里的真值，并且**不调 _commit**：一次被
        拒绝的编辑不该产生撤销快照 / 脏标记。用气泡提示说明原因，比把
        控件置灰更直观（用户能自己把另一个轴改回来）。
        """
        cur_w, cur_h = it.page_size()
        new_w, new_h = ((value, cur_h) if is_width else (cur_w, value))
        if new_w <= 1e-9 and new_h <= 1e-9:
            source.blockSignals(True)
            source.setValue(float(cur_w if is_width else cur_h))
            source.blockSignals(False)
            QToolTip.showText(
                source.mapToGlobal(QPoint(0, source.height())),
                "宽和高不能同时为 0：直线至少要有一个方向的长度", source)
            return
        self._commit(lambda: it.set_page_size(new_w, new_h))

    def _set_widget_type(self, it, key: str) -> None:
        """切 widget 变体：写顶层 ``widgetType``，延后重建面板刷新提示。"""
        self._commit(lambda: it.set_page_field("widgetType", normalize_variant(key)))
        QTimer.singleShot(0, lambda: self.update_for_selected(it))

    # ------------------------------------------------------------------
    # 单选：常规 / 外观 / 布局
    # ------------------------------------------------------------------
    def _build_item(self, it) -> None:
        # 注册页的构建器，nav 立刻建好；真正的控件只在用户切到该页时才建。
        specs = [
            ("general", "常规", lambda: self._page_general(it)),
            ("appearance", "外观", lambda: self._page_appearance(it)),
            ("layout", "布局", lambda: self._page_layout(it)),
            ("bindings", "变量绑定", lambda: self._page_bindings(it)),
        ]
        extra = self._page_specific(it)
        if extra is not None:
            key, title, widget = extra
            # 类型特有页很轻，直接构建并插到最前。
            widget.setObjectName(key)
            self._add_page_widget(key, title, widget, index=0)
        for key, title, builder in specs:
            self._register_lazy_page(key, title, builder)

    def _register_lazy_page(self, key: str, title: str, builder) -> None:
        """登记未构建的页：nav 有节点，stack 里放一个带布局的占位容器。

        占位容器从一开始就在 stack 里、之后再不摘除——切页时才把真实页
        addWidget 到它内部。这样避免运行时 removeWidget/insertWidget 一个
        复杂控件树（PySide6 里那一步要 70ms）。
        """
        self._pending_pages[key] = (title, builder)
        holder = QWidget(self.stack)
        holder.setObjectName(key)
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.stack.addWidget(holder)
        node = QTreeWidgetItem([title])
        node.setData(0, PAGE_ROLE, key)
        self.nav.addTopLevelItem(node)

    def _ensure_page(self, key: str) -> None:
        """把真实页塞进占位的容器（只做一次，不替换 stack 里的 widget）。"""
        pending = self._pending_pages.get(key)
        if pending is None:
            return
        _title, builder = pending
        widget = builder()
        widget.setObjectName(key + "_content")
        for i in range(self.stack.count()):
            holder = self.stack.widget(i)
            if holder.objectName() == key:
                holder.layout().addWidget(widget)
                break
        self._pending_pages.pop(key, None)
        self._built_pages.add(key)

    def _add_page_widget(self, key: str, title: str, widget: QWidget,
                         index: int | None = None) -> None:
        if index is None:
            self.stack.addWidget(widget)
        else:
            self.stack.insertWidget(index, widget)
        node = QTreeWidgetItem([title])
        node.setData(0, PAGE_ROLE, key)
        if index is None:
            self.nav.addTopLevelItem(node)
        else:
            self.nav.insertTopLevelItem(index, node)

    def _insert_first(self, key, title, widget) -> None:
        self._add_page_widget(key, title, widget, index=0)

    def _page_general(self, it) -> PropertyPage:
        page = PropertyPage()
        basic = self._card(page, "基本信息")
        name_edit = make_line(it.get_name(), tooltip="图元名称，图层树按它显示")
        name_edit.setObjectName("propName")
        name_edit.editingFinished.connect(
            lambda: self._rename_item(it, name_edit))
        basic.add_row(("名称", name_edit))
        basic.add_row(("类型", make_value_label(TYPE_LABELS.get(it.TYPE, it.TYPE))),
                      ("ID", make_value_label(str(it.item_id))))
        basic.add_hint("名称在整页内唯一：改成已存在的名字会被拒绝并提示，输入框"
                       "回到原名（组改名会连同成员的名称前缀一起换）。")
        # 父对象：可设 / 可清空（逻辑父对象，父移动时自身随动）
        parent_combo = self._make_parent_combo(it)
        basic.add_row(("父对象", parent_combo),
                      ("成员数", make_value_label(str(len(it.children_ids)))))
        basic.add_hint("设置父对象后，本图元的坐标改成父坐标系里的坐标：父对象平移 / 旋转"
                       "会带着它一起走，它自己不能再单独平移，但可以自己旋转。")

        state = self._card(page, "显示与层级")
        vis = make_check("显示", it.get_visibility(), tooltip="取消勾选后画布上隐藏")
        vis.toggled.connect(
            lambda value: self._commit(lambda: it.set_visibility(bool(value)))
        )
        state.add_row(("层级 Z", make_value_label(f"{it.zValue():g}")),
                      ("可见性", vis))
        cx, cy = it.page_center()
        state.add_row(("可选中", make_value_label("是" if it.get_selectable() else "否")),
                      ("中心点", make_value_label(f"{cx:.1f}, {cy:.1f}")))
        zbox = make_int(int(it.zValue()), -100000, 100000, 1,
                        tooltip="层级；数值越大越靠前")
        zbox.valueChanged.connect(
            lambda value: self._commit(lambda: it.set_page_field("zValue", float(value)))
        )
        lock = make_check(
            "锁定", it.is_locked(),
            tooltip="锁定后画布左下角显示同心圆，不能移动 / 旋转 / 缩放；仍可选中并改其它属性")
        lock.toggled.connect(lambda value: self._toggle_lock(it, bool(value)))
        state.add_row(("Z 值", zbox), ("状态", lock))
        state.add_hint("锁定只在设计模式生效：图元仍可改名、改外观、复制和删除，"
                       "运行预览不受影响。组内只要有锁定成员，整组位姿也一起保护。")
        return page

    def _page_appearance(self, it) -> PropertyPage:
        page = PropertyPage()
        card = self._card(page, "描边与填充")
        stroke = ColorField(parse_color(it.style_value("stroke", "#000000")))
        stroke.colorChanged.connect(
            lambda c: self._commit(lambda: it.set_style_value("stroke", color_str(c)))
        )
        width = make_int(int(float(it.style_value("strokeWidth", 2))), 0, 64, 1,
                         tooltip="描边宽度，0 表示不描边")
        width.valueChanged.connect(
            lambda v: self._commit(lambda: it.set_style_value("strokeWidth", int(v)))
        )
        card.add_row(("描边色", stroke), ("线宽", width))

        fill_color = ColorField(parse_color(it.style_value("fill_color", "#ffffff")))
        fill_color.colorChanged.connect(
            lambda c: self._commit(lambda: it.set_style_value("fill_color", color_str(c)))
        )
        fill = make_check("启用", bool(it.style_value("fill", False)),
                          tooltip="关闭时只画描边，内部透明")
        fill.toggled.connect(
            lambda v: self._commit(lambda: it.set_style_value("fill", bool(v)))
        )
        card.add_row(("填充色", fill_color), ("填充", fill))

        # 填充样式：枚举键 + 中文标签 + pattern 预览，与 widgetType 下拉同范式。
        # 缺字段时归一到 solid（不补写 JSON），显式切换才写 style.fill_style。
        fill_style_combo = QComboBox()
        fill_style_combo.setObjectName("propFillStyle")
        for key in BRUSH_STYLE_KEYS:
            fill_style_combo.addItem(_brush_style_icon(key),
                                     BRUSH_STYLE_LABELS[key], key)
        fill_style_combo.setCurrentIndex(fill_style_combo.findData(
            normalize_brush_style(it.style_value("fill_style"))))
        fill_style_combo.currentIndexChanged.connect(
            lambda _i: self._commit(
                lambda: it.set_style_value("fill_style",
                                           str(fill_style_combo.currentData()))
            )
        )
        card.add_row(("填充样式", fill_style_combo))

        opacity = OpacityField(int(it.style_value("opacity", 255)))
        opacity.valueChanged.connect(
            lambda v: self._commit(lambda: it.set_style_value("opacity", int(v)))
        )
        card.add_row(("不透明度", opacity))

        if it.TYPE in ("rect", "circle", "text", "image", "checkbox", "widget"):
            radius = make_int(int(float(it.style_value("cornerRadius", 0))), 0, 9999, 1,
                              tooltip="圆角半径（场景单位）")
            radius.valueChanged.connect(
                lambda v: self._commit(lambda: it.set_style_value("cornerRadius", float(v)))
            )
            card.add_row(("圆角", radius))
        # widget 变体的字号 / 字体族是顶层 widgetFontSize / widgetFontFamily
        # （不是 style.font_size / style.font_family），统一放到「控件」页编辑，
        # 这里只给 text 留 style.* 入口。
        if it.TYPE == "text":
            card.add_row(("字体", self._font_family_combo(it)),
                         ("字号", self._font_size_box(it)))
        card.add_hint("填充样式仅在「填充」开启时生效；颜色控件里的不透明度会"
                      "写进 style.opacity，与旧 Core 一致。")
        return page

    def _page_layout(self, it) -> PropertyPage:
        page = PropertyPage()
        # 有父对象时坐标即「父坐标系」坐标（父图元可视中心为原点、父角度为朝向）；
        # 无父对象时就是场景坐标。两种情况都走 *_local_* 口径，代码同一套。
        parented = bool(it.parent_id)
        title = "位置与尺寸（父坐标系）" if parented else "位置与尺寸（场景坐标）"
        card = self._card(page, title)
        cx, cy = it.page_local_center()
        w, h = it.page_size()
        x_box = make_double(cx, decimals=3,
                            tooltip="中心 X" + ("（相对父图元中心）" if parented else ""))
        y_box = make_double(cy, decimals=3,
                            tooltip="中心 Y" + ("（相对父图元中心）" if parented else ""))
        x_box.valueChanged.connect(
            lambda v: self._commit(lambda: it.set_page_center(v, it.page_center()[1]))
        )
        y_box.valueChanged.connect(
            lambda v: self._commit(lambda: it.set_page_center(it.page_center()[0], v))
        )
        if parented:
            # 有父对象：不能自行平移，位置只由父对象带动，输入框只读展示
            x_box.setEnabled(False)
            y_box.setEnabled(False)
        card.add_row(("中心 X", x_box), ("中心 Y", y_box))
        self._geo_bindings.extend([
            (x_box, lambda: it.page_local_center()[0]),
            (y_box, lambda: it.page_local_center()[1]),
        ])

        # 宽 / 高：矩形类改几何矩形，顶点类按比例缩放顶点。
        # 直线是特例：某一轴为 0 = 水平 / 竖直线（端点在该轴上重合），
        # 两个轴不能同时为 0，否则线段退化成一个点，见 _set_size_field。
        explicit = it.has_explicit_geometry()
        is_line = it.TYPE == "line"
        allow_zero = explicit or is_line
        w_ok = allow_zero or w > 1e-6
        h_ok = allow_zero or h > 1e-6
        w_box = make_double(w, 0.0 if allow_zero else 0.1, 1e6, 1.0, 3,
                            tooltip="宽；直线设为 0 = 端点 X 相同（页面竖直线）")
        h_box = make_double(h, 0.0 if allow_zero else 0.1, 1e6, 1.0, 3,
                            tooltip="高；直线设为 0 = 端点 Y 相同（页面水平线）")
        w_box.valueChanged.connect(
            lambda v: self._set_size_field(it, w_box, True, float(v)))
        h_box.valueChanged.connect(
            lambda v: self._set_size_field(it, h_box, False, float(v)))
        if not w_ok:
            w_box.setEnabled(False)
            w_box.setToolTip("该方向长度为 0 且不是直线，请在画布上拖端点")
        if not h_ok:
            h_box.setEnabled(False)
            h_box.setToolTip("该方向长度为 0 且不是直线，请在画布上拖端点")
        card.add_row(("宽 W", w_box), ("高 H", h_box))
        if is_line:
            card.add_hint(
                "直线的 W 或 H 设为 0 即把端点压到同一条轴上（场景坐标口径："
                "W=0 竖直、H=0 水平，与屏幕方向一致）。"
                "两者不能同时为 0。F8 正交画出来的线就是这两种；"
                "从 0 改回非 0 会以线段中心为基点对称拉开。")
        self._geo_bindings.extend([
            (w_box, lambda: it.page_size()[0]),
            (h_box, lambda: it.page_size()[1]),
        ])
        if it.TYPE == "text":
            card.add_hint(
                "文本图元字号会随 W/H 自动适配：缩小任一边框会同步缩小字号，"
                "避免文字被裁；只放大一边时受另一边限制，字号可能不变。"
                "直接改「字体大小」则反过来按文字重算边框。")

        # 旋转不被父对象锁：子图元可以自己转（绕自己的支点，带后代一起转）
        angle = make_double(it.page_local_angle(), -360.0, 360.0, 1.0, 3,
                            tooltip="旋转角（度）"
                                    + ("，相对父图元" if parented else ""))
        angle.valueChanged.connect(
            lambda v: self._commit(lambda: it.set_page_local_angle(v))
        )
        card.add_row(("旋转", angle))
        self._geo_bindings.append((angle, lambda: it.page_local_angle()))
        # 锁定：位姿输入框置灰。快照记录「未锁定时本来的可用状态」，
        # 这样解锁不会把 parented 的 X/Y、零宽高的 W/H 误开成可编辑。
        # 复选框在「常规」页，切换时由 _sync_pose_widgets 同步这里的状态。
        self._pose_widgets = [(box, box.isEnabled())
                              for box in (x_box, y_box, w_box, h_box, angle)]
        if self._pose_readonly(it):
            self._sync_pose_widgets(True)
            card.add_hint("该图元已锁定：位置 / 尺寸 / 旋转在设计模式下只读，"
                          "到「常规」页取消勾选「锁定」即可恢复编辑。")

        ox, oy = it.page_local_origin()
        ox_box = make_double(ox, decimals=3,
                             tooltip="旋转中心 X，默认等于几何中心")
        oy_box = make_double(oy, decimals=3,
                             tooltip="旋转中心 Y，默认等于几何中心")
        ox_box.valueChanged.connect(
            lambda v: self._commit(
                lambda: it.set_page_local_origin(v, it.page_local_origin()[1]))
        )
        oy_box.valueChanged.connect(
            lambda v: self._commit(
                lambda: it.set_page_local_origin(it.page_local_origin()[0], v))
        )
        ox_box.setReadOnly(True)
        oy_box.setReadOnly(True)
        card.add_row(("旋转中心 X", ox_box), ("旋转中心 Y", oy_box))
        self._geo_bindings.extend([
            (ox_box, lambda: it.page_local_origin()[0]),
            (oy_box, lambda: it.page_local_origin()[1]),
        ])
        card.add_hint("旋转中心默认是几何中心；也可以选中图元后按住 O 键 + "
                      "右键，把支点钉在点击的指定位置。")
        if not explicit:
            card.add_hint("该图元的形状由顶点 / 端点决定：宽高按比例缩放顶点"
                          "（保持形状），改形状本身请在画布上拖点。")
            card.add_hint("「中心」是图元自己身上的中心点（默认即几何中心）："
                          "旋转时它和旋转中心都钉在原地，不随转完的包围盒移动。")

        if parented:
            parent = self.scene.find_item(it.parent_id) if self.scene is not None else None
            name = parent.get_name() if parent is not None else f"#{it.parent_id}"
            card.add_hint(f"该图元有父对象「{name}」：坐标以父图元中心为原点，"
                          f"父对象怎么动这组数都不变；不能单独平移，"
                          f"但可以自己旋转（绕上面的旋转中心）。")

        rect = it.page_bounding_rect()
        card.add_row(("场景包围盒", make_value_label(
            f"{rect.left():.1f}, {rect.top():.1f}  {rect.width():.1f}×{rect.height():.1f}"
        )))
        card.add_hint("未编辑的字段保存时原样回写，page JSON 不会被重排。")
        return page

    # ------------------------------------------------------------------
    # 变量绑定页（设计态把图元属性绑到变量 tag；运行态读 / 写双向）
    # ------------------------------------------------------------------
    def _fill_tag_combo(self, combo: QComboBox, current: str,
                        field: str = "") -> None:
        """灌变量候选：第一项「（不绑定）」= 空 tag（清除绑定）。

        按属性兼容类型（COMPATIBLE_TYPES）过滤候选，不兼容的变量不进下拉；
        当前 tag 不在变量表里时追加成最后一项——存量自由字符串绑定显示
        真值、也不被变量表改动或类型过滤悄悄清掉。全程 blockSignals。
        """
        current = (current or "").strip()
        allowed = compatible_types(field)
        combo.blockSignals(True)
        try:
            combo.clear()
            combo.addItem("（不绑定）", "")
            for name in self._variable_names:
                if allowed is not None and self._type_filter_active \
                        and self._variable_types.get(name) not in allowed:
                    continue
                combo.addItem(name, name)
            if current and combo.findText(current) < 0:
                combo.addItem(current, current)
            # 可编辑 QComboBox 的 setCurrentText 只改编辑文本、不选中条目，
            # 必须显式 setCurrentIndex——否则索引停在「（不绑定）」，
            # 失焦触发 editingFinished 会把存量绑定误清掉。
            idx = combo.findText(current)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            combo.blockSignals(False)

    def _make_tag_combo(self, it, spec, current_tag: str) -> QWidget:
        """变量下拉 + 「…」选择器按钮；下拉本体对象名仍是 ``bindTag_<属性>``。

        下拉可编辑，候选来自变量管理界面；选变量或手填 tag 都允许。

        候选按该属性的兼容类型过滤（不兼容的变量不列出，手填不受限）。
        对象名沿用 ``bindTag_<属性>`` 便于自动化定位。提交走两处：
        从列表点选（activated）与行内编辑失焦 / 回车（lineEdit 的
        editingFinished），两处都会去重，不会凭空多撤销点。
        """
        combo = QComboBox()
        combo.setObjectName(f"bindTag_{spec.key}")
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.NoInsert)
        combo.setMinimumContentsLength(10)
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._fill_tag_combo(combo, current_tag, spec.key)
        allowed = compatible_types(spec.key)
        if allowed is not None:
            combo.setToolTip(
                "绑定变量：下拉只列出与该属性兼容的变量类型；"
                "也可手填任意 tag（外部按同名 key 推值 / 写出）。"
                "选「（不绑定）」或清空即取消该属性的绑定")
        else:
            combo.setToolTip(
                "绑定变量：下拉列出变量管理界面里的全部变量，可直接点选；"
                "也可手填任意 tag。选「（不绑定）」或清空即取消该属性的绑定")
        combo.activated.connect(
            lambda _i, c=combo, f=spec.key: self._commit_tag(it, c, f))
        editor = combo.lineEdit()
        if editor is not None:
            editor.editingFinished.connect(
                lambda c=combo, f=spec.key: self._commit_tag(it, c, f))
        self._bind_tag_combos.append((combo, spec.key))
        # 「…」按钮：弹变量选择器（组树 + 数组元素），选中的 tag 回写下拉
        pick = QToolButton()
        pick.setObjectName(f"bindPick_{spec.key}")
        pick.setText("…")
        pick.setToolTip("打开变量选择器：按变量组树浏览，数组变量可挑选元素")
        pick.clicked.connect(
            lambda _checked=False, c=combo, f=spec.key:
            self._open_variable_picker(it, c, f))
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        row.addWidget(combo, 1)
        row.addWidget(pick)
        return box

    def _page_bindings(self, it) -> PropertyPage:
        page = PropertyPage()
        card = self._card(page, "属性 → 变量 tag")
        specs = bindables_for(it.TYPE)
        # 事件行只对按钮图元可见；其它 widget 变体没有 pressed/released/clicked。
        if it.TYPE == "widget" and widget_variant(it.page_record()) != "pushbutton":
            specs = [s for s in specs if s.key not in EVENT_FIELDS]
        current = it.bindings()
        for spec in specs:
            row = current.get(spec.key, {})
            tag_edit = self._make_tag_combo(it, spec, str(row.get("tag", "")))

            if spec.key in EVENT_FIELDS:
                # 按钮事件：变量必须是 Bool，方向固定只写，动作决定写什么值。
                action_combo = QComboBox()
                action_combo.setObjectName(f"bindAction_{spec.key}")
                for value, label in ACTION_KINDS:
                    action_combo.addItem(label, value)
                cur_action = str(row.get("action") or "toggle")
                aidx = action_combo.findData(cur_action)
                action_combo.setCurrentIndex(aidx if aidx >= 0 else 0)
                if row.get("tag"):
                    action_combo.currentIndexChanged.connect(
                        lambda _i, c=action_combo, f=spec.key:
                        self._commit_action(it, c, f))
                else:
                    action_combo.setEnabled(False)
                card.add_row((spec.label, tag_edit), ("动作", action_combo))
                continue

            if spec.key == "appearance":
                # 外观变化：值类型恒为「外观变化」、恒只读（无用户写入口），
                # 不设 apply / mode 下拉；tag 下方挂值域 → 颜色区间表。
                card.add_row((spec.label, tag_edit))
                table = self._appearance_table(it, row.get("ranges"),
                                               bool(row.get("tag")))
                card.add_widget(self._appearance_bar(it, table))
                card.add_widget(table)
                continue

            combo = QComboBox()
            combo.setObjectName(f"bindApply_{spec.key}")
            for value, label in APPLY_KINDS:
                combo.addItem(label, value)
            cur_apply = str(row.get("apply", spec.apply))
            idx = combo.findData(cur_apply)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
            if row.get("tag"):
                combo.currentIndexChanged.connect(
                    lambda _i, c=combo, f=spec.key: self._commit_apply(it, c, f))
            else:
                combo.setEnabled(False)   # 未绑定时改值类型无意义

            # add_row 每行最多 2 组控件（内部 [:2]），方向另起一行
            card.add_row((spec.label, tag_edit), ("值类型", combo))
            if spec.key in WRITABLE_FIELDS:
                mode_combo = QComboBox()
                mode_combo.setObjectName(f"bindMode_{spec.key}")
                for value, label in MODE_KINDS:
                    mode_combo.addItem(label, value)
                cur_mode = str(row.get("mode", "r"))
                midx = mode_combo.findData(cur_mode)
                mode_combo.setCurrentIndex(midx if midx >= 0 else 0)
                if row.get("tag"):
                    mode_combo.currentIndexChanged.connect(
                        lambda _i, c=mode_combo, f=spec.key:
                        self._commit_mode(it, c, f))
                else:
                    mode_combo.setEnabled(False)
                card.add_row(("读写方向", mode_combo))

        # 数值缩放：X / Y 偏移各自的线性换算（偏移 = 变量值 × 增益 + 偏移量）。
        if any(s.key in ("offsetX", "offsetY") for s in specs):
            self._add_scale_rows(card, it, current)

        # card.add_hint(
        #     "变量下拉按各属性的兼容类型过滤候选（如勾选 / 可见性只列 Bool 变量，"
        #     "外观变化只列数值型）；下拉可编辑，手填任意 tag 同样有效。")
        # card.add_hint(
        #     "外观变化：绑定数值变量后按值域区间查表变色——命中「下限 ≤ 值 ≤ 上限」的"
        #     "第一行就套用它的前景色(描边)/背景色(填充)，都不命中保持设计态颜色；"
        #     "Bool 变量用 0/1 两段区间。")
        # card.add_hint(
        #     "读：外部按 tag 推值刷新画面显示，不改写设计数据。写：用户操作 widget 控件或"
        #     "勾选 checkbox 图元时，把新值作为写请求发给外部（PLC / 数据源），由业务层写设备。")
        # card.add_hint(
        #     "只有控件文本 / 控件数值 / 勾选状态三种属性能打开「读写 / 只写」——它们是运行态"
        #     "用户能产生新值的入口；其余属性恒为只读。未填 tag 前值类型 / 方向 / 区间表置灰。")
        # card.add_hint(
        #     "按钮（pushbutton）额外有「按下时 / 释放时 / 单击时」三行：只接受 Bool 变量，"
        #     "方向固定只写；动作可选置位(True) / 复位(False) / 翻转，运行态按事件写变量。")
        # card.add_hint(
        #     "X / Y 偏移：绑数值变量，运行态把图元中心移到「设计态初始中心 + 偏移」，"
        #     "偏移是场景坐标增量；只改实时变换，不改写设计数据。")
        return page

    # ------------------------------------------------------------------
    # 位置偏移的数值缩放：偏移 = 变量值 × 增益 + 偏移量
    # ------------------------------------------------------------------
    def _add_scale_rows(self, card: SectionCard, it, current: dict) -> None:
        """给 X / Y 偏移各挂一行「增益 / 偏移量」（缺省 1 / 0 = 恒等）。

        只影响运行态换算：外部推一个工程量（mm、百分比…），先线性换算成
        场景坐标增量再挪图元；设计态 ``_page`` 与几何都不动。未绑定 tag 的
        轴置灰——没有变量就没有换算对象。
        """
        card.add_hint("数值缩放：运行态偏移 = 变量值 × 增益 + 偏移量"
                      "（增益 1 / 偏移量 0 即原值直用）。")
        for axis, axis_label in (("offsetX", "X"), ("offsetY", "Y")):
            row = current.get(axis, {})
            scale = normalize_scale(row.get("scale")) or dict(DEFAULT_SCALE)
            bound = bool(row.get("tag"))
            gain = make_double(
                scale["gain"], -1.0e6, 1.0e6, 0.1, 6,
                tooltip="增益：偏移量 = 变量值 × 增益 + 偏移量")
            gain.setObjectName(f"bindScaleGain{axis_label}")
            bias = make_double(
                scale["bias"], -1.0e6, 1.0e6, 0.1, 6,
                tooltip="偏移量：变量值为 0 时图元相对设计位置的场景坐标增量")
            bias.setObjectName(f"bindScaleBias{axis_label}")
            for box in (gain, bias):
                box.setEnabled(bound)
                box.valueChanged.connect(
                    lambda _v, a=axis, g=gain, b=bias:
                    self._commit_scale(it, a, g, b))
            card.add_row((f"{axis_label} 缩放 增益", gain), ("偏移量", bias))

    def _commit_scale(self, it, axis: str, gain_box, bias_box) -> None:
        """写回某一轴的缩放；增益 1 / 偏移量 0 时 scale 键被删掉（恒等）。"""
        tag = it.binding_tag(axis)
        if not tag:
            return
        self._commit(lambda: it.set_binding(
            axis, tag, scale={"gain": gain_box.value(),
                              "bias": bias_box.value()}))

    # ------------------------------------------------------------------
    # 外观变化：值域 → 颜色区间表
    # ------------------------------------------------------------------
    def _appearance_table(self, it, ranges, enabled: bool) -> QTableWidget:
        table = QTableWidget()
        table.setObjectName("bindRanges_appearance")
        table.setColumnCount(len(_RANGE_HEADERS))
        table.setHorizontalHeaderLabels(list(_RANGE_HEADERS))
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.verticalHeader().setDefaultSectionSize(30)
        table.verticalHeader().setVisible(False)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setAlternatingRowColors(True)
        table.setMinimumHeight(110)
        table.setMaximumHeight(230)
        table.setToolTip("值落在「下限 ≤ 值 ≤ 上限」的第一行时，套用该行的"
                         "前景色(描边)与背景色(填充)；不命中保持设计态颜色")
        rows = normalize_ranges(ranges) \
            or [dict(r) for r in DEFAULT_APPEARANCE_RANGES]
        self._updating_ranges = True
        try:
            table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, key in enumerate(("min", "max")):
                    item = QTableWidgetItem(f"{row[key]:g}")
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    table.setItem(r, c, item)
                for c, key in enumerate(("stroke", "fill_color"), start=2):
                    cell = ColorField(QColor(row[key]))
                    cell.colorChanged.connect(
                        lambda _c, t=table: self._commit_appearance(it, t))
                    table.setCellWidget(r, c, cell)
        finally:
            self._updating_ranges = False
        table.itemChanged.connect(
            lambda _i, t=table: self._commit_appearance(it, t))
        table.setEnabled(enabled)
        return table

    def _appearance_bar(self, it, table) -> QWidget:
        bar = QWidget()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 0, 0, 0)
        add = QPushButton("＋区间", bar)
        add.setToolTip("在末尾追加一行区间")
        add.clicked.connect(lambda: self._add_range_row(it, table))
        remove = QPushButton("－删除区间", bar)
        remove.setToolTip("删除表中选中的区间行")
        remove.clicked.connect(lambda: self._remove_range_rows(it, table))
        lay.addWidget(add)
        lay.addWidget(remove)
        lay.addStretch(1)
        return bar

    def _add_range_row(self, it, table) -> None:
        if not it.binding_tag("appearance"):
            return
        last_hi = None
        if table.rowCount():
            hi_item = table.item(table.rowCount() - 1, 1)
            try:
                last_hi = float(hi_item.text()) if hi_item is not None else None
            except (TypeError, ValueError):
                last_hi = None
        lo = (last_hi + 1) if last_hi is not None else 0.0
        hi = (last_hi + 100) if last_hi is not None else 0.0
        self._updating_ranges = True
        try:
            r = table.rowCount()
            table.insertRow(r)
            for c, value in enumerate((lo, hi)):
                item = QTableWidgetItem(f"{value:g}")
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                table.setItem(r, c, item)
            for c, color in enumerate(("#000000", "#ffffff"), start=2):
                cell = ColorField(QColor(color))
                cell.colorChanged.connect(
                    lambda _c, t=table: self._commit_appearance(it, t))
                table.setCellWidget(r, c, cell)
        finally:
            self._updating_ranges = False
        self._commit_appearance(it, table)

    def _remove_range_rows(self, it, table) -> None:
        rows = sorted({i.row() for i in table.selectedIndexes()}, reverse=True)
        if not rows:
            return
        self._updating_ranges = True
        try:
            for r in rows:
                table.removeRow(r)
        finally:
            self._updating_ranges = False
        self._commit_appearance(it, table)

    def _commit_appearance(self, it, table) -> None:
        """把区间表内容写进 appearance 绑定；全部非法时不提交、保住编辑现场。"""
        if self._updating_ranges:
            return
        tag = it.binding_tag("appearance")
        if not tag:
            return
        raw = []
        for r in range(table.rowCount()):
            lo_item = table.item(r, 0)
            hi_item = table.item(r, 1)
            if lo_item is None or hi_item is None:
                continue
            fg = table.cellWidget(r, 2)
            bg = table.cellWidget(r, 3)
            raw.append({
                "min": lo_item.text().strip(),
                "max": hi_item.text().strip(),
                "stroke": fg.color().name() if fg is not None else "#000000",
                "fill_color": bg.color().name() if bg is not None else "#ffffff",
            })
        norm = normalize_ranges(raw)
        if raw and (not norm or len(norm) != len(raw)):
            # 有非法行（端点非数值 / 颜色无法识别）：整次不提交，保住编辑
            # 现场，等用户改合法；normalize 全空或丢行时也不写半成品
            return
        old = it.bindings().get("appearance", {}).get("ranges")
        if norm != old:
            self._commit(lambda: it.set_binding(
                "appearance", tag, apply="color_anim", ranges=norm))
        if len(norm) != table.rowCount():
            # 全删空后回退缺省等少数场景：重建页面回显真值
            QTimer.singleShot(0, lambda: self.update_for_selected(it))

    def _commit_tag(self, it, combo, field: str) -> None:
        tag = combo.currentText().strip()
        # 第一项「（不绑定）」的显示文本不是空串：选中它按清除绑定处理
        if combo.currentIndex() == 0 and not combo.itemData(0):
            tag = ""
        if tag == it.binding_tag(field):
            # 下拉失焦与点选可能各触发一次；tag 没变就不提交，
            # 避免凭空多一个撤销点 / 脏标记
            return
        if field in EVENT_FIELDS:
            old_action = str(it.bindings().get(field, {}).get("action")
                             or DEFAULT_ACTION)
            self._commit(lambda: it.set_binding(
                field, tag, apply="bool", mode="w", action=old_action))
        else:
            self._commit(lambda: it.set_binding(field, tag))
        # 绑定状态变了（新增 / 清空 tag），重建面板以刷新各下拉可用性
        QTimer.singleShot(0, lambda: self.update_for_selected(it))

    def _open_variable_picker(self, it, combo, field: str) -> None:
        """「…」按钮：弹变量选择器（组树 + 数组元素明细），选中回写并提交。

        类型过滤与下拉同一口径（COMPATIBLE_TYPES）；手填路径不受影响。
        """
        allowed = compatible_types(field)
        if not self._type_filter_active:
            allowed = None
        dialog = VariablePickerDialog(self._variable_tree, allowed, self)
        if dialog.exec() != QDialog.Accepted:
            return
        tag = dialog.selected_tag().strip()
        if not tag or tag == combo.currentText().strip():
            return
        idx = combo.findText(tag)
        if idx < 0:
            combo.addItem(tag, tag)   # 数组元素 tag 不在候选里，补一项再选中
            idx = combo.count() - 1
        combo.setCurrentIndex(idx)   # 可编辑下拉：setCurrentText 不选中条目
        self._commit_tag(it, combo, field)

    def _commit_apply(self, it, combo, field: str) -> None:
        apply = str(combo.currentData() or "text")
        self._commit(lambda: it.set_binding(field, it.binding_tag(field), apply))

    def _commit_mode(self, it, combo, field: str) -> None:
        mode = str(combo.currentData() or "r")
        self._commit(lambda: it.set_binding(field, it.binding_tag(field), mode=mode))

    def _commit_action(self, it, combo, field: str) -> None:
        """按钮事件动作：置位 / 复位 / 翻转，只在绑定了 tag 时由面板触发。"""
        action = str(combo.currentData() or DEFAULT_ACTION)
        old = it.bindings().get(field) or {}
        self._commit(lambda: it.set_binding(
            field, it.binding_tag(field), apply="bool", mode="w",
            action=action, ranges=old.get("ranges")))

    # ------------------------------------------------------------------
    # 类型特有页
    # ------------------------------------------------------------------
    def _page_specific(self, it):
        if it.TYPE == "table":
            page = PropertyPage()
            card = self._card(page, "设置")
            rec = it.page_record()
            rows_box = make_int(int(rec.get("table_rows", 6) or 6), 1, 200, 1,
                                tooltip="表格行数；格子从图元矩形顶边往下均分")
            cols_box = make_int(int(rec.get("table_cols", 8) or 8), 1, 200, 1,
                                tooltip="表格列数；格子从图元矩形左边往右均分")
            rows_box.setObjectName("propTableRows")
            cols_box.setObjectName("propTableCols")
            rows_box.valueChanged.connect(
                lambda v: self._commit(lambda: it.set_page_field("table_rows", int(v))))
            cols_box.valueChanged.connect(
                lambda v: self._commit(lambda: it.set_page_field("table_cols", int(v))))

            spacing = QComboBox()
            spacing.setObjectName("propTableSpacing")
            spacing.addItem("均等", "equal")
            spacing.addItem("自定义", "custom")
            cur_mode = str(rec.get("table_spacing", "equal") or "equal")
            spacing.setCurrentIndex(spacing.findData(
                cur_mode if cur_mode in ("equal", "custom") else "equal"))
            # 自定义的行列权重输入：逗号分隔的正数，绘制时按比例归一化
            col_w = make_line(
                ", ".join(str(x) for x in (rec.get("table_col_weights") or [])),
                tooltip="每列宽度权重，逗号分隔；留空表示等分")
            row_w = make_line(
                ", ".join(str(x) for x in (rec.get("table_row_weights") or [])),
                tooltip="每行高度权重，逗号分隔；留空表示等分")
            col_w.setObjectName("propTableColWeights")
            row_w.setObjectName("propTableRowWeights")

            def _on_spacing():
                mode = str(spacing.currentData() or "equal")
                self._commit(lambda: it.set_page_field("table_spacing", mode))
                QTimer.singleShot(0, lambda: self.update_for_selected(it))

            spacing.currentIndexChanged.connect(lambda _i: _on_spacing())

            def _commit_weights(key, edit):
                raw = [s.strip() for s in edit.text().replace("，", ",").split(",")
                       if s.strip()]
                vals = []
                for s in raw:
                    try:
                        v = float(s)
                    except ValueError:
                        v = 0.0
                    vals.append(v if v > 0 else 1.0)
                self._commit(lambda: it.set_page_field(key, vals))

            col_w.editingFinished.connect(
                lambda e=col_w: _commit_weights("table_col_weights", e))
            row_w.editingFinished.connect(
                lambda e=row_w: _commit_weights("table_row_weights", e))

            card.add_row(("行数", rows_box), ("列数", cols_box))
            card.add_row(("间距", spacing))
            if cur_mode == "custom":
                card.add_row(("列宽权重", col_w))
                card.add_row(("行高权重", row_w))
                card.add_hint(
                    "权重填逗号分隔的正数（如 1, 2, 1），绘制时按比例归一化；"
                    "留空或个数不符时该方向退回等分。")
            card.add_hint(
                "表格是静态网格底图：格子只画在矩形内，随图元整体缩放/旋转/移动，"
                "不单独参与命中或编辑；边框与填充色在「外观」页改。")
            return "table", "表格", page

        if it.TYPE == "text":
            page = PropertyPage()
            card = self._card(page, "文本内容")
            edit = make_textarea(str(it.context or ""), "输入显示文本…", min_height=90)
            edit.textChanged.connect(
                lambda: self._commit(lambda: it.set_page_field("context", edit.toPlainText()))
            )
            card.add_widget(edit)
            card.add_row(("字体", self._font_family_combo(it)),
                         ("字体大小", self._font_size_box(it)))
            # 文本水平对齐：缺字段时归一到 center（存量口径），显式切换才写键。
            align_combo = QComboBox()
            align_combo.setObjectName("propTextAlign")
            for key in TEXT_ALIGN_KEYS:
                align_combo.addItem(TEXT_ALIGN_LABELS[key], key)
            align_combo.setCurrentIndex(align_combo.findData(
                normalize_text_align(it.style_value("text_align"))))
            align_combo.currentIndexChanged.connect(
                lambda _i: self._commit(
                    lambda: it.set_style_value("text_align",
                                               str(align_combo.currentData()))
                )
            )
            card.add_row(("对齐", align_combo))
            card.add_hint("改字体 / 字体大小或文字后，边框 / 背景会按文字实际尺寸自动重算"
                          "（不同字体下同一个字的宽高不同），中心与旋转支点保持不动。"
                          "想手动指定边框请在「布局」页改宽高"
                          "（下次改字号会再次按文字重算）。")
            return "context", "文本内容", page

        if it.TYPE == "image":
            page = PropertyPage()
            card = self._card(page, "图片来源")
            path_edit = make_line(str(it.image_path or ""), read_only=True)
            card.add_row(("文件", path_edit))
            browse = QPushButton("浏览…")
            browse.setObjectName("propField")
            browse.clicked.connect(lambda: self._pick_image(it, path_edit))
            card.add_widget(browse)
            card.add_hint("图片名按 basename 在资源目录里查找；缺失时只画边框。")
            return "image", "图片", page

        if it.TYPE == "checkbox":
            page = PropertyPage()
            card = self._card(page, "交互状态")
            checked = make_check("默认勾选", bool(it.checked))
            checked.toggled.connect(
                lambda v: self._commit(lambda: it.set_page_field("checked", bool(v)))
            )
            toggle = make_check("运行时可切换", bool(it.page_record().get("toggleEnabled", True)))
            toggle.toggled.connect(
                lambda v: self._commit(lambda: it.set_page_field("toggleEnabled", bool(v)))
            )
            card.add_row(("状态", checked), ("交互", toggle))
            return "interaction", "交互", page

        if it.TYPE == "widget":
            page = PropertyPage()
            card = self._card(page, "控件变体")
            rec = it.page_record()
            cur = normalize_variant(rec.get("widgetType"))
            combo = QComboBox()
            combo.setObjectName("widgetVariant")
            for key in WIDGET_VARIANTS:
                combo.addItem(WIDGET_VARIANT_LABELS[key], key)
            combo.setCurrentIndex(combo.findData(cur))
            combo.currentIndexChanged.connect(
                lambda _i: self._set_widget_type(it, str(combo.currentData()))
            )
            card.add_row(("控件类型", combo))

            widget_text = str(rec.get(
                "widgetText", WIDGET_DEFAULTS["widgetText"]) or "")
            if cur == "combobox":
                # 下拉框：用可视化列表逐项增删改，写回同一份 widgetText
                options_editor = ComboOptionsEditor(widget_text)
                options_editor.setObjectName("widgetComboOptions")
                options_editor.optionsChanged.connect(
                    lambda text: self._commit(
                        lambda: it.set_page_field("widgetText", text))
                )
                card.add_widget(options_editor)
            elif cur == "spinbox":
                # 数值输入：原始 key=value 文本 + 可视化「数值格式」卡片，
                # 两者共享同一份 widgetText（见 _add_spin_format_card）。
                edit = make_textarea(
                    widget_text,
                    placeholder="每行 key=value：min= / max= / value= …",
                    min_height=72,
                )
                edit.textChanged.connect(
                    lambda: self._commit(
                        lambda: it.set_page_field("widgetText", edit.toPlainText()))
                )
                card.add_widget(edit)
                self._add_spin_format_card(it, page, edit)
            else:
                edit = make_textarea(
                    widget_text,
                    placeholder="显示在控件上的文本 / 选项 / 数值范围…",
                    min_height=72,
                )
                edit.textChanged.connect(
                    lambda: self._commit(
                        lambda: it.set_page_field("widgetText", edit.toPlainText()))
                )
                card.add_widget(edit)

            fs = make_int(
                int(float(rec.get("widgetFontSize",
                                  WIDGET_DEFAULTS["widgetFontSize"]))),
                6, 200, 1, suffix=" pt", tooltip="控件字号（pt）")
            fs.valueChanged.connect(
                lambda v: self._commit(
                    lambda: it.set_page_field("widgetFontSize", int(v)))
            )
            card.add_row(("字体", self._widget_family_combo(it)), ("字号", fs))

            fg = ColorField(parse_color(str(rec.get(
                "widgetColor", WIDGET_DEFAULTS["widgetColor"]))))
            fg.colorChanged.connect(
                lambda c: self._commit(
                    lambda: it.set_page_field("widgetColor", color_str(c)))
            )
            bg = ColorField(parse_color(str(rec.get(
                "widgetBackground", WIDGET_DEFAULTS["widgetBackground"]))))
            bg.colorChanged.connect(
                lambda c: self._commit(
                    lambda: it.set_page_field("widgetBackground", color_str(c)))
            )
            card.add_row(("文字色", fg), ("背景色", bg))

            hints = {
                "textedit": "只读多行文本，可滚动、选中、复制。",
                "lineedit": "单行输入框，文本即初始内容。",
                "checkbox": "文本是勾选框标题，留空显示「选项」。",
                "combobox": "用上方列表逐项增删改：双击选项改文字，＋ 新增 / － 删除 / "
                            "↑↓ 调整顺序；选项仍按行保存在 widgetText，留空显示「选项 1」。",
                "pushbutton": "文本是按钮标题，留空显示「按钮」。",
                "label": "文本是标签文字，留空显示「标签」。",
                "spinbox": "每行一个 key=value：min= / max= / value=；"
                           "缺省 0 / 99 / min，超出范围自动收敛。"
                           "「数值格式」卡片的格式类型 / 小数位 / 字符域长度 / 自动补零"
                           "也是 widgetText 的 key=value 行（notation / decimals / width / "
                           "zeropad），缺省不写键，与原始文本框双向同步。",
                "progressbar": "每行一个 key=value：min= / max= / value= / "
                               "orientation=horizontal|vertical；"
                               "缺省 0 / 100 / 中值 / 横向。",
                "slider": "同进度条，可加 orientation=；运行态可拖动，"
                          "标签推值会调用控件的 setValue。",
            }
            card.add_hint(hints.get(cur, "") +
                          " 这些字段都在 page JSON 顶层，与旧 Core 同构"
                          "（widgetFontFamily 为可选键，选「（默认字体）」即不写具体字体）；"
                          "运行预览会挂载对应的真实 Qt 控件，字体族同步生效。")
            return "widget", "控件", page

        if it.TYPE == "group":
            page = PropertyPage()
            card = self._card(page, "组成员")
            listing = QListWidget()
            listing.setObjectName("propMemberList")
            listing.setFixedHeight(120)
            for cid in it.children_ids:
                child = self.scene.find_item(cid) if self.scene is not None else None
                label = child.get_name() if child is not None else f"(缺失 {cid})"
                listing.addItem(f"{cid:>5}   {label}")
            card.add_widget(listing)
            return "members", "组成员", page

        if it.TYPE in ("line", "triangle", "polygon", "polyline", "path",
                       "bezier"):
            page = PropertyPage()
            card = self._card(page, "顶点几何")
            verts = it.page_record().get("vertices") or []
            if it.TYPE == "line":
                text = (f"起点 {it.page_record().get('head_pos')}  "
                        f"终点 {it.page_record().get('end_pos')}")
            elif it.TYPE == "bezier":
                text = "4 个控制点 P0 / C1 / C2 / P3（场景绝对坐标）"
            elif it.TYPE == "polyline":
                text = f"{len(verts)} 个折点，开放折线（不闭合、不填充）"
            else:
                text = f"{len(verts)} 个顶点（场景绝对坐标）"
            card.add_row(("几何", make_value_label(text)))
            card.add_hint("顶点在 page JSON 里已烘焙 rotate，"
                          "属性面板不提供逐点编辑（避免与 Qt 几何不同步）。")
            if it.TYPE == "polyline":
                card.add_hint("折线在画布上连续左键加点、右键结束；"
                              "移动 / 旋转 / 缩放会同步变换全部折点。")
            if it.TYPE == "bezier":
                card.add_hint("贝塞尔曲线在画布上四击落子；path_segments 是含 "
                              "c1/c2 的精确真值，vertices 只是旧 Core 的折线兜底。"
                              "移动 / 旋转 / 缩放会同步变换全部控制点。")
            return "vertices", "顶点", page
        return None

    def _add_spin_format_card(self, it, page: PropertyPage, textarea) -> None:
        """spinbox「数值格式」卡片：格式类型 / 小数位 / 字符域长度 / 自动补零。

        四项都是 ``widgetText`` 的 key=value 行，与上方原始文本框双向同步：
        改卡片 → ``set_spin_format`` 增量写回并刷新文本框；改文本框 → 刷新卡片
        各控件回显。缺省值由 ``set_spin_format`` 删行，不补键。所有编辑走
        ``_commit``（一个撤销点、一次细粒度广播），只写 ``_page``、不碰几何。
        """
        card = self._card(page, "数值格式")

        def current_text() -> str:
            return str(it.page_record().get(
                "widgetText", WIDGET_DEFAULTS["widgetText"]) or "")

        fmt = widget_spin_format(current_text())

        notation = QComboBox()
        notation.setObjectName("spinNotation")
        for key in SPIN_NOTATION_KEYS:
            notation.addItem(SPIN_NOTATION_LABELS[key], key)
        notation.setCurrentIndex(notation.findData(fmt.notation))

        decimals = make_int(fmt.decimals, 0, 6, 1, tooltip="小数点后位数（0 = 整数）")
        decimals.setObjectName("spinDecimals")
        width = make_int(fmt.width, 0, 40, 1, tooltip="显示最小宽度，0 = 不限制")
        width.setObjectName("spinWidth")
        zeropad = make_check("自动补零", fmt.zeropad,
                             tooltip="宽度不足时左侧补 0（否则补空格）")
        zeropad.setObjectName("spinZeroPad")
        cap_label = make_value_label("")
        cap_label.setObjectName("spinCapacity")

        card.add_row(("格式类型", notation), ("小数位", decimals))
        card.add_row(("字符域长度", width), ("补零", zeropad))
        card.add_row(("有效范围", cap_label))
        card.add_hint("格式类型 / 小数位 / 字符域长度 / 自动补零写在 widgetText 的 "
                      "notation / decimals / width / zeropad 行，缺省不写键；"
                      "设了字符域长度后上下限由长度与小数位对称推导（含负号，可输负数），"
                      "手写 min/max 时取较保守的一侧。")

        widgets = (notation, decimals, width, zeropad)

        def refresh_from_text(text: str) -> None:
            f = widget_spin_format(text)
            for w in widgets:
                w.blockSignals(True)
            try:
                notation.setCurrentIndex(notation.findData(f.notation))
                decimals.setValue(f.decimals)
                width.setValue(f.width)
                zeropad.setChecked(f.zeropad)
            finally:
                for w in widgets:
                    w.blockSignals(False)
            rng = f"{f.minimum:g} ~ {f.maximum:g}"
            if f.capacity_maximum is None:
                cap_label.setText(f"{rng}（沿用 max）")
            elif f.maximum < f.capacity_maximum:
                cap = f"{f.capacity_maximum:.{f.decimals}f}"
                cap_label.setText(f"{rng}（手写上限，字符域容量 {cap}）")
            else:
                cap_label.setText(f"{rng}（按字符域对称推导）")

        def write(key: str, value) -> None:
            new_text = set_spin_format(current_text(), **{key: value})
            textarea.blockSignals(True)
            try:
                textarea.setPlainText(new_text)
            finally:
                textarea.blockSignals(False)
            self._commit(lambda: it.set_page_field("widgetText", new_text))
            # 上面为同步文本框 block 了 textChanged，这里显式刷新只读上限标签
            refresh_from_text(new_text)

        notation.currentIndexChanged.connect(
            lambda _i: write("notation", str(notation.currentData())))
        decimals.valueChanged.connect(
            lambda v: write("decimals", int(v)))
        width.valueChanged.connect(
            lambda v: write("width", int(v)))
        zeropad.toggled.connect(
            lambda v: write("zeropad", "1" if v else "0"))
        # 文本框手改 → 卡片回显（文本框自身已在控件页连过 _commit）
        textarea.textChanged.connect(
            lambda: refresh_from_text(textarea.toPlainText()))
        refresh_from_text(current_text())

    def _pick_image(self, it, path_edit) -> None:
        file_name, _ = QFileDialog.getOpenFileName(
            self, "选择图片", "", "图片 (*.png *.jpg *.jpeg *.bmp *.svg)"
        )
        if not file_name:
            return
        name = QFileInfo(file_name).fileName()
        self._commit(lambda: it.set_page_field("image_path", name))
        path_edit.setText(name)

    # ------------------------------------------------------------------
    # 空选中 / 多选
    # ------------------------------------------------------------------
    def _build_scene(self) -> None:
        page = PropertyPage()
        card = self._card(page, "页面")
        scene = self.scene
        count = len(scene.all_items()) if scene is not None else 0
        card.add_row(("图元数", make_value_label(str(count))))
        if scene is not None:
            r = scene.view_scene_rect()
            card.add_row(("保存视图", make_value_label(
                f"{r.x():.0f}, {r.y():.0f}  {r.width():.0f}×{r.height():.0f}")))
            bg = ColorField(scene.backgroundBrush().color())
            bg.colorChanged.connect(
                lambda c: self._scene_background(c)
            )
            card.add_row(("背景色", bg))
        card.add_hint("背景色随 page JSON 的 backgroundColor 字段保存。")
        self._add_page("scene", "页面属性", page)

    def _scene_background(self, color: QColor) -> None:
        if self.scene is None:
            return
        self.scene.set_background(color)
        self.scene.notify_edit(None)
        self.itemEdited.emit(None)

    # ------------------------------------------------------------------
    # 多选：共同属性批量编辑
    # ------------------------------------------------------------------
    #: 字段取值不一致时的标签后缀（与「多值」占位下拉一起提示用户）
    MULTI_MIXED_MARK = "＊"
    _MULTI_MIXED_TEXT = "（多值 · 选择以统一）"

    @staticmethod
    def _multi_uniform(items, getter):
        """返回 ``(是否全部一致, 代表值)``；代表值取首项，供控件回显。"""
        if not items:
            return True, None
        first = getter(items[0])
        for it in items[1:]:
            if getter(it) != first:
                return False, first
        return True, first

    def _multi_commit(self, items, apply) -> None:
        """把一次编辑写到全部选中图元：一个撤销点、一次细粒度广播。

        走 ``notify_edit(None, ids=...)`` 而不是逐项发信号，撤销栈只记一条；
        与单选 ``_commit`` 一样直写 ``_page``，不碰几何 / 不产生额外字段。
        """
        if self._updating or not items:
            return
        changed: list[int] = []
        for it in items:
            if not hasattr(it, "set_page_field"):
                continue
            apply(it)
            changed.append(it.item_id)
        if changed and self.scene is not None:
            self.scene.notify_edit(None, ids=changed)
        self.itemEdited.emit(self._target)

    @staticmethod
    def _mixed_tip(extra: str = "") -> str:
        text = ("标 ＊ 的字段在打开面板时取值不一致；输入新值会统一写入所有"
                "选中图元，标记在下次切换选中后刷新。")
        return text + (" " + extra if extra else "")

    def _mlabel(self, name: str, mixed: bool) -> str:
        return name + (self.MULTI_MIXED_MARK if mixed else "")

    def _multi_caption(self, card, mixed_names: list[str]) -> None:
        if mixed_names:
            card.set_badge(f"{len(mixed_names)} 项多值")
            card.add_hint(self._mixed_tip())

    def _multi_num(self, items, getter, setter, *, minimum, maximum,
                   step=1, decimals=0, tooltip=""):
        """数值字段：整数 / 浮点 spinbox，多值时保留首项值并标 ＊。"""
        uniform, raw = self._multi_uniform(items, getter)
        mixed = not uniform
        value = float(raw) if raw is not None else 0.0
        if decimals:
            widget = make_double(value, minimum, maximum, step, decimals,
                                 tooltip=tooltip)
            cast = float
        else:
            widget = make_int(int(value), int(minimum), int(maximum), int(step),
                              tooltip=tooltip)
            cast = int
        widget.valueChanged.connect(
            lambda v, s=setter, c=cast: self._multi_commit(
                items, lambda it: s(it, c(v))))
        if mixed:
            widget.setToolTip(self._mixed_tip(tooltip))
        return widget, mixed

    def _multi_color(self, items, key: str, default: str):
        uniform, raw = self._multi_uniform(
            items, lambda it: it.style_value(key, default))
        mixed = not uniform
        widget = ColorField(parse_color(str(raw if raw is not None else default)))
        widget.colorChanged.connect(
            lambda c, k=key: self._multi_commit(
                items, lambda it: it.set_style_value(k, color_str(c))))
        if mixed:
            widget.setToolTip(self._mixed_tip())
        return widget, mixed

    @staticmethod
    def _is_checked_state(state) -> bool:
        """``stateChanged`` 的载荷可能是 int 或 Qt.CheckState，统一判定。"""
        return getattr(state, "value", state) == 2

    def _multi_bool(self, items, getter, setter):
        """三态复选框：多值时半选，点一下统一写入 True / False。"""
        uniform, raw = self._multi_uniform(items, getter)
        mixed = not uniform
        widget = make_check("", bool(raw))
        widget.setTristate(True)
        # PySide6 的 setCheckState 只收 Qt.CheckState 枚举，传 int 会 TypeError
        widget.setCheckState(
            Qt.CheckState.PartiallyChecked if mixed else
            (Qt.CheckState.Checked if raw else Qt.CheckState.Unchecked))
        widget.stateChanged.connect(
            lambda state, s=setter: self._multi_commit(
                items, lambda it: s(it, self._is_checked_state(state))))
        if mixed:
            widget.setToolTip(self._mixed_tip())
        return widget, mixed

    def _multi_combo(self, items, key: str, choices, normalize, *,
                     object_name: str = ""):
        """枚举下拉：多值时把「（多值 · 选择以统一）」插到首项并选中。"""
        uniform, raw = self._multi_uniform(
            items, lambda it: normalize(it.style_value(key)))
        mixed = not uniform
        combo = QComboBox()
        if object_name:
            combo.setObjectName(object_name)
        for data, label in choices:
            combo.addItem(label, data)
        if mixed:
            combo.insertItem(0, self._MULTI_MIXED_TEXT, None)
            combo.setCurrentIndex(0)
        else:
            idx = combo.findData(raw)
            combo.setCurrentIndex(idx if idx >= 0 else 0)

        def on_changed(_index) -> None:
            if self._updating:
                return
            data = combo.currentData()
            if data is None:            # 占位项本身不提交
                return
            self._multi_commit(items, lambda it: it.set_style_value(key, data))
            if combo.count() and combo.itemData(0) is None:
                combo.blockSignals(True)
                combo.removeItem(0)
                combo.blockSignals(False)

        combo.currentIndexChanged.connect(on_changed)
        if mixed:
            combo.setToolTip(self._mixed_tip())
        return combo, mixed

    def _multi_font_family(self, items):
        """文本字体族：复用单选页的下拉构建（字体预览 / 剔除 GDI 位图字体）。"""
        uniform, raw = self._multi_uniform(
            items, lambda it: normalize_font_family(
                it.style_value("font_family", FONT_FAMILY_DEFAULT)))
        mixed = not uniform
        combo = self._make_family_combo(
            str(raw or FONT_FAMILY_DEFAULT), allow_default=False)
        combo.setObjectName("multiFontFamily")
        if mixed:
            combo.insertItem(0, self._MULTI_MIXED_TEXT, None)
            combo.setCurrentIndex(0)
        else:
            idx = combo.findData(raw)
            combo.setCurrentIndex(idx if idx >= 0 else 0)

        def on_changed(_index) -> None:
            if self._updating:
                return
            family = combo.currentData()
            if family is None:
                return
            value = normalize_font_family(str(family))
            self._multi_commit(
                items, lambda it: it.set_style_value("font_family", value))
            if combo.itemData(0) is None:
                combo.blockSignals(True)
                combo.removeItem(0)
                combo.blockSignals(False)

        combo.currentIndexChanged.connect(on_changed)
        if mixed:
            combo.setToolTip(self._mixed_tip())
        return combo, mixed

    def _page_multi_common(self, items) -> PropertyPage:
        """所有选中图元共有的可编辑属性；逐字段检测多值并统一写入。"""
        page = PropertyPage()

        def row(card, name, mixed, widget, bucket):
            if mixed:
                bucket.append(name)
            card.add_row((self._mlabel(name, mixed), widget))

        # --- 显示与层级 -------------------------------------------------
        state = self._card(page, "显示与层级")
        bucket: list[str] = []
        vis, m = self._multi_bool(items, lambda it: it.get_visibility(),
                                  lambda it, v: it.set_visibility(v))
        lock, ml = self._multi_bool(items, lambda it: it.is_locked(),
                                    lambda it, v: it.set_locked(v))
        vis.setObjectName("multiVisible")
        lock.setObjectName("multiLocked")
        state.add_row((self._mlabel("显示", m), vis),
                      (self._mlabel("锁定", ml), lock))
        if m:
            bucket.append("显示")
        if ml:
            bucket.append("锁定")
        zbox, mz = self._multi_num(
            items, lambda it: float(it.zValue()),
            lambda it, v: it.set_page_field("zValue", float(v)),
            minimum=-100000, maximum=100000, step=1, tooltip="层级；数值越大越靠前")
        zbox.setObjectName("multiZ")
        row(state, "层级 Z", mz, zbox, bucket)
        self._multi_caption(state, bucket)

        # --- 描边与填充 -------------------------------------------------
        appearance = self._card(page, "描边与填充")
        bucket = []
        stroke, m = self._multi_color(items, "stroke", "#000000")
        width, mw = self._multi_num(
            items, lambda it: int(float(it.style_value("strokeWidth", 2))),
            lambda it, v: it.set_style_value("strokeWidth", int(v)),
            minimum=0, maximum=64, step=1, tooltip="描边宽度，0 表示不描边")
        stroke.setObjectName("multiStroke")
        width.setObjectName("multiStrokeWidth")
        appearance.add_row((self._mlabel("描边色", m), stroke),
                           (self._mlabel("线宽", mw), width))
        if m:
            bucket.append("描边色")
        if mw:
            bucket.append("线宽")
        fill_color, mc = self._multi_color(items, "fill_color", "#ffffff")
        fill, mf = self._multi_bool(
            items, lambda it: bool(it.style_value("fill", False)),
            lambda it, v: it.set_style_value("fill", bool(v)))
        fill_color.setObjectName("multiFillColor")
        fill.setObjectName("multiFill")
        appearance.add_row((self._mlabel("填充色", mc), fill_color),
                           (self._mlabel("填充", mf), fill))
        if mc:
            bucket.append("填充色")
        if mf:
            bucket.append("填充")
        fill_style, mfs = self._multi_combo(
            items, "fill_style",
            [(key, BRUSH_STYLE_LABELS[key]) for key in BRUSH_STYLE_KEYS],
            normalize_brush_style, object_name="multiFillStyle")
        opacity, mo = self._multi_num(
            items, lambda it: int(it.style_value("opacity", 255)),
            lambda it, v: it.set_style_value("opacity", int(v)),
            minimum=0, maximum=255, step=1, tooltip="0 全透明，255 完全不透明")
        opacity.setObjectName("multiOpacity")
        appearance.add_row((self._mlabel("填充样式", mfs), fill_style),
                           (self._mlabel("不透明度", mo), opacity))
        if mfs:
            bucket.append("填充样式")
        if mo:
            bucket.append("不透明度")
        # 圆角只给支持圆角的图元类型显示（与单选「外观」页同一口径）
        rounded = ("rect", "circle", "text", "image", "checkbox", "widget")
        if items and all(it.TYPE in rounded for it in items):
            radius, mr = self._multi_num(
                items, lambda it: int(float(it.style_value("cornerRadius", 0))),
                lambda it, v: it.set_style_value("cornerRadius", float(v)),
                minimum=0, maximum=9999, step=1, tooltip="圆角半径（场景单位）")
            row(appearance, "圆角", mr, radius, bucket)
        appearance.add_hint("未编辑的字段保持原值；一次改动写入全部选中图元，"
                            "page JSON 里已有的其它字段不会被重排。")
        self._multi_caption(appearance, bucket)

        # --- 全为文本图元时才给字体 / 字号 / 对齐 ------------------------
        if items and all(it.TYPE == "text" for it in items):
            text = self._card(page, "文本")
            bucket = []
            family, mf = self._multi_font_family(items)
            size, ms = self._multi_num(
                items, lambda it: int(float(it.style_value("font_size", 10))),
                lambda it, v: it.set_style_value("font_size", int(v)),
                minimum=4, maximum=200, step=1, tooltip="字体大小（pt）")
            size.setObjectName("multiFontSize")
            text.add_row((self._mlabel("字体", mf), family),
                         (self._mlabel("字号", ms), size))
            if mf:
                bucket.append("字体")
            if ms:
                bucket.append("字号")
            align, ma = self._multi_combo(
                items, "text_align",
                [(key, TEXT_ALIGN_LABELS[key]) for key in TEXT_ALIGN_KEYS],
                normalize_text_align, object_name="multiTextAlign")
            row(text, "对齐", ma, align, bucket)
            text.add_hint("批量改字体 / 字号后，每个文本图元会各自按自己的文字"
                          "重算边框背景，中心与旋转支点保持不动。")
            self._multi_caption(text, bucket)
        return page

    def _page_multi_summary(self, items) -> PropertyPage:
        page = PropertyPage()
        card = self._card(page, "选择概要")
        actual = [it for it in items if hasattr(it, "TYPE")]
        kinds: dict[str, int] = {}
        for it in actual:
            kinds[it.TYPE] = kinds.get(it.TYPE, 0) + 1
        card.add_row(("数量", make_value_label(str(len(items)))),
                     ("类型数", make_value_label(str(len(kinds)))))
        detail = "  ".join(f"{TYPE_LABELS.get(k, k)}×{v}" for k, v in
                           sorted(kinds.items(), key=lambda kv: -kv[1])[:8])
        card.add_row(("类型分布", make_value_label(detail or "—")))
        if actual:
            zs = [it.zValue() for it in actual]
            card.add_row(("Z 范围", make_value_label(f"{min(zs):g} ~ {max(zs):g}")))
        card.add_hint("「共同属性」页可一次修改所有选中图元的共有属性；"
                      "要看或编辑具体某个图元，请单独点选它或在图层树里定位。")
        self._add_page("multi_summary", "选择概要", page)
        return page

    def _build_multi(self, items) -> None:
        actual = [it for it in items if hasattr(it, "TYPE")]
        # 「共同属性」固定在第一页：默认打开即可批量编辑。对象名沿用 "multi"，
        # 既有门禁 stack.widget(0).objectName() == "multi" 因此不受影响。
        self._add_page("multi", "共同属性", self._page_multi_common(actual))
        self._page_multi_summary(items)
