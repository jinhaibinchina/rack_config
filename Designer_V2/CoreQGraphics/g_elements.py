"""14 类图元：对应 ``Designer/Core/elements.py`` 的 paint 配方。

场景坐标直接取自 page JSON（Qt 原生），不做任何 sceneToView 投影：
旋转由 ``QGraphicsItem.setRotation`` 承担，paint 只画局部几何。

与旧实现的两处差异：
* 旧 Core ``widget_element.paint`` 不区分变体（只画矩形 + "Widget"），变体
  外观来自 ``EmbeddedWidgetLayer`` 挂载的真实 QWidget；重写版设计态按
  ``g_widgets.paint_variant`` 自绘 7 种占位外观，运行态另挂真实控件。
* 选中时统一补一层青色虚线框；旧实现只有 group/image 画选中框。
  验证脚本在「无选中」状态下对拍，因此该差异不进入 diff。
"""

from __future__ import annotations

import math
import os
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtCore import QPointF, QRectF, Qt,QSize
from PySide6.QtGui import (
    QBrush, QColor, QFontMetricsF, QPainter, QPainterPath, QPainterPathStroker,
    QPen, QPixmap,
)

from .g_element import (
    BaseItem, _page_xy, mirrored_angle, norm_deg, rotate_xy,
)
from .g_path import (
    PATH_FILL_RULE_KEY, PATH_SEGMENTS_KEY, fill_rule_value, map_path,
    path_to_segments, path_to_vertices, segments_to_path,
)
from .g_style import (
    HOVER_COLOR, TEXT_PAD_X, TEXT_PAD_Y, dashed_pen_for, font_for, parse_color,
    text_align_flags, text_metrics,
)
from .g_widgets import paint_variant

# 零厚度轴的「命中带」半宽（page 场景单位）。水平线 / 竖直线的几何包围盒
# 有一条边长度为 0，Qt 默认用 boundingRect() 做命中测试，退化矩形点不中，
# 所以两侧各外扩这么宽，让线仍然可以点选 / 框选。60 的总带宽沿用旧 Core
# 的口径（``line_element.update_boundingRect`` 里的 60 / 30）。
LINE_HIT_HALF = 30.0
# 触发加厚的「细轴」判定阈值，与旧 Core 一致
LINE_THIN_AXIS = 6.0
def load_svg(path: str, size: QSize | None = None) -> QPixmap:
        renderer = QSvgRenderer(path)
        if not renderer.isValid():
            return QPixmap()
        sz = size or renderer.defaultSize()      # 取 SVG 的 viewBox 尺寸
        pm = QPixmap(sz)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        renderer.render(painter)                  # 不传 target rect = 铺满整张
        painter.end()
        return pm

def _selection_overlay(painter: QPainter, item: BaseItem) -> None:
    if not item.isSelected():
        return
    painter.save()
    painter.setPen(dashed_pen_for(HOVER_COLOR))
    painter.drawRect(item.boundingRect())
    painter.restore()


def _load_pixmap(name: str) -> QPixmap:
    if not name:
        return QPixmap()
    file_name = os.path.basename(str(name).replace("\\", "/"))
    try:
        from res.designer_resource_manager import resource_manager as res_mng

        path = res_mng.get_img_path(file_name)
    except Exception:
        path = os.path.join(
            os.path.dirname(__file__), "..", "..", "res", "myDesigner", "img", file_name
        )
    return QPixmap(path)


class RectItem(BaseItem):
    TYPE = "rect"
    DRAW_KIND = "box"

    def paint(self, painter: QPainter, option, widget=None) -> None:
        s = self._style
        r = self._local_rect
        painter.save()
        self.apply_paint_flip(painter)
        if s.fill:
            painter.setBrush(s.brush())
        painter.setPen(s.pen(self.stroke_color()))
        radius = s.corner_radius
        if radius > 0:
            rx = min(radius, r.width() / 2.0)
            ry = min(radius, r.height() / 2.0)
            painter.drawRoundedRect(r, rx, ry)
        else:
            painter.drawRect(r)
        painter.restore()
        _selection_overlay(painter, self)

    def draw_step(self, points: list[QPointF], preview: QPointF | None) -> bool:
        """两点框选：p1=起点，p2=终点（或实时光标预览）。"""
        if not points:
            return False
        p1 = points[0]
        p2 = points[1] if len(points) >= 2 else preview
        if p2 is None:
            return False
        cx = (p1.x() + p2.x()) / 2.0
        cy = (p1.y() + p2.y()) / 2.0
        w = max(abs(p2.x() - p1.x()), 1e-3)
        h = max(abs(p2.y() - p1.y()), 1e-3)
        self.set_page_center(cx, cy)
        self.set_page_size(w, h)
        return len(points) >= 2


class TableItem(RectItem):
    """静态网格图元：在矩形里按行/列画格子线，可整体缩放 / 旋转 / 移动。

    页面字段（可选，缺省值在读取侧兜底，不回写，保持 round-trip 零改动）：

    * ``table_rows`` / ``table_cols``：行 / 列数，缺省 6 / 8；
    * ``table_spacing``：``"equal"``（均等，缺省）/ ``"custom"``（自定义）；
    * ``table_col_weights`` / ``table_row_weights``：自定义时每列 / 每行的
      权重（正数，绘制时归一化成比例）；长度不符或非法时退回等分。

    几何仍走 RectItem 的 ``center_pos/size/rotate``，网格线只画在局部矩形内，
    不参与命中 / 布尔 / 顶点编辑——它就是一张带格子的底图。
    """

    TYPE = "table"
    DRAW_KIND = "box"

    @staticmethod
    def _norm_weights(raw, count: int) -> list[float]:
        """把权重列表归一化成长度 count 的比例；非法/长度不符退回等分。"""
        try:
            vals = [float(x) for x in (raw or [])]
        except (TypeError, ValueError):
            vals = []
        if len(vals) != count:
            return [1.0 / count] * count
        vals = [v if v > 0 else 1.0 for v in vals]
        total = sum(vals)
        if total <= 0:
            return [1.0 / count] * count
        return [v / total for v in vals]

    def grid_layout(self) -> tuple[list[float], list[float]]:
        """当前网格线的场景（局部）坐标 ``(xs, ys)``，含两端外框。"""
        rec = self._page
        try:
            rows = max(1, int(rec.get("table_rows", 6) or 6))
        except (TypeError, ValueError):
            rows = 6
        try:
            cols = max(1, int(rec.get("table_cols", 8) or 8))
        except (TypeError, ValueError):
            cols = 8
        custom = str(rec.get("table_spacing", "equal")) == "custom"
        r = self._local_rect
        cw = (self._norm_weights(rec.get("table_col_weights"), cols)
              if custom else [1.0 / cols] * cols)
        rh = (self._norm_weights(rec.get("table_row_weights"), rows)
              if custom else [1.0 / rows] * rows)
        xs = [r.left()]
        acc = r.left()
        for w in cw:
            acc += w * r.width()
            xs.append(acc)
        ys = [r.top()]
        acc = r.top()
        for h in rh:
            acc += h * r.height()
            ys.append(acc)
        return xs, ys

    def paint(self, painter: QPainter, option, widget=None) -> None:
        super().paint(painter, option, widget)   # 外框 + 填充 + 选中框
        xs, ys = self.grid_layout()
        s = self._style
        painter.save()
        self.apply_paint_flip(painter)
        pen = QPen(s.pen(self.stroke_color()))
        painter.setPen(pen)
        # 只画内部格线；两端 0/-1 是外框，RectItem.paint 已经画过
        for x in xs[1:-1]:
            painter.drawLine(QPointF(x, ys[0]), QPointF(x, ys[-1]))
        for y in ys[1:-1]:
            painter.drawLine(QPointF(xs[0], y), QPointF(xs[-1], y))
        painter.restore()


class CircleItem(RectItem):
    TYPE = "circle"
    DRAW_KIND = "circle"

    def paint(self, painter: QPainter, option, widget=None) -> None:
        s = self._style
        painter.save()
        if s.fill:
            painter.setBrush(s.brush())
        painter.setPen(s.pen(self.stroke_color()))
        painter.drawEllipse(self._local_rect)
        painter.restore()
        _selection_overlay(painter, self)

    def draw_step(self, points: list[QPointF], preview: QPointF | None) -> bool:
        """第一点为圆心，第二点（或光标）决定半径（欧氏距离）。"""
        if not points:
            return False
        p1 = points[0]
        p2 = points[1] if len(points) >= 2 else preview
        if p2 is None:
            return False
        r = max(math.hypot(p2.x() - p1.x(), p2.y() - p1.y()), 1e-3)
        self.set_page_center(p1.x(), p1.y())
        self.set_page_radius(r)
        return len(points) >= 2

    def set_page_radius(self, r: float) -> None:
        r = max(float(r), 1e-3)
        self._page["radius_w"] = r
        self._page["radius_h"] = r
        self._page["center_pos"] = {
            "x": round(self._page_center[0], 3), "y": round(self._page_center[1], 3)
        }
        self._page["origin_pos"] = dict(self._page["center_pos"])
        self._w_scene, self._h_scene = 2.0 * r, 2.0 * r
        self._local_rect = QRectF(
            -self._w_scene / 2, -self._h_scene / 2, self._w_scene, self._h_scene
        )
        self._dirty = True
        self._geo_dirty = True
        self.update()


class TextItem(BaseItem):
    TYPE = "text"
    # 与属性面板 make_int(..., 4, 200) 对齐，反算结果一定能回显
    _MIN_FONT = 4
    _MAX_FONT = 200

    def _on_text_changed(self) -> None:
        """改字号 / 改文本后，边框背景按文字实际尺寸重算，并按水平对齐锚定。

        对照旧 Core ``text_element``：那边是**由宽度反算字号**
        （``calc_font_size`` 逐步试到 boundingRect 高度达标，再由文字宽度反算
        高度）。新场景反过来——``style.font_size`` 是用户直接给的真值，边框
        只是文字的容器，所以这里按同一份 ``font_for`` 字体量出文字像素尺寸、
        外扩 ``TEXT_PAD_X/Y``，直接作为场景宽高写回 page 的 width / height。
        另外只在显式编辑时触发，加载 / round-trip 完全不碰存量几何。

        ``set_page_size`` 保持中心不动（向四周对称长），这里按对齐方式补一步
        平移，对照旧 Core ``text_element.anchor_left_edge``：

        * ``left``  —— 钉住文字框**左上角**，多出来的宽高往右下长；
        * ``right`` —— 钉住**右下角**，往左上长；
        * ``center``（含存量缺字段兜底）—— 中心不动，即改动前的旧行为。

        锚点取局部矩形的角：中心补偿量是 ``±(新尺寸-旧尺寸)/2``，沿**局部轴**
        算出后经 ``rotate_xy`` 旋到场景系，所以图元带旋转 / 自定义支点时角点
        依然钉得住。位移走 ``set_page_center``（支点随中心刚性平移、center_pos
        / origin_pos 同步写回）；设计态子图元受父级平移锁约束，锚定会跳过。
        """
        wpx, hpx = text_metrics(self.context or "", self._style.font_size,
                                self._style.font_family)
        w_view = wpx + 2.0 * TEXT_PAD_X
        h_view = hpx + 2.0 * TEXT_PAD_Y
        w, h = w_view, h_view
        if "width" not in self._page and "radius_w" not in self._page:
            # 极老的存量记录可能没有尺寸字段，补上矩形口径再让 set_page_size 写
            self._page["width"], self._page["height"] = 0.0, 0.0

        # set_page_size 不改中心 / 支点，先记下旧几何供锚定补偿用。
        # live_page_pose 实时反读，拖动过（记录未烘焙）也拿得到真实中心。
        old_cx, old_cy, angle = self.live_page_pose()[:3]
        old_w, old_h = self._w_scene, self._h_scene

        # 抑制反向联动：这次是「字号 / 文字 -> 边框」，别再让 set_page_size
        # 把刚设的字号按新边框反算回去。
        prev = self._text_resizing
        self._text_resizing = True
        try:
            self.set_page_size(w, h)
            align = self._style.text_align  # Style.from_dict 已 normalize 过
            if align == "center":
                pass
            else:
                # set_page_size 已把新尺寸落到 _w_scene/_h_scene，用实际值算差，
                # 万一内部有 clamp 也不会跟补偿位移错位。
                dw = (self._w_scene - old_w) / 2.0
                dh = (self._h_scene - old_h) / 2.0
                if abs(dw) >= 1e-9 or abs(dh) >= 1e-9:
                    # 局部位移 → 场景位移（rotate_xy 与 setRotation 同为 y 向下
                    # 正角顺时针口径），带旋转的文本角点也钉得住。
                    sdx, sdy = rotate_xy(dw, dh, 0.0, 0.0, angle)
                    if align == "left":
                        # 钉左上：中心往右下挪半份尺寸差
                        self.set_page_center(old_cx + sdx, old_cy + sdy)
                    elif align == "right":
                        # 钉右下：中心往左上挪半份尺寸差
                        self.set_page_center(old_cx - sdx, old_cy - sdy)
        finally:
            self._text_resizing = prev

    def _ensure_text_fits(self) -> None:
        """运行态文本变化后的阈值扩框：**只扩不缩、只改几何、不写 ``_page``**。

        运行态 tag 绑定刷新 context 走 ``apply_binding``，那条路径刻意不写
        ``_page``（保住 JSON round-trip 与 sceneRect 一致），因此不会触发
        ``_on_text_changed``。文字变长时会溢出命中区 / 选中框，这里在实测
        尺寸超出当前容器时把几何撑大：

        * 目标尺寸 = ``text_metrics`` + ``TEXT_PAD``，与 ``_on_text_changed``
          完全同口径（同一份字体度量、同一组内边距）；
        * 仅当宽或高任一维**超出**才动作，两维都取 ``max(目标, 当前)`` —— 只增
          不减，文本在两个值间跳变时包围盒不会逐帧抖；
        * 以中心为锚点（局部矩形恒以原点为中心），与 ``set_page_size`` 一致，
          扩框后中心与支点都不动；
        * 只动 ``_w_scene`` / ``_h_scene`` / ``_local_rect``，不碰 ``_page``、
          不置脏、不进 undo；reload 后回到设计时尺寸。
        """
        wpx, hpx = text_metrics(self.context or "", self._style.font_size,
                                self._style.font_family)
        target_w = wpx + 2.0 * TEXT_PAD_X
        target_h = hpx + 2.0 * TEXT_PAD_Y
        if (target_w <= self._w_scene + 1e-6
                and target_h <= self._h_scene + 1e-6):
            return
        new_w = max(target_w, self._w_scene)
        new_h = max(target_h, self._h_scene)
        self.prepareGeometryChange()
        self._w_scene, self._h_scene = new_w, new_h
        self._local_rect = QRectF(-new_w / 2, -new_h / 2, new_w, new_h)
        self.update()

    def fit_text_in_box(self) -> None:
        """运行态文本自适应：**固定设计框**，只缩字号，必要时末尾省略号。

        与 :meth:`_ensure_text_fits` 相反：日志 / 状态栏这类按行排好的画面
        不能让某一条文本变长就把框往左右撑开（会以中心为锚点盖住相邻
        图元）。这里保持 ``_w_scene`` / ``_h_scene`` / ``_local_rect`` 不动，
        用与 ``_on_size_changed`` 同一份 ``_fit_font_size`` 二分找能装进原框
        的最大字号，且只缩不增；字号降到下限仍装不下时，用 ``QFontMetricsF``
        生成省略号文本放到 ``_runtime_text``（只存在内存，不写 ``_page``）。

        ``paint`` 优先取 ``_runtime_text``，没有这个属性时完全走原逻辑，
        因此设计态加载 / 逐字段 round-trip 不受影响。
        """
        self._runtime_text = None
        text = self.context or ""
        w_view, h_view = float(self._w_scene), float(self._h_scene)
        target_w = max(w_view - 2.0 * TEXT_PAD_X, 1.0)
        target_h = max(h_view - 2.0 * TEXT_PAD_Y, 1.0)
        size = min(int(round(self._style.font_size)),
                   self._fit_font_size(w_view, h_view))
        if size != self._style.font_size:
            self._style.font_size = float(size)
        wpx, hpx = text_metrics(text, size, self._style.font_family)
        if wpx <= target_w + 1e-6 and hpx <= target_h + 1e-6:
            return
        fm = QFontMetricsF(font_for(self._style.font_family, size, True))
        self._runtime_text = fm.elidedText(
            text, Qt.ElideRight, int(target_w))
        self.update()

    def _on_size_changed(self, w: float, h: float) -> None:
        """手动改边框 / 拖角 / 组缩放时**反算字号**，让文字始终装得进边框。

        对照旧 Core ``text_element.change_size``：那边先按用户给的 width 换算
        出视图像素高度，再用 ``calc_font_size`` 从 1 逐步试到文字
        ``boundingRect`` 高度达标，最后由文字宽度派生 height。新场景保留用户
        给定的 w/h（拖角与组缩放都靠它做仿射变换，派生高度会让每帧比例抖动、
        整棵子树几何失真），只把 ``style.font_size`` 调整到「文字 + 内边距
        装得进新框」的最大整数值。

        由 ``_on_text_changed`` 触发的 set_page_size 已经置了
        ``_text_resizing``，这里直接跳过，两个方向不会互相递归。
        """
        if self._text_resizing or w <= 0 or h <= 0:
            return
        w_view, h_view = float(w), float(h)
        fs = self._fit_font_size(w_view, h_view)
        if fs == int(round(self._style.font_size)):
            return
        prev = self._text_resizing
        self._text_resizing = True
        try:
            self.set_style_value("font_size", fs)
        finally:
            self._text_resizing = prev

    def _fit_font_size(self, w_view: float, h_view: float) -> int:
        """二分找能装进 ``(w_view, h_view)`` 的最大整数字号。

        与旧 Core ``calc_font_size`` 的「从 1 逐步试到刚好装得下」同口径，
        但用二分代替 1..500 的线性扫描（拖角每帧都要算，组里可能有多个文本）。
        字号上界与属性面板 ``make_int(..., 4, 200)`` 对齐。
        """
        text = self.context or ""
        family = self._style.font_family
        target_w = max(float(w_view) - 2.0 * TEXT_PAD_X, 1.0)
        target_h = max(float(h_view) - 2.0 * TEXT_PAD_Y, 1.0)

        def fits(fs: int) -> bool:
            tw, th = text_metrics(text, fs, family)
            return tw <= target_w + 1e-6 and th <= target_h + 1e-6

        lo, hi = self._MIN_FONT, self._MAX_FONT
        if not fits(lo):
            return lo
        if fits(hi):
            return hi
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if fits(mid):
                lo = mid
            else:
                hi = mid - 1
        return lo

    def paint(self, painter: QPainter, option, widget=None) -> None:
        s = self._style
        r = self._local_rect
        painter.save()
        self.apply_paint_flip(painter)
        painter.setFont(font_for(s.font_family, s.font_size, True))
        # 圆角半径就是场景单位（rx / ry 同值），各自夹在对应边的一半以内。
        # 属性面板给 text 提供了「圆角」输入框，这里必须真的读到它。
        radius = s.corner_radius
        rx = ry = 0.0
        if radius > 0:
            rx = min(radius, r.width() / 2.0)
            ry = min(radius, r.height() / 2.0)
        rounded = rx > 0 and ry > 0
        if s.stroke_width > 0:
            stroke = self.stroke_color()
            stroke.setAlpha(255)
            painter.setPen(s.pen(stroke))
            if s.fill:
                painter.setBrush(s.brush())
            if rounded:
                painter.drawRoundedRect(r, rx, ry)
            else:
                painter.drawRect(r)
        else:
            painter.setPen(s.pen(self.stroke_color(), 1.0))
            if s.fill:
                if rounded:
                    # fillRect 没有圆角版本：临时切到 NoPen + 画刷只填圆角底，
                    # 再 restore 回文字用的笔（strokeWidth=0 时不画边框，文字
                    # 颜色仍走 stroke_color，与无圆角时逐像素一致）。
                    painter.save()
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(s.brush())
                    painter.drawRoundedRect(r, rx, ry)
                    painter.restore()
                else:
                    # fillRect 接受 QBrush：默认 solid 与旧的 QColor 写法逐像素
                    # 一致，选了填充样式后文本背景也跟着变（旧写法会绕过 brush）。
                    painter.fillRect(r, s.brush())
        # 一次排版搞定：先 boundingRect 量出紧凑矩形再往里面 drawText，等于
        # 每帧对同一个字符串排两次版（实测占 text paint 的 40%+，103 个文本就是
        # 每帧 17 ms，框选时肉眼看得到卡顿）。直接画进 r，靠 TextDontClip 保留
        # 「文字超出边框也不裁」的旧观感。水平对齐走 style.text_align：存量缺
        # 字段兜底 center（与旧 AlignCenter 逐像素一致），新建文本默认 left；
        # 垂直方向恒居中，所以切对齐只动水平位置，不改变文字的上下位置。
        # 运行态自适应文本可能带省略号；设计态没有 _runtime_text 属性，
        # 仍按原 context 画，逐像素口径不变。
        text = getattr(self, "_runtime_text", None)
        if text is None:
            text = self.context or ""
        painter.drawText(r, text_align_flags(s.text_align) | Qt.TextDontClip,
                         text)
        painter.restore()
        _selection_overlay(painter, self)


class ImageItem(BaseItem):
    TYPE = "image"

    

    def __init__(self, record) -> None:
        super().__init__(record)
        self._pixmap = _load_pixmap(self.image_path)

    def _reload_pixmap(self) -> None:
        self._pixmap = _load_pixmap(self.image_path)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        s = self._style
        r = self._local_rect
        painter.save()
        self.apply_paint_flip(painter)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        highlight = self.isSelected() or self._hover
        if highlight:
            painter.setPen(dashed_pen_for(HOVER_COLOR))
            painter.drawRect(r)
        if self._pixmap is not None and not self._pixmap.isNull():

            painter.drawPixmap(r.toRect(), self._pixmap)
        else:
            path =os.path.abspath(os.path.join(
                    os.path.dirname(__file__),  "Core", "img",
                    "item_graphicsView.svg"))
            
            painter.drawPixmap(r.toRect(),load_svg(path,r.toRect().size()) )
        painter.restore()
        if not highlight:
            _selection_overlay(painter, self)


class CheckboxItem(RectItem):
    TYPE = "checkbox"
    DRAW_KIND = "place"

    def paint(self, painter: QPainter, option, widget=None) -> None:
        super().paint(painter, option, widget)
        if not self.checked:
            return
        r = self._local_rect
        short = min(r.width(), r.height())
        if short <= 4.0:
            return
        painter.save()
        self.apply_paint_flip(painter)
        painter.setPen(self._style.pen(self.stroke_color(), max(2.0, short * 0.12)))
        path = QPainterPath(QPointF(-r.width() * 0.28, r.height() * 0.02))
        path.lineTo(QPointF(-r.width() * 0.06, -r.height() * 0.22))
        path.lineTo(QPointF(r.width() * 0.30, r.height() * 0.26))
        painter.drawPath(path)
        painter.restore()

    def draw_step(self, points: list[QPointF], preview: QPointF | None) -> bool:
        if points:
            self.set_page_center(points[0].x(), points[0].y())
        return len(points) >= 1


class WidgetItem(RectItem):
    """``widget`` 控件图元：7 种变体共用一套 5 字段顶层序列化口径。

    字段与默认值逐字对齐旧 Core ``widget_element``（见 ``g_widgets``），
    缺字段的老页面只按默认值显示、绝不回写，保证 round-trip 零改动。
    """

    TYPE = "widget"
    DRAW_KIND = "place"

    def paint(self, painter: QPainter, option, widget=None) -> None:
        super().paint(painter, option, widget)
        painter.save()
        self.apply_paint_flip(painter)
        paint_variant(painter, self._local_rect, self._page)
        painter.restore()

    def draw_step(self, points: list[QPointF], preview: QPointF | None) -> bool:
        if points:
            self.set_page_center(points[0].x(), points[0].y())
        return len(points) >= 1


class GroupItem(BaseItem):
    TYPE = "group"
    _scaling = False

    def set_page_size(self, w: float, h: float) -> None:
        """改组宽高 = 递归改变组内成员的尺寸与位置（对照旧 Core change_size）。

        属性面板布局页、``+`` / ``-`` 快捷键都走这里。委托给场景统一处理，
        因为成员是平铺图元，必须由场景拿到 ``index.descendants()`` 才能覆盖
        整棵子树（含嵌套组）。
        """
        scene = self.scene()
        if (not self._scaling and scene is not None
                and hasattr(scene, "resize_group")):
            self._scaling = True
            try:
                if scene.resize_group(self, float(w), float(h)):
                    return
            finally:
                self._scaling = False
        BaseItem.set_page_size(self, w, h)

    def resize_by(self, factor: float) -> None:
        """``+`` / ``-``：组整体缩放，必须连成员一起缩放。"""
        if factor <= 0:
            return
        w, h = self.page_size()
        self.set_page_size(w * factor, h * factor)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        scene = self.scene()
        if scene is not None and getattr(scene, "is_run_mode", False):
            return
        r = self._local_rect
        corners = [
            QPointF(r.left(), r.top()), QPointF(r.right(), r.top()),
            QPointF(r.right(), r.bottom()), QPointF(r.left(), r.bottom()),
        ]
        painter.save()
        self.apply_paint_flip(painter)
        painter.setPen(dashed_pen_for(
            HOVER_COLOR if (self.isSelected() or self._hover) else self._style.stroke
        ))
        painter.drawPolygon(corners)
        painter.restore()
        if not self.isSelected():
            _selection_overlay(painter, self)


class _PointBasedItem(BaseItem):
    """line / triangle / polygon / path / polyline 的公共几何构建。"""

    # 顶点下限：三角 / 多边形 / 路径都是「闭合面域」，3 个点才能围出面积；
    # 开放折线（polyline）把这条下限降到 2 —— 只有一个折点的折线就是两条首尾
    # 相连的线段，是合法结果（见 PolylineItem._MIN_VERTICES）。
    _MIN_VERTICES = 3

    def __init__(self, record) -> None:
        super().__init__(record)
        # 顶点类把旋转烘焙进顶点，记录里的 ``rotate`` 就是「已烘焙的真实朝向」
        # （旧 Core 加载时先反旋再正旋，读它等于恒等，所以这么存是安全的）。
        self._baked_angle = float(record.get("rotate", 0.0) or 0.0)

    def page_angle(self) -> float:
        """当前朝向 = 已烘焙角度 + 还没烘焙的 Qt 旋转。

        顶点类改角度后要烘焙才能存盘（见 ``bake_rotation``），烘焙会把 Qt 旋转
        归零；只读 ``rotation()`` 的话属性面板的「旋转」框会立刻归 0，再输一次
        绝对角就变成「在已转过的姿态上再转一次」。
        """
        if self._geo_dirty:
            return norm_deg(self._baked_angle + float(self.rotation()))
        return float(self._page.get("rotate", 0.0) or 0.0)

    def _sync_baked_angle(self) -> None:
        """把 ``_baked_angle`` 落到记录（顶点类的 rotate 字段就是它）。"""
        self._page["rotate"] = float(self._baked_angle)

    def _account_bake(self, dangle: float = 0.0) -> None:
        """重建前记账：待烘焙的 Qt 旋转（还可能叠加一段刚体增量）要进顶点。

        ``page_angle() = _baked_angle + rotation()``，而重建会把 Qt 旋转清零并把
        它折进顶点，所以朝向要按「旧烘焙角 + 待烘焙角 + 本次刚体增量」重新记。
        """
        self._baked_angle = norm_deg(self._baked_angle + float(self.rotation())
                                     + float(dangle))

    def to_page_record(self) -> dict:
        if self._geo_dirty:
            self.bake_rotation()
        out = super().to_page_record()
        # 基类按 Qt rotation 写 rotate（烘焙后恒为 0），顶点类要写真实朝向。
        # 值相等就别动：未编辑的图元必须原样回写（连 0 和 0.0 都不改）。
        if abs(float(out.get("rotate", 0.0) or 0.0)
               - float(self._baked_angle)) > 1e-12:
            out["rotate"] = float(self._baked_angle)
        return out

    def page_size(self) -> tuple[float, float]:
        """包围盒尺寸（按实时顶点量，且先抵消自身旋转）。

        矩形类的宽高是「自身坐标系」里的尺寸、与角度无关；顶点类要保持同一口径，
        所以把实时顶点绕中心反转 ``-angle`` 再取 AABB——旋转 30° 的多边形照样
        报 300×200，而不是旋转后的 620×473。
        """
        pts = self._live_page_points()
        if not pts:
            return super().page_size()
        cx, cy = self.page_center()
        angle = self.page_angle()
        if abs(angle) > 1e-9:
            pts = [rotate_xy(x, y, cx, cy, -angle) for x, y in pts]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return max(xs) - min(xs), max(ys) - min(ys)

    def set_page_size(self, w: float, h: float) -> None:
        """按比例缩放顶点，把包围盒调成 ``w × h``（顶点类没有几何矩形可改）。

        在**自身坐标系**里缩（先把顶点反转到 -angle，缩完再转回去），否则旋转过的
        图形会被沿着屏幕横竖方向拉斜。缩放基准取**可视中心**而不是包围盒中心：
        改完宽高的图元中心 / 支点都还在原地，否则顶点类转一次再改宽高，旋转中心
        会跟着包围盒跳。某个方向当前长度为 0（水平线 / 垂直线）时该方向保持
        不动：0 乘任何系数还是 0，真想把它拉出来得挪端点，那是画布上的编辑。
        属性面板据此把该输入框置灰，不让人改了没反应。
        """
        if w <= 0 and h <= 0:
            return
        pts = self._live_page_points()
        if len(pts) < 2:
            return
        cx, cy = self.page_center()
        ox, oy = self.page_origin()
        angle = self.page_angle()
        rotated = abs(angle) > 1e-9
        un = ([rotate_xy(x, y, cx, cy, -angle) for x, y in pts]
              if rotated else list(pts))
        xs = [p[0] for p in un]
        ys = [p[1] for p in un]
        cur_w = max(xs) - min(xs)
        cur_h = max(ys) - min(ys)
        fx = (float(w) / cur_w) if cur_w > 1e-6 and w > 0 else 1.0
        fy = (float(h) / cur_h) if cur_h > 1e-6 and h > 0 else 1.0
        if abs(fx - 1.0) < 1e-12 and abs(fy - 1.0) < 1e-12:
            return
        # 支点是刚体上的点：按同一组比例在自身坐标系里缩，默认支点时它等于中心
        uox, uoy = (rotate_xy(ox, oy, cx, cy, -angle) if rotated else (ox, oy))
        scaled = []
        for x, y in un:
            nx, ny = cx + (x - cx) * fx, cy + (y - cy) * fy
            if rotated:
                nx, ny = rotate_xy(nx, ny, cx, cy, angle)
            scaled.append(QPointF(nx, ny))
        nox, noy = cx + (uox - cx) * fx, cy + (uoy - cy) * fy
        if rotated:
            nox, noy = rotate_xy(nox, noy, cx, cy, angle)
        # 缩放要把「还没烘焙的 Qt 旋转」一并折进顶点（set_page_vertices 会
        # setRotation(0)），所以朝向按总角度记账，别只留旧的 _baked_angle
        self._baked_angle = norm_deg(float(angle))
        self._apply_scaled_points(scaled, center=(cx, cy), pivot=(nox, noy))

    def resize_by(self, factor: float) -> None:
        """``+`` / ``-`` 快捷键：顶点类按比例缩放顶点。

        基类只放大 ``_local_rect``，而顶点类的 ``paint`` 画的是 ``_points_local``，
        照基类走会「框变了、形状不变」。
        """
        if factor <= 0:
            return
        w, h = self.page_size()
        self.set_page_size(w * factor, h * factor)

    def apply_scale_about(self, anchor, sx: float, sy: float) -> None:
        """组尺寸变化时，按同一仿射变换搬走顶点类的全部顶点 / 端点。

        顶点类没有「宽高矩形」可改，几何全在 ``vertices`` / ``head_pos`` 里；
        中心与支点必须一起按 ``F(p)`` 变换后显式传下去，否则重建会按新包围盒
        重找中心（三角形转过之后旋转中心会跳）。
        """
        ax, ay = float(anchor[0]), float(anchor[1])

        def f(x, y):
            return ax + (float(x) - ax) * sx, ay + (float(y) - ay) * sy

        cx, cy = self.page_center()
        ox, oy = self.page_origin()
        pts = [QPointF(*f(x, y)) for x, y in self._live_page_points()]
        if len(pts) < 2:
            return
        # 顶点已按 F() 逐点反射，形状本身是对的；但 rotate 字段记的是「朝向」，
        # 反射后必须同步取反，否则属性面板角度与存盘 rotate 还停在翻转前。
        # set_page_vertices 会清 Qt 旋转并把 _baked_angle 写回记录。
        self._baked_angle = mirrored_angle(self.page_angle(), sx, sy)
        prev = self._suppress_propagate
        self._suppress_propagate = True
        try:
            self._apply_scaled_points(pts, center=f(cx, cy), pivot=f(ox, oy))
        finally:
            self._suppress_propagate = prev

    def _apply_scaled_points(self, points: list[QPointF], center=None,
                             pivot=None) -> None:
        """把缩放后的 page 顶点写回几何（子类按各自存储格式覆写）。"""
        self.set_page_vertices(points, center=center, pivot=pivot)

    def mirror_geometry(self, axis: str) -> bool:
        """顶点类的几何镜像由场景层 ``flip_selected`` 统一以负缩放完成。

        场景层对整批图元（含各自子树）做一次绕共同中心的仿射反射
        ``F(p)=C+(p-C)·(sx,sy)``，已经按各类的存储格式翻好顶点 / 端点 /
        贝塞尔控制点。这里返回 False 表示「没有 flip 字段要切」，避免重复翻
        转；顶点类也不存 flip_h / flip_v——形状镜像全在顶点表里。
        """
        return False

    def _local_points(self) -> list[QPointF]:
        """局部顶点（场景坐标，相对可视中心）。路径类按 ``_path_local`` 覆写。"""
        return list(self._points_local)

    def _live_page_points(self) -> list[tuple[float, float]]:
        """把局部顶点反读成 page 场景坐标（顶点类的顶点已是绝对坐标）。"""
        out: list[tuple[float, float]] = []
        for pt in self._local_points():
            s = self.mapToScene(pt)
            out.append((s.x(), s.y()))
        return out

    def _bake_live_geometry(self, center=None, pivot=None) -> None:
        """把当前实时几何写回记录（顶点类默认走多边形顶点）。"""
        pts = self._live_page_points()
        if len(pts) >= self._MIN_VERTICES:
            self.set_page_vertices([QPointF(x, y) for x, y in pts],
                                   center=center, pivot=pivot)

    def bake_rotation(self) -> None:
        """把 Qt 旋转折进顶点。

        顶点类的 ``vertices`` / ``head_pos`` 是「已烘焙 rotate 的场景绝对坐标」，
        加载时不再按 ``rotate`` 二次旋转（与旧 Core 一致）。因此自行旋转（[ / ]
        或改角度）之后必须先烘焙，否则存盘丢旋转：记录里 ``rotate`` 变了而顶点
        没动，重新打开会弹回原位。

        烘焙是**纯记账**：顶点一个都不动，只把「Qt 变换」换成「绝对顶点 +
        rotate=0」。所以中心 / 支点必须原样带过去（``live_page_pose`` 里已经是
        绕支点转过之后的刚体位置），绝不能让重建按新包围盒重新找中心——那样
        三角形转 30° 之后旋转中心会往下跳一大截（包围盒中心本来就跟着形状转）。
        """
        qt = float(self.rotation())
        if abs(qt) < 1e-9:
            return
        cx, cy, _angle, ox, oy = self.live_page_pose()
        prev = self._suppress_propagate
        self._suppress_propagate = True
        try:
            self._bake_live_geometry(center=(cx, cy), pivot=(ox, oy))
        finally:
            self._suppress_propagate = prev
        # 这一段旋转从「Qt 变换」转成了「顶点坐标」，朝向累计到 _baked_angle
        self._baked_angle = norm_deg(self._baked_angle + qt)
        self._sync_baked_angle()

    def apply_rigid_pose(self, px: float, py: float, dangle: float,
                         dx: float, dy: float) -> None:
        """父级刚体运动直接烘焙进顶点（顶点类不用 Qt 旋转，见 ``_setup_vertices``）。"""
        pts = self._live_page_points()
        if len(pts) < self._MIN_VERTICES:
            return
        cx, cy = self.page_center()
        ox, oy = self.page_origin()
        moved = []
        for x, y in pts:
            nx, ny = rotate_xy(x, y, px, py, dangle)
            moved.append(QPointF(nx + dx, ny + dy))
        ncx, ncy = rotate_xy(cx, cy, px, py, dangle)
        nox, noy = rotate_xy(ox, oy, px, py, dangle)
        self._account_bake(dangle)
        self.set_page_vertices(moved, center=(ncx + dx, ncy + dy),
                               pivot=(nox + dx, noy + dy))

    def set_page_vertices(self, vertices: list[QPointF], center=None,
                          pivot=None) -> None:
        """由落点重建多边形/三角顶点（page 场景坐标，angle=0 烘焙进顶点）。

        ``center`` / ``pivot`` 传了就按传入值落（旋转、父级刚体运动、缩放都要把
        中心与支点一起按同一变换搬走，否则默认支点会被「新包围盒中心」顶掉）；
        都不传就是「新形状」口径——中心落在顶点包围盒中心、默认支点跟过去
        （绘制落子、重建顶点走这条）。
        """
        if len(vertices) < self._MIN_VERTICES:
            return
        self.prepareGeometryChange()
        old_center = self.page_center()
        rec = [{"x": round(p.x(), 3), "y": round(p.y(), 3)} for p in vertices]
        self._page["vertices"] = rec
        if pivot is None:
            # 新形状：顶点就是全部几何，朝向以落点为准
            self._baked_angle = 0.0
        xs = [p.x() for p in vertices]
        ys = [p.y() for p in vertices]
        if "width" in self._page:
            self._page["width"] = round(max(xs) - min(xs), 3)
            self._page["height"] = round(max(ys) - min(ys), 3)
        if center is None:
            cx = (min(xs) + max(xs)) / 2.0
            cy = (min(ys) + max(ys)) / 2.0
        else:
            cx, cy = float(center[0]), float(center[1])
        self._write_center(cx, cy)
        # 重建期间别让 on_item_moved 把这次 setPos 当成「外部拖动」去平移支点
        # （它拿的是旧中心差分，会把默认支点推到包围盒角落）
        self._suppress_geo = True
        try:
            self._setup_vertices(rec, 0.0, center=(cx, cy))
        finally:
            self._suppress_geo = False
        if pivot is None:
            # 顶点决定中心：默认支点要跟着走，否则新建的多边形支点还停在 (0,0) /
            # 第一个落点，面板读数错、旋转绕到画布外
            self._rebase_pivot(old_center, (cx, cy))
        else:
            self._write_origin(float(pivot[0]), float(pivot[1]))
        self._sync_baked_angle()
        self._dirty = True
        self._geo_dirty = True
        self.update()

    def _setup_vertices(self, vertices, angle: float, center=None) -> None:
        # JSON 的 vertices 是「已烘焙 rotate 的场景绝对顶点」：Core 的
        # _apply_scene_vertices 把 angle 折进 _vertices_local，
        # get_scene_vertices() 又还原成原值。这里绝不能再旋转一次，
        # 否则 rotate != 0 的 polygon（page_1 的 1660/1662）bbox 会对不上。
        pts = [(float(v["x"]), float(v["y"])) for v in vertices]
        if not pts:
            self._setup_rect(*self._page_center, *self._page_size, angle)
            return
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        if center is None:
            # 加载记录（各顶点类 __init__）必须认记录里的 center_pos。顶点是把
            # 旋转烘焙进去的，而「绕自定义支点转出来的刚体中心」在转完后并不
            # 等于新顶点的包围盒中心（不规则折线差得尤其多）。若在这里按 bbox
            # 重找中心，复制 / 存盘重载后中心就会跳到 bbox 上，而 origin_pos
            # 仍是刚体口径 —— 画布上的蓝色支点环相对图形整体偏一大截。
            # set_page_vertices 的「新形状」路径总会显式传 center，不受影响。
            rec_center = self._page.get("center_pos")
            if isinstance(rec_center, dict) and "x" in rec_center and "y" in rec_center:
                cx = float(rec_center["x"])
                cy = float(rec_center["y"])
            else:
                cx = (min(xs) + max(xs)) / 2.0
                cy = (min(ys) + max(ys)) / 2.0
        else:
            cx, cy = float(center[0]), float(center[1])
        scene_rect = QRectF(QPointF(min(xs), min(ys)), QPointF(max(xs), max(ys)))
        center_v = QPointF(cx, cy)
        self._suppress_geo = True
        try:
            self.setPos(center_v)
            self.setRotation(0.0)
            self.setTransformOriginPoint(QPointF(0.0, 0.0))
        finally:
            self._suppress_geo = False
        self._points_local = [QPointF(x, y) - center_v for x, y in pts]
        self._local_rect = QRectF(scene_rect).translated(-center_v.x(),
                                                         -center_v.y())
        self._w_scene = self._local_rect.width()
        self._h_scene = self._local_rect.height()

    # ------------------------------------------------------------------
    # 捕捉点：用真实顶点，而不是包围盒四角
    # ------------------------------------------------------------------
    def _snap_vertices_local(self) -> list[QPointF]:
        """局部坐标下的可视顶点（子类可覆盖，如 path 走 ``_local_points()``）。"""
        return list(getattr(self, "_points_local", []) or [])

    def snap_closed(self) -> bool:
        """形状是否闭合（闭合的再补一条「末点 → 首点」边的中点）。"""
        return False

    def snap_points(self) -> tuple[list[QPointF], list[QPointF]]:
        """端点取**真实顶点**，中点取各边中点 + 图元中心。

        基类按 ``_local_rect`` 取包围盒四角：线一旦斜放、三角形 / 多边形不是
        轴对齐矩形，包围盒角点根本不在图形上（斜线的包围盒角能离可见端点几十个
        单位），鼠标凑到看得见的端点旁边反而没有捕捉点。旧 Core 对线也是取
        ``get_scene_head_pos() / get_scene_end_pos()``，这里与它对齐。
        """
        pts = self._snap_vertices_local()
        if len(pts) < 2:
            return super().snap_points()
        tf = self.sceneTransform()
        ends = [tf.map(p) for p in pts]
        mids = [tf.map(QPointF(0.0, 0.0))]
        for a, b in zip(ends, ends[1:]):
            mids.append(QPointF((a.x() + b.x()) / 2.0, (a.y() + b.y()) / 2.0))
        if self.snap_closed() and len(ends) > 2:
            a, b = ends[-1], ends[0]
            mids.append(QPointF((a.x() + b.x()) / 2.0, (a.y() + b.y()) / 2.0))
        return ends, mids


class LineItem(_PointBasedItem):
    TYPE = "line"
    DRAW_KIND = "line"

    def __init__(self, record) -> None:
        super().__init__(record)
        hx, hy = _page_xy(record, "head_pos")
        ex, ey = _page_xy(record, "end_pos")
        angle = float(record.get("rotate", 0.0) or 0.0)
        cx, cy = (hx + ex) / 2.0, (hy + ey) / 2.0
        self._page_center = (cx, cy)
        self._page_size = (abs(ex - hx), abs(ey - hy))
        self._setup_line(hx, hy, ex, ey, cx, cy, angle)

    def _setup_line(self, hx, hy, ex, ey, cx, cy, angle) -> None:
        # 零厚度轴要留一条「命中带」才能点选 / 框选。旧 Core 想加厚到 60，
        # 但 setWidth(60) + setLeft(-30) 的顺序错了：QRectF.setLeft 只挪左
        # 边、保持右边不动，结果宽度变 90、中心还往一侧偏 15。这里改成
        # 两侧对称外扩，中心仍钉在线上（拖角手柄 / 选中框才不会歪）。
        left, right = min(hx, ex), max(hx, ex)
        top, bottom = min(hy, ey), max(hy, ey)
        rect = QRectF(QPointF(left, top), QPointF(right, bottom))
        if abs(rect.width()) < LINE_THIN_AXIS and abs(rect.height()) > LINE_THIN_AXIS:
            rect.adjust(-LINE_HIT_HALF, 0.0, LINE_HIT_HALF, 0.0)
        elif abs(rect.height()) < LINE_THIN_AXIS and abs(rect.width()) > LINE_THIN_AXIS:
            rect.adjust(0.0, -LINE_HIT_HALF, 0.0, LINE_HIT_HALF)
        center = QPointF(cx, cy)
        self._suppress_geo = True
        try:
            self.setPos(center)
            self.setRotation(0.0)
            self.setTransformOriginPoint(QPointF(0.0, 0.0))
        finally:
            self._suppress_geo = False
        self._points_local = [QPointF(hx, hy) - center, QPointF(ex, ey) - center]
        self._local_rect = QRectF(rect).translated(-center.x(), -center.y())
        self._w_scene = self._local_rect.width()
        self._h_scene = self._local_rect.height()

    def set_page_size(self, w: float, h: float) -> None:
        """直线专用 W/H：某一轴为 0 即水平 / 竖直线，两轴不能同时为 0。

        基类按「当前尺寸 × 比例」缩放顶点，遇到 0 轴没有比例基准（0 乘任何
        数还是 0），也无法从 0 重新拉开。这里对「目标或当前含 0」的情况直接
        重写两个端点：先在自身坐标系（反转 -angle）里以线段中心为基点把两端
        对称张开 ±w/2 / ±h/2，再转回 page 绝对坐标。端点原有的左右 / 上下
        次序保留，改完不会把线段翻向；中心与支点都不动，旋转烘焙进端点后
        ``set_page_head_end`` 默认路径会把 ``rotate`` 归零，两者正好一致。

        两轴都非 0 仍走基类，保留「自身坐标系缩放 + 支点 / 旋转记账」语义。
        """
        if w <= 0 and h <= 0:
            return
        cur_w, cur_h = self.page_size()
        if w > 0 and h > 0 and cur_w > 1e-6 and cur_h > 1e-6:
            return super().set_page_size(w, h)
        pts = self._live_page_points()
        if len(pts) < 2:
            return
        angle = self.page_angle()
        cx, cy = self.page_center()
        a = rotate_xy(pts[0][0], pts[0][1], cx, cy, -angle)
        b = rotate_xy(pts[1][0], pts[1][1], cx, cy, -angle)
        sx = 1.0 if b[0] >= a[0] else -1.0
        sy = 1.0 if b[1] >= a[1] else -1.0
        hw, hh = max(float(w), 0.0) / 2.0, max(float(h), 0.0) / 2.0
        head = rotate_xy(cx - sx * hw, cy - sy * hh, cx, cy, angle)
        end = rotate_xy(cx + sx * hw, cy + sy * hh, cx, cy, angle)
        # 不传 pivot：中心没变，_rebase_pivot 会把自定义支点原样留下。
        self.set_page_head_end(QPointF(*head), QPointF(*end))

    def draw_step(self, points: list[QPointF], preview: QPointF | None) -> bool:
        """第一点=起点，第二点（或光标）=终点。"""
        if not points:
            return False
        head = points[0]
        end = points[1] if len(points) >= 2 else preview
        if end is None:
            return False
        self.set_page_head_end(head, end)
        return len(points) >= 2

    def apply_rigid_pose(self, px: float, py: float, dangle: float,
                         dx: float, dy: float) -> None:
        pts = self._live_page_points()
        if len(pts) < 2:
            return
        ox, oy = self.page_origin()
        ends = []
        for x, y in pts:
            nx, ny = rotate_xy(x, y, px, py, dangle)
            ends.append(QPointF(nx + dx, ny + dy))
        nox, noy = rotate_xy(ox, oy, px, py, dangle)
        self._account_bake(dangle)
        self.set_page_head_end(ends[0], ends[1],
                               pivot=(nox + dx, noy + dy))

    def _apply_scaled_points(self, points: list[QPointF], center=None,
                             pivot=None) -> None:
        """线只有两个端点，缩放直接改写 ``head_pos`` / ``end_pos``。"""
        if len(points) >= 2:
            self.set_page_head_end(points[0], points[1], pivot=pivot)

    def _bake_live_geometry(self, center=None, pivot=None) -> None:
        """线只有两个端点，烘焙走 ``head_pos`` / ``end_pos``（不用顶点表）。"""
        pts = self._live_page_points()
        if len(pts) >= 2:
            self.set_page_head_end(QPointF(*pts[0]), QPointF(*pts[1]),
                                   pivot=pivot)

    def set_page_head_end(self, head: QPointF, end: QPointF,
                          pivot=None) -> None:
        hx, hy = head.x(), head.y()
        ex, ey = end.x(), end.y()
        old_center = self.page_center()
        cx, cy = (hx + ex) / 2.0, (hy + ey) / 2.0
        self._page["head_pos"] = {"x": round(hx, 3), "y": round(hy, 3)}
        self._page["end_pos"] = {"x": round(ex, 3), "y": round(ey, 3)}
        if pivot is None:
            # 端点是这条线的唯一几何：默认支点跟到新中心，自定义支点整体平移
            # （以前这里无条件写 origin_pos = center，画布上右键设的支点会被拖端点冲掉）
            self._baked_angle = 0.0
            self._rebase_pivot(old_center, (cx, cy))
        else:
            self._write_origin(float(pivot[0]), float(pivot[1]))
        self._write_center(cx, cy)
        self._sync_baked_angle()
        self._page["length"] = math.hypot(ex - hx, ey - hy)
        self._page_size = (abs(ex - hx), abs(ey - hy))
        center = QPointF(cx, cy)
        self._suppress_geo = True
        try:
            self.setPos(center)
        finally:
            self._suppress_geo = False
        self.prepareGeometryChange()
        self._setup_line(hx, hy, ex, ey, cx, cy, 0.0)
        self._dirty = True
        self._geo_dirty = True
        self.update()

    def paint(self, painter: QPainter, option, widget=None) -> None:
        if len(self._points_local) < 2:
            return
        painter.save()
        painter.setPen(self._style.pen(self.stroke_color()))
        painter.drawLine(self._points_local[0], self._points_local[1])
        painter.restore()
        _selection_overlay(painter, self)


class TriangleItem(_PointBasedItem):
    TYPE = "triangle"

    def __init__(self, record) -> None:
        super().__init__(record)
        vertices = record.get("vertices") or []
        if len(vertices) < 3:
            cx, cy = self._page_center
            w, h = self._page_size
            vertices = [
                {"x": cx, "y": cy - h / 2},
                {"x": cx - w / 2, "y": cy + h / 2},
                {"x": cx + w / 2, "y": cy + h / 2},
            ]
        self._setup_vertices(vertices, self._page_angle)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        self._draw_polygon(painter)

    def snap_closed(self) -> bool:
        """三角形 / 多边形都是闭合图形：补首尾边中点。"""
        return True

    def _draw_polygon(self, painter: QPainter) -> None:
        if len(self._points_local) < 2:
            return
        path = QPainterPath(self._points_local[0])
        for pt in self._points_local[1:]:
            path.lineTo(pt)
        path.closeSubpath()
        painter.save()
        painter.setBrush(self._style.brush())
        painter.setPen(self._style.pen(self.stroke_color()))
        painter.drawPath(path)
        painter.restore()
        _selection_overlay(painter, self)


class PolygonItem(TriangleItem):
    TYPE = "polygon"

    def __init__(self, record) -> None:
        # 不套 TriangleItem 的「顶点不足就造默认三角形」：多边形按记录原样建
        _PointBasedItem.__init__(self, record)
        self._setup_vertices(record.get("vertices") or [], self._page_angle)


class PolylineItem(_PointBasedItem):
    """开放折线：任意多个落点首尾相连，**不闭合、不填充**。

    与 ``polygon`` / ``path`` 的唯一区别就是「闭合」这一条：多边形在画布上
    右键**闭合**（首尾补一条边并填充面域），折线右键只是**停止落点**，末点与
    首点之间不会补边，也不画填充。几何 / 序列化 / 平移 / 旋转 / 缩放 / 复制 /
    模板 / 撤销全部复用 ``_PointBasedItem`` 的顶点口径：``vertices`` 就是场景
    绝对坐标（已烘焙 rotate），存盘与旧版多边形同构。

    顶点下限是 2（``_MIN_VERTICES``）：只有一个折点的折线就是两段折线段，
    属于合法图形；闭合面域才需要 3 点围出面积。
    """

    TYPE = "polyline"
    DRAW_KIND = "poly"

    _MIN_VERTICES = 2

    def __init__(self, record) -> None:
        _PointBasedItem.__init__(self, record)
        self._setup_vertices(record.get("vertices") or [], self._page_angle)

    # ------------------------------------------------------------------
    # 几何
    # ------------------------------------------------------------------
    def _polyline_local_path(self) -> QPainterPath:
        """局部坐标下的开放折线（不 closeSubpath）。"""
        pts = self._points_local
        path = QPainterPath()
        if len(pts) < 2:
            return path
        path.moveTo(pts[0])
        for pt in pts[1:]:
            path.lineTo(pt)
        return path

    def shape(self) -> QPainterPath:
        """命中区 = 折线本体按线宽描边后的带子。

        Qt 默认拿 ``boundingRect`` 当命中区：水平 / 竖直折线的包围盒有一条边
        长度为 0，鼠标明明点在线条上也判不中（与 ``line`` 的零厚度问题同源）。
        这里用 ``QPainterPathStroker`` 把折线描成一条有厚度的带，最细也留
        ``LINE_HIT_HALF`` 的容差，包围盒本身保持真实几何、不虚胖。
        """
        path = self._polyline_local_path()
        if path.isEmpty():
            return super().shape()
        width = max(float(self._style.stroke_width), 1.0) + 2.0 * LINE_HIT_HALF
        stroker = QPainterPathStroker()
        stroker.setWidth(width)
        stroker.setCapStyle(Qt.RoundCap)
        stroker.setJoinStyle(Qt.RoundJoin)
        return stroker.createStroke(path).united(path)

    def draw_step(self, points: list[QPointF], preview: QPointF | None) -> bool:
        """多击落子：已落点连成折线，最后再接一段到光标做预览。

        永远返回 ``False`` —— 折线不做「落够 N 点自动完成」，结束只认右键
        （``GraphicsScene.finish_polygon``）。落点不足 2 个时无法构成线段。
        """
        pts = [QPointF(p) for p in points]
        if preview is not None:
            pts.append(QPointF(preview))
        if len(pts) < 2:
            return False
        self.set_page_vertices(pts)
        return False

    def snap_closed(self) -> bool:
        """开放折线没有「末点 → 首点」那条边，不补闭合边中点。"""
        return False

    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------
    def paint(self, painter: QPainter, option, widget=None) -> None:
        if len(self._points_local) < 2:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(self._style.pen(self.stroke_color()))
        painter.setBrush(Qt.NoBrush)      # 开放折线不填充面域
        painter.drawPath(self._polyline_local_path())
        painter.restore()
        scene = self.scene()
        if ((scene is None or not getattr(scene, "is_run_mode", False))
                and (self.isSelected() or self._drawing)):
            self._draw_vertex_handles(painter)
        _selection_overlay(painter, self)

    def _draw_vertex_handles(self, painter: QPainter) -> None:
        """选中 / 绘制时标出每个折点，方便看清「折」在哪。"""
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(QPen(QColor(22, 119, 255), 1.2))
        painter.setBrush(QBrush(QColor(255, 255, 255)))
        for point in self._points_local:
            painter.drawEllipse(point, 2.6, 2.6)
        painter.restore()


class PathItem(_PointBasedItem):
    TYPE = "path"

    def __init__(self, record) -> None:
        # 老页面只有 vertices；布尔结果另有 path_segments 精确曲线表示。
        self._segment_mode = bool(record.get(PATH_SEGMENTS_KEY))
        super().__init__(record)
        if self._segment_mode:
            self._build_segments(record.get(PATH_SEGMENTS_KEY) or [])
        else:
            self._build_path(record.get("vertices") or [])

    def _build_path(self, vertices, center=None) -> None:
        """按旧版折线顶点记录（含 ``move`` 标记）重建 path。"""
        pts = [(float(v["x"]), float(v["y"])) for v in vertices]
        if not pts:
            return
        if center is None:
            cx = (min(p[0] for p in pts) + max(p[0] for p in pts)) / 2.0
            cy = (min(p[1] for p in pts) + max(p[1] for p in pts)) / 2.0
        else:
            cx, cy = float(center[0]), float(center[1])
        scene_rect = QRectF(
            QPointF(min(p[0] for p in pts), min(p[1] for p in pts)),
            QPointF(max(p[0] for p in pts), max(p[1] for p in pts)),
        )
        center_v = QPointF(cx, cy)
        self._suppress_geo = True
        try:
            self.setPos(center_v)
            self.setRotation(0.0)
            self.setTransformOriginPoint(QPointF(0.0, 0.0))
        finally:
            self._suppress_geo = False
        self._local_rect = QRectF(scene_rect).translated(-center_v.x(),
                                                         -center_v.y())
        self._w_scene = self._local_rect.width()
        self._h_scene = self._local_rect.height()
        path = QPainterPath()
        for v, (x, y) in zip(vertices, pts):
            pt = QPointF(x, y) - center_v
            if v.get("move"):
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        path.closeSubpath()
        self._path_local = path

    def _build_segments(self, segments, center=None) -> None:
        """按精确 move/line/curve 段重建；控制点就是场景绝对坐标。"""
        if not segments:
            return
        if center is None:
            if "center_pos" in self._page:
                # 非对称路径旋转后，逻辑中心通常不再是旋转几何的 AABB 中心；
                # 加载必须尊重持久化位姿，不能仅读取一次就把它改掉。
                cx, cy = _page_xy(self._page, "center_pos")
            else:
                page_path = segments_to_path(
                    segments,
                    fill_rule=fill_rule_value(self._page.get(PATH_FILL_RULE_KEY)))
                bounds = page_path.boundingRect()
                cx, cy = bounds.center().x(), bounds.center().y()
        else:
            cx, cy = float(center[0]), float(center[1])
        center_v = QPointF(cx, cy)
        path = segments_to_path(
            segments,
            point_map=lambda pt: QPointF(pt.x(), pt.y()) - center_v,
            fill_rule=fill_rule_value(self._page.get(PATH_FILL_RULE_KEY)),
        )
        self._suppress_geo = True
        try:
            self.setPos(center_v)
            self.setRotation(0.0)
            self.setTransformOriginPoint(QPointF(0.0, 0.0))
        finally:
            self._suppress_geo = False
        # 不能用控制点的 AABB：贝塞尔实际极值可能严格小于控制点包围盒。
        self._local_rect = path.boundingRect()
        self._w_scene = self._local_rect.width()
        self._h_scene = self._local_rect.height()
        self._path_local = path

    def _local_points(self) -> list[QPointF]:
        """可视端点；曲线控制点不当顶点吸附，曲线末端仍保留。"""
        path = self._path_local
        if path is None:
            return []
        if self._segment_mode:
            out: list[QPointF] = []
            index = 0
            while index < path.elementCount():
                element = path.elementAt(index)
                if element.isCurveTo() and index + 2 < path.elementCount():
                    end = path.elementAt(index + 2)
                    out.append(QPointF(end.x, end.y))
                    index += 3
                else:
                    out.append(QPointF(element.x, element.y))
                    index += 1
            return out
        recs = self._page.get("vertices") or []
        n = min(len(recs), path.elementCount()) if recs else path.elementCount()
        return [QPointF(path.elementAt(i).x, path.elementAt(i).y) for i in range(n)]

    def _snap_vertices_local(self) -> list[QPointF]:
        return self._local_points()

    def snap_closed(self) -> bool:
        # 布尔结果是闭合面域；旧手绘路径保持既有吸附点集合不变。
        return self._segment_mode

    def _live_page_path(self) -> QPainterPath:
        """当前实时路径（含 Qt 旋转 / 拖动），已是 page 绝对坐标。"""
        if self._path_local is None:
            return QPainterPath()
        return QPainterPath(self.sceneTransform().map(self._path_local))

    def to_page_record(self) -> dict:
        if self._segment_mode and self._path_local is not None:
            # 与普通顶点不同，曲线还有控制点；即使只平移、Qt rotation == 0，
            # 也必须把整份实时几何写回，不能只更新 center_pos。
            cx, cy, _qt, ox, oy = self.live_page_pose()
            self._baked_angle = norm_deg(self._baked_angle + float(self.rotation()))
            previous = self._suppress_propagate
            self._suppress_propagate = True
            try:
                self._replace_path(self._live_page_path(), center=(cx, cy),
                                   pivot=(ox, oy))
            finally:
                self._suppress_propagate = previous
        return super().to_page_record()

    def page_size(self) -> tuple[float, float]:
        if self._segment_mode and self._path_local is not None:
            # 旋转可已烘焙进绝对路径，局部 AABB 因而可能是旋转后的外框；
            # 与其它顶点类一致，先反转到自身坐标系再量宽高。
            cx, cy = self.page_center()
            angle = self.page_angle()
            path = self._live_page_path()
            if abs(angle) > 1e-9:
                path = map_path(
                    path,
                    lambda pt: QPointF(*rotate_xy(pt.x(), pt.y(), cx, cy, -angle)))
            bounds = path.boundingRect()
            return bounds.width(), bounds.height()
        return super().page_size()

    def _records_from_points(self, points: list[QPointF]) -> list[dict]:
        """按旧记录的 ``move`` 分段标记重排顶点表。"""
        recs = self._page.get("vertices") or []
        if len(recs) != len(points):
            recs = [{} for _ in points]
        out: list[dict] = []
        for rec, pt in zip(recs, points):
            item = {"x": round(pt.x(), 3), "y": round(pt.y(), 3)}
            if rec.get("move"):
                item["move"] = True
            out.append(item)
        if out and not any(v.get("move") for v in out):
            out[0]["move"] = True
        return out

    def _replace_path(self, page_path: QPainterPath, center=None,
                      pivot=None) -> None:
        """精确路径统一写回：曲线段 + 旧版折线兜底 + 中心 / 支点。"""
        if page_path.isEmpty():
            return
        self.prepareGeometryChange()
        old_center = self.page_center()
        self._segment_mode = True
        self._page[PATH_SEGMENTS_KEY] = path_to_segments(page_path)
        self._page[PATH_FILL_RULE_KEY] = (
            "winding" if page_path.fillRule() == Qt.WindingFill else "odd_even")
        self._page["vertices"] = path_to_vertices(page_path)
        if pivot is None:
            self._baked_angle = 0.0
        bounds = page_path.boundingRect()
        if "width" in self._page:
            self._page["width"] = round(bounds.width(), 3)
            self._page["height"] = round(bounds.height(), 3)
        if center is None:
            cx, cy = bounds.center().x(), bounds.center().y()
        else:
            cx, cy = float(center[0]), float(center[1])
        self._write_center(cx, cy)
        self._suppress_geo = True
        try:
            self._build_segments(self._page[PATH_SEGMENTS_KEY], center=(cx, cy))
        finally:
            self._suppress_geo = False
        if pivot is None:
            self._rebase_pivot(old_center, (cx, cy))
        else:
            self._write_origin(float(pivot[0]), float(pivot[1]))
        self._sync_baked_angle()
        self._dirty = True
        self._geo_dirty = True
        self.update()

    def _replace_points(self, points: list[QPointF], center=None,
                        pivot=None) -> None:
        """手绘 / 顶点编辑是显式折线化：移除精确段，保留旧版路径语义。"""
        if len(points) < 3:
            return
        self._segment_mode = False
        self._page.pop(PATH_SEGMENTS_KEY, None)
        self._page.pop(PATH_FILL_RULE_KEY, None)
        self.prepareGeometryChange()
        old_center = self.page_center()
        rec = self._records_from_points(points)
        self._page["vertices"] = rec
        if pivot is None:
            self._baked_angle = 0.0
        xs = [p.x() for p in points]
        ys = [p.y() for p in points]
        if "width" in self._page:
            self._page["width"] = round(max(xs) - min(xs), 3)
            self._page["height"] = round(max(ys) - min(ys), 3)
        if center is None:
            cx = (min(xs) + max(xs)) / 2.0
            cy = (min(ys) + max(ys)) / 2.0
        else:
            cx, cy = float(center[0]), float(center[1])
        self._write_center(cx, cy)
        self._suppress_geo = True
        try:
            self._build_path(rec, center=(cx, cy))
        finally:
            self._suppress_geo = False
        if pivot is None:
            self._rebase_pivot(old_center, (cx, cy))
        else:
            self._write_origin(float(pivot[0]), float(pivot[1]))
        self._sync_baked_angle()
        self._dirty = True
        self._geo_dirty = True
        self.update()

    def set_page_size(self, w: float, h: float) -> None:
        if not self._segment_mode:
            return super().set_page_size(w, h)
        if w <= 0 and h <= 0:
            return
        current = self._live_page_path()
        if current.isEmpty():
            return
        cx, cy = self.page_center()
        ox, oy = self.page_origin()
        angle = self.page_angle()
        local = current.boundingRect()
        if angle:
            local_path = map_path(
                current,
                lambda pt: QPointF(*rotate_xy(pt.x(), pt.y(), cx, cy, -angle)))
            local = local_path.boundingRect()
        else:
            local_path = current
        cur_w, cur_h = local.width(), local.height()
        fx = float(w) / cur_w if cur_w > 1e-6 and w > 0 else 1.0
        fy = float(h) / cur_h if cur_h > 1e-6 and h > 0 else 1.0
        if abs(fx - 1.0) < 1e-12 and abs(fy - 1.0) < 1e-12:
            return

        def scale(point: QPointF) -> QPointF:
            x = cx + (point.x() - cx) * fx
            y = cy + (point.y() - cy) * fy
            return QPointF(*rotate_xy(x, y, cx, cy, angle)) if angle else QPointF(x, y)

        scaled = map_path(local_path, scale)
        uox, uoy = (rotate_xy(ox, oy, cx, cy, -angle) if angle else (ox, oy))
        nox, noy = cx + (uox - cx) * fx, cy + (uoy - cy) * fy
        if angle:
            nox, noy = rotate_xy(nox, noy, cx, cy, angle)
        self._baked_angle = norm_deg(angle)
        self._replace_path(scaled, center=(cx, cy), pivot=(nox, noy))

    def apply_scale_about(self, anchor, sx: float, sy: float) -> None:
        if not self._segment_mode:
            return super().apply_scale_about(anchor, sx, sy)
        ax, ay = float(anchor[0]), float(anchor[1])

        def transform(point: QPointF) -> QPointF:
            return QPointF(ax + (point.x() - ax) * sx,
                           ay + (point.y() - ay) * sy)

        cx, cy = self.page_center()
        ox, oy = self.page_origin()
        previous = self._suppress_propagate
        self._suppress_propagate = True
        try:
            # _live_page_path 含尚未烘焙的 Qt 旋转，而 _replace_path 会清零
            # rotation；先把这段角度入账，否则拖角后几何还转着、rotate 却变 0。
            self._account_bake()
            # 负缩放（flip_selected 的水平 / 竖直镜像）要连朝向一起翻：
            # 顶点虽已逐点反射、形状是对的，但 rotate 字段还停在翻转前，
            # 之后再缩放 / 旋转就会按错误朝向记账，曲线看起来「缩放歪了」。
            # 这条分支覆写了 _PointBasedItem.apply_scale_about，必须自己补。
            self._baked_angle = mirrored_angle(self._baked_angle, sx, sy)
            self._replace_path(map_path(self._live_page_path(), transform),
                               center=transform(QPointF(cx, cy)).toTuple(),
                               pivot=transform(QPointF(ox, oy)).toTuple())
        finally:
            self._suppress_propagate = previous

    def apply_rigid_pose(self, px: float, py: float, dangle: float,
                         dx: float, dy: float) -> None:
        if not self._segment_mode:
            return super().apply_rigid_pose(px, py, dangle, dx, dy)
        cx, cy = self.page_center()
        ox, oy = self.page_origin()

        def transform(point: QPointF) -> QPointF:
            x, y = rotate_xy(point.x(), point.y(), px, py, dangle)
            return QPointF(x + dx, y + dy)

        self._account_bake(dangle)
        self._replace_path(map_path(self._live_page_path(), transform),
                           center=transform(QPointF(cx, cy)).toTuple(),
                           pivot=transform(QPointF(ox, oy)).toTuple())

    def paint(self, painter: QPainter, option, widget=None) -> None:
        if self._path_local is None:
            return
        painter.save()
        painter.setBrush(self._style.brush())
        painter.setPen(self._style.pen(self.stroke_color()))
        painter.drawPath(self._path_local)
        painter.restore()
        _selection_overlay(painter, self)

    def _apply_scaled_points(self, points: list[QPointF], center=None,
                             pivot=None) -> None:
        self._replace_points(points, center=center, pivot=pivot)

    def _bake_live_geometry(self, center=None, pivot=None) -> None:
        if self._path_local is None:
            return
        if self._segment_mode:
            self._replace_path(self._live_page_path(), center=center, pivot=pivot)
            return
        pts = self._live_page_points()
        if len(pts) >= 3:
            self._replace_points([QPointF(x, y) for x, y in pts],
                                 center=center, pivot=pivot)

    def set_page_vertices(self, vertices: list[QPointF], center=None,
                          pivot=None) -> None:
        """手绘 / 属性面板顶点编辑走旧版折线格式。"""
        self._replace_points(vertices, center=center, pivot=pivot)


class BezierItem(PathItem):
    """三次贝塞尔曲线：P0 / C1 / C2 / P3 四个控制点定一段 ``cubicTo``。

    几何、序列化、平移/旋转/缩放/复制/模板/撤销全部复用 ``PathItem`` 的
    精确段（``path_segments`` 里只有 ``move + curve``），控制点 c1/c2 会跟着
    一起变换，不会退化成折线；``vertices`` 仍是旧 Core 能读的折线兜底。
    与布尔结果路径的区别：**开放、不填充**，选中时画控制点和手柄线。
    """

    TYPE = "bezier"

    def __init__(self, record) -> None:
        # 手工写的 JSON 可能只给 4 个 vertices：先补出精确段再交给 PathItem。
        if not record.get(PATH_SEGMENTS_KEY):
            verts = list(record.get("vertices") or [])[:4]
            if len(verts) == 4:
                try:
                    pts = [QPointF(float(v["x"]), float(v["y"])) for v in verts]
                except (KeyError, TypeError, ValueError):
                    pts = []
                if len(pts) == 4:
                    record = dict(record)
                    path = QPainterPath(pts[0])
                    path.cubicTo(pts[1], pts[2], pts[3])
                    record[PATH_SEGMENTS_KEY] = path_to_segments(path)
        super().__init__(record)

    def draw_step(self, points: list[QPointF], preview: QPointF | None) -> bool:
        """四击定曲线；点不足时把光标当终点补齐，每帧都有连续预览。

        第 1 击只有起点（曲线退化成一个点），第 2 击 C1=C2=P1 是直线，
        第 3 击补上 C2，第 4 击落定。``_DRAW_CLICKS`` 里本类型是 4。
        """
        pts = [QPointF(p) for p in points]
        if preview is not None and len(pts) < 4:
            pts.append(QPointF(preview))
        if len(pts) < 2:
            return False
        c1 = pts[1]
        c2 = pts[2] if len(pts) > 2 else c1
        p3 = pts[3] if len(pts) > 3 else c2
        path = QPainterPath(pts[0])
        path.cubicTo(c1, c2, p3)
        self._replace_path(path)
        return len(points) >= 4

    def _bezier_points_local(self) -> list[QPointF]:
        """局部（视图）坐标下的 P0 / C1 / C2 / P3，来自实时路径。"""
        path = self._path_local
        if path is None or path.elementCount() < 4:
            return []
        return [QPointF(path.elementAt(i).x, path.elementAt(i).y)
                for i in range(4)]

    def _local_points(self) -> list[QPointF]:
        # 吸附点取 4 个控制点（父类在精确段模式下只给曲线端点）。
        return self._bezier_points_local()

    def snap_closed(self) -> bool:
        return False

    def set_page_vertices(self, vertices: list[QPointF], center=None,
                          pivot=None) -> None:
        """顶点编辑仍保持曲线：4 个点重新定一段 cubicTo，不折线化。"""
        pts = [QPointF(p) for p in list(vertices or [])[:4]]
        if len(pts) < 4:
            return
        path = QPainterPath(pts[0])
        path.cubicTo(pts[1], pts[2], pts[3])
        self._replace_path(path, center=center, pivot=pivot)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        path = self._path_local
        if path is None:
            return
        s = self._style
        painter.save()
        painter.setPen(s.pen(self.stroke_color()))
        painter.setBrush(Qt.NoBrush)   # 开放曲线不填充
        painter.drawPath(path)
        painter.restore()
        scene = self.scene()
        if ((scene is None or not getattr(scene, "is_run_mode", False))
                and (self.isSelected() or self._drawing)):
            self._draw_bezier_handles(painter)
        _selection_overlay(painter, self)

    def _draw_bezier_handles(self, painter: QPainter) -> None:
        pts = self._bezier_points_local()
        if len(pts) < 4:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(QPen(QColor(22, 119, 255, 170), 1.0, Qt.DashLine))
        painter.setBrush(Qt.NoBrush)
        painter.drawLine(pts[0], pts[1])
        painter.drawLine(pts[3], pts[2])
        painter.setPen(QPen(QColor(22, 119, 255), 1.4))
        painter.setBrush(QBrush(QColor(255, 255, 255)))
        for point in pts:
            painter.drawEllipse(point, 3.0, 3.0)
        painter.restore()


ITEM_TYPES: dict[str, type[BaseItem]] = {
    cls.TYPE: cls
    for cls in (
        LineItem, RectItem, TableItem, CheckboxItem, WidgetItem, GroupItem,
        CircleItem, TextItem, ImageItem, TriangleItem, PolygonItem,
        PolylineItem, PathItem, BezierItem,
    )
}
