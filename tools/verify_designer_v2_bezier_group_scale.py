"""Designer_V2 组内贝塞尔缩放门禁。

运行::

    .venv/Scripts/python.exe tools/verify_designer_v2_bezier_group_scale.py

红线：
1. 组缩放时贝塞尔的 ``path_segments`` move + curve 全部按同一 F() 变换，
   c1 / c2 必须同步（不能退化成折线、不能只搬端点）；
2. 精确段分支 ``PathItem.apply_scale_about`` 覆写了顶点类实现，负缩放
   （翻转）时必须自己把 ``_baked_angle`` 取反，否则翻转后再缩放 / 旋转
   会按错误朝向记账；
3. 旋转组、嵌套组、逐帧增量缩放、存盘回读都不丢控制点或角度。
"""

from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QPainterPath  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from Designer_V2.CoreQGraphics.g_path import PATH_SEGMENTS_KEY  # noqa: E402
from Designer_V2.CoreQGraphics.g_scene import GraphicsScene  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond, detail="") -> None:
    ok = bool(cond)
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def close(a, b, tol: float = 0.05) -> bool:
    return abs(float(a) - float(b)) <= tol


def transform(pt, anchor, factor: float) -> tuple[float, float]:
    return (anchor[0] + (pt[0] - anchor[0]) * factor,
            anchor[1] + (pt[1] - anchor[1]) * factor)


def control_points(item) -> list[tuple[float, float]]:
    """按 move / curve 顺序展开 P0、C1、C2、P3（真值在 path_segments）。"""
    out: list[tuple[float, float]] = []
    for rec in item._page.get(PATH_SEGMENTS_KEY) or []:
        if rec.get("kind") == "move":
            out.append((float(rec["x"]), float(rec["y"])))
        elif rec.get("kind") == "curve":
            out.extend((
                (float(rec["c1x"]), float(rec["c1y"])),
                (float(rec["c2x"]), float(rec["c2y"])),
                (float(rec["x"]), float(rec["y"])),
            ))
    return out


def scene_control_points(item) -> list[tuple[float, float]]:
    """实时路径的控制点（含尚未烘焙的 Qt 旋转），从局部反读回场景坐标。"""
    path = item._path_local
    tf = item.sceneTransform()
    return [(p.x(), p.y()) for p in (
        tf.map(QPointF(path.elementAt(i).x, path.elementAt(i).y))
        for i in range(path.elementCount()))]


def sample_points(item, n: int = 5) -> list[tuple[float, float]]:
    path, tf = item._path_local, item.sceneTransform()
    return [(p.x(), p.y()) for p in (
        tf.map(path.pointAtPercent(k / n)) for k in range(n + 1))]


def points_close(got, expected, tol: float = 0.05) -> bool:
    return (len(got) == len(expected)
            and all(close(a[0], b[0], tol) and close(a[1], b[1], tol)
                    for a, b in zip(got, expected)))


def make_group(scene, angle: float = 0.0, nested: bool = False):
    bezier = scene.create_item("bezier", (100.0, 100.0))
    path = QPainterPath(QPointF(0.0, 0.0))
    path.cubicTo(QPointF(80.0, -120.0), QPointF(220.0, 120.0),
                 QPointF(300.0, 0.0))
    bezier._replace_path(path)
    rect = scene.create_item("rect", (500.0, 100.0))
    rect.set_page_size(100.0, 100.0)
    scene.clearSelection()
    bezier.setSelected(True)
    rect.setSelected(True)
    group = scene.group_selected()
    if angle:
        group.set_page_angle(angle)
    if nested:
        outer_rect = scene.create_item("rect", (-300.0, 300.0))
        outer_rect.set_page_size(100.0, 100.0)
        scene.clearSelection()
        group.setSelected(True)
        outer_rect.setSelected(True)
        group = scene.group_selected()
    return bezier, group


def scale_group(scene, group, factor: float) -> None:
    scene.clearSelection()
    group.setSelected(True)
    w, h = group.page_size()
    group.set_page_size(w * factor, h * factor)


def main() -> int:
    app = QApplication.instance() or QApplication([])

    print("\n[1] 组内贝塞尔整体缩放（控制点 + 采样点）")
    s = GraphicsScene()
    bezier, group = make_group(s)
    anchor = group.page_origin()
    before_cp = control_points(bezier)
    before_scene = scene_control_points(bezier)
    before_sample = sample_points(bezier)
    check("缩放前是精确段",
          len(before_cp) == 4
          and sum(r.get("kind") == "curve"
                  for r in bezier._page[PATH_SEGMENTS_KEY]) == 1)
    scale_group(s, group, 2.0)
    check("P0/C1/C2/P3 全部随 F() 缩放",
          points_close(control_points(bezier),
                       [transform(p, anchor, 2.0) for p in before_cp]))
    check("实时控制点一致",
          points_close(scene_control_points(bezier),
                       [transform(p, anchor, 2.0) for p in before_scene]))
    check("曲线采样点一致",
          points_close(sample_points(bezier),
                       [transform(p, anchor, 2.0) for p in before_sample]))
    check("未退化成折线", len(control_points(bezier)) == 4)
    check("缩放不改朝向", close(bezier.page_angle(), 0.0))

    print("\n[2] 旋转组缩放")
    s2 = GraphicsScene()
    b2, g2 = make_group(s2, angle=30.0)
    a2 = g2.page_origin()
    cp2 = control_points(b2)
    scale_group(s2, g2, 1.7)
    check("旋转组控制点正确",
          points_close(control_points(b2),
                       [transform(p, a2, 1.7) for p in cp2]))
    check("旋转组朝向保持", close(b2.page_angle(), 30.0), str(b2.page_angle()))

    print("\n[3] 翻转后角度取反（PathItem 精确段分支）")
    s3 = GraphicsScene()
    b3, g3 = make_group(s3, angle=30.0)
    s3.clearSelection()
    g3.setSelected(True)
    s3.flip_selected("h")
    check("贝塞尔朝向随镜像取反", close(b3.page_angle(), -30.0),
          str(b3.page_angle()))
    check("记录 rotate 同步", close(b3.to_page_record().get("rotate", 0.0), -30.0))
    before3 = control_points(b3)
    a3 = g3.page_origin()
    scale_group(s3, g3, 2.0)
    check("翻转后再缩放控制点正确",
          points_close(control_points(b3),
                       [transform(p, a3, 2.0) for p in before3]))
    check("翻转后缩放朝向保持", close(b3.page_angle(), -30.0))

    print("\n[4] 竖直翻转 + 缩放")
    s4 = GraphicsScene()
    b4, g4 = make_group(s4, angle=-25.0)
    s4.clearSelection()
    g4.setSelected(True)
    s4.flip_selected("v")
    check("竖直翻转朝向取反", close(b4.page_angle(), 25.0), str(b4.page_angle()))
    before4 = control_points(b4)
    a4 = g4.page_origin()
    scale_group(s4, g4, 2.0)
    check("竖直翻转后缩放正确",
          points_close(control_points(b4),
                       [transform(p, a4, 2.0) for p in before4]))

    print("\n[5] 嵌套组缩放")
    s5 = GraphicsScene()
    b5, g5 = make_group(s5, nested=True)
    a5 = g5.page_origin()
    cp5 = control_points(b5)
    scale_group(s5, g5, 1.3)
    check("嵌套组控制点正确",
          points_close(control_points(b5),
                       [transform(p, a5, 1.3) for p in cp5]))

    print("\n[6] 逐帧增量缩放")
    s6 = GraphicsScene()
    b6, g6 = make_group(s6)
    a6 = g6.page_origin()
    cp6 = control_points(b6)
    s6.clearSelection()
    g6.setSelected(True)
    for _ in range(10):
        w, h = g6.page_size()
        s6.resize_item_about(g6, a6, 2 ** 0.1, 2 ** 0.1)
    check("逐帧缩放无累积漂移",
          points_close(control_points(b6),
                       [transform(p, a6, 2.0) for p in cp6], tol=0.06))

    print("\n[7] 存盘回读")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "bezier_group.json")
        s3.save_page(path)
        loaded = GraphicsScene()
        loaded.load_page(path)
        b3_loaded = next(it for it in loaded.all_items() if it.TYPE == "bezier")
        check("控制点回读一致",
              points_close(control_points(b3_loaded), control_points(b3)))
        check("角度回读一致",
              close(b3_loaded.page_angle(), b3.page_angle()))
        check("曲线采样点回读一致",
              points_close(sample_points(b3_loaded), sample_points(b3)))

    print("\n" + ("FAILED: %d 项\n" % len(FAILURES) if FAILURES else "ALL PASS\n"))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
