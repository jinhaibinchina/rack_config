"""OPC UA ↔ RuntimeStage TagBus 桥接。

链路（两个方向都只走既有组件，不改核心运行态代码）：

    OPC UA Server ──订阅──> OpcUaManager.node_changed
                          └─> stage.tags.update(tag, value) ─> 图元/控件显示
    画面反向写 ──stage.tags.writeRequested──> OpcUaManager.write(tag, value)

``TagBus`` 自带 80ms 合流与读写回环抑制，所以这里不做去重、不直接碰图元。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QObject, Signal

from common.com.opcua import OpcConfig, OpcUaManager
from Designer_V2.CoreQGraphics.runtime import RuntimeStage

from .scene_variables import SceneVariables, VariableSpec


def coerce_for_type(value: Any, spec: VariableSpec | None) -> Any:
    """把界面输入收敛到变量声明类型（OpcUaManager 还会按节点类型再兜一层）。"""
    type_name = (spec.type_name if spec else "String").lower()
    if type_name in ("bool", "boolean"):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "on", "yes", "是", "开")
        return bool(value)
    if type_name.startswith("float") or type_name == "double":
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0
    if type_name.startswith("int") or type_name.startswith("uint"):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return 0
    return "" if value is None else str(value)


class OpcUaTagBridge(QObject):
    """把一个 OPC UA endpoint 的订阅值灌进 stage.tags，并回写画面操作。"""

    valueChanged = Signal(str, object)       # (tag, value)
    connectionChanged = Signal(bool, str)    # (connected, endpoint)
    logMessage = Signal(str, str)            # (text, level)

    def __init__(self, stage: RuntimeStage, variables: SceneVariables,
                 *, publish_ms: int = 200, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.stage = stage
        self.variables = variables
        self.endpoint = variables.endpoint
        self.publish_ms = max(50, int(publish_ms))
        self._client: OpcUaManager | None = None
        self._values: dict[str, Any] = {}
        self._connected = False
        self._stopped = False

    def start(self) -> None:
        if self._stopped or self._client is not None:
            return
        client = OpcUaManager(OpcConfig(
            endpoint=self.endpoint,
            publish_period_ms=self.publish_ms,
            watchdog_interval=5.0,
            operation_timeout=3.0,
        ))
        client.connected_changed.connect(self._on_connected)
        client.state_message.connect(self._on_state)
        client.node_changed.connect(self._on_node_changed)
        client.node_error.connect(self._on_node_error)
        self.stage.tags.writeRequested.connect(self._on_write_requested)
        client.subscribe(self.variables.node_map)
        client.start()
        self._client = client
        self.logMessage.emit(f"开始连接 {self.endpoint}", "info")

    @property
    def connected(self) -> bool:
        return self._connected

    def values(self) -> dict[str, Any]:
        return dict(self._values)

    def value(self, tag: str, default: Any = None) -> Any:
        return self._values.get(tag, default)

    def read(self, tag: str) -> Any:
        return self._client.read(tag) if self._client is not None else None

    def write(self, tag: str, value: Any) -> bool:
        if self._client is None or not self._connected:
            self.logMessage.emit("未连接 OPC UA 服务，写入未执行", "warn")
            return False
        ref = self.variables.array_ref_of(tag)
        if ref is not None:
            # 派生元素不是独立节点：读整数组 → 改一个下标 → 写回基础节点。
            spec = self.variables.by_tag(ref.base_tag)
            if spec is None or not spec.dims:
                self.logMessage.emit(f"{tag} 找不到基础数组变量", "error")
                return False
            current = self.read(ref.base_tag)
            arr = spec.set_element_value(
                current, ref.indices, coerce_for_type(value, spec))
            ok = bool(self._client.write(ref.base_tag, arr))
        else:
            spec = self.variables.by_tag(tag)
            converted = coerce_for_type(value, spec)
            ok = bool(self._client.write(tag, converted))
        if ok:
            self.logMessage.emit(f"写入 {tag} = {value!r}", "write")
        else:
            self.logMessage.emit(
                f"写入失败 {tag}: {self._client.last_error}", "error")
        return ok

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        client = self._client
        if client is not None:
            try:
                self.stage.tags.writeRequested.disconnect(self._on_write_requested)
            except (RuntimeError, TypeError):
                pass
            client.node_changed.disconnect(self._on_node_changed)
            client.node_error.disconnect(self._on_node_error)
            client.connected_changed.disconnect(self._on_connected)
            client.state_message.disconnect(self._on_state)
            client.stop()
            self._client = None

    def _on_connected(self, connected: bool) -> None:
        self._connected = bool(connected)
        self.connectionChanged.emit(self._connected, self.endpoint)
        self.logMessage.emit(
            "OPC UA 连接已建立" if connected else "OPC UA 连接断开，等待重连",
            "ok" if connected else "warn")

    def _on_state(self, text: str) -> None:
        self.logMessage.emit(str(text), "info")

    def _on_node_error(self, key: str, text: str) -> None:
        self.logMessage.emit(f"{key}: {text}", "error")

    def _push(self, tag: str, value: Any) -> None:
        """订阅值 → TagBus → 绑定图元；数组元素派生 tag 走同一出口。"""
        self._values[tag] = value
        self.stage.tags.update(tag, value)
        self.valueChanged.emit(tag, value)
        if tag in self.variables.bound_tags:
            self.logMessage.emit(f"订阅 {tag} = {value!r}", "read")

    def _on_node_changed(self, tag: str, value: Any) -> None:
        tag = str(tag)
        self._push(tag, value)
        # OPC UA 只有数组基础节点；把变化按维度展开到 base[i,j] 派生 tag，
        # 否则图元绑定的派生 tag 永远等不到值。
        if isinstance(value, (list, tuple)):
            base = self.variables.by_tag(tag)
            if base is None:
                return
            for ref in self.variables.array_refs:
                if ref.base_tag != tag:
                    continue
                try:
                    element = base.element_value(value, ref.indices)
                except (ValueError, IndexError):
                    continue
                if element is not None:
                    self._push(ref.tag, element)

    def _on_write_requested(self, tag: str, value: Any) -> None:
        self.logMessage.emit(f"画面请求写 {tag} = {value!r}", "write")
        self.write(tag, value)
