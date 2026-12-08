"""“程序监控”CodeEditor 的 Modbus TCP 在线监控源。

与示教器 ``robot_teach_pendant.py`` 的在线模式完全同口径：

* V[n] 当前值   → ``REG_VAR_BASE=46220``，float32（2 字/值） → ``set_var_values``
* DI[n]/DO[n]   → ``DI_BASE=46400`` / ``DO_BASE=46440``      → ``set_io_values``
* 执行行        → ``REG_SYSTEM_IN_BASE=46000`` 的 [sys_status, ipc]
  （bit0=running，ipc 为当前指令地址；按行号直接标执行行）

Demo2 的场景绑定仍然走 OPC UA；但 editor 的在线监控**只走 Modbus TCP**。
``mode=sim`` 时起本地 pymodbus 仿真服务，``mode=device`` 时用命令行参数
连真实 PLC。
"""

from __future__ import annotations

import asyncio
import re
import socket
import threading
import time
import warnings
from typing import Any, Callable

from PySide6.QtCore import QObject, QTimer, Signal

from App_PopPick_Motion_Editer.com import ModbusClient

# pymodbus 3.16 的旧 datastore 会打印 v4 弃用提示；本项目仍在 3.x 上跑。
warnings.filterwarnings("ignore", message=".*deprecated and will be removed in v4.*")

REG_SYSTEM_IN_BASE = 46000
REG_VAR_BASE = 46220
DI_BASE = 46400
DO_BASE = 46440
VAR_COUNT = 64
IO_COUNT = 32
PLC_UNIT = 1


def _symbols_from_editor(editor) -> list[dict]:
    """把编辑器里的 VAR / MAP 声明转成在线监视符号表。"""
    symbols: list[dict] = []
    var_index = 0
    for name, kind, type_name in getattr(editor, "_declared_vars", []):
        if kind == "MAP":
            match = re.search(r"V\[(\d+)\]", type_name or "")
            if match:
                symbols.append({"name": name, "index": int(match.group(1)),
                                "is_const": False, "type_name": ""})
            continue
        if kind == "CONST":
            continue                      # 常量不占 V 寄存器
        symbols.append({"name": name, "index": var_index,
                        "is_const": False, "type_name": type_name or ""})
        var_index += 1
    return symbols


class EditorModbusMonitor(QObject):
    """周期读 Modbus 寄存器并刷进 CodeEditor 的在线监视。"""

    statusChanged = Signal(bool, str)

    def __init__(self, editor, host: str, port: int, *, unit: int = PLC_UNIT,
                 interval_ms: int = 250, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.editor = editor
        self.host = host
        self.port = int(port)
        self.unit = int(unit)
        self.client = ModbusClient()
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self.poll)
        self._symbols_ready = False
        self._warned = False

    @property
    def connected(self) -> bool:
        return self.client.is_connected()

    def start(self) -> bool:
        try:
            ok = self.client.connect(self.host, self.port, self.unit)
        except Exception as exc:                      # noqa: BLE001 - 界面里只报状态
            ok = False
            self._warn(f"连接失败：{exc}")
        self.statusChanged.emit(bool(ok), f"{self.host}:{self.port}")
        if ok:
            self._install_symbols()
            self.poll()
            self._timer.start()
        return bool(ok)

    def _install_symbols(self) -> None:
        if self._symbols_ready:
            return
        self.editor.set_var_symbols(_symbols_from_editor(self.editor))
        self._symbols_ready = True

    def _warn(self, text: str) -> None:
        if self._warned:
            return
        self._warned = True
        self.statusChanged.emit(False, text)

    def poll(self) -> None:
        """示教器同款轮询：V 值 + DI/DO + 系统状态里的执行行。"""
        if not self.client.is_connected():
            if not self.client.check_and_reconnect():
                return
        self._install_symbols()

        values = self.client.read_vars(VAR_COUNT)
        if values is not None:
            self.editor.set_var_values({i: v for i, v in enumerate(values)})

        di = do = None
        for method, count in (("read_dis", IO_COUNT), ("read_dos", IO_COUNT)):
            result = getattr(self.client, method, lambda _n: None)(count)
            if result is None:
                continue
            parsed = result if isinstance(result, dict) \
                else {i: int(v) for i, v in enumerate(result)}
            if method == "read_dis":
                di = parsed
            else:
                do = parsed
        self.editor.set_io_values(di, do)

        system = self.client.read_system_in(0, 2)
        if system and len(system) >= 2:
            status, ipc = int(system[0]), int(system[1])
            lines = len(self.editor.document().toPlainText().splitlines())
            if status & 0x0001 and 0 < ipc <= lines:
                self.editor.set_exec_line(ipc, scroll=False)
            else:
                self.editor.set_exec_line(-1)

    def stop(self) -> None:
        self._timer.stop()
        if self.client.is_connected():
            self.client.disconnect()


class ModbusEditorSimServer:
    """本地 Modbus TCP 仿真服务：寄存器地址与示教器 com.py 一致。"""

    def __init__(self, host: str = "127.0.0.1", port: int = 5020, *,
                 message: Callable[[str], None] | None = None) -> None:
        self.host = host
        self.port = int(port)
        self._message = message or (lambda _text: None)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: Any = None
        self._block: Any = None
        self._writer: Any = None
        self._thread: threading.Thread | None = None
        self._started = False
        self._tick = 0

    def start(self, timeout: float = 5.0) -> None:
        if self._started:
            return
        from pymodbus.datastore import (
            ModbusDeviceContext, ModbusSequentialDataBlock, ModbusServerContext,
        )
        from pymodbus.server import ModbusTcpServer

        size = DO_BASE + IO_COUNT + 10
        block = ModbusSequentialDataBlock(1, [0] * size)
        self._block = block
        self._seed()
        context = ModbusServerContext(ModbusDeviceContext(hr=block), single=True)

        def run() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop

            async def serve() -> None:
                self._server = ModbusTcpServer(
                    context, address=(self.host, self.port))
                await self._server.serve_forever()

            loop.run_until_complete(serve())
            loop.close()

        self._thread = threading.Thread(
            target=run, name="EditorModbusSim", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._server is not None:
                break
            time.sleep(0.01)
        if self._server is None:
            raise RuntimeError("本地 Modbus 仿真服务启动超时")
        from pymodbus.client import ModbusTcpClient
        self._writer = ModbusTcpClient(self.host, port=self.port, timeout=2)
        self._writer.connect()      # 推值走真实 Modbus 写，不直接改 datastore 副本
        self._started = True
        self._message(f"Modbus 仿真服务已启动 {self.host}:{self.port}"
                      f"（V/DI/DO 与示教器同地址）")

    def _regs(self) -> list[int]:
        return self._block.simdata[0].values  # type: ignore[union-attr]

    def _seed(self) -> None:
        regs = self._regs()
        regs[REG_SYSTEM_IN_BASE:REG_SYSTEM_IN_BASE + 2] = [1, 3]  # running, ipc=3
        for index, value in enumerate((1.5, -2.0, 3.25, 10.0)):
            regs[REG_VAR_BASE + index * 2:
                 REG_VAR_BASE + index * 2 + 2] = ModbusClient.float32_to_regs(value)
        regs[DI_BASE] = 1
        regs[DI_BASE + 2] = 1
        regs[DO_BASE + 1] = 1

    def _write(self, address: int, values: list[int]) -> None:
        if self._writer is None:
            return
        self._writer.write_registers(address, values=values)

    def step(self) -> None:
        """确定性地推一次值，供自动模拟和门禁共用。"""
        if not self._started:
            return
        self._tick += 1
        self._write(REG_VAR_BASE,
                    ModbusClient.float32_to_regs(1.5 + self._tick))
        self._write(REG_SYSTEM_IN_BASE + 1, [3 + (self._tick % 3)])
        self._write(DI_BASE, [self._tick % 2])
        self._write(DO_BASE + 1, [(self._tick + 1) % 2])

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        loop, server = self._loop, self._server
        if loop is not None and server is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(server.shutdown(), loop).result(3)
                loop.call_soon_threadsafe(loop.stop)
            except Exception:                        # noqa: BLE001 - 关窗兜底
                pass
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:                        # noqa: BLE001
                pass
            self._writer = None


def free_port() -> int:
    """给本地仿真挑一个空闲端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
