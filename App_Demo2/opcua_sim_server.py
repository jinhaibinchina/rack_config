"""本地 OPC UA 仿真服务端（asyncua），点位直接取自场景 JSON。

目的：没有真实 PLC 时也能把整条链路跑通——服务端节点 NodeId 与
``demo_test.json`` 里的 ``address`` 完全一致（ns=4;s=|var|...），
客户端用 ``common.com.opcua.OpcUaManager`` 订阅，值变化经 TagBus 刷画面。

``step()`` 是确定性的模拟推值：翻转 btn_start、轮换 current_task、
递增循环时间，方便人工按钮和自动门禁共用同一个入口。
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Callable
from urllib.parse import urlparse

from asyncua import Server, ua

from .scene_variables import VariableSpec

_TYPE_MAP: dict[str, ua.VariantType] = {
    "Bool": ua.VariantType.Boolean,
    "Boolean": ua.VariantType.Boolean,
    "Int8": ua.VariantType.SByte,
    "UInt8": ua.VariantType.Byte,
    "Int16": ua.VariantType.Int16,
    "UInt16": ua.VariantType.UInt16,
    "Int32": ua.VariantType.Int32,
    "UInt32": ua.VariantType.UInt32,
    "Int64": ua.VariantType.Int64,
    "UInt64": ua.VariantType.UInt64,
    "Float32": ua.VariantType.Float,
    "Float64": ua.VariantType.Double,
    "String": ua.VariantType.String,
    # 结构体点位在本 demo 里降成字符串展示，不引入自定义 DataType。
    "ST_AlarmShow": ua.VariantType.String,
}

_TASKS = ("取料中", "放料中", "视觉拍照", "等待任务…")


def variant_type(type_name: str) -> ua.VariantType:
    return _TYPE_MAP.get(str(type_name), ua.VariantType.String)


def initial_value(type_name: str) -> Any:
    vtype = variant_type(type_name)
    if vtype is ua.VariantType.Boolean:
        return False
    if vtype in (ua.VariantType.String, ua.VariantType.XmlElement):
        return "等待任务…"
    if vtype in (ua.VariantType.Float, ua.VariantType.Double):
        return 0.0
    return 0


def node_id_of(address: str) -> ua.NodeId:
    """把 ``ns=4;s=|var|Foo.Bar`` 解析成 asyncua 的 NodeId。"""
    fields = dict(part.split("=", 1) for part in address.split(";") if "=" in part)
    ns = int(fields.get("ns", "0"))
    if "s" in fields:
        return ua.NodeId(fields["s"], ns)
    if "i" in fields:
        return ua.NodeId(int(fields["i"]), ns)
    if "g" in fields:
        return ua.NodeId(fields["g"], ns, ua.NodeIdType.Guid)
    raise ValueError(f"无法解析 NodeId: {address!r}")


class DemoOpcUaServer:
    """后台线程里的 OPC UA Server；主线程通过 ``set_value/step`` 推值。"""

    def __init__(self, endpoint: str, specs: list[VariableSpec],
                 *, message: Callable[[str], None] | None = None) -> None:
        self.endpoint = endpoint
        self.specs = specs
        self._message = message or (lambda _text: None)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._server: Server | None = None
        self._nodes: dict[str, Any] = {}
        self._ready = threading.Event()
        self._error = ""
        self._task_index = 0
        self._started = False

    @property
    def error(self) -> str:
        return self._error

    def start(self, timeout: float = 8.0) -> None:
        if self._started:
            return
        self._started = True
        self._ready.clear()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run, name="DemoOpcUaServer", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            raise RuntimeError(f"OPC UA 仿真服务启动超时 {self.endpoint}: {self._error}")
        if self._error:
            raise RuntimeError(f"OPC UA 仿真服务启动失败: {self._error}")
        self._message(f"仿真服务已启动 {self.endpoint}（{len(self._nodes)} 个点）")

    def _run(self) -> None:
        assert self._loop is not None
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._build())
            self._ready.set()
            self._loop.run_forever()
        except Exception as exc:  # noqa: BLE001 - 线程里不能把异常抛给 UI
            self._error = f"{type(exc).__name__}: {exc}"
            self._ready.set()
        finally:
            try:
                self._loop.close()
            except RuntimeError:
                pass

    async def _build(self) -> None:
        server = Server()
        # asyncua 2.x：地址空间要先 init，否则 register_namespace 会报 BadNodeIdUnknown
        await server.init()
        server.set_endpoint(self.endpoint)
        server.set_server_name("AppsManagersV2 App_Demo2 仿真服务")
        server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        # 场景里的点位固定使用 ns=4；asyncua 内置 ns=0/1，这里补到 4。
        # register_namespace 对重复 URI 会返回同一个下标，所以每次用不同 URI。
        ns = 0
        extra = 0
        while ns < 4 and extra < 10:
            ns = await server.register_namespace(
                f"http://appsmanagers.local/App_Demo2/{extra}")
            extra += 1
        root = server.get_objects_node()
        folder = await root.add_folder(
            ua.NodeId("App_Demo2.Variables", 2), "App_Demo2 变量")

        created: dict[Any, Any] = {}
        for spec in self.specs:
            nid = node_id_of(spec.node_id)
            node = created.get(nid)
            if node is None:
                count = max(1, int(spec.array_count))
                value = initial_value(spec.type_name)
                # 数组变量在 OPC UA 上只有一个节点；绑定里的 base[i,j] 是派生 tag。
                initial = [value] * count if count > 1 else value
                node = await folder.add_variable(
                    nid, spec.name or spec.tag, initial,
                    varianttype=variant_type(spec.type_name))
                await node.set_writable()
                created[nid] = node
            # 结构体成员的普通 tag 与 base[i].member 可能指向同一个节点。
            self._nodes[spec.tag] = node
        await server.start()
        self._server = server

    def _call(self, coro, timeout: float = 3.0):
        loop = self._loop
        if loop is None or not loop.is_running():
            coro.close()
            return None
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout)

    def read_value(self, tag: str) -> Any:
        node = self._nodes.get(tag)
        return self._call(node.read_value()) if node is not None else None

    def set_value(self, tag: str, value: Any) -> bool:
        node = self._nodes.get(tag)
        if node is None:
            return False
        self._call(node.write_value(value, varianttype=self._vtype(tag)))
        return True

    def _vtype(self, tag: str) -> ua.VariantType:
        for spec in self.specs:
            if spec.tag == tag:
                return variant_type(spec.type_name)
        return ua.VariantType.String

    def set_array_element(self, tag: str, indices: tuple[int, ...], value: Any) -> bool:
        """改数组节点的一个元素：读整数组 → 改下标 → 整组写回（触发订阅推送）。"""
        spec = next((s for s in self.specs if s.tag == tag), None)
        node = self._nodes.get(tag)
        if spec is None or not spec.dims or node is None:
            return False
        current = self.read_value(tag)
        values = spec.set_element_value(current, indices, value)
        self._call(node.write_value(values, varianttype=self._vtype(tag)))
        return True

    def step(self) -> tuple[str, bool, str]:
        """推一轮模拟值，返回 (任务文本, 启动按钮, 循环时间文本)。"""
        start_tag = "GlobalVars.GVL_HMI.btn_start"
        task_tag = "GlobalVars.GVL_HMI.current_task"
        cycle_tag = "GlobalVars.GVL_HMI.avl_main_task_circle_time"
        running = not bool(self.read_value(start_tag))
        self.set_value(start_tag, running)
        self._task_index = (self._task_index + 1) % len(_TASKS)
        task = "运行中 · " + _TASKS[self._task_index] if running else _TASKS[self._task_index]
        self.set_value(task_tag, task)
        if cycle_tag in self._nodes:
            old = int(self.read_value(cycle_tag) or 0)
            self.set_value(cycle_tag, (old + 1) % 1000)
        # 数组元素演示：货架 [0,0] 与工作站 [0] 同步翻转，绑定会跟着刷新。
        storage_tag = "GlobalVars.GVL_HMI.displayStorageInfo.axHasBox"
        station_tag = "GlobalVars.GVL_HMI.displayWorkstationInfo.axHasBox"
        if storage_tag in self._nodes:
            raw = self.read_value(storage_tag)
            values = list(raw) if isinstance(raw, (list, tuple)) else []
            if values:
                self.set_array_element(storage_tag, (0, 0), not bool(values[0]))
        if station_tag in self._nodes:
            raw = self.read_value(station_tag)
            values = list(raw) if isinstance(raw, (list, tuple)) else []
            if values:
                self.set_array_element(station_tag, (0,), not bool(values[0]))
        self._message(f"模拟推值：btn_start={running}, current_task={task!r}, "
                      f"axHasBox[0,0] 已翻转")
        return task, running, task

    def stop(self, wait_ms: int = 3000) -> bool:
        loop, thread = self._loop, self._thread
        if loop is None or thread is None:
            return True
        if self._server is not None:
            try:
                self._call(self._server.stop(), wait_ms / 2000.0)
            except Exception:  # noqa: BLE001 - 停机不应把关窗流程卡住
                pass
        try:
            loop.call_soon_threadsafe(loop.stop)
        except RuntimeError:
            pass
        thread.join(timeout=wait_ms / 1000.0)
        alive = thread.is_alive()
        if not alive:
            self._loop, self._thread, self._server = None, None, None
            self._nodes.clear()
            self._started = False
        return not alive
