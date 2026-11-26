"""Designer_V2 变量管理门禁。

运行::

    .venv/Scripts/python.exe tools/verify_designer_v2_variables.py

红线：
1. 变量表数据只写入 page JSON 顶层 ``variables``，不碰任何图元字段；
2. 未编辑变量时页面逐字段 round-trip 零改动，也不产生 ``variables`` 键；
3. 变量增删改走 ``_do`` / ``variablesChanged`` 统一提交，撤销 / 重做能回灌；
4. CSV 导出再导入字段不丢；绑定 tag 的引用数能被统计并显示在表里；
4+. OPC UA 节点结构 JSON 可导入：类型经 OPCUA_TYPE_MAP 映射、地址取
   node_id、writable 映射 access、组名取根 name，同名跳过；
5. 可绑定属性是白名单：线宽 / 描边色 / 不透明度 / 圆角不开放绑定；
6. 属性面板绑定页的 tag 是**可编辑下拉**：候选来自变量管理界面，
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

from PySide6.QtWidgets import QApplication, QComboBox, QTableWidget  # noqa: E402

from Designer_V2.CoreQGraphics.g_scene import GraphicsScene  # noqa: E402
from Designer_V2.CoreQGraphics.ui import DesignerWindow  # noqa: E402
from Designer_V2.CoreQGraphics.ui.variable_manager import (  # noqa: E402
    ALL_GROUP, COLUMNS, GROUP_ROLE,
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
    check("未知类型回退 Int16", var["type"] == "Int16", var["type"])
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

    print("\n[2] 模型 CRUD / 唯一性 / CSV")
    store = VariableStore()
    store.load({"groups": [{"id": "g1", "name": "组1", "variables": [
        {"id": "v1", "name": "a", "address": "4x.0"}]}]})
    group = store.group("g1")
    check("装载已有变量", group is not None and len(group["variables"]) == 1)
    check("缺省字段补齐", group["variables"][0]["poll_ms"] == "100ms")
    check("同名拒绝", not store.unique_name("A"))
    check("改名拒绝重复", not store.unique_name("A", "v2"))
    check("排除自身可重报", store.unique_name("a", "v1"))
    store.set_value("g1", 0, "address", "MW100")
    check("字段写入", store.group("g1")["variables"][0]["address"] == "MW100")
    store.add_variable("g1", "b")
    check("新增变量", len(store.group("g1")["variables"]) == 2)
    try:
        store.set_value("g1", 0, "name", "b")
        check("重复名抛异常", False)
    except ValueError:
        check("重复名抛异常", True)
    store.apply_batch("g1", [0, 1], {"poll_ms": "500ms", "connection": ""})
    check("批量只改非空字段", all(
        v["poll_ms"] == "500ms" for v in store.group("g1")["variables"]))
    store.remove_variables("g1", [0])
    check("删除变量", [v["name"] for v in store.group("g1")["variables"]] == ["b"])

    with tempfile.TemporaryDirectory() as tmp:
        csv_path = os.path.join(tmp, "vars.csv")
        rows = store.export_csv(csv_path)
        second = VariableStore()
        added, skipped = second.import_csv(csv_path)
        check("CSV 导出行数", rows == 1, str(rows))
        check("CSV 导入", added == 1 and skipped == 0, f"{added}/{skipped}")
        imported_group = next(g for g in second.groups if g["name"] == "组1")
        check("CSV 字段无损",
              imported_group["variables"][0]["poll_ms"] == "500ms"
              and imported_group["variables"][0]["name"] == "b")
        added2, skipped2 = second.import_csv(csv_path)
        check("CSV 同名跳过", added2 == 0 and skipped2 == 1)

        print("\n[3] 页面零污染 round-trip")
        plain_path = os.path.join(tmp, "plain.json")
        original = make_page(plain_path, with_variables=False)
        win = DesignerWindow(plain_path)
        check("无变量页不建键", win.scene.variables() is None)
        check("Dock 初始为空", win.variables.table.rowCount() == 0)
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
        check("变量灌入表格", dock.table.rowCount() == 1, str(dock.table.rowCount()))
        check("树显示变量组", any(
            "变量组_1" in dock.tree.topLevelItem(0).child(i).text(0)
            for i in range(dock.tree.topLevelItem(0).childCount())))
        children = [dock.tree.topLevelItem(0).child(i)
                    for i in range(dock.tree.topLevelItem(0).childCount())]
        group_node = next(n for n in children if n.data(0, GROUP_ROLE) == "g1")
        dock.tree.setCurrentItem(group_node)
        check("可选择变量组", dock._group_id() == "g1"
              and dock.table.rowCount() == 1)
        check("动作齐备", all(k in win2.actions for k in (
            "toggle_variables", "var_add_group", "var_add", "var_delete",
            "var_batch", "var_import", "var_import_json", "var_export")))

        # 菜单添加变量：Dock 改模型 -> 主窗口写 header + 记撤销点
        win2._do("var_add")
        check("添加后 2 行", dock.table.rowCount() == 2)
        check("写入页面顶层", len(win2.scene.variables()["groups"][0]["variables"]) == 2)
        check("标脏", win2.scene.is_modified())
        check("可撤销", win2.history.can_undo())

        win2._do("undo")
        check("撤销回到 1 行", dock.table.rowCount() == 1)
        check("撤销后页面同步", len(win2.scene.variables()["groups"][0]["variables"]) == 1)
        win2._do("redo")
        check("重做回到 2 行", dock.table.rowCount() == 2)

        # 单元格编辑：地址列
        addr_col = COLUMNS.index("address")
        dock.table.item(0, addr_col).setText("MW200")
        check("单元格改值入模型", dock.store.group("g1")["variables"][0]["address"] == "MW200")
        check("单元格改值入页面",
              win2.scene.variables()["groups"][0]["variables"][0]["address"] == "MW200")
        win2._do("undo")
        check("编辑可撤销",
              win2.scene.variables()["groups"][0]["variables"][0]["address"] == "4x.0")

        print("\n[5] 绑定引用 / 属性面板补全")
        item = win2.scene.create_item("text", (10.0, 20.0))
        item.set_binding("context", "speed")
        win2._sync_variable_ui()
        refs_col = COLUMNS.index("refs")
        check("引用统计", count_binding_refs(win2.scene.all_items())["speed"] == 1)
        check("引用列显示",
              dock.table.item(0, refs_col).text() == "1",
              dock.table.item(0, refs_col).text())
        check("属性面板补全候选",
              "speed" in win2.property_panel._variable_names)
        check("图元字段未被变量表污染",
              "variables" not in item.to_page_record())

        # 再存一次：variables 与绑定共存，且只多这一个顶层键
        win2.scene.save_page()
        with open(var_path, "r", encoding="utf-8") as f:
            saved = json.load(f)
        check("保存后保留变量表", "variables" in saved)
        check("保存后保留绑定",
              saved["items"][-1].get("bindings", {}).get("context", {}).get("tag") == "speed")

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
        item.set_binding("opacity", "speed")   # 绕过面板直写非法键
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
        combo = panel.findChild(QComboBox, "bindTag_context")
        check("tag 下拉存在且可编辑",
              combo is not None and combo.isEditable(), repr(combo))
        check("下拉候选含全部变量",
              combo.findText("speed") >= 0 and combo.findText("变量_1") >= 0)
        check("下拉首项是不绑定", combo.itemData(0) == "")
        idx = combo.findText("speed")
        combo.setCurrentIndex(idx)          # 模拟用户点选
        combo.activated.emit(idx)
        check("点选变量即写入绑定",
              text_item.binding_tag("context") == "speed")
        combo2 = panel.findChild(QComboBox, "bindTag_context")
        combo2.setCurrentIndex(0)           # 选「（不绑定）」
        combo2.activated.emit(0)
        check("选不绑定即清除绑定", text_item.binding_tag("context") == "")

        # 存量自由字符串 tag：不在变量表里也要显示，且变量表刷新后不被清掉
        text_item.set_binding("context", "GVL_HMI.free_tag")
        panel.update_for_selected(text_item)
        combo3 = panel.findChild(QComboBox, "bindTag_context")
        check("自由 tag 回显", combo3.currentText() == "GVL_HMI.free_tag")
        panel.set_variable_names(["speed", "speed_1", "new_var"])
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

        print("\n[8] JSON 导入（OPC UA 节点结构）")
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
                # 同名 + 无名：两个都该跳过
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
        group3 = store3.group(store3.groups[0]["id"])
        check("组名取根 name", group3["name"] == "gTest")
        by_name = {v["name"]: v for v in group3["variables"]}
        check("类型映射 Double→Float64", by_name["lr_val"]["type"] == "Float64")
        check("类型映射 Boolean→Bool", by_name["b_val"]["type"] == "Bool")
        check("地址取 node_id",
              by_name["lr_val"]["address"] == "ns=3;s=\"gTest\".\"lr_val\"")
        check("连接取 endpoint",
              by_name["lr_val"]["connection"] == "opc.tcp://192.168.1.100:4840")
        check("writable→rw", by_name["lr_val"]["access"] == "rw")
        check("只读→r", by_name["di_val"]["access"] == "r")
        check("path 进备注", "gTest/di_val" in by_name["di_val"]["note"])
        added2, skipped2 = store3.import_json(json_path)
        check("JSON 重导全跳过（含重名/空名）",
              added2 == 0 and skipped2 == 5, f"{added2}/{skipped2}")

        # 无 variables 列表时退回 children 树递归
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
        check("树导入类型与地址",
              store4.groups[0]["variables"][0]["type"] == "Float32"
              and store4.groups[0]["variables"][1]["type"] == "UInt8"
              and store4.groups[0]["variables"][0]["address"] == "ns=2;s=n1")
        check("空 endpoint 退回默认连接",
              store4.groups[0]["variables"][0]["connection"] == "连接_1")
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

        # Dock 层：JSON 导入进 store 后表格可见（切「显示所有变量」）
        dock.store.import_json(json_path)
        dock.tree.setCurrentItem(dock.tree.topLevelItem(0).child(0))
        name_col = COLUMNS.index("name")
        check("Dock 表格显示导入变量",
              any(dock.table.item(r, name_col) is not None
                  and dock.table.item(r, name_col).text() == "lr_val"
                  for r in range(dock.table.rowCount())))

    print("\n" + ("FAILED: %d 项\n" % len(FAILURES) if FAILURES else "ALL PASS\n"))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
