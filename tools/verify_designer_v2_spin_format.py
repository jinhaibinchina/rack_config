"""Designer_V2 数值输入控件（spinbox）格式属性门禁。

运行::

    .venv/Scripts/python.exe tools/verify_designer_v2_spin_format.py

覆盖：widgetText 的 notation/decimals/width/zeropad 解析缺省 / 十进制小数 /
科学计数 / 字符域补宽补零与容量上限推导 / 手写 max 取较小者 /
设计态自绘与运行态控件文本同源 / 属性面板格式卡片
双向同步与缺省不补键 / 细粒度广播 ids / 撤销重做 / 几何与其它字段零改动 /
存量整数页面行为零改动 / min>max 交换与 value clamp。全程内存建场景，
不读写任何 page_*.json。
"""

from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QPlainTextEdit,
    QSpinBox, QWidget,
)

from Designer_V2.CoreQGraphics.g_widgets import (  # noqa: E402
    SPIN_NOTATION_DECIMAL, SPIN_NOTATION_SCIENTIFIC, derived_spin_maximum,
    derived_spin_minimum, format_spin_value, set_spin_format,
    widget_display_text, widget_spin_config, widget_spin_format,
)
from Designer_V2.CoreQGraphics.ui import DesignerWindow  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond, detail="") -> None:
    ok = bool(cond)
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def one(root, object_name: str):
    found = [w for w in root.findChildren(QWidget)
             if w.objectName() == object_name]
    return found[0] if found else None


def widget_page(panel):
    for i in range(panel.stack.count()):
        if panel.stack.widget(i).objectName() == "widget":
            return panel.stack.widget(i)
    return None


def main() -> int:
    app = QApplication.instance() or QApplication([])  # noqa: F841

    print("=== 1. 解析缺省与存量零改动 ===")
    f0 = widget_spin_format("min=0\nmax=100\nvalue=62")
    check("缺省解析：十进制 / 0 位 / 不补宽 / 不补零",
          (f0.notation, f0.decimals, f0.width, f0.zeropad)
          == (SPIN_NOTATION_DECIMAL, 0, 0, False), str(f0))
    check("缺省显示与旧 widget_spin_config 一致",
          widget_display_text("spinbox", "min=0\nmax=100\nvalue=62")
          == str(widget_spin_config("min=0\nmax=100\nvalue=62")[2]))
    check("空文本缺省 0/99/0",
          widget_spin_format("").minimum == 0
          and widget_spin_format("").maximum == 99
          and widget_spin_format("").value == 0)

    print("\n=== 2. min>max 交换 / value clamp / 非法值回退 ===")
    fs = widget_spin_format("min=100\nmax=1\nvalue=999")
    check("min>max 交换", (fs.minimum, fs.maximum) == (1.0, 100.0), str(fs))
    check("value clamp 到 max", fs.value == 100.0, str(fs.value))
    fb = widget_spin_format("min=oops\nmax=abc\ndecimals=xyz\nnotation=???")
    check("非法数值回退缺省",
          (fb.minimum, fb.maximum, fb.decimals, fb.notation)
          == (0.0, 99.0, 0, SPIN_NOTATION_DECIMAL), str(fb))
    fc = widget_spin_format("decimals=99\nwidth=-5")
    check("小数位/宽度被 clamp", (fc.decimals, fc.width) == (6, 0), str(fc))

    print("\n=== 2b. 字符域容量推导最大值 ===")
    # 图片场景：width=7 / decimals=1，小数点占 1 位 → 整数 5 位 → 99999.9
    cap = widget_spin_format("decimals=1\nwidth=7")
    check("图片场景推导上限 99999.9", cap.maximum == 99999.9, str(cap))
    check("容量字段与推导函数一致",
          cap.capacity_maximum == derived_spin_maximum(7, 1, 0.0) == 99999.9)
    check("未写 max 时不再固定 99",
          widget_spin_format("width=7").maximum == 9999999.0,
          str(widget_spin_format("width=7").maximum))
    small = widget_spin_format("min=0\nmax=1000\ndecimals=1\nwidth=7")
    large = widget_spin_format("min=0\nmax=200000\ndecimals=1\nwidth=7")
    check("手写 max 较小则生效", small.maximum == 1000.0, str(small.maximum))
    check("手写 max 较大则被容量压住", large.maximum == 99999.9,
          str(large.maximum))
    check("负号额外占 1 位 → 9999.9",
          widget_spin_format("min=-1\ndecimals=1\nwidth=7").maximum == 9999.9)
    check("整数无小数点 → 9999999",
          widget_spin_format("width=7").maximum == 9999999.0)
    check("未设字符域仍 99 且容量为空",
          widget_spin_format("").maximum == 99.0
          and widget_spin_format("").capacity_maximum is None)
    check("存量手写 max 不受影响",
          widget_spin_format("min=0\nmax=100\nvalue=62").maximum == 100.0)
    check("value clamp 到容量上限",
          widget_spin_format("value=999999\ndecimals=1\nwidth=7").value
          == 99999.9)
    check("宽度过小安全退化",
          widget_spin_format("decimals=1\nwidth=1").capacity_maximum == 0.9)

    print("\n=== 2c. 字符域对称负下限 / 负数可输入 ===")
    neg = widget_spin_format("decimals=1\nwidth=7")
    check("未写 min 时下限对称推导 -99999.9",
          neg.minimum == -99999.9 and neg.maximum == 99999.9, str(neg))
    check("推导下限与函数一致",
          neg.minimum == derived_spin_minimum(7, 1) == -99999.9)
    check("存量无字符域 min 仍 0",
          widget_spin_format("min=0\nmax=100").minimum == 0.0)
    check("手写负 min 生效",
          widget_spin_format("min=-10\ndecimals=1\nwidth=7").minimum == -10.0)
    from Designer_V2.CoreQGraphics.g_widgets import create_control

    def state_of(widget, text):
        return getattr(widget.lineEdit().validator().validate(text, len(text))[0],
                       "value", -1)

    neg_w = create_control({"widgetType": "spinbox", "widgetText":
                            "decimals=1\nwidth=7"})
    check("validator 接受负数 -5", state_of(neg_w, "-5") == 2,
          str(state_of(neg_w, "-5")))
    check("validator 接受下限值", state_of(neg_w, "-99999.9") == 2,
          str(state_of(neg_w, "-99999.9")))
    neg_w.deleteLater()
    stock = create_control({"widgetType": "spinbox", "widgetText":
                            "min=0\nmax=100"})
    check("存量 validator 仍拒绝负数", state_of(stock, "-5") == 0,
          str(state_of(stock, "-5")))
    stock.deleteLater()

    pad_neg = widget_spin_format("decimals=1\nwidth=7\nzeropad=1")
    check("补零负号留在最左 -0005.0",
          format_spin_value(pad_neg, -5.0) == "-0005.0",
          repr(format_spin_value(pad_neg, -5.0)))
    pad_w = create_control({"widgetType": "spinbox", "widgetText":
                            "decimals=1\nwidth=7\nzeropad=1"})
    # valueFromText 直接调用：兼容程序化回读两种写法
    check("valueFromText 回读新负号串",
          pad_w.valueFromText("-0005.0") == -5.0)
    check("valueFromText 兼容旧中间负号串",
          pad_w.valueFromText("000-5.0") == -5.0)
    # validator：新格式被接受并正确回读（旧中间负号串会被 Qt 事先拦掉，属预期）
    check("validator 接受新负号串", state_of(pad_w, "-0005.0") == 2,
          str(state_of(pad_w, "-0005.0")))
    pad_w.lineEdit().setText("-0005.0")
    pad_w.interpretText()
    check("新负号串 interpretText 回读为 -5", pad_w.value() == -5.0,
          str(pad_w.value()))
    pad_w.deleteLater()

    print("\n=== 3. 四种格式显示 ===")
    decimal = "min=0\nmax=100\nvalue=62\ndecimals=2"
    sci = "min=0\nmax=1\nvalue=0.5\ndecimals=3\nnotation=scientific"
    pad = "min=1\nmax=1000\nvalue=7\nwidth=7\nzeropad=1"
    space = "min=1\nmax=1000\nvalue=7\nwidth=7"
    check("十进制小数显示", widget_display_text("spinbox", decimal) == "62.00",
          widget_display_text("spinbox", decimal))
    check("科学计数显示", widget_display_text("spinbox", sci) == "5.000e-01",
          widget_display_text("spinbox", sci))
    check("补零宽度显示", widget_display_text("spinbox", pad) == "0000007",
          widget_display_text("spinbox", pad))
    check("空格宽度显示", widget_display_text("spinbox", space) == " " * 6 + "7",
          repr(widget_display_text("spinbox", space)))
    check("format_spin_value 与设计态同源",
          format_spin_value(widget_spin_format(pad)) == "0000007")

    print("\n=== 4. 运行态真实控件类型与文本 ===")
    from Designer_V2.CoreQGraphics.g_widgets import create_control

    def control(text):
        return create_control({"widgetType": "spinbox", "widgetText": text})

    plain = control("min=0\nmax=100\nvalue=62")
    check("存量整数走原生 QSpinBox", type(plain) is QSpinBox, type(plain).__name__)
    check("存量控件文本 62", plain.text() == "62", plain.text())
    plain.deleteLater()

    dec_w = control(decimal)
    check("小数格式走 QDoubleSpinBox 子类",
          isinstance(dec_w, QDoubleSpinBox), type(dec_w).__name__)
    check("小数控件文本与自绘同源", dec_w.text() == "62.00", dec_w.text())
    dec_w.deleteLater()

    sci_w = control(sci)
    check("科学计数控件文本与自绘同源", sci_w.text() == "5.000e-01", sci_w.text())
    sci_w.deleteLater()

    pad_w = control(pad)
    check("补零控件文本与自绘同源", pad_w.text() == "0000007", pad_w.text())
    pad_w.deleteLater()

    print("\n=== 5. set_spin_format 增量写回 / 缺省不补键 ===")
    check("回到缺省删键",
          set_spin_format("min=0\nmax=100\nvalue=62\ndecimals=2", decimals=0)
          == "min=0\nmax=100\nvalue=62")
    merged = set_spin_format("min=0\nmax=100\nvalue=62", width=7, zeropad=1)
    check("增量追加保序", merged == "min=0\nmax=100\nvalue=62\nwidth=7\nzeropad=1",
          merged)
    check("只改指定键不冲掉其它",
          set_spin_format("min=-5\nmax=9\nvalue=3\nfoo=bar", decimals=1)
          == "min=-5\nmax=9\nvalue=3\nfoo=bar\ndecimals=1")

    print("\n=== 6. 属性面板格式卡片 ===")
    window = DesignerWindow()
    app.processEvents()
    scene, panel = window.scene, window.property_panel
    it = scene.create_item("widget:spinbox", (100.0, 200.0), (320.0, 120.0),
                           widgetText="min=0\nmax=100\nvalue=62")
    iid = it.item_id
    window.history.reset()

    scene.clearSelection()
    it.setSelected(True)
    app.processEvents()
    wp = widget_page(panel)
    check("控件页有数值格式卡片",
          one(wp, "spinNotation") is not None
          and one(wp, "spinDecimals") is not None
          and one(wp, "spinWidth") is not None
          and one(wp, "spinZeroPad") is not None)
    textarea = [w for w in wp.findChildren(QPlainTextEdit)
                if w.objectName() == "propTextArea"][0]
    check("卡片回显缺省值",
          one(wp, "spinNotation").currentData() == SPIN_NOTATION_DECIMAL
          and one(wp, "spinDecimals").value() == 0
          and one(wp, "spinWidth").value() == 0
          and not one(wp, "spinZeroPad").isChecked())
    cap_label = one(wp, "spinCapacity")
    check("上限标签初始回显手写 max",
          cap_label is not None and "100" in cap_label.text()
          and "沿用 max" in cap_label.text(),
          cap_label.text() if cap_label else "-")

    ids_seen: list = []
    scene.itemChanged.connect(lambda ids: ids_seen.append(list(ids or [])))
    geo0 = (it.page_center(), it.page_size(), it.page_local_angle())
    rec0 = dict(it.page_record())

    print("\n=== 7. 卡片编辑 → 写回 / 同步 / 广播 ===")
    one(wp, "spinDecimals").setValue(2)
    app.processEvents()
    check("小数位写回 widgetText",
          it.page_record()["widgetText"].endswith("decimals=2"),
          repr(it.page_record()["widgetText"]))
    check("文本框同步", "decimals=2" in textarea.toPlainText())
    check("广播本图元 id", ids_seen and ids_seen[-1] == [iid],
          str(ids_seen[-1] if ids_seen else None))

    one(wp, "spinWidth").setValue(7)
    app.processEvents()
    z = one(wp, "spinZeroPad")
    z.setChecked(True)
    app.processEvents()
    nt = one(wp, "spinNotation")
    nt.setCurrentIndex(nt.findData(SPIN_NOTATION_SCIENTIFIC))
    app.processEvents()
    check("四项都写回",
          all(k in it.page_record()["widgetText"]
              for k in ("decimals=2", "width=7", "zeropad=1",
                        "notation=scientific")),
          repr(it.page_record()["widgetText"]))
    check("上限标签随格式刷新并标明手写较小",
          "9999.99" in cap_label.text() and "手写上限" in cap_label.text(),
          cap_label.text())

    print("\n=== 8. 文本框手改 → 卡片回显 ===")
    # 不 blockSignals：模拟用户真实手改，textChanged 同时触发回显与写回
    textarea.setPlainText("min=0\nmax=100\nvalue=62")
    app.processEvents()
    check("文本框改动刷新卡片",
          one(wp, "spinDecimals").value() == 0
          and one(wp, "spinWidth").value() == 0
          and not one(wp, "spinZeroPad").isChecked()
          and one(wp, "spinNotation").currentData() == SPIN_NOTATION_DECIMAL)
    # 恢复一个格式态供后续写回 / 几何检查
    textarea.setPlainText("min=0\nmax=100\nvalue=62\nwidth=7\nzeropad=1")
    app.processEvents()
    check("文本框手改也写回真值", "width=7" in it.page_record()["widgetText"],
          repr(it.page_record()["widgetText"]))

    print("\n=== 9. 几何 / 其它字段零改动 ===")
    check("几何零改动",
          (it.page_center(), it.page_size(), it.page_local_angle()) == geo0)
    rec1 = it.page_record()
    diff = {k for k in set(rec0) | set(rec1) if rec0.get(k) != rec1.get(k)}
    check("只有 widgetText 变化", diff == {"widgetText"}, str(diff))

    print("\n=== 10. 撤销 / 重做 ===")
    scene.itemChanged.disconnect()

    def cur_text() -> str:
        obj = scene.find_item(iid)
        return obj.page_record()["widgetText"] if obj is not None else ""

    final_text = cur_text()
    for _ in range(15):
        if cur_text() == "min=0\nmax=100\nvalue=62":
            break
        if not window.history.undo():
            break
        app.processEvents()
    check("撤销回到初始文本", cur_text() == "min=0\nmax=100\nvalue=62",
          repr(cur_text()))
    for _ in range(15):
        if cur_text() == final_text:
            break
        if not window.history.redo():
            break
        app.processEvents()
    check("重做恢复格式文本", cur_text() == final_text, repr(cur_text()))

    scene.clearSelection()
    app.processEvents()

    print(f"\n结果：{'全部通过' if not FAILURES else str(len(FAILURES)) + ' 项失败'}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
