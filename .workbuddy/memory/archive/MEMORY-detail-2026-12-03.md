# 通用约定
- PySide6；`.ui` 走 `uic_compat.loadUi`；脚本/门禁/打包用 `.venv/Scripts/python.exe`，装包一律 `.venv/Scripts/python.exe -m pip`
- 新运行态代码从 `Designer/CoreQGraphics/runtime/RuntimeStage` 起手，别复制 `base_element`；运行态对 `_page` 零污染
- 料仓真值 `rack_store_model`+`rack_stores_status_model`，重载后 `refresh_models()`，判料位别用 `bool(state)`

# CoreQGraphics（编辑器）
入口 `python -m Designer.CoreQGraphics.ui [page.json]`，属性面板复用 `Core/property_widgets.py`
- 硬约束：page_1 逐图元 0/1618、JSON round-trip 零改动；门禁 `tools/verify_core_qgraphics*.py`
- 脏标记 `_dirty`/`_geo_dirty`；只写 `_page`；关窗 `is_modified()`
- `set_scene_mode` 只发自己的 `sceneModeChanged(bool)`，别用 Qt 内置 `sceneRectChanged`；视图在 `setScene()` 连/断；网格显隐靠 `drawBackground` 判 `is_run_mode`
- 平铺层级 `parent_id/children_ids`+SceneIndex，不用 `setParentItem`；删组递归删后代
- `translate_locked()` 仅设计态锁子图元平移；`locked` 只在交互层拦（`pose_blocked()`/`editable_pose()`），别动 `set_page_center`/`moveBy`
- 支点 `scene(q)=pos+o+R(q-o)`；平移用 `pos()` 不用 `scenePos()`；中心只画红点
- 顶点旋转烘焙进顶点，`page_angle()=_baked_angle-rotation()`，`closeSubpath()` elementCount 多 1；自定义支点刚体中心≠顶点 bbox 中心，加载必须认记录 `center_pos`，无记录才退回 bbox；门禁 `verify_designer_v2_copy_pivot.py`
- 网格步长 2 的幂（18~90px）；`aim(always=True)` 退格点；唯一红十字（描深色底），T 门控对齐；捕捉点取真实顶点（`frame_corners()`/`_PointBasedItem.snap_points()`），排除选中项自身点，`_selection_own_points()` 缓存
- 交互：左键不拖图元（含 CTRL）；移动双击=跟手（增量、单击落定、Esc 回原位、抓根父）；右键自接管；CAD 分点落子；缩放走 `_zoom_at()`
- 框选性能：选中变化只 `_refresh_selection_dirty()`→`updateScene()` 标脏区，别整屏 `update()`；框选中 `is_band_selecting()` 只置 `_selection_pending`，松手 `selectionSettled` 补面板/图层树；`TextItem.paint` 用一次 drawText
- 复制/组缩放 `_capture_subtree`/`_instantiate` 深拷贝重发 id，组 `F(p)=A+(p-A)·(sx,sy)`；复制偏移是视图坐标，经 `SceneProjection.inverse_delta()` 反投影
- 控件只读绑定：`g_binding.control_binding_readonly()`（widgetValue/widgetText 全 `r` 才真）是设计态/运行态唯一口径；spinbox 设计占位不画分隔线+三角、真实控件 `setReadOnly(True)`+`setButtonSymbols(NoButtons)`；combobox 占位不画三角、QSS `drop-down/down-arrow` 宽度 0、NoFocus+鼠标透明，原焦点存 `_v2_focus_policy` 供还原；`WidgetHost._apply_readonly` 同步箭头/样式，`Stage._binding_readonly` 换页复位；门禁 `verify_designer_v2_spinbox_readonly.py`、`verify_designer_v2_combobox_readonly.py`
- 文本双向：`style.font_size` 真值，`style.font_family` 缺省 `Arial`（存量不补键）；改字号/字体→改框，改框→`_fit_font_size()` 二分；`text_metrics()` 与 `paint` 同族；字体候选走 `available_font_families()`；圆角 `rx=radius*ky`/`ry=radius*kx`，strokeWidth=0 用 NoPen+brush+drawRoundedRect
- 运行态文本自适应：`apply_binding('context')` 不扩框；走 `TextItem.fit_text_in_box()`（固定框、只缩字号、超框 elidedText 写 `_runtime_text`，paint 优先）；`_page` 零改动
- 名字整页唯一：`BaseItem.set_name`→`scene.rename_item`，`rename_problem()` 判空/重名（去空白、区分大小写），被拒不写字段不占撤销点；组改名重名组名与成员前缀都不动；存量重名不校验
- widget 9 类（旧7+progressbar/slider）：`widgetText` 里 `min=/max=/value=/orientation=` 是范围唯一真值；顶层字段 6 个（含 `widgetFontFamily`，空串=默认字体）；`widget_style_sheet` 补 `QProgressBar::chunk`/`QSlider` groove+handle；proxy 独立顶层不进索引；`QSizePolicy.Fixed` 控件 provider `create()` 里 `setFixedSize(图元框)`
- 增量刷新：`structureChanged`/`itemChanged(ids)`；写操作走 `emit_structure_changed()`/`emit_items_changed(ids)`；`_after_edit()` 只剩 `history.commit()`；验证几何变化必须用 `moveBy`（设计态 `set_page_center` 对带父项被拒→假绿）
- 布尔 rect/circle/triangle/polygon/path 场景坐标并交差，空结果原子失败不占 ID；`path_segments+path_fill_rule` 保留曲线/孔洞；变换同步 c1/c2；单图元与组可存 `toolbox_templates.json`；门禁 `verify_core_qgraphics_boolean.py`
- 贝塞尔 `bezier` 继承 `PathItem`，真值 `path_segments` move+curve；四击落子、开放不填充、不参与布尔；`map_path`/`shift_segments` 同步 c1/c2，别折线化
- 变量导入写盘：OPC UA 老导出含 surrogateescape 孤立代理字符，`import_json` 用 `sanitize_surrogates()`，`VariableStore.to_page()` 兜底；`save_page()` 内存编码→临时文件→`os.replace` 原子替换，禁 `open(w)+json.dump`；门禁 `verify_designer_v2_variables.py` 第14组
- 变量选择器：父类型不兼容时别整棵丢，`variable_picker.py` 用 `_has_compatible_member()` 保留父为不可选展开项，只给兼容成员挂 `VAR_ROLE`；成员 tag 带下标（`_member_path()`）；门禁第17组
- 按钮事件绑定：`pressed/released/clicked` 属 `EVENT_FIELDS`，只兼容 Bool、固定 `mode='w'`，binding 多存 `action=set|reset|toggle`；属性面板只对 pushbutton 显示三行+动作下拉；`RuntimeStage._wire_button_event()` 连真信号，写常量/翻转取 `TagBus.value(tag)`，发 `writeRequested` 不改 `_values`；门禁第15组
- 位置偏移绑定：`offsetX/offsetY` 可绑定（数值型），语义=设计初始中心+场景坐标偏移；`RuntimeElement._adopt()` 抓基线，`apply_position_offset()` 用 `it.setPos(it.pos()+delta)`，还原自身+后代 `_page`+`mark_clean()`+清 `scene._modified`；实时位置用 `live_page_pose()`；门禁第16组

# 适配层（rack / safety）
- 几何一律 page 坐标；`change_position(pos)` 对齐左上角：`delta=pos-tl`→`setPos(item.pos()+proj.delta(delta))`；`getSize()` 用 `proj.inverse_size()`；四角 `中心+R(θ)·(±w/2,±h/2)`（rack 例外 AABB）
- 旧 sceneRect 固定 ±100000 照抄，否则 `centerOn(0,0)` 被夹→整幅偏移
- 命中测试 `event.position()` 转场景坐标；`isinstance` 对壳失效用 `_is_group_like`/`_is_element_like`；组隐藏不传子项（`_self_visible`/`_eff_visible`）
- 旧「场景即 QWidget」拆 Scene+View，入口 `self.scene` 指向 View；补 `get_bg_color`/`grid_size`/`scale_factor`/`is_use_for_agv_map`；背景 alpha 按 `QPalette.Base` 合成
- `safety_scene_adapter`：`SceneManager` 复刻 `m_items`/`m_name_items`/`m_sorted_items`/`findItem`；`run_mode_station_change=Signal(object)` 双形态载荷别改 `Signal(int)`；559 图元对拍零差异
- resize 钉左上角：`resizeEvent` 里 `anchor=mapToScene(0,0)`→`super()`→`_pin_top_left(anchor)`

# 统一运行态框架 `runtime/`
`RuntimeStage`/`RuntimeScene`/`RuntimeView`/`RuntimeRegistry`+`RuntimeElement`/`WidgetHost`+`ControlProvider`/`TagBus`；文档 `docs/unified_runtime_template_design.md`，门禁 `tools/verify_unified_runtime.py`；核心 `g_*.py` 零改动
- 三口径：`widget_mode=host|builtin|none`（host 自建 proxy，不调 `set_scene_mode(True)`）、`fit_mode=fit|pin|none`、`geometry_profile=strict|rack|safety`
- `RuntimeElement` 只记 `item_id`、`item()` 现查；`WidgetHost.reset()` 在 `load_page()` 前；`set_factory` 只登记不建控件，逐张 `set_widget_factory` 后补 `stage.widgets.rebuild()`；`set_mapping()` 在 `load()` 前
- proxy：独立顶层+resize+`setTransformOriginPoint(w/2,h/2)`+`pos=mapToScene(0,0)-半尺寸`+z+0.5；回收 `setWidget(None)`→hide→setParent(None)→deleteLater
- 旧 API 门面 `stage.scene_manager`/`stage.pages_manager`；未覆盖：位图快照缓存、PageDeck 动画标脏、snap7、活跃页订阅、safety 双形态信号代理
- `sceneRect=0` 回退直接用 `fit_rect()`（视图坐标），只有 header 的 sceneRect 才 `projection.rect()`
- 零污染改图元：改色写 `item._style`+`update()`；位移 `change_position()` 后还原父+后代 `_page`+`mark_clean()`+清 `scene._modified`；text 只写 `item.context`+`update()`
- AGV 投影轴交换 `(0.25,0.25,True,0,0)`：page 的 y 位移在视图是 x 位移；控件尺寸=projection 后 scene 尺寸
- 整页控件挂 widget 图元（servo_panel.py）：`signature()` 固定，`controlCreated`/`controlDestroyed` 清引用；`FixtureRuntime(panel_provider=...)` 可换任意 QWidget 或外部 C++ 窗口

# 落地项目
- `App_Demo2/`：`python -m App_Demo2`（默认仿真 4842，`--mode device` 连 PLC），门禁 `tools/verify_app_demo2.py`；`RuntimeStage(..., navigation=True, fit_mode="none")`，布局后 `fit_scene()` 一次
  - 数组元素绑定：OPC UA 只有基础数组节点，tag `base[i,j]` 是派生行；`scene_variables.py` 解析 `array_dims`+`ArrayRef`，`element_value/set_element_value` 兼容扁平 list 与 list[list]（按 dims 取 offsets）；`opcua_bridge.py` 订阅基础节点展开标量推 TagBus，写派生 tag 整组写回；仿真按 `array_count` 建节点
  - 结构体成员绑定：`asManualServo[1].stop` 是独立 Member 节点（address 自带 `[1]`）；`member_specs` 递归 members，`node_map` 按 NodeId 去重优先绑 tag；写入走 `OpcUaManager.write_node(node_id, value)`（别用业务 tag 当 NodeId）；仿真按 NodeId 去重建模
  - `common/com/opcua._coerce()` 遇 list/tuple 逐元素收敛，否则 `bool(list)` 压成标量
- `App_test_fixture/`：`python -m App_test_fixture.fixture_app --source demo|none|modbus`，门禁 `tools/verify_test_fixture.py`；`AXIS_*_FIELDS`→`PanelSpec.from_config()`→`ServoAxisPanel.__init__` 三处解包同形（3 元组）；离屏中文 □ → `fixture_app.ensure_cjk_fonts()` 加载 `msyh.ttc`/`simhei.ttf`
- `App_PopPick_V2/`：`PopPickRuntime`=stage+`PageSnapshots`+`HmiPagesHost`，框架零改动；门禁 `tools/verify_pop_pick_v2.py`（几何对拍 0）
  - 卡片 page 4000×3000；`fit_mode="none"`；位图三本账 `_animating`/`_static`/`_items`，`_showing()` 唯一真值
  - 背景撑满视口 `background_fitter.py`：`proj.inverse_rect(视口包围盒)` 外扩 2%；零污染同 CleanVisuals；装载期不 sync；触发三重（wrap resize、滚动条+事件过滤、50ms 轮询）；`_fit_view` 与 `_cards()` 排除背景
  - 水墨 `ink_pond_widget.py`：`_fish_pose(f,t)` 唯一真值；逃窜时间纯函数、2.8s 归位；`startle_at()` 唯一入口；门禁 93/93
  - 水波/青蛙：`_wave_ring` 唯一水环画法；`_frog_wave_events(t)` 零状态解析枚举；`_frog_pose(t)` 7s 周期 8 段，朝向取瞬时速度纵向压平×0.28，呼吸 `sin(2π·3u)`
- CodeEditor 共享：`App_PopPick_Motion_Editer/code_editor.py` 是 CodeEditor/RobotHighlighter/LineNumberArea 唯一真值；App_Demo2 “程序监控” `stage.load()` 前 `stage.set_mapping({"程序监控": factory})`，启动打开 `res/App_PopPick/PopPick_V2.0.2.robot`（`_startup_program_text()`）；editor 在线监控只走 Modbus TCP（`App_Demo2/editor_modbus.py` 轮询 V(46220,f32)/DI(46400)/DO(46440)/system(46000[status,ipc]) → `set_var_values`/`set_io_values`/`set_exec_line`；device `--modbus-host/--modbus-port`）；门禁 `verify_app_demo2.py` 36/36
  - proxy 内字体按 page 坐标：`_fit_program_font()` 按图元高度/每屏行数二分 pointSizeF；改字体必须走 `CodeEditor.set_editor_font()`（统一 widget/doc/行号栏，同步宽度与占位，wheelEvent/reset_zoom 同走）
  - 滚轮归属：在 `view.viewport()` 装过滤器，命中 proxy 就复制 `QWheelEvent` 转给 **`editor.viewport()`** 并 return True；Enter/Leave 切 `view.set_zoom_enabled(False/True)`；CodeEditor.wheelEvent 普通滚轮强制 accept（PySide6 用 `isInverted()`）

# Modbus（`App_test_fixture/modbus_link.py`）
- pymodbus 0-based 协议地址（40001→0）；`MODBUS_ADDRESS_MODE`/`MODBUS_START` 一处平移；映射表相对 `offset`（字）+`type/scale/access/bit`；读按跨度一次批量读
- `'f'`=2 字、`'d'`=4 字，encode/decode 严格互逆、统一 `>` 网络序；别用 `common/com/modbus.set_float/set_double`（字节序反）
- `MODBUS_FLOAT_WORD_ORDER="little"`：`_ordered_words()` 整体字列表反序（不是两两交换）；uint32/int32 同吃，单点可 `word_order="big"` 覆盖
- `byte`=BOOL 按字节打包：`byte=0`→bit0、`byte=1`→bit8；写入「算掩码→读一字→位或/位与→`&0xFFFF`」幂等读-改-写，别用 `+=/-=`；`DEBUG_WRITE=False`
- `PLCManager` 心跳每 500ms 写寄存器 1000 → 映射表占 1000 会被覆盖（`heartbeat_conflicts()`）；`overlap_conflicts()` 把「同地址多个 byte 且 byte 互异」视为合法
- 点位名≠图元名：`values` key 是 `cfg.TAG[...]`，`element_of()` 按 JSON `name` 查；新增显示图元加 `TEXT_BINDINGS` 一行+映射表一行
