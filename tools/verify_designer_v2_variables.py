"""Designer_V2 变量管理门禁。

运行::

    .venv/Scripts/python.exe tools/verify_designer_v2_variables.py

红线：
1. 变量表数据只写入 page JSON 顶层 ``variables``，不碰任何图元字段；
2. 未编辑变量时页面逐字段 round-trip 零改动，也不产生 ``variables`` 键；
3. 变量增删改走 ``_do`` / ``variablesChanged`` 统一提交，撤销 / 重做能回灌；
4. CSV 导出再导入字段不丢（组列支持 ``A.B`` 嵌套路径）；
4+. OPC UA 节点结构 JSON 可导入：类型经 OPCUA_TYPE_MAP 映射、地址取
   node_id、writable 映射 access、Object 树保留为嵌套变量组，合成结构体
   成员挂 ``members`` 随变量落盘；
4++. 变量管理是**单张树形表格**（第一列名称可展开：组 / 数组元素 / 结构体
   成员派生行）；变量身份是**全路径**（组路径.变量名），不同组允许同名；
4+++. 绑定页「…」弹变量选择器：组树 + 数组元素明细 + 搜索 + 类型过滤，
   选中的全路径 tag（含 path[i] / path[i,j] / path.member）回写进绑定；
4++++. 多维数组：``array_dims`` 存闭区间对（``[0,19,0,9]``），长度 =
   类型字节数 × 元素总数，OPC UA ``ArrayDimensions`` 导入即还原维度，
   表格与选择器递归展开成 ``path[i,j]``；
4+++++. OPC UA 自定义结构体（UDT / 枚举）：浏览层读限定的 DataType 名
   （如 ``标签通讯.ST_AlarmShow``）与 DataType NodeId，导出 JSON 带上；
   变量表的 type 不再是白名单，自定义名原样保留、长度可手填；
4++++++. CODESYS 数组 / 长度口径：``name[i]`` 真子节点推断 ``array_dims``，
   元素与 ``Dimensions`` / ``IndexMin`` / ``IndexMax`` 不当独立变量或成员；
   枚举映射 Int16、长 URI 取末段；字符串长度取快照字符数、UDT 按成员
   汇总×元素数；结构体成员挂在元素行下（``path[i].member``）；
5. 可绑定属性是白名单：线宽 / 描边色 / 不透明度 / 圆角不开放绑定；
6. 属性面板绑定页的 tag 是**可编辑下拉**：候选来自变量管理界面（全路径），
   存量自由字符串 tag 仍显示且不被变量表改动清掉，选「（不绑定）」即清除。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from collections import Counter

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QDialogButtonBox, QDoubleSpinBox, QPushButton,
    QTableWidget, QTreeWidgetItem,
)

from Designer_V2.CoreQGraphics.g_binding import (  # noqa: E402
    EVENT_FIELDS, WRITABLE_FIELDS, compatible_types, normalize_binding,
)
from Designer_V2.CoreQGraphics.g_scene import GraphicsScene  # noqa: E402
from Designer_V2.CoreQGraphics.runtime import RuntimeStage  # noqa: E402
from Designer_V2.CoreQGraphics.ui import DesignerWindow  # noqa: E402
from Designer_V2.CoreQGraphics.ui.variable_manager import (  # noqa: E402
    ALL_GROUP, COLUMNS, GROUP_ROLE, KIND_ROLE, PATH_ROLE, REF_ROLE,
    VIEW_COLUMNS,
)
from Designer_V2.CoreQGraphics.ui.variable_picker import (  # noqa: E402
    VAR_ROLE, VariablePickerDialog,
)
from Designer_V2.CoreQGraphics.variable_model import (  # noqa: E402
    VariableStore, canonical_poll, count_binding_refs, display_value,
    normalize_variable, parse_value,
)

FAILURES: list[str] = []


def check(name: str, cond, detail="") -> None:
    ok = bool(cond)
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def _iter_items(item) -> list:
    """递归收集 QTreeWidgetItem 自身 + 全部后代。"""
    out = [item]
    for i in range(item.childCount()):
        out.extend(_iter_items(item.child(i)))
    return out


def _tree_items(tree) -> list:
    out: list = []
    for i in range(tree.topLevelItemCount()):
        out.extend(_iter_items(tree.topLevelItem(i)))
    return out


def open_binding_page(panel) -> None:
    """切到「变量绑定」页再查控件。

    属性面板的页是懒加载的（``_register_lazy_page``）：``update_for_selected``
    之后只有当前页的控件在对象树里，不切页 ``findChild`` 一定拿到 None。
    """
    panel._select_page("bindings")


def close_quietly(win) -> None:
    """关窗时先清脏，避免「未保存的修改」确认框在离屏环境里卡死自动化。"""
    scene = getattr(win, "scene", None)
    if scene is not None:
        for it in scene.all_items():
            it.mark_clean()
        if hasattr(scene, "_modified"):
            scene._modified = False
    win.close()


def _var_rows(dock) -> list:
    """树形表格里的真实变量行。"""
    return [it for it in _tree_items(dock.table)
            if it.data(0, KIND_ROLE) == "var"]


def _row_path(dock, row_item) -> str:
    return str(row_item.data(0, PATH_ROLE) or "")


def make_page(path: str, with_variables: bool = True) -> dict:
    """造一页最小可保存页面；用 scene 自己生成图元记录，避免手搓字段。"""
    scene = GraphicsScene()
    scene.create_item("text", (100.0, 200.0))
    scene.mark_saved()
    data = scene.page_data()
    if with_variables:
        data["variables"] = {"groups": [{
            "id": "g1", "name": "变量组_1",
            "variables": [{
                "id": "v1", "name": "speed", "connection": "连接_1",
                "type": "Int16", "address": "4x.0", "poll_ms": "100ms",
                "high_limit": "100", "high_alarm": True,
            }],
        }]}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)
    return data


def main() -> int:
    app = QApplication.instance() or QApplication([])

    print("\n[1] 字段规范化 / 显示解析")
    var = normalize_variable({"name": " t1 ", "type": "unknown",
                              "array_count": 0, "length": "4",
                              "high_alarm": "开", "linear": 1,
                              "poll_ms": "1000ms", "plc_max": "3.5"})
    check("自定义类型名保留（含命名空间前缀）", var["type"] == "unknown", var["type"])
    check("空类型回退 Int16", normalize_variable({"type": "  "})["type"] == "Int16")
    check("超长类型名截断", len(normalize_variable({"type": "X" * 200})["type"]) == 80)
    check("名称去空白", var["name"] == "t1")
    check("数组数量下限 1", var["array_count"] == 1)
    check("长度转整数", var["length"] == 4)
    check("布尔开→True", var["high_alarm"] is True)
    check("数值 1→True", var["linear"] is True)
    check("1000ms→1s", var["poll_ms"] == "1s", var["poll_ms"])
    check("浮点字段", var["plc_max"] == 3.5)
    check("显示开", display_value("high_alarm", True) == "开")
    check("解析只读", parse_value("access", "只读") == "r")
    check("解析非法数值回退", parse_value("length", "abc") == 2)
    check("未限制原样", canonical_poll("<不采集>") == "<不采集>")

    print("\n[2] 模型 CRUD / 路径唯一性 / CSV")
    store = VariableStore()
    store.load({"groups": [{"id": "g1", "name": "组1", "variables": [
        {"id": "v1", "name": "a", "address": "4x.0"}]}]})
    group = store.group("g1")
    check("装载已有变量", group is not None and len(group["variables"]) == 1)
    check("缺省字段补齐", group["variables"][0]["poll_ms"] == "100ms")
    check("路径拼接", store.path_of(group, group["variables"][0]) == "组1.a")
    check("同路径拒绝", not store.unique_path("组1.A"))
    check("排除自身可重报", store.unique_path("组1.a", "v1"))
    check("别组同名路径唯一", store.unique_path("组2.a"))
    store.set_value("g1", 0, "address", "MW100")
    check("字段写入", store.group("g1")["variables"][0]["address"] == "MW100")
    store.add_variable("g1", "b")
    check("新增变量", len(store.group("g1")["variables"]) == 2)
    try:
        store.set_value("g1", 0, "name", "b")
        check("同组重名抛异常", False)
    except ValueError:
        check("同组重名抛异常", True)
    # 不同组允许同名：路径不同即合法
    g2 = store.add_group("组2")
    var2 = store.add_variable(g2["id"], "b")
    check("跨组同名允许", var2["name"] == "b"
          and store.path_of(g2, var2) == "组2.b")
    store.apply_batch("g1", [0, 1], {"poll_ms": "500ms", "connection": ""})
    check("批量只改非空字段", all(
        v["poll_ms"] == "500ms" for v in store.group("g1")["variables"]))
    store.remove_variables("g1", [0])
    check("删除变量", [v["name"] for v in store.group("g1")["variables"]] == ["b"])

    with tempfile.TemporaryDirectory() as tmp:
        csv_path = os.path.join(tmp, "vars.csv")
        rows = store.export_csv(csv_path)
        check("CSV 导出行数", rows == 2, str(rows))
        second = VariableStore()
        added, skipped = second.import_csv(csv_path)
        check("CSV 导入", added == 2 and skipped == 0, f"{added}/{skipped}")
        imported = {p: v for p, v in (
            (second.path_of(g, v), v) for g, _, v in second.iter_variables())}
        check("CSV 字段无损",
              imported["组1.b"]["poll_ms"] == "500ms"
              and imported["组2.b"]["name"] == "b"
              and set(imported) == {"组1.b", "组2.b"})
        added2, skipped2 = second.import_csv(csv_path)
        check("CSV 同路径跳过", added2 == 0 and skipped2 == 2)

        print("\n[3] 页面零污染 round-trip")
        plain_path = os.path.join(tmp, "plain.json")
        original = make_page(plain_path, with_variables=False)
        win = DesignerWindow(plain_path)
        check("无变量页不建键", win.scene.variables() is None)
        check("Dock 初始为空", win.variables.table.topLevelItemCount() == 0)
        check("Dock 对象名", win.variables.objectName() == "coreQgVariables")
        check("底部与属性页 tab 合并",
              win.variables in win.tabifiedDockWidgets(win.property_dock))
        check("页面数据零改动", win.scene.page_data() == original)
        win.scene.save_page()
        with open(plain_path, "r", encoding="utf-8") as f:
            check("存盘字节零改动", json.load(f) == original)
        check("未编辑不标脏", not win.scene.is_modified())

        print("\n[4] Dock 装配 / 编辑 / 撤销重做")
        var_path = os.path.join(tmp, "with_vars.json")
        make_page(var_path, with_variables=True)
        win2 = DesignerWindow(var_path)
        dock = win2.variables
        check("变量灌入表格", len(_var_rows(dock)) == 1)
        group_rows = [it for it in _tree_items(dock.table)
                      if it.data(0, KIND_ROLE) == "group"]
        check("组行显示", any(it.text(0) == "变量组_1" for it in group_rows))
        check("变量行路径", _row_path(dock, _var_rows(dock)[0]) == "变量组_1.speed")
        check("动作齐备", all(k in win2.actions for k in (
            "toggle_variables", "var_add_group", "var_add", "var_delete",
            "var_batch", "var_import", "var_import_json", "var_export")))

        # 菜单添加变量：Dock 改模型 -> 主窗口写 header + 记撤销点
        win2._do("var_add")
        check("添加后 2 行", len(_var_rows(dock)) == 2)
        check("写入页面顶层", len(win2.scene.variables()["groups"][0]["variables"]) == 2)
        check("标脏", win2.scene.is_modified())
        check("可撤销", win2.history.can_undo())

        win2._do("undo")
        check("撤销回到 1 行", len(_var_rows(dock)) == 1)
        check("撤销后页面同步", len(win2.scene.variables()["groups"][0]["variables"]) == 1)
        win2._do("redo")
        check("重做回到 2 行", len(_var_rows(dock)) == 2)

        # 单元格编辑：地址列（setText 触发 itemChanged → store）
        addr_col = VIEW_COLUMNS.index("address")
        target = _var_rows(dock)[0]
        target.setText(addr_col, "MW200")
        check("单元格改值入模型", dock.store.group("g1")["variables"][0]["address"] == "MW200")
        check("单元格改值入页面",
              win2.scene.variables()["groups"][0]["variables"][0]["address"] == "MW200")
        win2._do("undo")
        check("编辑可撤销",
              win2.scene.variables()["groups"][0]["variables"][0]["address"] == "4x.0")

        # 组改名 → 变量路径跟着变
        dock.store.rename_group("g1", "GVL_HMI")
        dock._refill()
        check("组改名后路径刷新",
              _row_path(dock, _var_rows(dock)[0]) == "GVL_HMI.speed")
        dock.store.rename_group("g1", "变量组_1")
        dock._refill()

        print("\n[5] 绑定引用 / 属性面板候选（全路径）")
        item = win2.scene.create_item("text", (10.0, 20.0))
        item.set_binding("context", "变量组_1.speed")
        win2._sync_variable_ui()
        refs_col = VIEW_COLUMNS.index("refs")
        check("引用统计", count_binding_refs(win2.scene.all_items())["变量组_1.speed"] == 1)
        check("引用列显示",
              _var_rows(dock)[0].text(refs_col) == "1",
              _var_rows(dock)[0].text(refs_col))
        check("属性面板候选为全路径",
              "变量组_1.speed" in win2.property_panel._variable_names)
        check("图元字段未被变量表污染",
              "variables" not in item.to_page_record())

        # 再存一次：variables 与绑定共存，且只多这一个顶层键
        win2.scene.save_page()
        with open(var_path, "r", encoding="utf-8") as f:
            saved = json.load(f)
        check("保存后保留变量表", "variables" in saved)
        check("保存后保留绑定",
              saved["items"][-1].get("bindings", {}).get("context", {}).get("tag")
              == "变量组_1.speed")

        print("\n[6] 绑定白名单 / 变量下拉")
        from Designer_V2.CoreQGraphics.g_binding import (
            BINDABLE_PROPERTIES, BY_KEY, bindables_for, iter_page_bindings,
        )
        keys = {p.key for p in BINDABLE_PROPERTIES}
        check("关键属性开放绑定",
              {"context", "checked", "visible", "appearance",
               "font_size", "widgetText", "widgetValue"} <= keys)
        for retired in ("stroke", "strokeWidth", "opacity", "cornerRadius"):
            check(f"{retired} 不在白名单", retired not in BY_KEY
                  and all(p.key != retired for p in bindables_for("rect")))
        item.set_binding("opacity", "变量组_1.speed")   # 绕过面板直写非法键
        check("非白名单字段拒写", "bindings" not in item.to_page_record()
              or "opacity" not in (item.to_page_record().get("bindings") or {}))
        bound_fields = [f for f, _ in iter_page_bindings(item.to_page_record())]
        check("运行态遍历跳过非白名单",
              "opacity" not in bound_fields and bound_fields == ["context"],
              str(bound_fields))

        win3 = DesignerWindow(var_path)
        panel = win3.property_panel
        text_item = win3.scene.create_item("text", (10.0, 20.0))
        panel.update_for_selected(text_item)
        open_binding_page(panel)
        combo = panel.findChild(QComboBox, "bindTag_context")
        check("tag 下拉存在且可编辑",
              combo is not None and combo.isEditable(), repr(combo))
        check("下拉候选含全路径变量",
              combo.findText("变量组_1.speed") >= 0
              and combo.findText("变量组_1.变量_1") >= 0)
        check("下拉首项是不绑定", combo.itemData(0) == "")
        idx = combo.findText("变量组_1.speed")
        combo.setCurrentIndex(idx)          # 模拟用户点选
        combo.activated.emit(idx)
        check("点选变量即写入绑定",
              text_item.binding_tag("context") == "变量组_1.speed")
        combo2 = panel.findChild(QComboBox, "bindTag_context")
        combo2.setCurrentIndex(0)           # 选「（不绑定）」
        combo2.activated.emit(0)
        check("选不绑定即清除绑定", text_item.binding_tag("context") == "")

        # 存量自由字符串 tag：不在变量表里也要显示，且变量表刷新后不被清掉
        text_item.set_binding("context", "GVL_HMI.free_tag")
        panel.update_for_selected(text_item)
        combo3 = panel.findChild(QComboBox, "bindTag_context")
        check("自由 tag 回显", combo3.currentText() == "GVL_HMI.free_tag")
        panel.set_variable_names(["变量组_1.speed", "变量组_1.speed_1", "new_var"])
        check("变量表刷新后自由 tag 保留",
              combo3.currentText() == "GVL_HMI.free_tag")
        check("刷新后新变量进候选", combo3.findText("new_var") >= 0)
        check("刷新后绑定未被清掉",
              text_item.binding_tag("context") == "GVL_HMI.free_tag")

        print("\n[7] 类型约束 / 外观变化（值域→颜色）")
        from Designer_V2.CoreQGraphics.g_binding import (
            COMPATIBLE_TYPES, DEFAULT_APPEARANCE_RANGES, TEXTUAL_TYPES,
            compatible_types, match_range, normalize_binding, normalize_ranges,
        )
        check("类型兼容表覆盖全部白名单属性",
              set(COMPATIBLE_TYPES) == keys)
        check("勾选只收 Bool", compatible_types("checked") == frozenset({"Bool"}))
        check("可见性只收 Bool", compatible_types("visible") == frozenset({"Bool"}))
        check("控件数值只收数值型",
              "String" not in COMPATIBLE_TYPES["widgetValue"]
              and COMPATIBLE_TYPES["widgetValue"]
              == frozenset(compatible_types("font_size")))
        check("文本内容收 String+数值+Bool",
              compatible_types("context") == frozenset(TEXTUAL_TYPES))
        check("外观变化收数值+Bool",
              "Int16" in COMPATIBLE_TYPES["appearance"]
              and "Bool" in COMPATIBLE_TYPES["appearance"]
              and "String" not in COMPATIBLE_TYPES["appearance"])

        # ranges 规范化：非法行丢弃 / 端点交换 / 颜色统一
        norm = normalize_ranges([
            {"min": "abc", "max": 5, "stroke": "#000000", "fill_color": "#ffffff"},
            {"min": 100, "max": 0, "stroke": "red", "fill_color": 0x339966},
        ])
        check("非法行丢弃", len(norm) == 1)
        check("端点交换成闭区间", norm[0]["min"] == 0.0 and norm[0]["max"] == 100.0)
        check("颜色统一 #rrggbb", norm[0]["stroke"] == "#ff0000"
              and norm[0]["fill_color"] == "#339966")
        entry = normalize_binding({"tag": "t", "apply": "color_anim",
                                   "mode": "r", "ranges": norm})
        check("normalize 保留 ranges", entry.get("ranges") == norm)
        entry2 = normalize_binding({"tag": "t", "apply": "text"})
        check("非外观绑定不带 ranges", "ranges" not in entry2)
        check("命中第一匹配区间", match_range(norm, 50) == norm[0])
        check("不命中返回 None", match_range(norm, -1) is None)
        check("Bool True 走 1", match_range(
            [{"min": 1, "max": 1, "stroke": "#000000", "fill_color": "#ffffff"}],
            True) is not None)
        check("非数值返回 None", match_range(norm, "abc") is None)

        # 面板：类型过滤 + 区间表
        panel.set_variable_names(
            ["speed", "run_flag", "title"],
            {"speed": "Int16", "run_flag": "Bool", "title": "String"})
        panel.update_for_selected(text_item)
        c_checked = panel.findChild(QComboBox, "bindTag_checked")   # text 无此行
        check("text 图元无勾选绑定行", c_checked is None)
        box = win3.scene.create_item("checkbox", (0.0, 0.0))
        panel.update_for_selected(box)
        c_checked = panel.findChild(QComboBox, "bindTag_checked")
        check("勾选下拉只列 Bool 变量",
              c_checked is not None
              and c_checked.findText("run_flag") >= 0
              and c_checked.findText("speed") < 0
              and c_checked.findText("title") < 0)
        rect = win3.scene.create_item("rect", (0.0, 0.0))
        panel.update_for_selected(rect)
        c_ctx = panel.findChild(QComboBox, "bindTag_context")  # rect 无文本行
        check("rect 无文本绑定行", c_ctx is None)
        c_app = panel.findChild(QComboBox, "bindTag_appearance")
        check("外观变化下拉列数值+Bool",
              c_app is not None
              and c_app.findText("speed") >= 0
              and c_app.findText("run_flag") >= 0
              and c_app.findText("title") < 0)
        table = panel.findChild(QTableWidget, "bindRanges_appearance")
        check("未绑 tag 区间表置灰且有缺省行",
              table is not None and not table.isEnabled()
              and table.rowCount() == len(DEFAULT_APPEARANCE_RANGES))

        idx = c_app.findText("speed")
        c_app.setCurrentIndex(idx)
        c_app.activated.emit(idx)
        app.processEvents()   # 让提交后的面板重建（singleShot(0)）生效
        table = panel.findChild(QTableWidget, "bindRanges_appearance")
        entry = rect.bindings().get("appearance", {})
        check("首绑补缺省区间",
              len(entry.get("ranges", [])) == len(DEFAULT_APPEARANCE_RANGES))
        check("绑定后区间表可用",
              table is not None and table.isEnabled())
        table.item(0, 1).setText("100")
        ranges = rect.bindings()["appearance"]["ranges"]
        check("改上限写进绑定", ranges[0]["max"] == 100.0)
        table.item(0, 1).setText("xyz")          # 非法输入
        check("非法行不写脏数据",
              rect.bindings()["appearance"]["ranges"][0]["max"] == 100.0)
        panel.update_for_selected(rect)          # 重建回显真值
        table = panel.findChild(QTableWidget, "bindRanges_appearance")
        check("重建后回显规范化值",
              table.item(0, 1).text() == "100")
        check("区间表随绑定落盘",
              rect.to_page_record().get("bindings", {})
              .get("appearance", {}).get("ranges", [])[0]["max"] == 100.0)

        print("\n[8] JSON 导入（OPC UA 节点结构 / 树形 / 结构体成员）")
        from Designer_V2.CoreQGraphics.variable_model import OPCUA_TYPE_MAP
        check("OPC UA 类型映射", OPCUA_TYPE_MAP["Double"] == "Float64"
              and OPCUA_TYPE_MAP["Float"] == "Float32"
              and OPCUA_TYPE_MAP["Boolean"] == "Bool"
              and OPCUA_TYPE_MAP["SByte"] == "Int8")

        def _var_entry(name, dtype, writable, nid, path):
            return {"name": name, "path": path, "node_id": nid,
                    "node_class": "Variable", "data_type": dtype,
                    "value": "", "writable": writable, "synthetic": False}

        opcua_payload = {
            "endpoint": "opc.tcp://192.168.1.100:4840",
            "node_id": "ns=3;s=\"gTest\"", "name": "gTest",
            "path": "CATL_Rack_system/DataBlocksGlobal/gTest",
            "node_class": "Object", "children_count": 0, "children": [],
            "variables": [
                _var_entry("lr_val", "Double", True,
                           "ns=3;s=\"gTest\".\"lr_val\"",
                           "CATL_Rack_system/DataBlocksGlobal/gTest/lr_val"),
                _var_entry("di_val", "Int16", False,
                           "ns=3;s=\"gTest\".\"di_val\"",
                           "CATL_Rack_system/DataBlocksGlobal/gTest/di_val"),
                _var_entry("b_val", "Boolean", True,
                           "ns=3;s=\"gTest\".\"b_val\"",
                           "CATL_Rack_system/DataBlocksGlobal/gTest/b_val"),
                # 同路径 + 无名：两个都该跳过
                _var_entry("lr_val", "Double", True,
                           "ns=3;s=\"gTest\".\"lr_val\"", "dup"),
                {"name": "  ", "path": "", "node_id": "ns=3;s=x",
                 "node_class": "Variable", "data_type": "Int16"},
            ],
        }
        json_path = os.path.join(tmp, "gtest_structure.json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(opcua_payload, f, ensure_ascii=False, indent=2)
        store3 = VariableStore()
        added, skipped = store3.import_json(json_path)
        check("JSON 导入计数", added == 3 and skipped == 2, f"{added}/{skipped}")
        root3 = store3.groups[0]
        check("组名取根 name", root3["name"] == "gTest")
        by_name = {v["name"]: v for v in root3["variables"]}
        check("类型映射 Double→Float64", by_name["lr_val"]["type"] == "Float64")
        check("类型映射 Boolean→Bool", by_name["b_val"]["type"] == "Bool")
        check("地址取 node_id",
              by_name["lr_val"]["address"] == "ns=3;s=\"gTest\".\"lr_val\"")
        check("连接取 endpoint",
              by_name["lr_val"]["connection"] == "opc.tcp://192.168.1.100:4840")
        check("writable→rw", by_name["lr_val"]["access"] == "rw")
        check("只读→r", by_name["di_val"]["access"] == "r")
        check("path 进备注", "gTest/di_val" in by_name["di_val"]["note"])
        check("全路径生成",
              store3.path_of(root3, by_name["lr_val"]) == "gTest.lr_val")
        added2, skipped2 = store3.import_json(json_path)
        check("JSON 重导全跳过（含重名/空名）",
              added2 == 0 and skipped2 == 5, f"{added2}/{skipped2}")

        # children 树：Object 节点成嵌套组，层级保留
        tree_payload = {"endpoint": "", "name": "tree_root", "children": [
            {"name": "folder", "node_class": "Object", "children": [
                _var_entry("nested_1", "Float", True, "ns=2;s=n1", "f/nested_1"),
                _var_entry("nested_2", "Byte", False, "ns=2;s=n2", "f/nested_2"),
            ]},
        ]}
        tree_path = os.path.join(tmp, "tree.json")
        with open(tree_path, "w", encoding="utf-8") as f:
            json.dump(tree_payload, f, ensure_ascii=False)
        store4 = VariableStore()
        added3, skipped3 = store4.import_json(tree_path)
        check("children 树递归收集", added3 == 2 and skipped3 == 0,
              f"{added3}/{skipped3}")
        root4 = store4.groups[0]
        check("树根成组", root4["name"] == "tree_root")
        folder = (root4.get("groups") or [None])[0]
        check("Object 节点成嵌套组",
              folder is not None and folder["name"] == "folder")
        check("嵌套组内变量类型与地址",
              folder["variables"][0]["type"] == "Float32"
              and folder["variables"][1]["type"] == "UInt8"
              and folder["variables"][0]["address"] == "ns=2;s=n1")
        check("嵌套全路径",
              store4.path_of(folder, folder["variables"][0])
              == "tree_root.folder.nested_1")
        check("空 endpoint 退回默认连接",
              folder["variables"][0]["connection"] == "连接_1")

        # 结构体：合成成员挂 members，不当独立变量
        struct_payload = {"endpoint": "", "name": "gTest", "children": [
            {"name": "udt", "node_class": "Variable", "data_type": "MyStruct",
             "node_id": "ns=3;s=\"gTest\".\"udt\"", "writable": True,
             "path": "gTest/udt", "synthetic": False, "children": [
                 {"name": "enable", "node_class": "Variable",
                  "data_type": "Boolean", "node_id": "", "writable": False,
                  "path": "gTest/udt/enable", "synthetic": True},
                 {"name": "pos", "node_class": "Variable",
                  "data_type": "Double", "node_id": "", "writable": False,
                  "path": "gTest/udt/pos", "synthetic": True},
             ]},
        ]}
        struct_path = os.path.join(tmp, "struct.json")
        with open(struct_path, "w", encoding="utf-8") as f:
            json.dump(struct_payload, f, ensure_ascii=False)
        store6 = VariableStore()
        added6, skipped6 = store6.import_json(struct_path)
        check("结构体只算一个变量", added6 == 1 and skipped6 == 0,
              f"{added6}/{skipped6}")
        udt = store6.groups[0]["variables"][0]
        check("成员挂 members", [m["name"] for m in udt.get("members", [])]
              == ["enable", "pos"])
        check("成员类型映射", udt["members"][0]["type"] == "Bool"
              and udt["members"][1]["type"] == "Float64")
        check("成员不当独立变量", len(store6.groups[0]["variables"]) == 1)

        # members 随变量 round-trip（load 保留）
        store7 = VariableStore()
        store7.load(store6.to_page())
        check("members round-trip", [m["name"] for m in
              store7.groups[0]["variables"][0]["members"]] == ["enable", "pos"])

        # 非法 JSON / 顶层非对象
        bad_path = os.path.join(tmp, "bad.json")
        with open(bad_path, "w", encoding="utf-8") as f:
            f.write("{ not json")
        try:
            store4.import_json(bad_path)
            check("非法 JSON 抛异常", False)
        except ValueError:
            check("非法 JSON 抛异常", True)
        list_path = os.path.join(tmp, "list.json")
        with open(list_path, "w", encoding="utf-8") as f:
            json.dump([1, 2, 3], f)
        try:
            store4.import_json(list_path)
            check("顶层非对象抛异常", False)
        except ValueError:
            check("顶层非对象抛异常", True)

        # Dock 层：导入后树形表格可见（组行 + 变量行 + 嵌套组行 + 成员行）
        dock.store.import_json(json_path)
        dock._refill()
        texts = [it.text(0) for it in _tree_items(dock.table)]
        check("Dock 表格显示导入变量", "lr_val" in texts, str(texts[:8]))
        dock.store.import_json(tree_path)
        dock._refill()
        texts = [it.text(0) for it in _tree_items(dock.table)]
        check("Dock 表格显示嵌套组", any(t.startswith("folder") for t in texts),
              str(texts))
        dock.store.import_json(struct_path)
        dock._refill()
        texts = [it.text(0) for it in _tree_items(dock.table)]
        check("Dock 表格显示结构体成员", "enable" in texts and "pos" in texts,
              str(texts))

        # 数组变量展开元素行
        gtest = next(g for g in dock.store.groups if g["name"] == "gTest")
        gtest_gid = gtest["id"]
        dock.store.set_value(gtest_gid, 0, "array_count", "3")
        dock._refill()
        texts = [it.text(0) for it in _tree_items(dock.table)]
        check("数组展开元素行",
              "lr_val[0]" in texts and "lr_val[1]" in texts
              and "lr_val[2]" in texts, str(texts))
        element_rows = [it for it in _tree_items(dock.table)
                        if it.data(0, KIND_ROLE) == "element"]
        check("元素行带绑定路径",
              element_rows[0].data(0, PATH_ROLE) == "gTest.lr_val[0]",
              str(element_rows[0].data(0, PATH_ROLE)))
        dock.store.set_value(gtest_gid, 0, "array_count", "1")
        dock._refill()

        print("\n[9] 变量选择器（组树 + 数组元素 + 成员，全路径 tag）")
        from Designer_V2.CoreQGraphics.ui.variable_picker import (
            VariablePickerDialog,
        )
        store5 = VariableStore()
        store5.load({"groups": [{"id": "g1", "name": "GVL_HMI", "variables": [
            {"id": "v1", "name": "run_flag", "type": "Bool", "array_count": 1},
            {"id": "v2", "name": "aQueue", "type": "Int16", "array_count": 4,
             "note": "入队信号"},
            {"id": "v4", "name": "udt", "type": "Int16", "members": [
                {"name": "enable", "type": "Bool"},
                {"name": "pos", "type": "Float64"},
            ]},
        ], "groups": [{"id": "g2", "name": "子组", "variables": [
            {"id": "v3", "name": "speed", "type": "Float64"}]}]}]})
        snap = store5.tree_snapshot()
        check("快照保留嵌套组",
              snap["groups"][0]["groups"][0]["name"] == "子组"
              and snap["groups"][0]["groups"][0]["variables"][0]["name"] == "speed")
        check("快照带成员", [m["name"] for m in
              snap["groups"][0]["variables"][2]["members"]] == ["enable", "pos"])

        def _tree_texts(item) -> list:
            return [i.text(0) for i in _iter_items(item)]

        # 类型过滤：只列 Bool，Int16 数组 / 结构体 / Float64 都不出现
        dlg = VariablePickerDialog(snap, frozenset({"Bool"}), None)
        texts = _tree_texts(dlg.tree.topLevelItem(0))
        check("选择器按类型过滤", any("run_flag" in t for t in texts)
              and not any("aQueue" in t or "speed" in t for t in texts),
              str(texts))
        dlg.deleteLater()

        # 不过滤：嵌套组可见、数组显示 [0..3]、成员节点在树上
        dlg2 = VariablePickerDialog(snap, None, None)
        texts = _tree_texts(dlg2.tree.topLevelItem(0))
        check("选择器嵌套组可见", any("子组" in t for t in texts), str(texts))
        check("数组节点显示区间", any("aQueue[0..3]" in t for t in texts))
        check("成员节点可见", "enable" in texts and "pos" in texts, str(texts))
        items = _iter_items(dlg2.tree.topLevelItem(0))

        queue_item = next(i for i in items if "aQueue" in i.text(0))
        dlg2.tree.setCurrentItem(queue_item)
        check("数组明细 4 行", dlg2.detail.rowCount() == 4,
              str(dlg2.detail.rowCount()))
        ok_btn = dlg2.buttons.button(QDialogButtonBox.Ok)
        check("数组未选元素前确定不可用", not ok_btn.isEnabled())
        dlg2.detail.selectRow(2)
        check("选元素得全路径 tag", dlg2.selected_tag() == "GVL_HMI.aQueue[2]",
              dlg2.selected_tag())
        check("选元素后确定可用", ok_btn.isEnabled())
        check("明细含类型与注释", dlg2.detail.item(0, 1).text() == "Int16"
              and "入队信号" in dlg2.detail.item(0, 2).text())
        speed_item = next(i for i in items if i.text(0) == "speed")
        dlg2.tree.setCurrentItem(speed_item)
        check("标量点选即得全路径 tag",
              dlg2.selected_tag() == "GVL_HMI.子组.speed",
              dlg2.selected_tag())
        member_item = next(i for i in items if i.text(0) == "pos")
        dlg2.tree.setCurrentItem(member_item)
        check("选成员得 path.member tag",
              dlg2.selected_tag() == "GVL_HMI.udt.pos",
              dlg2.selected_tag())

        # 搜索：按名字 / 按路径
        dlg2.search.setText("que")
        texts = _tree_texts(dlg2.tree.topLevelItem(0))
        check("搜索过滤变量", any("aQueue" in t for t in texts)
              and not any("run_flag" in t for t in texts), str(texts))
        dlg2.search.setText("子组.speed")
        texts = _tree_texts(dlg2.tree.topLevelItem(0))
        check("搜索支持路径", "speed" in texts, str(texts))
        dlg2.search.setText("")
        dlg2.deleteLater()

        # 绑定页「…」按钮：打补丁假对话框模拟用户选中，验证回写提交
        import Designer_V2.CoreQGraphics.ui.property_panel as pp
        from PySide6.QtWidgets import QToolButton
        panel.set_variable_names(
            ["speed", "run_flag", "aQueue"],
            {"speed": "Float64", "run_flag": "Bool", "aQueue": "Int16"},
            snap)
        panel.update_for_selected(text_item)
        pick = panel.findChild(QToolButton, "bindPick_context")
        check("绑定行带选择器按钮", pick is not None)
        captured: dict = {}

        class _FakePicker:
            def __init__(self, tree, allowed, parent=None):
                captured["allowed"] = allowed
                captured["has_tree"] = tree is not None

            def exec(self):
                return VariablePickerDialog.Accepted

            def selected_tag(self):
                return "GVL_HMI.aQueue[3]"

        orig_picker = pp.VariablePickerDialog
        pp.VariablePickerDialog = _FakePicker
        try:
            pick.click()
        finally:
            pp.VariablePickerDialog = orig_picker
        check("选择器拿到组树与类型过滤",
              captured.get("has_tree") is True
              and captured.get("allowed") is not None)
        check("选择结果写入绑定 tag",
              text_item.binding_tag("context") == "GVL_HMI.aQueue[3]",
              text_item.binding_tag("context"))

        print("\n[10] 多维数组（维度 / 长度 / 导入 / 展开 / 绑定路径）")
        from Designer_V2.CoreQGraphics.variable_model import (
            DIMS_FIELD, MAX_ARRAY_ELEMENTS, TYPE_SIZES, dims_count, dims_from_lengths,
            dims_text, element_tag, iter_indices, normalize_dims,
        )

        check("类型字节数表",
              TYPE_SIZES["Bool"] == 1 and TYPE_SIZES["Int16"] == 2
              and TYPE_SIZES["Float64"] == 8)
        check("维度扁平显示", dims_text([[0, 19], [0, 9]]) == "[0,19,0,9]")
        check("维度文本解析", normalize_dims("[0,19,0,9]") == [[0, 19], [0, 9]])
        check("维度上下界交换与去重",
              normalize_dims("9,0,2,2") == [[0, 9], [2, 2]])
        check("维度元素数", dims_count([[0, 19], [0, 9]]) == 200)
        check("OPC UA 长度→维度", dims_from_lengths([20, 10]) == [[0, 19], [0, 9]])
        check("非法维度拒绝", normalize_dims("[0,1,2]") == []
              and normalize_dims([0, 5000]) == [])
        check("超量数组拒绝",
              normalize_dims(f"[0,{MAX_ARRAY_ELEMENTS},0,2]") == [])
        check("维度单元格解析", parse_value(DIMS_FIELD, "[1,4,0,9]")
              == [[1, 4], [0, 9]])
        check("多维下标枚举",
              list(iter_indices([[0, 1], [2, 3]]))
              == [(0, 2), (0, 3), (1, 2), (1, 3)])
        check("多维绑定 tag", element_tag("GVL.queue", (3, 7))
              == "GVL.queue[3,7]")

        # JSON 导入：ArrayDimensions=[20,10] → 200 元素、Bool 长度 200
        multi_payload = {"endpoint": "", "name": "multi", "children": [
            {"name": "aStorageTaskInQueue", "node_class": "Variable",
             "data_type": "Boolean", "node_id": "ns=3;s=queue",
             "writable": True, "path": "multi/aStorageTaskInQueue",
             "array_dimensions": [20, 10], "value_rank": 2},
            {"name": "aAllowMoveJogN", "node_class": "Variable",
             "data_type": "Boolean", "node_id": "ns=3;s=jog",
             "writable": True, "path": "multi/aAllowMoveJogN",
             "array_dimensions": [4], "value_rank": 1},
        ]}
        multi_path = os.path.join(tmp, "multi.json")
        with open(multi_path, "w", encoding="utf-8") as f:
            json.dump(multi_payload, f, ensure_ascii=False)
        store8 = VariableStore()
        added8, skipped8 = store8.import_json(multi_path)
        check("多维 JSON 导入", added8 == 2 and skipped8 == 0,
              f"{added8}/{skipped8}")
        queue = store8.groups[0]["variables"][0]
        check("导入维度成对", queue[DIMS_FIELD] == [[0, 19], [0, 9]],
              str(queue.get(DIMS_FIELD)))
        check("导入元素数 200", queue["array_count"] == 200)
        check("导入长度 200 字节", queue["length"] == 200, str(queue["length"]))
        jog = store8.groups[0]["variables"][1]
        check("1D 数组长度", jog[DIMS_FIELD] == [[0, 3]]
              and jog["length"] == 4 and jog["array_count"] == 4)
        check("多维全路径", store8.path_of(store8.groups[0], queue)
              == "multi.aStorageTaskInQueue")

        # 改维度 → 元素数 / 长度跟着重算
        gid8 = store8.groups[0]["id"]
        store8.set_value(gid8, 0, DIMS_FIELD, "[1,4,0,9]")
        check("改维度重算元素数", queue["array_count"] == 40, str(queue["array_count"]))
        check("改维度重算长度", queue["length"] == 40)
        store8.set_value(gid8, 0, "type", "Int16")
        check("改类型重算长度", queue["length"] == 80)
        store8.set_value(gid8, 0, DIMS_FIELD, "")
        check("清空维度回标量", DIMS_FIELD not in queue and queue["array_count"] == 1
              and queue["length"] == 2)

        # CSV 往返：维度列不丢
        csv8 = os.path.join(tmp, "multi.csv")
        store8.export_csv(csv8)
        with open(csv8, encoding="utf-8-sig") as f:
            csv_text = f.read()
        check("CSV 带数组计数字段", "array_dims" in csv_text.splitlines()[0])
        store9 = VariableStore()
        store9.import_csv(csv8)
        check("CSV 往返维度不丢",
              store9.groups[0]["variables"][1].get(DIMS_FIELD)
              == [[0, 3]], str(store9.groups[0]["variables"][1]))

        # Dock：表格递归展开二维数组
        dock.store.import_json(multi_path)
        dock._refill()
        texts = [it.text(0) for it in _tree_items(dock.table)]
        check("表格展开二维首元素", "aStorageTaskInQueue[0,0]" in texts, str(texts[-8:]))
        check("表格展开二维末元素", "aStorageTaskInQueue[19,9]" in texts)
        elems = [it for it in _tree_items(dock.table)
                 if it.data(0, KIND_ROLE) == "element"]
        tag8 = [it.data(0, PATH_ROLE) for it in elems
                if "aStorageTaskInQueue" in str(it.data(0, PATH_ROLE))]
        check("元素行多维绑定路径",
              "multi.aStorageTaskInQueue[3,7]" in tag8, str(tag8[:3]))

        # 选择器：树节点 + 明细行返回多维 tag（store8 上一段清过维度，重新载入）
        store10 = VariableStore()
        store10.import_json(multi_path)
        snap8 = store10.tree_snapshot()
        dlg8 = VariablePickerDialog(snap8, None, None)
        items8 = _tree_texts(dlg8.tree.topLevelItem(0))
        check("选择器显示多维区间",
              any("aStorageTaskInQueue[0..19,0..9]" in t for t in items8),
              str(items8))
        node8 = next(i for i in _iter_items(dlg8.tree.topLevelItem(0))
                     if "aAllowMoveJogN" in i.text(0))
        dlg8.tree.setCurrentItem(node8)
        check("选择器多维明细 4 行", dlg8.detail.rowCount() == 4)
        dlg8.detail.selectRow(2)
        check("选择器多维 tag", dlg8.selected_tag() == "multi.aAllowMoveJogN[2]",
              dlg8.selected_tag())
        dlg8.deleteLater()

        # 导出端：ArrayDimensions 要透传到结构 JSON
        from tools.opcua.opcua_browser_gui import _array_dimensions
        check("导出取 ArrayDimensions 真值",
              _array_dimensions({"array_dimensions": [20, 10], "value_rank": 2})
              == [20, 10])
        check("导出合成成员从值推维度",
              _array_dimensions({"value_rank": 2, "value": [[1, 2], [3, 4]]})
              == [2, 2])
        check("标量为无维度",
              _array_dimensions({"value_rank": -1, "value": 5}) == [])
        src_mgr = open(os.path.join(
            ROOT, "common", "com", "opcua", "opcua_manager.py"),
            encoding="utf-8").read()
        check("浏览层读 ValueRank / ArrayDimensions",
              "AttributeIds.ValueRank" in src_mgr
              and "AttributeIds.ArrayDimensions" in src_mgr)

    print("\n[11] OPC UA 自定义结构体类型")
    import asyncio
    from contextlib import nullcontext

    from asyncua import ua

    from common.com.opcua.structure import StructureReader
    from tools.opcua.opcua_browser_gui import NodeBrowser

    class _FakeNode:
        def __init__(self, display: str, bname: str, ns: int) -> None:
            self._display, self._bname, self._ns = display, bname, ns

        async def read_display_name(self):
            text = ua.LocalizedText()
            text.Text = self._display
            return text

        async def read_browse_name(self):
            qn = ua.QualifiedName()
            qn.Name, qn.NamespaceIndex = self._bname, self._ns
            return qn

    class _FakeClient:
        def __init__(self, display: str, bname: str, ns: int) -> None:
            self.node = _FakeNode(display, bname, ns)

        def get_node(self, _nid):
            return self.node

        async def get_namespace_array(self):
            return ["http://opcfoundation.org/UA/", "标签通讯"]

    def _qualified(display: str, bname: str) -> str:
        reader = StructureReader(_FakeClient(display, bname, 1))
        return asyncio.run(reader.qualified_type_name(ua.NodeId(bname, 1)))

    check("DisplayName 带命名空间前缀",
          _qualified("标签通讯.ST_AlarmShow", "ST_AlarmShow")
          == "标签通讯.ST_AlarmShow")
    check("命名空间 URI 短名做前缀",
          _qualified("", "ST_AlarmShow") == "标签通讯.ST_AlarmShow")
    check("BrowseName 自带前缀不重复拼",
          _qualified("", "标签通讯.ST_AlarmShow") == "标签通讯.ST_AlarmShow")

    # 浏览器导出：自定义类型名 / DataType NodeId / decoded_type 都要带出去
    udt_member = {
        "name": "enable", "node_class": "Variable", "node_id": "", "synthetic": True,
        "data_type": "标签通讯.ST_AlarmShow", "value": False,
    }
    udt_var = {
        "name": "asManualServo", "node_class": "Variable",
        "node_id": "ns=3;s=servo", "data_type": "标签通讯.ST_AlarmShow",
        "data_type_node_id": "ns=3;i=5001", "writable": False,
        "children": [udt_member],
    }

    class _FakeMgr:
        def browse_children(self, _nid):
            return [udt_var]

        def read_structure(self, _nid):
            return {"type": "ST_AlarmShow", "fields": [], "error": ""}

    class _FakeBrowser:
        def _busy(self):
            return nullcontext()

        _endpoint_edit = type("_Edit", (), {"text": lambda self: ""})()
        _mgr = _FakeMgr()

    payload11 = NodeBrowser._collect_structure(_FakeBrowser(), {
        "node_id": "ns=3;s=servo", "name": "asManualServo",
        "node_class": "Variable", "struct": True,
        "data_type": "标签通讯.ST_AlarmShow", "_path": "",
    })
    exported11 = payload11["variables"][0]
    check("导出变量带自定义类型名",
          exported11["data_type"] == "标签通讯.ST_AlarmShow",
          exported11["data_type"])
    check("导出变量带 DataType NodeId",
          exported11["data_type_node_id"] == "ns=3;i=5001")
    check("导出结构体成员带类型名",
          payload11["children"][0]["children"][0]["data_type"]
          == "标签通讯.ST_AlarmShow")
    check("导出 decoded_type 用限定名",
          payload11["decoded_type"] == "标签通讯.ST_AlarmShow",
          payload11["decoded_type"])

    # 模型：自定义类型不被回退成 Int16，长度保留手填值，成员类型同样保留
    tmp11 = tempfile.mkdtemp()
    json11 = os.path.join(tmp11, "udt_structure.json")
    with open(json11, "w", encoding="utf-8") as f:
        json.dump(payload11, f, ensure_ascii=False)
    store11 = VariableStore()
    added11, skipped11 = store11.import_json(json11)
    udt11 = store11.groups[0]["variables"][0]
    check("UDT JSON 导入", added11 == 1 and skipped11 == 0, f"{added11}/{skipped11}")
    check("UDT 类型名原样保留",
          udt11["type"] == "标签通讯.ST_AlarmShow", udt11["type"])
    check("UDT 成员类型名保留",
          udt11["members"][0]["type"] == "标签通讯.ST_AlarmShow",
          str(udt11.get("members")))
    check("UDT 长度按成员汇总", udt11["length"] == 1, str(udt11["length"]))
    store11.set_value(store11.groups[0]["id"], 0, "length", "36")
    check("UDT 长度可手填", udt11["length"] == 36)
    check("variable_types 带完整类型名",
          "标签通讯.ST_AlarmShow" in store11.variable_types().values())
    csv11 = os.path.join(tmp11, "udt.csv")
    store11.export_csv(csv11)
    store12 = VariableStore()
    store12.import_csv(csv11)
    check("CSV 往返 UDT 类型",
          store12.groups[0]["variables"][0]["type"] == "标签通讯.ST_AlarmShow")

    # 表格：类型列可编辑，且已有自定义值不会被编辑器冲成 Int16
    dock.store.import_json(json11)
    dock._refill()
    row11 = next((it for it in _var_rows(dock)
                  if it.text(0) == "asManualServo"), None)
    check("UDT 行出现在表格", row11 is not None)
    if row11 is not None:
        col11 = VIEW_COLUMNS.index("type")
        check("表格显示 UDT 类型名",
              row11.text(col11) == "标签通讯.ST_AlarmShow", row11.text(col11))
        delegate11 = dock.table.itemDelegateForColumn(col11)
        editor11 = delegate11.createEditor(dock.table, None, row11)
        check("类型列可手填", bool(editor11.isEditable()))
        delegate11.setEditorData(
            editor11, dock.table.indexFromItem(row11, col11))
        check("自定义类型回填编辑器",
              editor11.currentText() == "标签通讯.ST_AlarmShow",
              editor11.currentText())

    print("\n[12] CODESYS 数组 / 枚举 / 长度口径（对照参考图）")
    tmp12 = tempfile.mkdtemp()

    def _child(name: str, dtype: str, value: str = "",
               children: list | None = None) -> dict:
        node = {"name": name, "node_class": "Variable",
                "node_id": f"ns=3;s={name}", "data_type": dtype,
                "value": value, "writable": False}
        if children is not None:
            node["children"] = children
        return node

    member_nodes = [
        _child("AlarmCode", "CODESYSPV3/3S/IecVarAccess.E_AlarmCode", "1"),
        _child("Timestamp", "String", "abcdefghijklmnopqrstuv"),
        _child("Category", "CODESYSPV3/3S/IecVarAccess.E_AlarmCategory", "2"),
        _child("wsText", "WString", "abc"),
        _child("bVisible", "Boolean", "true"),
    ]
    children12 = [
        _child("Dimensions", "UInt32", "10"),
        _child("IndexMin", "Int32", "0"),
        _child("IndexMax", "Int32", "9"),
    ]
    for i in range(10):
        kids = member_nodes if i == 0 else []
        children12.append(_child(f"Alarms2HMI[{i}]", "标签通讯.ST_AlarmShow",
                                 "", kids))
    payload12 = {
        "endpoint": "opc.tcp://192.168.1.1:4840", "name": "GVL_HMI",
        "node_class": "Object", "children": [
            _child("Alarms2HMI", "标签通讯.ST_AlarmShow", "", children12)],
    }
    json12 = os.path.join(tmp12, "codesys.json")
    with open(json12, "w", encoding="utf-8") as f:
        json.dump(payload12, f, ensure_ascii=False)
    store13 = VariableStore()
    added12, skipped12 = store13.import_json(json12)
    check("数组只导一个变量", added12 == 1 and skipped12 == 0,
          f"{added12}/{skipped12}")
    udt12 = store13.groups[0]["variables"][0]
    check("从元素下标推数组维度", udt12.get("array_dims") == [[0, 9]],
          str(udt12.get("array_dims")))
    check("元数据节点不进成员",
          {m["name"] for m in udt12.get("members") or []}
          == {"AlarmCode", "Timestamp", "Category", "wsText", "bVisible"},
          str([m["name"] for m in udt12.get("members") or []]))
    members12 = {m["name"]: m for m in udt12["members"]}
    check("枚举成员映射 Int16",
          members12["AlarmCode"]["type"] == "Int16"
          and members12["Category"]["type"] == "Int16",
          str([members12[k]["type"] for k in ("AlarmCode", "Category")]))
    check("WString 不被吞成 String",
          members12["wsText"]["type"] == "WString")
    check("字符串长度取快照字符数",
          members12["Timestamp"]["length"] == 22
          and members12["wsText"]["length"] == 6,
          str([members12[k]["length"] for k in ("Timestamp", "wsText")]))
    check("结构体长度按成员汇总 × 元素数",
          udt12["length"] == (2 + 22 + 2 + 6 + 1) * 10,
          str(udt12["length"]))

    dock.store.import_json(json12)
    dock._refill()
    rows12 = _var_rows(dock)
    check("元素不是独立变量行",
          not any(it.text(0).startswith("Alarms2HMI[") for it in rows12))
    elem12 = [it for it in _tree_items(dock.table)
              if it.data(0, KIND_ROLE) == "element"
              and it.text(0).startswith("Alarms2HMI[")]
    check("表格展开 10 个元素行", len(elem12) == 10, str(len(elem12)))
    len_col12 = VIEW_COLUMNS.index("length")
    check("元素行显示单元素长度",
          all(it.text(len_col12) == "33" for it in elem12),
          str([it.text(len_col12) for it in elem12[:3]]))
    member_rows12 = [it for it in _tree_items(dock.table)
                     if it.data(0, KIND_ROLE) == "member"
                     and it.parent() in elem12[:1]]
    check("成员行显示长度列",
          any(it.text(0) == "Timestamp" and it.text(len_col12) == "22"
              for it in member_rows12),
          str([(it.text(0), it.text(len_col12)) for it in member_rows12]))

    snap12 = store13.tree_snapshot()
    dlg12 = VariablePickerDialog(snap12, None, None)
    texts12 = _tree_texts(dlg12.tree.topLevelItem(0))
    check("选择器显示推断的数组区间",
          any("Alarms2HMI[0..9]" in t for t in texts12), str(texts12))
    dlg12.deleteLater()

    # 实际截图里的形态：数组被 OPC UA 浏览成 Object 文件夹，元数据节点和
    # 十个元素节点都是它的 Variable 子节点。导入前必须合并成一个数组变量，
    # 否则表格会比 PLC 多出 Dimensions / IndexMin / IndexMax 三项。
    folder_payload12 = {
        "endpoint": "opc.tcp://192.168.1.1:4840", "name": "GVL_HMI",
        "node_class": "Object", "children": [{
            "name": "Alarms2HMI", "node_class": "Object",
            "node_id": "ns=3;s=Alarms2HMI",
            "path": "/GVL_HMI/Alarms2HMI",
            "children": children12,
        }],
    }
    json14 = os.path.join(tmp12, "codesys_folder.json")
    with open(json14, "w", encoding="utf-8") as f:
        json.dump(folder_payload12, f, ensure_ascii=False)
    store14 = VariableStore()
    added14, skipped14 = store14.import_json(json14)
    check("Object 数组文件夹只导一个变量",
          added14 == 1 and skipped14 == 0, f"{added14}/{skipped14}")
    var14 = store14.groups[0]["variables"][0]
    check("Object 文件夹数组维度",
          var14.get("array_dims") == [[0, 9]], str(var14.get("array_dims")))
    check("Object 文件夹元数据不进成员",
          {m["name"] for m in var14.get("members") or []}
          == {"AlarmCode", "Timestamp", "Category", "wsText", "bVisible"},
          str([m["name"] for m in var14.get("members") or []]))
    check("Object 文件夹元素不当独立变量",
          not any(v["name"].startswith("Alarms2HMI[")
                  for v in store14.groups[0]["variables"]))

    # 导出端同样要把 OPC UA 数组包装节点挡在结构 JSON 之外。
    from tools.opcua.opcua_browser_gui import (
        _ARRAY_META_NAMES, _dims_from_elements, _element_indices,
        apply_array_meta)
    check("导出识别数组元素节点",
          _element_indices("Alarms2HMI[2,3]", "Alarms2HMI") == [2, 3]
          and _element_indices("Other[1]", "Alarms2HMI") is None)
    check("导出识别数组元数据节点",
          {"dimensions", "indexmin", "indexmax"} <= _ARRAY_META_NAMES)
    fake_kids = [
        {"name": "Dimensions", "node_class": "Variable"},
        {"name": "Alarms2HMI[0]", "node_class": "Variable"},
        {"name": "Alarms2HMI[9]", "node_class": "Variable"},
        {"name": "Alarms2HMI[2,3]", "node_class": "Variable"},
    ]
    check("导出从元素节点推多维长度",
          _dims_from_elements(fake_kids, "Alarms2HMI") == [[0, 9], [0, 3]],
          str(_dims_from_elements(fake_kids, "Alarms2HMI")))

    # 导出端把元素节点过滤掉后，维度/元素类型必须回填到父节点 entry，
    # 否则 Object 数组文件夹导入后会变成没有类型的空组行。
    exported_entry = {"name": "Alarms2HMI", "node_class": "Object",
                      "data_type": "", "array_dimensions": []}
    apply_array_meta(
        exported_entry, [[0, 9]],
        {"name": "Alarms2HMI[0]", "data_type": "标签通讯.ST_AlarmShow",
         "data_type_node_id": "ns=3;s=ST_AlarmShow"})
    check("导出回填数组维度",
          exported_entry["array_dimensions"] == [10]
          and exported_entry["array_dims"] == [[0, 9]]
          and exported_entry["value_rank"] == 1, str(exported_entry))
    check("导出回填元素类型",
          exported_entry["data_type"] == "标签通讯.ST_AlarmShow"
          and exported_entry["data_type_node_id"] == "ns=3;s=ST_AlarmShow",
          str(exported_entry))

    # 新导出文件的真实形态：Object 数组节点有维度、没有元素/元数据子节点。
    exported_payload = {
        "endpoint": "opc.tcp://192.168.1.1:4840", "name": "GVL_HMI",
        "node_class": "Object", "children": [dict(exported_entry)],
    }
    json15 = os.path.join(tmp12, "codesys_exported.json")
    with open(json15, "w", encoding="utf-8") as f:
        json.dump(exported_payload, f, ensure_ascii=False)
    store15 = VariableStore()
    added15, skipped15 = store15.import_json(json15)
    check("新导出 JSON 只导一个变量",
          added15 == 1 and skipped15 == 0, f"{added15}/{skipped15}")
    var15 = store15.groups[0]["variables"][0]
    check("新导出 JSON 变量有类型维度",
          var15["type"] == "标签通讯.ST_AlarmShow"
          and var15.get("array_dims") == [[0, 9]],
          f"{var15['type']} / {var15.get('array_dims')}")
    check("新导出 JSON 不产生空组",
          len(store15.groups) == 1
          and not store15.groups[0].get("groups"),
          str(store15.groups[0].get("groups")))

    # 真实极端形态：元素被过滤，但第一个元素的成员已提到数组节点上。
    # 导入后每个元素行必须能展开出这些成员（用户截图的核心诉求）。
    exported_with_members = dict(exported_entry)
    exported_with_members["children"] = [
        _child("AlarmCode", "CODESYSPV3/3S/IecVarAccess.E_AlarmCode", "1"),
        _child("Timestamp", "String", "abcdefghijklmnopqrstuv"),
        _child("Category", "CODESYSPV3/3S/IecVarAccess.E_AlarmCategory", "2"),
        _child("wsText", "WString", "abc"),
        _child("bVisible", "Boolean", "true"),
    ]
    payload16 = {
        "endpoint": "opc.tcp://192.168.1.1:4840", "name": "GVL_HMI",
        "node_class": "Object", "children": [exported_with_members],
    }
    json16 = os.path.join(tmp12, "codesys_exported_members.json")
    with open(json16, "w", encoding="utf-8") as f:
        json.dump(payload16, f, ensure_ascii=False)
    store16 = VariableStore()
    check("带成员新导出只导一个变量",
          store16.import_json(json16) == (1, 0))
    var16 = store16.groups[0]["variables"][0]
    check("带成员新导出保留结构定义",
          {m["name"] for m in var16.get("members") or []}
          == {"AlarmCode", "Timestamp", "Category", "wsText", "bVisible"},
          str([m["name"] for m in var16.get("members") or []]))
    dock.store = store16
    dock._refill()
    elems16 = [it for it in _tree_items(dock.table)
               if it.data(0, KIND_ROLE) == "element"
               and it.text(0).startswith("Alarms2HMI[")]
    check("带成员新导出展开 10 个元素", len(elems16) == 10, str(len(elems16)))
    check("元素行可展开成员",
          all(any(it.data(0, KIND_ROLE) == "member"
                  for i in range(row.childCount())
                  for it in [row.child(i)])
              for row in elems16[:1]),
          str([row.childCount() for row in elems16[:2]]))

    # [13] CODESYS 结构体数组在 OPC UA 里是 Object，没有 DataType 属性；
    # 类型列必须从结构成员签名推断为 PLC 声明的 UDT，不能回退成 Int16。
    sig_members = [
        _child("AlarmCode", "CODESYSPV3/3S/IecVarAccess.E_AlarmCode", "1"),
        _child("Timestamp", "String", "abcdefghijklmnopqrstuv"),
        _child("Category", "CODESYSPV3/3S/IecVarAccess.E_AlarmCategory", "2"),
        _child("wsText", "String", "abc"),
        _child("bVisible", "Boolean", "true"),
    ]
    entry17 = {"name": "Alarms2HMII", "node_class": "Object",
               "data_type": "", "array_dimensions": []}
    apply_array_meta(entry17, [[0, 9]], None, sig_members)
    check("导出按成员签名补 UDT 类型",
          entry17["data_type"] == "ST_AlarmShow", str(entry17["data_type"]))

    payload17 = {
        "endpoint": "opc.tcp://192.168.1.1:4840", "name": "GVL_HMI",
        "node_class": "Object", "children": [dict(entry17)],
    }
    json17 = os.path.join(tmp12, "codesys_udt_array.json")
    with open(json17, "w", encoding="utf-8") as f:
        json.dump(payload17, f, ensure_ascii=False)
    store17 = VariableStore()
    check("旧导出无类型仍只导一个变量", store17.import_json(json17) == (1, 0))
    var17 = store17.groups[0]["variables"][0]
    check("旧导出按成员签名补 UDT 类型",
          var17["type"] == "ST_AlarmShow", var17["type"])
    dock.store = store17
    dock._refill()
    elems17 = [it for it in _tree_items(dock.table)
               if it.data(0, KIND_ROLE) == "element"
               and it.text(0).startswith("Alarms2HMII[")]
    check("元素行继承 UDT 类型",
          len(elems17) == 10
          and all(it.text(dock._col("type")) == "ST_AlarmShow"
                  for it in elems17),
          str([it.text(dock._col("type")) for it in elems17[:3]]))

    # [14] OPC UA 老导出里的 surrogateescape 脏字符不能写坏场景文件。
    # globalvars_structure.json / globalvars_poppick.json 含孤立代理字符，
    # 导入后若直接 json.dump(ensure_ascii=False) 会在写盘半途抛异常。
    print("\n[14] 孤立代理字符导入 + 原子存盘")
    dirty_path = os.path.join(ROOT, "globalvars_structure.json")
    store18 = VariableStore()
    added18, _ = store18.import_json(dirty_path)
    text18 = json.dumps(store18.to_page(), ensure_ascii=False)
    bad18 = [ch for ch in text18 if 0xD800 <= ord(ch) <= 0xDFFF]
    check("导入后不再含孤立代理字符", added18 > 0 and not bad18,
          f"新增 {added18}，残留 {len(bad18)}")
    try:
        json.dumps(store18.to_page(), ensure_ascii=False).encode("utf-8")
        utf8_ok = True
    except UnicodeEncodeError:
        utf8_ok = False
    check("导入变量可正常 UTF-8 写盘", utf8_ok)

    atomic_path = os.path.join(tmp12, "atomic_scene.json")
    with open(atomic_path, "w", encoding="utf-8") as f:
        json.dump({"keep": 1}, f)
    atomic_scene = GraphicsScene()
    atomic_scene.page_data = lambda: {"bad": "\ud800"}  # type: ignore[assignment]
    try:
        atomic_scene.save_page(atomic_path)
        raised = False
    except UnicodeEncodeError:
        raised = True
    with open(atomic_path, encoding="utf-8") as f:
        intact = json.load(f)
    check("存盘失败不截断原场景", raised and intact == {"keep": 1},
          f"抛异常={raised}, 残留={intact!r}")

    # [15] 按钮事件绑定：Bool 变量 + 按下/释放/单击 + 置位/复位/翻转。
    print("\n[15] 按钮事件绑定")
    check("按钮事件在可写白名单", set(EVENT_FIELDS) <= WRITABLE_FIELDS)
    check("按钮事件只兼容 Bool",
          all(compatible_types(k) == frozenset({"Bool"}) for k in EVENT_FIELDS))
    check("动作显式留盘",
          normalize_binding({"tag": "btn.x", "action": "reset"}).get("action")
          == "reset")

    button_page = {
        "sceneRect": {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0},
        "items": [{
            "id": 1, "name": "事件按钮", "type": "widget",
            "center_pos": {"x": 0.0, "y": 0.0},
            "origin_pos": {"x": 0.0, "y": 0.0},
            "width": 160.0, "height": 60.0, "rotate": 0.0,
            "style": {"stroke": "#000000", "strokeWidth": 1,
                      "fill": False, "fill_color": "#000000",
                      "font_size": 10, "opacity": 255},
            "widgetType": "pushbutton", "widgetText": "启动",
            "widgetFontSize": 20, "widgetColor": "#000000",
            "widgetBackground": "#ffffff",
            "bindings": {
                "pressed": {"tag": "btn.signal", "apply": "bool",
                            "mode": "w", "action": "set"},
                "released": {"tag": "btn.signal", "apply": "bool",
                             "mode": "w", "action": "reset"},
                "clicked": {"tag": "btn.toggle", "apply": "bool",
                            "mode": "w", "action": "toggle"},
            },
        }],
    }
    btn_path = os.path.join(tmp12, "button_events.json")
    with open(btn_path, "w", encoding="utf-8") as f:
        json.dump(button_page, f, ensure_ascii=False)
    btn_stage = RuntimeStage(page_path=btn_path)
    writes: list[tuple[str, object]] = []
    btn_stage.tags.writeRequested.connect(
        lambda tag, value: writes.append((tag, value)))
    check("按钮场景装载", bool(btn_stage.load()) and btn_stage.page_write_count() == 3,
          f"write links={btn_stage.page_write_count()}")
    button = btn_stage.widget("事件按钮")
    check("按钮是 QPushButton", isinstance(button, QPushButton))
    button.pressed.emit()
    button.released.emit()
    button.clicked.emit()
    check("按下/释放/单击按动作写值",
          writes == [("btn.signal", True), ("btn.signal", False),
                     ("btn.toggle", True)], str(writes))
    btn_stage.tags.update("btn.toggle", True)
    btn_stage.tags.flush_now()
    button.clicked.emit()
    check("翻转取 TagBus 最新值", writes[-1] == ("btn.toggle", False),
          str(writes[-1]))
    btn_stage.release()

    win_btn = DesignerWindow(btn_path)
    panel_btn = win_btn.property_panel
    target_btn = win_btn.scene.all_items()[0]
    panel_btn.update_for_selected(target_btn)
    open_binding_page(panel_btn)
    check("按钮属性页有事件行与动作下拉",
          panel_btn.findChild(QComboBox, "bindTag_pressed") is not None
          and panel_btn.findChild(QComboBox, "bindAction_clicked") is not None)
    target_btn.set_page_field("widgetType", "label")
    panel_btn.update_for_selected(target_btn)
    open_binding_page(panel_btn)
    check("非按钮控件不显示事件行",
          panel_btn.findChild(QComboBox, "bindTag_pressed") is None)

    # [16] 位置偏移绑定：相对设计态初始中心的场景坐标，运行态零污染。
    print("\n[16] 图元位置偏移绑定")
    allowed_pos = compatible_types("offsetX") or frozenset()
    check("位置偏移只兼容数值变量",
          "Float64" in allowed_pos and "Bool" not in allowed_pos)
    pos_page = {
        "sceneRect": {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0},
        "items": [{
            "id": 1, "name": "位置方块", "type": "rect",
            "center_pos": {"x": 100.0, "y": 200.0},
            "origin_pos": {"x": 100.0, "y": 200.0},
            "width": 80.0, "height": 60.0, "rotate": 0.0,
            "style": {"stroke": "#000000", "strokeWidth": 1,
                      "fill": True, "fill_color": "#888888",
                      "font_size": 10, "opacity": 255},
            "bindings": {
                "offsetX": {"tag": "pos.x", "apply": "number", "mode": "r"},
                "offsetY": {"tag": "pos.y", "apply": "number", "mode": "r"},
            },
        }],
    }
    pos_path = os.path.join(tmp12, "position_binding.json")
    with open(pos_path, "w", encoding="utf-8") as f:
        json.dump(pos_page, f, ensure_ascii=False)
    pos_stage = RuntimeStage(page_path=pos_path)
    check("位置场景装载", bool(pos_stage.load())
          and pos_stage.page_binding_count() == 2)
    pos_item = pos_stage.element_of("位置方块")
    before_pos = pos_item.get_scene_center_pos()
    check("初始中心取自设计态",
          (before_pos.x(), before_pos.y()) == (100.0, 200.0),
          f"({before_pos.x()}, {before_pos.y()})")
    pos_stage.tags.update_many({"pos.x": 50.0, "pos.y": -20.0})
    pos_stage.tags.flush_now()
    app.processEvents()
    # 零污染口径下 _page 仍是设计值，实时位置要从 Qt 变换反读。
    live_item = pos_item.item()
    live_cx, live_cy = live_item.live_page_pose()[:2] if live_item else (0, 0)
    check("X/Y 偏移写入实时场景坐标",
          (live_cx, live_cy) == (150.0, 180.0),
          f"live=({live_cx}, {live_cy}), page={pos_item.get_scene_center_pos()}")
    check("位置绑定不污染设计数据", pos_stage.scene.page_data() == pos_page)
    pos_stage.release()

    win_pos = DesignerWindow(pos_path)
    panel_pos = win_pos.property_panel
    panel_pos.update_for_selected(win_pos.scene.all_items()[0])
    open_binding_page(panel_pos)
    check("属性面板有位置绑定行",
          panel_pos.findChild(QComboBox, "bindTag_offsetX") is not None
          and panel_pos.findChild(QComboBox, "bindTag_offsetY") is not None)
    gain_x = panel_pos.findChild(QDoubleSpinBox, "bindScaleGainX")
    bias_x = panel_pos.findChild(QDoubleSpinBox, "bindScaleBiasX")
    check("属性面板有数值缩放行且缺省恒等",
          gain_x is not None and bias_x is not None
          and (gain_x.value(), bias_x.value()) == (1.0, 0.0),
          f"gain={None if gain_x is None else gain_x.value()}")
    close_quietly(win_pos)

    # 数值缩放：偏移 = 变量值 × 增益 + 偏移量（工程量 → 场景像素的线性换算）
    print("\n[16+] 图元位置偏移的数值缩放")
    scaled_page = json.loads(json.dumps(pos_page))
    scaled_page["items"][0]["bindings"]["offsetX"] = {
        "tag": "pos.x", "apply": "number", "mode": "r",
        "scale": {"gain": 2.0, "bias": 10.0},
    }
    scaled_path = os.path.join(tmp12, "position_scale.json")
    with open(scaled_path, "w", encoding="utf-8") as f:
        json.dump(scaled_page, f, ensure_ascii=False)
    scaled_stage = RuntimeStage(page_path=scaled_path)
    check("缩放场景装载", bool(scaled_stage.load())
          and scaled_stage.page_binding_count() == 2)
    scaled_item = scaled_stage.element_of("位置方块")
    scaled_stage.tags.update_many({"pos.x": 50.0, "pos.y": -20.0})
    scaled_stage.tags.flush_now()
    app.processEvents()
    scaled_live = scaled_item.item()
    s_cx, s_cy = scaled_live.live_page_pose()[:2] if scaled_live else (0, 0)
    # X: 100 + 50×2 + 10 = 210；Y 未配缩放，仍按原值 −20 → 180。
    check("缩放换算后落到场景坐标",
          (s_cx, s_cy) == (210.0, 180.0),
          f"live=({s_cx}, {s_cy})")
    check("缩放绑定不污染设计数据",
          scaled_stage.scene.page_data() == scaled_page)
    scaled_stage.release()

    scaled_win = DesignerWindow(scaled_path)
    scaled_panel = scaled_win.property_panel
    scaled_target = scaled_win.scene.all_items()[0]
    scaled_panel.update_for_selected(scaled_target)
    open_binding_page(scaled_panel)
    g_box = scaled_panel.findChild(QDoubleSpinBox, "bindScaleGainX")
    b_box = scaled_panel.findChild(QDoubleSpinBox, "bindScaleBiasX")
    check("缩放值回显到面板",
          g_box is not None and b_box is not None
          and (g_box.value(), b_box.value()) == (2.0, 10.0),
          f"gain={None if g_box is None else g_box.value()}")
    g_box.setValue(3.0)
    check("面板改增益写进绑定",
          (scaled_target.bindings().get("offsetX", {}).get("scale") or {})
          .get("gain") == 3.0)
    g_box.setValue(1.0)
    b_box.setValue(0.0)
    check("改回恒等即删掉 scale 键",
          "scale" not in (scaled_target.bindings().get("offsetX") or {}))
    close_quietly(scaled_win)

    # [17] 变量选择器：父变量类型不兼容时，兼容的结构体成员仍要可选。
    print("\n[17] 变量选择器结构体成员")
    demo_store = VariableStore()
    demo_store.load({"groups": [
        {"id": "g1", "name": "Demo", "variables": [
            {"name": "asManualServo", "type": "Int16",
             "address": "ns=4;s=Demo.asManualServo", "array_dims": [[0, 4]],
             "members": [{"name": "enable", "type": "Bool"},
                         {"name": "velocity", "type": "Float64"}]},
        ]},
    ]})
    demo_store.groups[0]["name"] = "GlobalVars"
    picker = VariablePickerDialog(demo_store.tree_snapshot(), frozenset({"Bool"}))
    picker.search.setText("asManualServo")
    paths: list[str] = []
    parent_selectable = False

    def collect_picker_items(node) -> None:
        for i in range(node.childCount()):
            child = node.child(i)
            payload = child.data(0, VAR_ROLE)
            if payload:
                paths.append(str(payload["path"]))
                if str(payload["path"]).endswith("asManualServo"):
                    parent_selectable = True
            collect_picker_items(child)

    collect_picker_items(picker.tree.topLevelItem(0))
    check("Bool 过滤下能看到结构体 Bool 成员",
          "GlobalVars.asManualServo.enable" in paths, str(paths))
    check("类型不兼容的父变量不可选",
          not parent_selectable and "GlobalVars.asManualServo.velocity" not in paths,
          str(paths))
    picker.close()
    picker.deleteLater()

    # [17b] 结构体数组的成员节点地址带 [1]：选择器拼 tag 不能漏掉下标。
    idx_store = VariableStore()
    idx_store.load({"groups": [
        {"id": "g1", "name": "GlobalVars", "variables": [], "groups": [
            {"id": "g2", "name": "GVL_HMI", "variables": [
                {"name": "asManualServo", "type": "Int16",
                 "address": "ns=4;s=Demo.asManualServo",
                 "array_dims": [[0, 4]],
                 "members": [{"name": "acknowErr", "type": "Bool",
                              "note": "DeviceSet/.../asManualServo[1]/acknowErr"}]},
            ]},
        ]},
    ]})
    picker_idx = VariablePickerDialog(idx_store.tree_snapshot(),
                                      frozenset({"Bool"}))
    picker_idx.search.setText("asManualServo")
    idx_paths: list[str] = []

    def collect_idx(node) -> None:
        for i in range(node.childCount()):
            child = node.child(i)
            payload = child.data(0, VAR_ROLE)
            if payload:
                idx_paths.append(str(payload["path"]))
            collect_idx(child)

    collect_idx(picker_idx.tree.topLevelItem(0))
    check("结构体数组成员 tag 带下标",
          "GlobalVars.GVL_HMI.asManualServo[1].acknowErr" in idx_paths,
          str(idx_paths))
    picker_idx.close()
    picker_idx.deleteLater()

    # 收尾：先把遗留窗口无损关掉再退出。离屏平台下 Qt 析构期若还有活动的
    # DesignerWindow / 属性面板，会访问悬空控件直接崩（退出码 139）。
    for win in QApplication.topLevelWidgets():
        scene = getattr(win, "scene", None)
        if scene is not None and hasattr(scene, "all_items"):
            for it in scene.all_items():
                it.mark_clean()
            if hasattr(scene, "_modified"):
                scene._modified = False
        win.close()
        win.deleteLater()
    app.processEvents()

    print("\n" + ("FAILED: %d 项\n" % len(FAILURES) if FAILURES else "ALL PASS\n"))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
