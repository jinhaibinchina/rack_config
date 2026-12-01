"""Designer_V2 多选「共同属性」批量编辑门禁。

运行::

    .venv/Scripts/python.exe tools/verify_designer_v2_multi_edit.py

覆盖：多选页装配 / 一致值与多值标记 / 各字段批量写入 / 细粒度广播 ids /
撤销重做 / 几何零改动 / 单选与空选中不受影响 / 文本专有字段。
全程只在内存里建场景，不读写任何 page_*.json。
"""

from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QLabel, QSpinBox, QWidget,
)

from Designer_V2.CoreQGraphics.ui import DesignerWindow  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond, detail="") -> None:
    ok = bool(cond)
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def nav_titles(panel) -> list[str]:
    return [panel.nav.topLevelItem(i).text(0)
            for i in range(panel.nav.topLevelItemCount())]


def by_name(root, object_name: str) -> list:
    return [w for w in root.findChildren(QWidget)
            if w.objectName() == object_name]


def one(root, object_name: str):
    found = by_name(root, object_name)
    return found[0] if found else None


def card_titles(root) -> list[str]:
    return [w.text() for w in root.findChildren(QLabel)
            if w.objectName() == "propSectionTitle"]


def check_state(box) -> int:
    state = box.checkState()
    return getattr(state, "value", state)


def main() -> int:
    app = QApplication.instance() or QApplication([])  # noqa: F841
    window = DesignerWindow()
    app.processEvents()
    scene, panel = window.scene, window.property_panel

    rects = []
    for i, color in enumerate(("#ff0000", "#ff0000", "#00ff00")):
        it = scene.create_item("rect", (100.0 + i * 400.0, 200.0), (200.0, 160.0))
        it.set_style_value("stroke", color)
        rects.append(it)
    # 隐藏图元不会被 Qt 选中，多值样本改用 fill / fill_style / stroke 来造
    rects[0].set_style_value("fill", True)
    rects[1].set_style_value("fill", True)
    rects[2].set_style_value("fill", False)
    rects[0].set_style_value("fill_style", "solid")
    rects[1].set_style_value("fill_style", "solid")
    rects[2].set_style_value("fill_style", "dense1")
    ids = [it.item_id for it in rects]
    window.history.reset()

    print("=== 1. 多选页装配 ===")
    scene.select_items(rects)
    app.processEvents()
    check("多选两页：共同属性 + 选择概要",
          nav_titles(panel) == ["共同属性", "选择概要"], str(nav_titles(panel)))
    common = panel.stack.widget(0)
    check("共同属性页对象名沿用 multi",
          common is not None and common.objectName() == "multi",
          common.objectName() if common else "-")
    check("概要页对象名 multi_summary",
          panel.stack.count() > 1
          and panel.stack.widget(1).objectName() == "multi_summary")
    check("共同属性页有显示层级 / 描边填充卡片",
          {"显示与层级", "描边与填充"} <= set(card_titles(common)),
          str(card_titles(common)))
    check("非文本多选不出现文本卡片", "文本" not in card_titles(common))

    print("\n=== 2. 多值检测与标记 ===")
    labels = [w.text() for w in common.findChildren(QLabel)
              if w.objectName() == "propLabel"]
    check("取值不一致的字段标 ＊",
          any("描边色＊" in t for t in labels)
          and any("填充样式＊" in t for t in labels)
          and any("填充＊" in t for t in labels), str(labels))
    check("一致字段不标 ＊",
          any(t.startswith("显示") and "＊" not in t for t in labels)
          and any(t.startswith("线宽") and "＊" not in t for t in labels), str(labels))
    vis = one(common, "multiVisible")
    check("一致布尔不是半选", vis is not None and check_state(vis) == 2,
          check_state(vis) if vis else "-")
    fill_box = one(common, "multiFill")
    check("多值布尔用三态半选", fill_box is not None and check_state(fill_box) == 1,
          check_state(fill_box) if fill_box else "-")
    combo = one(common, "multiFillStyle")
    check("多值枚举首项是多值占位",
          isinstance(combo, QComboBox) and combo.count() > 0
          and "多值" in combo.itemText(0) and combo.currentIndex() == 0,
          f"{combo.itemText(0) if combo else '-'} idx={combo.currentIndex() if combo else '-'}")

    print("\n=== 3. 各字段一次写入全部选中图元 ===")
    geom_before = [
        {k: it.to_page_record().get(k)
         for k in ("center_pos", "origin_pos", "width", "height", "rotate")}
        for it in rects
    ]
    stroke = one(common, "multiStroke")
    stroke.set_color(QColor("#123456"), notify=True)
    app.processEvents()
    check("批量描边色",
          all(scene.find_item(i).style_value("stroke") == "#123456" for i in ids),
          str([scene.find_item(i).style_value("stroke") for i in ids]))

    width = one(common, "multiStrokeWidth")
    width.setValue(9)
    app.processEvents()
    check("批量线宽",
          all(scene.find_item(i).style_value("strokeWidth") == 9 for i in ids))

    lock = one(common, "multiLocked")
    lock.setChecked(True)
    app.processEvents()
    check("批量锁定",
          all(scene.find_item(i).is_locked() for i in ids))

    combo = one(common, "multiFillStyle")
    idx = combo.findData("dense1")
    combo.setCurrentIndex(idx)
    app.processEvents()
    check("多值枚举选中后统一写入",
          all(scene.find_item(i).style_value("fill_style") == "dense1" for i in ids))
    check("占位项在提交后移除",
          all("多值" not in combo.itemText(i) for i in range(combo.count())))

    opacity = one(common, "multiOpacity")
    prev_opacity = [scene.find_item(i).style_value("opacity", 255) for i in ids]
    seen: list[list[int]] = []
    slot = lambda changed: seen.append(list(changed))
    scene.itemChanged.connect(slot)
    opacity.setValue(180)
    app.processEvents()
    check("批量不透明度",
          all(scene.find_item(i).style_value("opacity") == 180 for i in ids))
    check("一次编辑只广播一次细粒度 ids",
          len(seen) == 1 and set(seen[0]) == set(ids), str(seen))
    scene.itemChanged.disconnect(slot)

    print("\n=== 4. 撤销 / 重做（紧跟该次编辑，避免其它编辑插入撤销点） ===")
    window.history.undo()
    app.processEvents()
    check("撤销回退批量不透明度",
          [scene.find_item(i).style_value("opacity", 255) for i in ids]
          == prev_opacity,
          str([scene.find_item(i).style_value("opacity", 255) for i in ids]))
    window.history.redo()
    app.processEvents()
    check("重做恢复批量不透明度",
          all(scene.find_item(i).style_value("opacity") == 180 for i in ids))
    # restore 重建了图元对象 / 面板，重新取引用
    common = panel.stack.widget(0)

    # 可见性放最后测：隐藏会改变 Qt 的选中集合，后续面板引用会失效
    vis = one(common, "multiVisible")
    vis.setChecked(False)
    app.processEvents()
    check("批量显示 / 隐藏",
          all(not scene.find_item(i).get_visibility() for i in ids))

    check("批量样式编辑不碰几何",
          all({k: scene.find_item(i).to_page_record().get(k)
               for k in ("center_pos", "origin_pos", "width", "height", "rotate")}
              == old
              for i, old in zip(ids, geom_before)))
    check("批量编辑后页面标脏", scene.is_modified())

    print("\n=== 5. 单选 / 空选中不受影响 ===")
    scene.clearSelection()
    first = scene.find_item(ids[0])
    first.set_visibility(True)      # 上一步批量隐藏了，隐藏图元 Qt 不给选中
    first.setSelected(True)
    app.processEvents()
    check("单选回到常规 / 外观 / 布局",
          "常规" in nav_titles(panel) and "共同属性" not in nav_titles(panel),
          str(nav_titles(panel)))
    scene.clearSelection()
    app.processEvents()
    check("空选中回到页面属性",
          nav_titles(panel) == ["页面属性"], str(nav_titles(panel)))

    print("\n=== 6. 全文本多选的专有字段 ===")
    texts = []
    for i in range(2):
        it = scene.create_item("text", (i * 300.0, 900.0))
        it.set_page_field("context", f"T{i}")
        it.set_style_value("font_size", 12 + i * 12)
        texts.append(it)
    scene.select_items(texts)
    app.processEvents()
    common = panel.stack.widget(0)
    check("全文本多选出现文本卡片", "文本" in card_titles(common),
          str(card_titles(common)))
    check("文本字号字段多值标 ＊",
          any("字号＊" in w.text() for w in common.findChildren(QLabel)
              if w.objectName() == "propLabel"))
    size = one(common, "multiFontSize")
    size.setValue(20)
    app.processEvents()
    check("批量字号写入全部文本",
          all(it.style_value("font_size") == 20 for it in texts))
    family = one(common, "multiFontFamily")
    check("文本字体下拉存在", family is not None)

    # 与 design_window.closeEvent 同一口径：析构期 Qt 先销毁 C++ scene，
    # 残留选中会补发 selectionChanged 打到已失效的对象上，先清干净再关窗。
    scene.clearSelection()
    scene.mark_saved()
    window.close()
    app.processEvents()

    print(f"\n结果：{'全部通过' if not FAILURES else str(len(FAILURES)) + ' 项失败'}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
