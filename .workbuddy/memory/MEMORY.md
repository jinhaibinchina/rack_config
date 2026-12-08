# 通用
- PySide6；`.ui` 走 `uic_compat.loadUi`；脚本/门禁/打包/装包一律 `.venv/Scripts/python.exe`（装包 `-m pip`）
- 旧设计器 `Designer/`，新设计器 `Designer_V2/CoreQGraphics`；运行态对 `_page` 零污染
- 硬约束：page_1 逐图元 0/1618、JSON round-trip 零改动；门禁 `tools/verify_core_qgraphics*.py`、`verify_designer_v2_*.py`
- 料仓真值 `rack_store_model`+`rack_stores_status_model`，重载后 `refresh_models()`，判料位别用 `bool(state)`

# CoreQGraphics 编辑器
（细节原文见 `memory/archive/MEMORY-detail-2026-12-03.md`）
- 只写 `_page`；脏标记 `_dirty`/`_geo_dirty`；增删走 `structureChanged`/`itemChanged(ids)`，`_after_edit()` 只 commit history
- 平铺层级 `parent_id/children_ids`+SceneIndex（不用 `setParentItem`）；支点 `scene(q)=pos+o+R(q-o)`；平移用 `pos()`；顶点类旋转烘焙进顶点，加载认记录 `center_pos`
- 文本：`style.font_size` 真值、改框二分 `_fit_font_size()`；运行态 `fit_text_in_box()` 不扩框
- 名字整页唯一 `rename_problem()`；控件 9 类，`widgetText` 里 `min=/max=/value=/orientation=` 是范围真值
- 绑定白名单 `g_binding.BINDABLE_PROPERTIES`；`control_binding_readonly()` 是只读唯一口径；按钮事件 `EVENT_FIELDS` 只 Bool + `action`
- 位置偏移 `offsetX/offsetY`：基线 `_bind_base_center`，`apply_position_offset()` 用 `setPos` + 还原 `_page`；数值缩放 `scale={gain,bias}`（偏移=值×增益+偏移量，恒等不写键）
- 属性面板页是懒加载：自动化查控件前必须 `_select_page("bindings")`

# 统一运行态 `runtime/`
`RuntimeStage/RuntimeScene/RuntimeView/RuntimeRegistry`+`RuntimeElement`/`WidgetHost`+`ControlProvider`/`TagBus`
- 三口径：`widget_mode=host|builtin|none`、`fit_mode=fit|pin|none`、`geometry_profile=strict|rack|safety`
- proxy 独立顶层 + `setTransformOriginPoint(w/2,h/2)` + `pos=mapToScene(0,0)-半尺寸`；零污染改色写 `_style`
- 适配层几何一律 page 坐标；`change_position()` 对齐左上角；旧 sceneRect ±100000 照抄

# 落地项目
- `App_Demo2`：`python -m App_Demo2`（仿真 4842 / `--mode device`）；`fit_mode="none"` 后手动 `fit_scene()` 一次；数组 `base[i,j]` 派生、结构体成员独立节点写 `write_node(node_id,...)`；editor 监控只走 Modbus TCP
- `App_test_fixture`：`--source demo|none|modbus`；离屏中文 □ 用 `ensure_cjk_fonts()`
- `App_PopPick_V2`：`PopPickRuntime` 零改框架；卡片 4000×3000；位图三本账 `_animating/_static/_items`；背景 `background_fitter.py`；水墨 `ink_pond_widget.py`
- Modbus：pymodbus 0-based（40001→0）、`'f'`=2 字网络序、`little` 整字列表反序、`byte` 位打包读-改-写、心跳寄存器 1000 冲突
