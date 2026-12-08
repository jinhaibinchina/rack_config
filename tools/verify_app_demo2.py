"""App_Demo2 门禁：场景加载 / OPC UA 读写闭环 / 数组元素绑定 / 零污染。

运行：

    .venv/Scripts/python.exe tools/verify_app_demo2.py

全程 offscreen，使用动态空闲端口起内置仿真服务，不碰真实 PLC。
绑定清单从当前 ``demo_test.json`` 现场读取，场景改动后门禁仍有效。
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from App_Demo2.demo_app import (  # noqa: E402
    PROGRAM_FILE, _startup_program_text, build,
)
from App_Demo2.scene_variables import DEFAULT_SCENE, load_scene_variables  # noqa: E402
from App_PopPick_Motion_Editer.code_editor import CodeEditor  # noqa: E402

STORAGE_TAG = "GlobalVars.GVL_HMI.displayStorageInfo.axHasBox[0,0]"
STORAGE_TAG_01 = "GlobalVars.GVL_HMI.displayStorageInfo.axHasBox[0,1]"
STATION_TAG = "GlobalVars.GVL_HMI.displayWorkstationInfo.axHasBox[0]"
MEMBER_TAG = "GlobalVars.GVL_HMI.asManualServo[1].stop"
results: list[tuple[str, bool, str]] = []


class _WheelSpy(QObject):
    """记录编辑器是否真的收到了转发的滚轮事件。"""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[QEvent] = []

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Wheel:
            self.events.append(event)
        return False


def _free_endpoint() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return f"opc.tcp://127.0.0.1:{sock.getsockname()[1]}"


ENDPOINT = _free_endpoint()


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  {detail}" if detail else ""))


def pump(app: QApplication, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_until(app: QApplication, pred, seconds: float = 10.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    variables = load_scene_variables(DEFAULT_SCENE)
    page = json.loads(Path(DEFAULT_SCENE).read_text(encoding="utf-8"))
    bindings: list[tuple[str, str, str, str]] = []
    for item in page.get("items", ()):
        for field, entry in (item.get("bindings") or {}).items():
            if isinstance(entry, dict) and entry.get("tag"):
                bindings.append((str(item.get("name")), str(entry["tag"]),
                                 str(field), str(entry.get("mode") or "r")))
    read_entries = [b for b in bindings if b[3] in ("r", "rw")]
    read_tags = {tag for _, tag, _, _ in read_entries}
    write_bindings = [b for b in bindings if b[3] in ("w", "rw")]

    # 场景后续扩容过（162 → 170），这里只守住下界，不再钉死旧数字。
    check("场景变量解析", len(variables.specs) >= 162,
          f"{len(variables.specs)} 个点位")
    check("派生元素 tag 已识别", STORAGE_TAG in variables.bound_tags
          and any(ref.tag == STORAGE_TAG for ref in variables.array_refs),
          f"数组元素 {len(variables.array_refs)} 个")
    check("绑定点位可解析",
          all(variables.resolve_spec(tag) for _, tag, _, _ in bindings),
          f"{len(bindings)} 条绑定（读 {len(read_entries)} / 写 {len(write_bindings)}）")

    member_spec = variables.by_tag(MEMBER_TAG)
    check("结构体成员 tag 解析到节点",
          member_spec is not None and variables.is_member_tag(MEMBER_TAG)
          and member_spec.type_name == "Bool"
          and member_spec.node_id.endswith("asManualServo[1].stop"),
          member_spec.node_id if member_spec else "未解析")
    check("结构体成员 tag 进订阅映射",
          variables.node_map.get(MEMBER_TAG) ==
          (member_spec.node_id if member_spec else None))

    window, bridge, server = build(
        "sim", endpoint=ENDPOINT, auto_step=False, publish_ms=100)
    stage = window.stage
    try:
        editor = stage.widget("程序监控")
        check("程序监控嵌入 CodeEditor", isinstance(editor, CodeEditor),
              type(editor).__name__)
        startup_text = _startup_program_text()
        check("启动自动打开 robot 程序",
              isinstance(editor, CodeEditor) and editor.toPlainText() == startup_text,
              f"{PROGRAM_FILE.name}: {len(startup_text.splitlines())} 行")
        font_pt = editor.font().pointSizeF() if isinstance(editor, CodeEditor) else 0.0
        check("程序编辑器字号按图元放大", font_pt > 11.0,
              f"{font_pt:.1f}pt（默认 11pt 在 page 坐标里不可读）")
        doc_pt = editor.document().defaultFont().pointSizeF() \
            if isinstance(editor, CodeEditor) else 0.0
        no_pt = editor.line_number_area.font().pointSizeF() \
            if isinstance(editor, CodeEditor) else 0.0
        check("行号栏字号与正文同步",
              abs(doc_pt - font_pt) < 0.1 and abs(no_pt - font_pt) < 0.1,
              f"正文/文档 {font_pt:.1f}/{doc_pt:.1f}pt，行号 {no_pt:.1f}pt")

        # 编辑器内的滚轮只滚编辑器，不泄漏给 QGraphicsView 缩放画布；
        # 进入 / 离开编辑器时显式关 / 开画布缩放门控。
        # QAbstractScrollArea 的滚轮由 viewport 处理，发给控件本身不会滚动。
        window.show()
        pump(app, 0.2)
        scale_before_wheel = stage.view.transform().m11()
        sb_before = editor.verticalScrollBar().value()
        wheel = QWheelEvent(
            QPointF(10, 10), QPointF(10, 10), QPoint(0, 0), QPoint(0, -120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(editor.viewport(), wheel)
        check("editor 内滚轮滚动文本且不缩放画布",
              wheel.isAccepted() and stage.view.transform().m11() == scale_before_wheel
              and editor.verticalScrollBar().value() > sb_before,
              f"accepted={wheel.isAccepted()}, 滚动条 {sb_before}→"
              f"{editor.verticalScrollBar().value()}, "
              f"scale={stage.view.transform().m11():.3f}")

        # view 自己会吃掉滚轮，必须在 view 层把 editor 区域的事件转进去。
        proxy = editor.graphicsProxyWidget()
        center = stage.view.mapFromScene(proxy.sceneBoundingRect()).boundingRect().center()
        wheel_vp = QWheelEvent(
            QPointF(center), QPointF(center), QPoint(0, 0), QPoint(0, -120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False)
        scale_before_vp = stage.view.transform().m11()
        sb_before_vp = editor.verticalScrollBar().value()
        spy = _WheelSpy()
        editor.viewport().installEventFilter(spy)
        handled = window.eventFilter(stage.view.viewport(), wheel_vp)
        editor.viewport().removeEventFilter(spy)
        sb_after_vp = editor.verticalScrollBar().value()
        check("视图层把 editor 区域滚轮转给 viewport",
              handled and len(spy.events) == 1 and spy.events[0].isAccepted()
              and sb_after_vp > sb_before_vp
              and stage.view.transform().m11() == scale_before_vp,
              f"handled={handled}, 到达 viewport {len(spy.events)} 次, "
              f"滚动条 {sb_before_vp}→{sb_after_vp}, "
              f"scale={stage.view.transform().m11():.3f}")

        QApplication.sendEvent(editor, QEvent(QEvent.Type.Enter))
        check("进入 editor 关闭画布缩放", not stage.view.is_zoom_enabled())
        QApplication.sendEvent(editor, QEvent(QEvent.Type.Leave))
        check("离开 editor 恢复画布缩放", stage.view.is_zoom_enabled())
        check("场景装载", len(stage.elements()) == len(page.get("items", ())),
              stage.report())
        check("设计态绑定注册",
              stage.page_binding_count() == len(read_entries)
              and stage.page_write_count() == len(write_bindings),
              f"读 {stage.page_binding_count()}/{len(read_entries)}，"
              f"写 {stage.page_write_count()}/{len(write_bindings)}")

        ok = wait_until(app, lambda: bridge.connected, 12.0)
        check("OPC UA 连接", ok, ENDPOINT)
        ok = wait_until(app, lambda: all(
            tag in bridge.values() for tag in read_tags), 12.0)
        check("订阅初值到达（含派生 tag）", ok,
              f"已收 {len(bridge.values())} 个点")

        # 结构体成员是独立节点：派生 tag 必须按真实 NodeId 写入并回读标量。
        ok = MEMBER_TAG in bridge.values()
        check("结构体成员节点订阅", ok,
              f"{MEMBER_TAG}={bridge.value(MEMBER_TAG)!r}")
        ok = bridge.write(MEMBER_TAG, True)
        ok = ok and wait_until(
            app, lambda: bridge.value(MEMBER_TAG) is True, 6.0)
        check("结构体成员 tag 写入", ok,
              f"{MEMBER_TAG}={bridge.value(MEMBER_TAG)!r}, "
              f"last_error={bridge._client.last_error if bridge._client else ''!r}")  # noqa: SLF001

        # 真机 OPC UA 会把二维数组回传成 list[list[bool]]（20 行 × 10 列），
        # 派生 tag 必须取到标量元素，不能把整行塞给 bool 绑定。
        base_tag = variables.array_ref_of(STORAGE_TAG).base_tag  # type: ignore[union-attr]
        spec = variables.by_tag(base_tag)
        nested = [[False] * 10 for _ in range(20)]
        nested[0][1] = True
        check("嵌套数组按二维下标取值",
              spec is not None and spec.element_value(nested, (0, 1)) is True
              and spec.element_value(nested, (0, 0)) is False)
        updated = spec.set_element_value(nested, (0, 2), True)  # type: ignore[union-attr]
        check("嵌套数组写回不改原值",
              updated[0][2] is True and nested[0][2] is False)
        # 直测展开即可，不要 pump：订阅发布会把仿真服务里的旧值推回来覆盖。
        bridge._on_node_changed(base_tag, nested)  # noqa: SLF001 - 门禁直测展开
        check("嵌套推送展开成标量派生值",
              bridge.value(STORAGE_TAG_01) is True
              and bridge.value(STORAGE_TAG) is False,
              f"[0,1]={bridge.value(STORAGE_TAG_01)!r}, "
              f"[0,0]={bridge.value(STORAGE_TAG)!r}")

        # editor 的在线监控只走 Modbus TCP，不再由 OPC UA 的 prg_texts 驱动。
        monitor = window.editor_monitor
        sim = window.modbus_sim
        ok = wait_until(
            app, lambda: monitor is not None and monitor.connected
            and bool(getattr(editor, "_var_values", None)), 6.0)
        check("程序监控 Modbus TCP 已连接", ok,
              f"{getattr(monitor, 'host', '?')}:{getattr(monitor, 'port', '?')}")
        check("Modbus V 值刷进在线监视",
              isinstance(editor, CodeEditor) and editor._var_values.get(0) == 1.5,  # noqa: SLF001
              f"V[0]={getattr(editor, '_var_values', {}).get(0)!r}")
        io_values = getattr(editor, "_io_values", None) or {}
        check("Modbus DI/DO 刷进在线监视",
              bool(io_values.get("di")) and bool(io_values.get("do"))
              and io_values["di"][0] == 1 and io_values["do"][1] == 1,
              f"DI[0]={(io_values.get('di') or {}).get(0)!r}, "
              f"DO[1]={(io_values.get('do') or {}).get(1)!r}")
        check("Modbus 系统状态标记执行行",
              isinstance(editor, CodeEditor) and editor._exec_line == 3,  # noqa: SLF001
              f"_exec_line={getattr(editor, '_exec_line', None)!r}")

        # 服务端推值（真实 Modbus 写）→ 轮询 → editor 刷新。
        if sim is not None:
            sim.step()
            if monitor is not None:
                monitor.poll()
        pump(app, 0.2)
        check("Modbus 推值刷新在线监视",
              isinstance(editor, CodeEditor)
              and editor._var_values.get(0) == 2.5  # noqa: SLF001
              and editor._exec_line == 4,  # noqa: SLF001
              f"V[0]={getattr(editor, '_var_values', {}).get(0)!r}, "
              f"_exec_line={getattr(editor, '_exec_line', None)!r}")

        # 用户报的用例：axHasBox[0,0] 变化 → 对应箱子图元可见性刷新。
        target_item = next((n for n, t, _, _ in bindings if t == STORAGE_TAG), "")
        element = stage.element_of(target_item)
        before = bool(bridge.value(STORAGE_TAG))
        expected = not before
        ok = bridge.write(STORAGE_TAG, expected)
        ok = ok and wait_until(
            app, lambda: bool(bridge.value(STORAGE_TAG)) is expected, 6.0)
        pump(app, 0.3)
        item = element.item() if element else None
        visible = bool(item and item.isVisible())
        check("数组元素写入并刷可见性", ok and visible is expected,
              f"{target_item}: 值={bridge.value(STORAGE_TAG)!r}, 可见={visible}")

        # 服务端推值同样要展开到派生 tag（工作站 axHasBox[0]）。
        before2 = bridge.value(STATION_TAG)
        server.step()  # type: ignore[union-attr]
        ok = wait_until(app, lambda: bridge.value(STATION_TAG) != before2, 6.0)
        pump(app, 0.3)
        check("服务端数组推值到派生 tag", ok,
              f"{STATION_TAG}: {before2!r} → {bridge.value(STATION_TAG)!r}")

        # 场景里已加的按钮：pressed 事件（置位）应经 TagBus 写到 OPC UA。
        pressed = next(((n, t) for n, t, f, _ in bindings if f == "pressed"), None)
        if pressed is not None:
            button = stage.widget(pressed[0])
            ok = isinstance(button, QPushButton)
            if ok:
                button.pressed.emit()  # type: ignore[union-attr]
                ok = wait_until(
                    app, lambda: bool(bridge.value(pressed[1])) is True, 6.0)
            check("按钮事件写 OPC UA（置位）", ok,
                  f"{pressed[0]} → {pressed[1]}={bridge.value(pressed[1])!r}")

        member_button = next(
            ((n, t) for n, t, f, _ in bindings
             if f == "pressed" and t == MEMBER_TAG), None)
        if member_button is not None:
            bridge.write(MEMBER_TAG, False)
            pump(app, 0.2)
            button = stage.widget(member_button[0])
            ok = isinstance(button, QPushButton)
            if ok:
                button.pressed.emit()  # type: ignore[union-attr]
                ok = wait_until(
                    app, lambda: bridge.value(MEMBER_TAG) is True, 6.0)
            check("按钮事件写结构体成员", ok,
                  f"{member_button[0]} → {MEMBER_TAG}={bridge.value(MEMBER_TAG)!r}, "
                  f"last_error={bridge._client.last_error if bridge._client else ''!r}")  # noqa: SLF001

        # 日志行文本变长时不能扩框（会以中心为锚点盖住相邻图元），
        # 应固定设计框、只缩字号；实在装不下时给出省略号文本。
        text_binding = next(
            ((n, t) for n, t, f, _ in bindings if f == "context"), None)
        if text_binding is not None:
            text_item = stage.element_of(text_binding[0])
            it = text_item.item() if text_item else None
            if it is not None:
                rect_before = it.boundingRect()
                font_before = float(it._style.font_size)
                long_text = ("2026-10-08-15:21:37.8 MOVL Plan SUCCESS: "
                             "s=2643.01,v0=0.00,vmax=2444.54") * 30
                ok = bridge.write(text_binding[1], long_text)
                ok = ok and wait_until(
                    app, lambda: bridge.value(text_binding[1]) == long_text, 6.0)
                pump(app, 0.4)
                rect_after = it.boundingRect()
                elided = getattr(it, "_runtime_text", None)
                check("长文本不撑破设计框",
                      ok and rect_after.width() == rect_before.width()
                      and rect_after.height() == rect_before.height(),
                      f"{rect_before.width():.1f}×{rect_before.height():.1f} → "
                      f"{rect_after.width():.1f}×{rect_after.height():.1f}")
                check("长文本缩字号并省略",
                      float(it._style.font_size) <= font_before
                      and bool(elided) and elided != long_text,
                      f"字号 {font_before:.0f} → {it._style.font_size:.0f}, "
                      f"显示 {str(elided)[:40]!r}")

        view = stage.view
        check("运行态画布缩放已开启",
              view.is_zoom_enabled() and view.is_pan_enabled()
              and view.fit_mode == "none")
        anchor = QPoint(240, 180)
        pump(app, 0.2)   # 等初始 fit_scene 跑完
        scale_before = view.transform().m11()
        scene_before = view.mapToScene(anchor)
        view._zoom_at(anchor, 1.2)  # noqa: SLF001 - 门禁直测缩放锚点
        scene_after = view.mapToScene(anchor)
        drift_px = (scene_after - scene_before).manhattanLength() \
            * view.transform().m11()
        check("滚轮缩放以光标为锚点",
              view.transform().m11() > scale_before
              # 滚动条值是整数像素，容差按像素算；固定场景坐标阈值在
              # fit 后缩放很小时会误报（1px 对应十几场景单位）。
              and drift_px < 2.0,
              f"scale {scale_before:.3f} → {view.transform().m11():.3f}, "
              f"锚点漂移 {drift_px:.3f}px")

        check("运行态零污染", stage.scene.page_data() == page,
              "page_data() == demo_test.json")
    finally:
        window.release()
        app.processEvents()

    failed = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    if failed:
        print("失败项: " + ", ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
