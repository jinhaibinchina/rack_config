"""Designer_V2 变量管理门禁。

运行::

    .venv/Scripts/python.exe tools/verify_designer_v2_variables.py

红线：
1. 变量表数据只写入 page JSON 顶层 ``variables``，不碰任何图元字段；
2. 未编辑变量时页面逐字段 round-trip 零改动，也不产生 ``variables`` 键；
3. 变量增删改走 ``_do`` / ``variablesChanged`` 统一提交，撤销 / 重做能回灌；
4. CSV 导出再导入字段不丢；绑定 tag 的引用数能被统计并显示在表里。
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

from PySide6.QtWidgets import QApplication  # noqa: E402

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
            "var_batch", "var_import", "var_export")))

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

    print("\n" + ("FAILED: %d 项\n" % len(FAILURES) if FAILURES else "ALL PASS\n"))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
