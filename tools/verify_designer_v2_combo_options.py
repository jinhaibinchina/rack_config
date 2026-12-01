"""Designer_V2 下拉框（combobox）选项可视化编辑门禁。

运行::

    .venv/Scripts/python.exe tools/verify_designer_v2_combo_options.py

覆盖：控件页用可视化列表（非多行文本框）/ 初始选项回显 / 双击改文字 /
新增 / 删除 / 上移下移排序 / 写回 widgetText 真值 / 细粒度广播 ids /
撤销重做 / 几何与 JSON 其它字段零改动 / 非 combobox 仍是多行文本框 /
空文本缺省「选项 1」。全程内存建场景，不读写任何 page_*.json。
"""

from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QListWidget, QPlainTextEdit, QWidget,
)

from Designer_V2.CoreQGraphics.ui import DesignerWindow  # noqa: E402
from Designer_V2.CoreQGraphics.ui.property_panel import (  # noqa: E402
    ComboOptionsEditor,
)

FAILURES: list[str] = []


def check(name: str, cond, detail="") -> None:
    ok = bool(cond)
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def by_name(root, object_name: str) -> list:
    return [w for w in root.findChildren(QWidget)
            if w.objectName() == object_name]


def one(root, object_name: str):
    found = by_name(root, object_name)
    return found[0] if found else None


def list_texts(lst: QListWidget) -> list[str]:
    return [lst.item(i).text() for i in range(lst.count())]


def main() -> int:
    app = QApplication.instance() or QApplication([])  # noqa: F841
    window = DesignerWindow()
    app.processEvents()
    scene, panel = window.scene, window.property_panel

    # --- 1. 建一个下拉框图元，带 3 个初始选项 ---
    it = scene.create_item(
        "widget:combobox", (100.0, 200.0), (320.0, 120.0),
        widgetText="苹果\n香蕉\n橘子",
    )
    check("创建了 widget 图元", it is not None and it.TYPE == "widget")
    check("初始变体为 combobox", it.page_record().get("widgetType") == "combobox")
    iid = it.item_id
    window.history.reset()

    scene.clearSelection()
    it.setSelected(True)
    app.processEvents()

    print("=== 1. 控件页装配 ===")
    titles = [panel.nav.topLevelItem(i).text(0)
              for i in range(panel.nav.topLevelItemCount())]
    check("控件属性页存在", "控件" in titles, str(titles))
    widget_page = None
    for i in range(panel.stack.count()):
        if panel.stack.widget(i).objectName() == "widget":
            widget_page = panel.stack.widget(i)
            break
    check("widget 页可定位", widget_page is not None)

    editor = one(widget_page, "widgetComboOptions")
    check("combobox 用可视化编辑器", isinstance(editor, ComboOptionsEditor))
    lst = one(widget_page, "comboOptionsList") if editor else None
    check("编辑器内有选项列表", isinstance(lst, QListWidget))
    textareas = [w for w in (widget_page.findChildren(QPlainTextEdit) if widget_page else [])
                 if w.objectName() == "propTextArea"]
    check("combobox 不再出现多行选项文本框", not textareas, str(len(textareas)))
    check("初始选项回显", list_texts(lst) == ["苹果", "香蕉", "橘子"],
          str(list_texts(lst)))
    check("有增 / 删 / 上移 / 下移按钮", all(
        one(widget_page, n) is not None for n in (
            "comboOptionsAdd", "comboOptionsDelete",
            "comboOptionsUp", "comboOptionsDown")))

    print("\n=== 2. 初始快照：几何 / 其它字段 ===")
    geo0 = (it.page_center(), it.page_size(), it.page_local_angle())
    rec0 = dict(it.page_record())
    ids_seen: list = []
    scene.itemChanged.connect(lambda ids: ids_seen.append(list(ids or [])))

    print("\n=== 3. 双击改文字 → 写回真值 ===")
    lst.item(1).setText("香瓜")
    app.processEvents()
    check("改文字写回 widgetText",
          it.page_record()["widgetText"] == "苹果\n香瓜\n橘子",
          repr(it.page_record()["widgetText"]))
    check("改文字广播本图元 id", ids_seen and ids_seen[-1] == [iid],
          str(ids_seen[-1] if ids_seen else None))

    print("\n=== 4. 新增 / 删除 / 排序 ===")
    editor.add_option()
    app.processEvents()
    check("新增一项（默认名）", list_texts(lst)[-1] == "选项 4", str(list_texts(lst)))
    check("新增写回 widgetText",
          it.page_record()["widgetText"].splitlines()[-1] == "选项 4")

    # 取消编辑态（新增会自动进入 inline editor），避免后续 setText 落在编辑器里
    lst.item(0).setText("西瓜")
    app.processEvents()
    # 选中末项后删除
    lst.setCurrentRow(lst.count() - 1)
    editor.delete_selected()
    app.processEvents()
    check("删除末项", list_texts(lst) == ["西瓜", "香瓜", "橘子"],
          str(list_texts(lst)))
    check("删除写回 widgetText",
          it.page_record()["widgetText"] == "西瓜\n香瓜\n橘子",
          repr(it.page_record()["widgetText"]))

    # 上移：选中「橘子」(index 2) → 上移到 1
    lst.setCurrentRow(2)
    editor.move_selected(-1)
    app.processEvents()
    check("上移排序", list_texts(lst) == ["西瓜", "橘子", "香瓜"],
          str(list_texts(lst)))
    check("上移写回 widgetText",
          it.page_record()["widgetText"] == "西瓜\n橘子\n香瓜")

    # 下移：选中首项「西瓜」→ 下移到 1
    lst.setCurrentRow(0)
    editor.move_selected(1)
    app.processEvents()
    check("下移排序", list_texts(lst) == ["橘子", "西瓜", "香瓜"],
          str(list_texts(lst)))
    check("下移写回 widgetText",
          it.page_record()["widgetText"] == "橘子\n西瓜\n香瓜")

    print("\n=== 5. 边界：上下越界不动 / 末尾单项 ===")
    before = list_texts(lst)
    lst.setCurrentRow(0)
    editor.move_selected(-1)   # 首项再上移，应无操作
    app.processEvents()
    check("首项上移越界无变化", list_texts(lst) == before, str(list_texts(lst)))
    lst.setCurrentRow(lst.count() - 1)
    editor.move_selected(1)    # 末项再下移，应无操作
    app.processEvents()
    check("末项下移越界无变化", list_texts(lst) == before, str(list_texts(lst)))

    print("\n=== 6. 几何 / 其它字段零改动 ===")
    check("几何零改动",
          (it.page_center(), it.page_size(), it.page_local_angle()) == geo0)
    rec1 = it.page_record()
    diff_keys = {k for k in set(rec0) | set(rec1) if rec0.get(k) != rec1.get(k)}
    check("只有 widgetText 变化", diff_keys == {"widgetText"}, str(diff_keys))

    print("\n=== 7. 撤销 / 重做 ===")
    scene.itemChanged.disconnect()

    def cur_text() -> str:
        # restore() 会重建图元对象，必须每次按 id 重新取，不能缓存 it
        obj = scene.find_item(iid)
        return obj.page_record()["widgetText"] if obj is not None else ""

    final_text = cur_text()
    check("编辑后文本非初始", final_text != "苹果\n香蕉\n橘子", final_text)
    # 逐次撤销，直到回到初始文本（最多 12 步，防死循环）
    for _ in range(12):
        if cur_text() == "苹果\n香蕉\n橘子":
            break
        if not window.history.undo():
            break
        app.processEvents()
    check("撤销回到初始选项", cur_text() == "苹果\n香蕉\n橘子", repr(cur_text()))
    # 重做回到最后一步
    for _ in range(12):
        if cur_text() == final_text:
            break
        if not window.history.redo():
            break
        app.processEvents()
    check("重做恢复编辑结果", cur_text() == final_text, repr(cur_text()))

    print("\n=== 8. 空文本缺省「选项 1」===")
    empty = ComboOptionsEditor("")
    check("空文本显示单项选项 1", list_texts(empty.list) == ["选项 1"],
          str(list_texts(empty.list)))

    print("\n=== 9. 非 combobox 仍是多行文本框 ===")
    scene.clearSelection()
    line = scene.create_item("widget:lineedit", (400.0, 200.0), (320.0, 120.0),
                             widgetText="你好")
    line.setSelected(True)
    app.processEvents()
    wp2 = None
    for i in range(panel.stack.count()):
        if panel.stack.widget(i).objectName() == "widget":
            wp2 = panel.stack.widget(i)
            break
    check("lineedit 不出现选项编辑器",
          one(wp2, "widgetComboOptions") is None)
    tas = [w for w in wp2.findChildren(QPlainTextEdit)
           if w.objectName() == "propTextArea"]
    check("lineedit 保留多行文本框", len(tas) >= 1, str(len(tas)))

    # 关窗前清理选中，避免 Qt 析构期回调噪音
    scene.clearSelection()
    app.processEvents()

    print(f"\n结果：{'全部通过' if not FAILURES else str(len(FAILURES)) + ' 项失败'}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
