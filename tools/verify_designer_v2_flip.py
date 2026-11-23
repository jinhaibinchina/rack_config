"""Designer_V2 旋转图元镜像翻转门禁。

运行::

    .venv/Scripts/python.exe tools/verify_designer_v2_flip.py

红线：
1. 负缩放（水平 / 竖直翻转）必须同步把朝向取反，否则 paint 的局部镜像
   ``R(θ)·M`` 与真值 ``M·R(θ)`` 差 ``R(2θ)``，旋转过的组框与成员会错开；
2. 顶点类翻真实顶点，矩形类 / 组翻位置 + flip 标志，两者口径一致；
3. 正比例缩放不动角度；翻两次回到原姿态；存盘 rotate 与顶点不丢。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402

from Designer_V2.CoreQGraphics.g_element import mirrored_angle  # noqa: E402
from Designer_V2.CoreQGraphics.g_scene import GraphicsScene  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond, detail="") -> None:
    ok = bool(cond)
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def points_close(got, expected, tol: float = 0.02) -> bool:
    a = sorted((round(float(p[0]), 2), round(float(p[1]), 2)) for p in got)
    b = sorted((round(float(p[0]), 2), round(float(p[1]), 2)) for p in expected)
    return len(a) == len(b) and all(
        abs(x - u) <= tol and abs(y - v) <= tol
        for (x, y), (u, v) in zip(a, b))


def corners(item) -> list[tuple[float, float]]:
    return [(p.x(), p.y()) for p in item.frame_corners()]


def vertices(item) -> list[tuple[float, float]]:
    return list(item._live_page_points())


def union_center(items):
    rect = None
    for it in items:
        r = it.page_bounding_rect()
        rect = r if rect is None else rect.united(r)
    return rect.center()


def make_group(scene, angle: float = 0.0):
    a = scene.create_item("rect", (100.0, 100.0))
    b = scene.create_item("rect", (400.0, 100.0))
    a.set_page_size(120.0, 60.0)
    b.set_page_size(120.0, 60.0)
    scene.clearSelection()
    a.setSelected(True)
    b.setSelected(True)
    group = scene.group_selected()
    if angle:
        group.set_page_angle(angle)
    return group, [group, a, b]


def flip_group(scene, group, axis: str) -> None:
    scene.clearSelection()
    group.setSelected(True)
    scene.flip_selected(axis)


def main() -> int:
    app = QApplication.instance() or QApplication([])

    print("\n[1] 反射角度公式")
    check("水平镜像 θ→-θ", abs(mirrored_angle(30.0, -1.0, 1.0) + 30.0) < 1e-9)
    check("竖直镜像 θ→-θ", abs(mirrored_angle(30.0, 1.0, -1.0) + 30.0) < 1e-9)
    check("双轴反射 θ→θ+180", abs(mirrored_angle(30.0, -1.0, -1.0) + 150.0) < 1e-9)
    check("正缩放角度原值", mirrored_angle(400.0, 2.0, 3.0) == 400.0)

    print("\n[2] 旋转组水平翻转")
    scene = GraphicsScene()
    group, members = make_group(scene, 30.0)
    center = union_center(members)
    before = {it.item_id: corners(it) for it in members}
    before_angle = {it.item_id: it.page_angle() for it in members}
    flip_group(scene, group, "h")
    check("组角度翻转", abs(group.page_angle() + 30.0) < 1e-6,
          str(group.page_angle()))
    for it in members:
        expected = [(2 * center.x() - p[0], p[1]) for p in before[it.item_id]]
        check(f"id={it.item_id} 框随成员镜像",
              points_close(corners(it), expected))
        check(f"id={it.item_id} 角度取反",
              abs(it.page_angle() + before_angle[it.item_id]) < 1e-6)
        check(f"id={it.item_id} flip_h 生效", bool(it.flip_h))

    print("\n[3] 再翻一次还原")
    flip_group(scene, group, "h")
    for it in members:
        check(f"id={it.item_id} 角点还原",
              points_close(corners(it), before[it.item_id]))
        check(f"id={it.item_id} 角度还原",
              abs(it.page_angle() - before_angle[it.item_id]) < 1e-6)
        check(f"id={it.item_id} flip_h 复位", not it.flip_h)

    print("\n[4] 旋转组竖直翻转")
    scene2 = GraphicsScene()
    group2, members2 = make_group(scene2, -25.0)
    center2 = union_center(members2)
    before2 = {it.item_id: corners(it) for it in members2}
    flip_group(scene2, group2, "v")
    check("组竖直角度翻转", abs(group2.page_angle() - 25.0) < 1e-6,
          str(group2.page_angle()))
    for it in members2:
        expected = [(p[0], 2 * center2.y() - p[1]) for p in before2[it.item_id]]
        check(f"id={it.item_id} 竖直镜像", points_close(corners(it), expected))
        check(f"id={it.item_id} flip_v 生效", bool(it.flip_v))

    print("\n[5] 未旋转组回归")
    scene3 = GraphicsScene()
    group3, members3 = make_group(scene3, 0.0)
    center3 = union_center(members3)
    before3 = {it.item_id: corners(it) for it in members3}
    flip_group(scene3, group3, "h")
    for it in members3:
        expected = [(2 * center3.x() - p[0], p[1]) for p in before3[it.item_id]]
        check(f"id={it.item_id} 未旋转镜像", points_close(corners(it), expected))
        check(f"id={it.item_id} 角度保持 0", abs(it.page_angle()) < 1e-6)

    print("\n[6] 顶点类旋转后翻转")
    scene4 = GraphicsScene()
    tri = scene4.create_item("triangle", (100.0, 100.0))
    scene4.clearSelection()
    tri.setSelected(True)
    tri.set_page_angle(37.0)
    c4 = union_center([tri])
    b4 = vertices(tri)
    flip_group(scene4, tri, "h")
    expected4 = [(2 * c4.x() - p[0], p[1]) for p in b4]
    check("三角形顶点镜像", points_close(vertices(tri), expected4))
    check("三角形角度取反", abs(tri.page_angle() + 37.0) < 1e-6,
          str(tri.page_angle()))
    check("三角形不写 flip 字段", "flip_h" not in tri.to_page_record())

    print("\n[7] 正比例缩放不改角度")
    scene5 = GraphicsScene()
    rect = scene5.create_item("rect", (200.0, 200.0))
    rect.set_page_angle(41.0)
    scene5.resize_item_about(rect, (200.0, 200.0), 1.5, 1.5)
    check("缩放后角度不变", abs(rect.page_angle() - 41.0) < 1e-6,
          str(rect.page_angle()))

    print("\n[8] 存盘 round-trip")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "flipped.json")
        scene.save_page(path)
        reopened = GraphicsScene()
        reopened.load_page(path)
        restored = {it.item_id: it for it in reopened.all_items()}
        for it in members:
            other = restored.get(it.item_id)
            if other is None:
                check(f"id={it.item_id} 存盘存在", False)
                continue
            check(f"id={it.item_id} 角度回读",
                  abs(other.page_angle() - it.page_angle()) < 1e-6)
            check(f"id={it.item_id} 框回读",
                  points_close(corners(other), corners(it)))
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        group_rec = next(r for r in data["items"] if r.get("id") == group.item_id)
        check("组 rotate 落盘", abs(float(group_rec.get("rotate", 0.0))
                                  - group.page_angle()) < 1e-6,
              str(group_rec.get("rotate")))

    print("\n" + ("FAILED: %d 项\n" % len(FAILURES) if FAILURES else "ALL PASS\n"))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
