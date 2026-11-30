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

from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from App_Demo2.demo_app import build  # noqa: E402
from App_Demo2.scene_variables import DEFAULT_SCENE, load_scene_variables  # noqa: E402

STORAGE_TAG = "GlobalVars.GVL_HMI.displayStorageInfo.axHasBox[0,0]"
STORAGE_TAG_01 = "GlobalVars.GVL_HMI.displayStorageInfo.axHasBox[0,1]"
STATION_TAG = "GlobalVars.GVL_HMI.displayWorkstationInfo.axHasBox[0]"
results: list[tuple[str, bool, str]] = []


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
    read_tags = {tag for _, tag, _, mode in bindings if mode in ("r", "rw")}
    write_bindings = [b for b in bindings if b[3] in ("w", "rw")]

    check("场景变量解析", len(variables.specs) == 162,
          f"{len(variables.specs)} 个点位")
    check("派生元素 tag 已识别", STORAGE_TAG in variables.bound_tags
          and any(ref.tag == STORAGE_TAG for ref in variables.array_refs),
          f"数组元素 {len(variables.array_refs)} 个")
    check("绑定点位可解析",
          all(variables.resolve_spec(tag) for _, tag, _, _ in bindings),
          f"{len(bindings)} 条绑定（读 {len(read_tags)} / 写 {len(write_bindings)}）")

    window, bridge, server = build(
        "sim", endpoint=ENDPOINT, auto_step=False, publish_ms=100)
    stage = window.stage
    try:
        check("场景装载", len(stage.elements()) == len(page.get("items", ())),
              stage.report())
        check("设计态绑定注册",
              stage.page_binding_count() == len(read_tags)
              and stage.page_write_count() == len(write_bindings),
              f"读 {stage.page_binding_count()}/{len(read_tags)}，"
              f"写 {stage.page_write_count()}/{len(write_bindings)}")

        ok = wait_until(app, lambda: bridge.connected, 12.0)
        check("OPC UA 连接", ok, ENDPOINT)
        ok = wait_until(app, lambda: all(
            tag in bridge.values() for tag in read_tags), 12.0)
        check("订阅初值到达（含派生 tag）", ok,
              f"已收 {len(bridge.values())} 个点")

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
        bridge._on_node_changed(base_tag, nested)  # noqa: SLF001 - 门禁直测展开
        pump(app, 0.2)
        check("嵌套推送展开成标量派生值",
              bridge.value(STORAGE_TAG_01) is True
              and bridge.value(STORAGE_TAG) is False,
              f"[0,1]={bridge.value(STORAGE_TAG_01)!r}, "
              f"[0,0]={bridge.value(STORAGE_TAG)!r}")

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
