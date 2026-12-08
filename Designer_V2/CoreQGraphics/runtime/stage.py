"""统一运行态顶层装配 :class:`RuntimeStage` + 轻量数据总线 :class:`TagBus`。

一个 stage 就是一套完整可运行的画面，装配顺序被固定在这里，业务侧不再需要
记住「先 load_page 还是先 set_scene_mode」「proxy 什么时候会失效」这些坑：

.. code-block:: text

    RuntimeStage(...)
      ├─ RuntimeScene     核心 GraphicsScene + 点击路由
      ├─ RuntimeView      运行态视图（取景 / 导航门控 / 坐标换算）
      ├─ RuntimeRegistry  图元门面索引（自动跟随 structureChanged 重建）
      ├─ WidgetHost       widget 图元 → 真实控件（provider 可插拔）
      └─ TagBus           外部数据 → 图元 / 控件的去抖绑定

    load(path) 时序：
      widgets.reset() → scene.load_page() → enter_run_mode()
      → registry.rebuild() → widgets.rebuild() → view.fit_scene()

``reset`` 必须在 ``load_page`` 之前：``clear_page()`` 会删光场景内所有 item，
包括自建 proxy；等删完再回收就只剩已析构的 C++ wrapper。

普通图元与 widget 图元的两条路径在该装配里是**同一个注册表**：

* 普通图元：``stage.element_of(name)`` → 改颜色 / 文本 / 可见性 / 位置 / 点击；
* widget 图元：``stage.widget(name)`` → 拿真实 QWidget；工厂由
  ``set_factory`` / ``set_mapping`` / ``set_provider`` 注入。

业务数据不绑死 PLC：外部把值推给 :meth:`TagBus.update`，由 :class:`TagBus`
按 ``flush_ms`` 合流后统一灌给绑定目标（PopPick 的 ``HmiPagesHost`` 和 rack
的 model 各自都有这套逻辑，这里抽成一份）。
"""

from __future__ import annotations

import os
import sys
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QWidget

if __package__ in (None, ""):
    _ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)


from .elements import (  # noqa: E402
    GEOMETRY_PROFILES, STRICT_PROFILE, GeometryProfile, RuntimeElement,
    RuntimeRegistry,
)
from .view import RuntimeScene, RuntimeView  # noqa: E402
from .widgets import (  # noqa: E402
    ControlProvider, DefaultControlProvider, WidgetHost,
)
from ..g_binding import (  # noqa: E402
    BY_KEY, DEFAULT_ACTION, EVENT_FIELDS, WRITABLE_FIELDS, coerce,
    control_binding_readonly, is_readable, is_writable,
)
from ..g_widgets import widget_variant  # noqa: E402


def _first_signal(widget: Any, names: tuple[str, ...]):
    """按优先级取控件上第一个真实存在的 Qt 信号（鸭子类型，兼容自定义控件）。"""
    for name in names:
        sig = getattr(widget, name, None)
        if sig is not None and hasattr(sig, "connect"):
            return sig, name
    return None, None


def _control_value(widget: Any, field: str) -> Any:
    """从真实控件读出当前值，供反向写使用。"""
    if field == "widgetText":
        for name in ("text", "toPlainText"):
            fn = getattr(widget, name, None)
            if callable(fn):
                try:
                    return fn()
                except (TypeError, ValueError):
                    pass
        return ""
    # widgetValue：数值 / 勾选 / 下拉，按能力探测
    for name in ("value", "isChecked", "currentText"):
        fn = getattr(widget, name, None)
        if callable(fn):
            try:
                return fn()
            except (TypeError, ValueError):
                pass
    return None


def _control_apply(field: str, apply: str) -> Callable[[Any, Any], None]:
    """widget 图元绑定的写值函数：按字段与控件能力探测 setter。"""
    def _apply(widget, value):
        if widget is None:
            return
        if field == "widgetText":
            text = "" if value is None else str(value)
            setter = (getattr(widget, "setText", None)
                      or getattr(widget, "setPlainText", None))
            if callable(setter):
                setter(text)
            return
        # widgetValue：数值控件 setValue，其余退回 setText
        num = value
        if isinstance(value, str):
            try:
                num = float(value)
            except ValueError:
                num = 0.0
        setter = getattr(widget, "setValue", None)
        if callable(setter):
            try:
                setter(num)
                return
            except (TypeError, ValueError):
                pass
        text_setter = (getattr(widget, "setText", None)
                       or getattr(widget, "setPlainText", None))
        if callable(text_setter):
            text_setter("" if value is None else str(value))

    return _apply


def _default_apply(target: Any, value: Any) -> None:
    """没给 ``apply`` 时的兜底：按控件 / 图元已有方法探测，不猜业务语义。"""
    if target is None:
        return
    if isinstance(target, RuntimeElement):
        target.context = "" if value is None else str(value)
        return
    for name, coerce in (("setChecked", lambda v: bool(v) if not isinstance(v, str)
                          else v.lower() in ("1", "true", "on")),
                         ("setValue", lambda v: int(float(v))),
                         ("setText", str)):
        method = getattr(target, name, None)
        if callable(method):
            try:
                method(coerce(value))
                return
            except (TypeError, ValueError):
                continue
    setter = getattr(target, "apply_value", None)
    if callable(setter):
        setter(value)


class TagBus(QObject):
    """外部数据 → 画面的合流总线。

    PLC / 网络逐点推送的值先进 ``_pending``，由一条 singleShot 定时器合流后
    发 :attr:`valuesChanged`。逐点直刷会让 ``QGraphicsProxyWidget`` 每来一个点
    重画整张页面；这是 PopPick 实测过的卡顿来源。
    """

    valuesChanged = Signal(object)   # dict[str, Any]  外部 → 画面

    # 反向写：用户操作画面产生的值 → 外部业务 / PLC。Designer_V2 只发请求，
    # 真正的设备写入由订阅方（业务层）完成，因此这里不依赖任何 PLC 客户端。
    writeRequested = Signal(str, object)   # (tag, value)

    def __init__(self, flush_ms: int = 80, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._values: dict[str, Any] = {}
        self._pending: dict[str, Any] = {}
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(16, int(flush_ms)))
        self._timer.timeout.connect(self.flush)

    def flush_ms(self) -> int:
        return self._timer.interval()

    def set_flush_ms(self, ms: int) -> None:
        self._timer.setInterval(max(16, int(ms)))

    def update(self, key: str, value: Any) -> None:  # noqa: A003 - 业务命名
        self._pending[str(key)] = value
        if not self._timer.isActive():
            self._timer.start()

    def update_many(self, values: dict) -> None:
        self._pending.update({str(k): v for k, v in values.items()})
        if not self._timer.isActive():
            self._timer.start()

    def flush(self) -> None:
        if not self._pending:
            return
        batch, self._pending = self._pending, {}
        self._values.update(batch)
        self.valuesChanged.emit(dict(batch))

    def flush_now(self) -> None:
        if self._timer.isActive():
            self._timer.stop()
        self.flush()

    # -- 反向写 ---------------------------------------------------------
    def request_write(self, key: str, value: Any) -> None:
        """请求把 ``key=value`` 写到外部（PLC / 数据源）。

        只发 :attr:`writeRequested`，不碰 :attr:`_values`（写下去的值是否已生效
        由外部回推 ``update()`` 决定，避免本地臆断）。回环抑制由绑定桥负责：读
        方向刷新控件时短暂屏蔽它的值变更信号，不会再次触发 writeRequested。
        """
        self.writeRequested.emit(str(key), value)

    # 正在被读方向刷值的控件签名集合；绑定桥用它抑制"读触发写"的回环。
    _suppress: set[int] = set()

    def is_suppressed(self, widget: Any) -> bool:
        return id(widget) in self._suppress

    def suppress(self, widget: Any) -> None:
        self._suppress.add(id(widget))

    def unsuppress(self, widget: Any) -> None:
        self._suppress.discard(id(widget))

    def value(self, key: str, default: Any = None) -> Any:
        return self._values.get(str(key), default)

    def values(self) -> dict[str, Any]:
        return dict(self._values)

    def clear(self) -> None:
        self._pending.clear()
        self._values.clear()

    def stop(self) -> None:
        self._timer.stop()
        self._pending.clear()


class StageBinding:
    """一条 ``tag key → 目标`` 绑定。

    目标用**解析函数**保存而不是缓存对象：换页 / 控件重建后解析到的是新对象，
    不需要业务重写绑定，也不会拿到悬空引用。
    """

    def __init__(self, stage: "RuntimeStage", key: str,
                 resolver: Callable[[], Any],
                 apply: Callable[[Any, Any], None] | None = None,
                 *, is_control: bool = False) -> None:
        self.stage = stage
        self.key = str(key)
        self.resolver = resolver
        self.apply = apply or _default_apply
        self.is_control = is_control
        self.enabled = True

    def target(self) -> Any:
        try:
            return self.resolver()
        except RuntimeError:
            return None

    def push(self, value: Any) -> None:
        if not self.enabled:
            return
        target = self.target()
        if target is not None:
            self.apply(target, value)

    def replay(self) -> None:
        """控件重建 / 换页后用缓存值补灌一次，避免先显示一屏 ``--``。"""
        if self.stage.tags.value(self.key, _MISSING) is not _MISSING:
            self.push(self.stage.tags.value(self.key))

    def close(self) -> None:
        self.enabled = False


_MISSING = object()


class RuntimeStage(QObject):
    """一套完整运行态画面。典型用法：

    >>> stage = RuntimeStage(page_path=".../page_1.json")
    >>> layout.addWidget(stage.view)                       # doctest: +SKIP
    >>> stage.set_factory("HMI1", lambda host: MyHmiPage(host))  # doctest: +SKIP
    >>> stage.load()                                       # doctest: +SKIP
    >>> stage.element_of("仓位编号1").set_color("#ff0000") # doctest: +SKIP
    >>> stage.tags.update("db41.slot1", 3)                 # doctest: +SKIP
    """

    pageAboutToLoad = Signal()
    pageLoaded = Signal(int)
    pageFailed = Signal(str)
    elementClicked = Signal(object)
    controlCreated = Signal(int, object)

    def __init__(self, parent: QObject | None = None, *, page_path: str = "",
                 widget_mode: str = "host", fit_mode: str = "fit",
                 navigation: bool = False, geometry_profile: Any = None,
                 provider: ControlProvider | None = None,
                 flush_ms: int = 80) -> None:
        super().__init__(parent)
        if isinstance(geometry_profile, str):
            geometry_profile = GEOMETRY_PROFILES.get(geometry_profile)
            if geometry_profile is None:
                raise ValueError(f"未知几何口径，可选 {sorted(GEOMETRY_PROFILES)}")
        self.page_path = page_path
        self.load_error = ""
        self.widget_mode = widget_mode
        self.scene = RuntimeScene()
        self.view = RuntimeView(self.scene, fit_mode=fit_mode,
                                navigation=navigation, stage=self)
        self.registry = RuntimeRegistry(
            self.scene, stage=self,
            profile=geometry_profile or STRICT_PROFILE)
        self.widgets = WidgetHost(self.scene, self.registry, stage=self,
                                  mode=widget_mode, provider=provider)
        self.scene.attach_registry(self.registry)
        self.tags = TagBus(flush_ms, self)
        self.tags.valuesChanged.connect(self._dispatch)
        self._bindings: list[StageBinding] = []
        # 由页面 bindings 字段派生的绑定，与业务手动 bind_* 分开记账：
        # reload() 只清这一批，不碰业务在构造时注册的绑定。
        self._page_bindings: list[StageBinding] = []
        # 由绑定方向推导出来的控件只读图元（换页时逐个复位，不碰业务手动设置）
        self._binding_readonly: set[int] = set()
        # 反向写记账：每条含 tag/apply/图元/控件与已连接的信号槽，换页/关窗时断开。
        self._write_links: list[dict] = []

        # 旧 API 门面：rack 的 model 拿 scene_manager，PopPick 的 PageDeck
        # 拿 pages_manager（只暴露 widget 卡片）。
        self.scene_manager = self.registry.legacy_manager(m_scene=self.view)
        self.pages_manager = self.registry.legacy_manager(
            only_widgets=True, m_scene=self.view)
        self.view.scene_manager = self.scene_manager

        self.scene.elementClicked.connect(self.elementClicked.emit)
        self.widgets.controlCreated.connect(self._on_control_created)
        self.widgets.controlCreated.connect(self.controlCreated.emit)

    # -- 装配 / 生命周期 ------------------------------------------------
    def load(self, path: str | None = None) -> int:
        """载入页面并切运行态；失败时返回 0、发 :attr:`pageFailed`，窗口仍可用。"""
        target = path or self.page_path
        if not target:
            self.load_error = "未指定页面路径"
            self.pageFailed.emit(self.load_error)
            return 0
        self.pageAboutToLoad.emit()
        self.load_error = ""
        try:
            self.widgets.reset()          # 必须在 clear_page 之前
            count = self.scene.load_page(target)
            self.page_path = target
            self.enter_run_mode(True)
            self.registry.rebuild()       # 显式再做一次，保证时序不依赖信号
            self.widgets.rebuild()
            self._clear_page_bindings()
            self._load_page_bindings()    # 设计态存的 bindings → TagBus 注册
            self.fit()
        except (OSError, ValueError, KeyError) as exc:
            self.load_error = f"场景载入失败：{exc}"
            self.pageFailed.emit(self.load_error)
            return 0
        if not count:
            self.load_error = f"场景为空或文件缺失：{target}"
            self.pageFailed.emit(self.load_error)
        self.pageLoaded.emit(count)
        return count

    def reload(self) -> int:
        """重新载入同一页面（设计器改完不想重启时用）。"""
        return self.load(self.page_path)

    def enter_run_mode(self, run: bool = True) -> None:
        """统一切运行态。

        ``builtin`` 走核心的 ``set_scene_mode(True)``（proxy 由核心创建）；
        ``host`` / ``none`` 刻意**不调**它，只写 ``is_run_mode`` 并关掉选中
        / hover / 拖拽——否则核心会按 widgetType 造一套默认控件，和
        :class:`~.widgets.WidgetHost` 的工厂抢同一批图元。
        """
        if self.widgets.mode == "builtin" and run:
            self.scene.set_scene_mode(True)
            self.view.apply_run_mode(True)
        elif run:
            self.scene._widget_layer_on = False
            self.view.apply_run_mode(True)
        else:
            self.scene.set_scene_mode(False)
            self.scene.is_run_mode = False

    @property
    def fit_mode(self) -> str:
        return self.view.fit_mode

    @property
    def geometry_profile(self) -> GeometryProfile:
        return self.registry.profile

    def fit(self) -> bool:
        return self.view.fit_scene()

    def attach(self, layout) -> None:
        """把 view 塞进调用方的 QLayout。"""
        layout.addWidget(self.view)

    def release(self) -> None:
        """关窗：回收控件 / 解绑信号 / 停定时器 / 清场景（可重复调用）。"""
        self.widgets.release()
        self.registry.disconnect_scene()
        self.tags.stop()
        self._clear_write_links()
        for binding in self._bindings:
            binding.close()
        self._bindings.clear()
        self._page_bindings.clear()
        self.scene.clear_page()

    def __del__(self):  # pragma: no cover - 解释器退出兜底
        try:
            self.widgets.release()
        except Exception:
            pass

    # -- 图元 / 控件查询 ------------------------------------------------
    def element_of(self, key: Any) -> Optional[RuntimeElement]:
        return self.registry.find(key)

    def elements(self) -> list[RuntimeElement]:
        return self.registry.sorted()

    def widget(self, key: Any) -> Optional[QWidget]:
        """按名字 / id 拿 widget 图元上的真实 QWidget。"""
        return self.widgets.control_of(key)

    def controls(self) -> dict[int, QWidget]:
        return self.widgets.controls()

    def set_interactive(self, keys, *, types: tuple[str, ...] | None = None,
                        enable: bool = True) -> int:
        """批量打开点击路由；``keys=None`` 表示全部 / 指定类型。"""
        if types is not None:
            self.scene.hit_types = tuple(types)
        if keys is None:
            targets = [e for e in self.registry.all()
                       if types is None or e.TYPE in types]
        else:
            targets = [self.registry.find(k) for k in keys]
        n = 0
        for element in targets:
            if element is not None:
                element.set_interactive(enable)
                n += 1
        return n

    # -- provider -------------------------------------------------------
    def set_provider(self, provider: ControlProvider) -> None:
        self.widgets.set_provider(provider)

    def set_factory(self, key: Any, factory: Callable) -> None:
        """PopPick 口径：某个 widget 图元用外部工厂造任意 QWidget。"""
        self.widgets.set_factory(key, factory)

    def set_mapping(self, mapping: dict) -> None:
        """批量 ``{图元名或 id: factory | QWidget | ControlProvider}``。"""
        self.widgets.set_mapping(mapping)

    @property
    def default_provider(self) -> DefaultControlProvider:
        return DefaultControlProvider()

    # -- 数据绑定 -------------------------------------------------------
    def _clear_page_bindings(self) -> None:
        """丢弃上一页由 bindings 字段派生的绑定（业务手动绑定不动）。"""
        self._clear_write_links()
        for iid in self._binding_readonly:
            self.widgets.set_readonly(iid, False)
        self._binding_readonly.clear()
        for binding in self._page_bindings:
            binding.close()
            if binding in self._bindings:
                self._bindings.remove(binding)
        self._page_bindings.clear()

    def _clear_write_links(self) -> None:
        """断开所有反向写的信号槽（换页 / 关窗）。"""
        for link in self._write_links:
            sig, slot = link.get("signal"), link.get("slot")
            if sig is not None and slot is not None:
                try:
                    sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        self._write_links.clear()

    def _load_page_bindings(self) -> int:
        """扫描当前页每个图元的 ``bindings`` 字段并注册读 / 写两路。

        设计态存的是自由字符串 tag；运行态按 ``mode`` 分：

        * ``mode='r'/'rw'``（读方向）：按 ``target`` 绑到 RuntimeElement 或真实控件；
          外部推值 → apply 写实时显示字段，不污染 ``_page``；
        * ``mode='w'/'rw'``（写方向，且字段在 WRITABLE_FIELDS）：把用户交互信号
          接到 :meth:`TagBus.request_write`，控件刷值时抑制回环。

        返回成功注册的"读绑定"条数。
        """
        scene = self.scene
        count = 0
        for it in scene.all_items():
            rec = it.page_record()
            raw = rec.get("bindings")
            if not isinstance(raw, dict) or not raw:
                continue
            iid = int(it.item_id)
            # 数值 / 下拉控件：值绑定全为只读时，真实控件同步切只读并去掉箭头。
            if (it.TYPE == "widget"
                    and widget_variant(rec) in ("spinbox", "combobox")
                    and control_binding_readonly(rec)):
                self.widgets.set_readonly(iid, True)
                self._binding_readonly.add(iid)
            for field, entry in raw.items():
                field = str(field)
                spec = BY_KEY.get(field)
                if spec is None:
                    continue
                tag = str((entry or {}).get("tag") or "").strip() \
                    if isinstance(entry, dict) else str(entry or "").strip()
                if not tag:
                    continue
                apply = str((entry or {}).get("apply") or spec.apply) \
                    if isinstance(entry, dict) else spec.apply
                mode = str((entry or {}).get("mode") or "r") \
                    if isinstance(entry, dict) else "r"
                ranges = (entry or {}).get("ranges") \
                    if isinstance(entry, dict) else None
                scale = (entry or {}).get("scale") \
                    if isinstance(entry, dict) else None
                norm = {"mode": mode}

                # ---- 读方向 ------------------------------------------
                if is_readable(norm):
                    if spec.target == "control" and it.TYPE == "widget":
                        base_apply = _control_apply(field, apply)
                        # 包裹 apply：刷值时先把控件标为 suppress，避免值变更
                        # 信号再次触发 writeRequested（读→写回环）。
                        def read_apply(w, v, _base=base_apply):
                            if w is None:
                                return
                            self.tags.suppress(w)
                            try:
                                _base(w, v)
                            finally:
                                self.tags.unsuppress(w)
                        binding = self.bind_control(tag, iid, apply=read_apply)
                    else:
                        binding = self.bind_element(
                            tag, iid,
                            apply=lambda el, v, f=field, a=apply, r=ranges,
                            s=scale:
                            el.apply_binding(f, v, a, ranges=r, scale=s))
                    self._page_bindings.append(binding)
                    count += 1

                # ---- 写方向 ------------------------------------------
                if is_writable(norm) and field in WRITABLE_FIELDS:
                    if field in EVENT_FIELDS:
                        # 按钮事件：pressed/released/clicked → 置位/复位/翻转 Bool
                        if (it.TYPE == "widget" and widget_variant(it.page_record())
                                == "pushbutton"):
                            action = str((entry or {}).get("action")
                                         or DEFAULT_ACTION) \
                                if isinstance(entry, dict) else DEFAULT_ACTION
                            self._wire_button_event(iid, field, tag, action)
                        continue
                    if spec.target == "control" and it.TYPE == "widget":
                        self._wire_control_write(iid, field, tag, apply)
                    elif field == "checked" and it.TYPE == "checkbox":
                        self._wire_checkbox_write(iid, tag, apply)
        return count

    def _wire_control_write(self, iid: int, field: str, tag: str,
                            apply: str, widget: Any = None) -> None:
        """把 widget 控件的值变更信号接到反向写。

        ``widget`` 由 controlCreated 回调显式传入（此刻可能还没进 WidgetHost
        索引）；_load_page_bindings 时留空，从 WidgetHost 现查。
        """
        if field in EVENT_FIELDS:
            return   # 按钮事件走 _wire_button_event，不按控件值回写
        if widget is None:
            widget = self.widgets.control_of(iid)
        if widget is None:
            return
        # 不同属性挑不同信号：文本用 editingFinished 避免每敲一个字就写一次，
        # 数值用 valueChanged，勾选用 toggled。
        if field == "widgetText":
            names = ("editingFinished", "textChanged",
                     "currentTextChanged", "toggled")
        else:
            names = ("valueChanged", "toggled", "currentIndexChanged",
                     "currentTextChanged")
        sig, sig_name = _first_signal(widget, names)
        if sig is None:
            return

        def on_change(*_args, _w=widget, _f=field, _t=tag, _a=apply):
            if self.tags.is_suppressed(_w):
                return
            value = _control_value(_w, _f)
            self.tags.request_write(_t, coerce(value, _a))

        sig.connect(on_change)
        self._write_links.append({"iid": iid, "kind": "control",
                                  "signal": sig, "slot": on_change})

    def _wire_button_event(self, iid: int, field: str, tag: str,
                           action: str, widget: Any = None) -> None:
        """按钮 pressed / released / clicked → 按 action 写 Bool tag。

        按钮是自复位控件，没有“当前值”可读；翻转取 TagBus 最近一次值，
        置位 / 复位直接写常量。真值是否生效由外部回推决定（与 TagBus 契约一致）。
        """
        if widget is None:
            widget = self.widgets.control_of(iid)
        sig = getattr(widget, field, None) if widget is not None else None
        if sig is None or not hasattr(sig, "connect"):
            return

        def on_event(*_args, _w=widget, _t=tag, _a=action):
            if self.tags.is_suppressed(_w):
                return
            if _a == "set":
                value = True
            elif _a == "reset":
                value = False
            else:
                value = not bool(self.tags.value(_t, False))
            self.tags.request_write(_t, bool(value))

        sig.connect(on_event)
        self._write_links.append({"iid": iid, "kind": "control",
                                  "signal": sig, "slot": on_event})

    def _wire_checkbox_write(self, iid: int, tag: str, apply: str) -> None:
        """checkbox 图元：点击切换显示态并写出；需打开图元点击路由。"""
        element = self.registry.find(iid)
        if element is None:
            return

        def on_click(_e=element, _t=tag, _a=apply, _iid=iid):
            it = _e.item()
            if it is None:
                return
            new_state = not bool(it.checked)
            # 只刷显示字段 + 写出，不写 _page（与读方向同一出口）
            _e.apply_binding("checked", new_state, "bool")
            self.tags.request_write(_t, coerce(new_state, _a))

        element.clicked.connect(on_click)
        element.set_interactive(True)   # 没有这条，点击路由不会命中该图元
        self._write_links.append({"iid": iid, "kind": "checkbox",
                                  "signal": element.clicked, "slot": on_click})

    def page_binding_count(self) -> int:
        """当前页由 bindings 字段派生的"读绑定"条数（诊断用）。"""
        return len(self._page_bindings)

    def page_write_count(self) -> int:
        """当前页由 bindings 字段派生的"反向写"条数（诊断用）。"""
        return sum(1 for link in self._write_links
                   if link.get("kind") in ("control", "checkbox"))

    def _dispatch(self, values: dict) -> None:
        for binding in list(self._bindings):
            if binding.key in values:
                binding.push(values[binding.key])

    def _on_control_created(self, iid: int, widget) -> None:
        # 控件被重建后：补灌缓存值 + 重接该图元的反向写信号。
        for binding in list(self._bindings):
            if binding.is_control:
                binding.replay()
        # 旧控件若曾接过写信号，先断开它（随 proxy 回收），再对新控件重接。
        for link in list(self._write_links):
            if link.get("kind") == "control" and link.get("iid") == int(iid):
                sig, slot = link.get("signal"), link.get("slot")
                if sig is not None and slot is not None:
                    try:
                        sig.disconnect(slot)
                    except (RuntimeError, TypeError):
                        pass
                self._write_links.remove(link)
                # 仅重接那些确实声明了 widget 可写的字段
                self._rewire_control_write(iid, widget)

    def _rewire_control_write(self, iid: int, widget) -> None:
        """控件重建后，按页面上该 widget 图元的 bindings 重接可写字段。"""
        element = self.registry.find(iid)
        if element is None or element.item() is None:
            return
        raw = element.item().page_record().get("bindings") or {}
        for field, entry in raw.items():
            field = str(field)
            spec = BY_KEY.get(field)
            if spec is None or field not in WRITABLE_FIELDS:
                continue
            norm = {"mode": str((entry or {}).get("mode") or "r")}
            if not is_writable(norm):
                continue
            tag = str((entry or {}).get("tag") or "").strip()
            if not tag:
                continue
            apply = str((entry or {}).get("apply") or spec.apply)
            if field in EVENT_FIELDS:
                action = str((entry or {}).get("action") or DEFAULT_ACTION)
                self._wire_button_event(iid, field, tag, action, widget=widget)
            else:
                self._wire_control_write(iid, field, tag, apply, widget=widget)

    def bind(self, key: str, target: Any,
             apply: Callable[[Any, Any], None] | None = None) -> StageBinding:
        """绑定一个**已解析**的对象（RuntimeElement / QWidget / 自定义对象）。"""
        binding = StageBinding(self, key, lambda t=target: t, apply,
                               is_control=isinstance(target, QWidget))
        self._bindings.append(binding)
        binding.replay()
        return binding

    def bind_element(self, key: str, element_key: Any,
                     apply: Callable[[RuntimeElement, Any], None] | None = None
                     ) -> StageBinding:
        """绑定到普通图元；目标按 key **每次现查**，换页不断线。"""
        binding = StageBinding(
            self, key, lambda: self.registry.find(element_key), apply)
        self._bindings.append(binding)
        binding.replay()
        return binding

    def bind_control(self, key: str, element_key: Any,
                     apply: Callable[[QWidget, Any], None] | None = None
                     ) -> StageBinding:
        """绑定到 widget 图元的真实控件；控件重建后自动 replay 缓存值。"""
        binding = StageBinding(
            self, key, lambda: self.widgets.control_of(element_key), apply,
            is_control=True)
        self._bindings.append(binding)
        binding.replay()
        return binding

    def unbind(self, binding: StageBinding) -> None:
        binding.close()
        if binding in self._bindings:
            self._bindings.remove(binding)

    def report(self) -> str:
        """一行状态摘要，便于日志排查。"""
        return (f"RuntimeStage(page={os.path.basename(self.page_path)!r}, "
                f"elements={len(self.registry)}, "
                f"widgets={len(self.registry.widgets())}, "
                f"proxies={len(self.widgets.proxies())}, "
                f"mode={self.widgets.mode}, profile={self.registry.profile.name}, "
                f"bindings={len(self._bindings)}, writes={self.page_write_count()}, "
                f"error={self.load_error!r})")
