"""Designer_V2 复制 / 存盘重载后旋转支点一致性门禁。

运行::

    .venv/Scripts/python.exe tools/verify_designer_v2_copy_pivot.py

红线：设过自定义支点又旋转过后，顶点类图元（line/polygon/polyline/path）的
“刚体中心”不再是顶点包围盒中心。复制走的是 ``to_page_record()`` → 重建，
存盘重载走的也是同一条路；重建时若按包围盒重找中心，而 ``origin_pos`` 仍
是刚体口径，画布上的蓝色支点环就会相对图形整体偏一大截（不规则折线尤其
明显，实测偏 263 单位）。两条路径都必须保持「环 - 中心」的相对关系不变。
"""

from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from Designer_V2.CoreQGraphics.g_scene import GraphicsScene  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond, detail="") -> None:
    ok = bool(cond)
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def rel_pivot(item) -> tuple[float, float]:
    """蓝色支点环相对可视中心的偏移——两条路径必须一致。"""
    r = item.pivot_scene_point()
    c = item.center_scene_point()
    return (round(r.x() - c.x(), 3), round(r.y() - c.y(), 3))


def near(a: tuple[float, float], b: tuple[float, float], tol=0.05) -> bool:
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def make_polyline(scene: GraphicsScene):
    """造一条不规则折线：旋转后 bbox 中心与刚体中心明显分叉。"""
    item = scene.create_item("polyline", center=(600.0, 400.0),
                             size=(300.0, 200.0))
    pts = [QPointF(400, 300), QPointF(800, 320), QPointF(430, 640)]
    item.set_page_vertices(pts)
    return item


def main() -> int:
    app = QApplication.instance() or QApplication([])

    # [1] 不规则折线：设自定义支点 + 旋转后，bbox 中心必须已与刚体中心分叉
    s = GraphicsScene()
    src = make_polyline(s)
    cx, cy = src.page_center()
    src.set_page_origin(cx + 24.0, cy - 18.0)
    src.rotate_by(30.0)
    rel0 = rel_pivot(src)
    pts = src._live_page_points()
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    bx = (min(xs) + max(xs)) / 2.0
    by = (min(ys) + max(ys)) / 2.0
    c = src.center_scene_point()
    check("旋转后 bbox 中心与刚体中心确实分叉（用例有效）",
          abs(bx - c.x()) + abs(by - c.y()) > 5.0,
          f"bbox=({bx:.1f},{by:.1f}) center=({c.x():.1f},{c.y():.1f})")

    # [2] 复制：环相对中心的偏移不变
    s.select_items([src])
    s.copy_selected()
    cp = s.paste_clipboard(offset=(30.0, 20.0))[0]
    check("复制后旋转支点相对中心不变", near(rel0, rel_pivot(cp)),
          f"原 {rel0} / 副本 {rel_pivot(cp)}")
    r0, r1 = src.pivot_scene_point(), cp.pivot_scene_point()
    check("复制后支点整体跟随粘贴偏移",
          near((round(r1.x() - r0.x(), 3), round(r1.y() - r0.y(), 3)),
               (30.0, 20.0)),
          f"Δ=({r1.x() - r0.x():.1f},{r1.y() - r0.y():.1f})")

    # [3] 存盘重载：同一条烘焙→重建路径，偏移同样不变
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "pivot.json")
        s.save_page(path)
        loaded = GraphicsScene()
        loaded.load_page(path)
        again = next(it for it in loaded.all_items()
                     if it.TYPE == "polyline")
        check("存盘重载后旋转支点相对中心不变",
              near(rel0, rel_pivot(again)),
              f"原 {rel0} / 重载 {rel_pivot(again)}")

    # [4] 矩形类走 Qt 旋转，回归不能被顶点类修复影响
    s2 = GraphicsScene()
    rect = s2.create_item("rect", center=(100.0, 100.0), size=(200.0, 120.0))
    rect.set_page_origin(124.0, 82.0)
    rect.rotate_by(30.0)
    relr = rel_pivot(rect)
    s2.select_items([rect])
    s2.copy_selected()
    rc = s2.paste_clipboard(offset=(10.0, 10.0))[0]
    check("矩形类复制后支点相对中心不变", near(relr, rel_pivot(rc)),
          f"原 {relr} / 副本 {rel_pivot(rc)}")

    # [5] 默认支点（未自定义）不能因修复多画环 / 漂移
    s3 = GraphicsScene()
    plain = make_polyline(s3)
    plain.rotate_by(15.0)
    s3.select_items([plain])
    s3.copy_selected()
    pc = s3.paste_clipboard(offset=(10.0, 10.0))[0]
    check("默认支点复制后仍为默认",
          not plain.has_custom_origin() and not pc.has_custom_origin(),
          f"{plain.has_custom_origin()}/{pc.has_custom_origin()}")

    print("\n" + ("FAILED: %d 项\n" % len(FAILURES) if FAILURES else "ALL PASS\n"))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
