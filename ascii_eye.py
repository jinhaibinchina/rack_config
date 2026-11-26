#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
代码之眼 - ASCII Eye (PySide6)

满屏流动的白色伪代码字符, 中央浮现一只正圆形的大眼睛:
  - 字符成串流动 (伪代码 token), 像真实终端输出
  - 中央圆形暗区 = 虹膜, 橙红色字符呈放射状环列, 中心是暗瞳孔
  - 瞳孔跟随鼠标, 无鼠标时自动扫视; 随机眨眼
  - 上下是密集大写字母流, 中间是稀疏代码

运行: python ascii_eye.py
按键: ESC 退出 | 空格 手动眨眼 | C 切换配色 | P 暂停
"""

import math
import random
import sys

from PySide6.QtCore import Qt, QTimer, QPointF, QRectF
from PySide6.QtGui import (QPainter, QColor, QFont, QFontMetricsF,
                           QGuiApplication, QRadialGradient, QBrush)
from PySide6.QtWidgets import QApplication, QWidget

# (名字, 背景, 代码字符 ramp 低->高, 虹膜字符 ramp 低->高)
PALETTES = [
    ("amber", QColor(14, 8, 6),
     [QColor(78, 48, 22), QColor(132, 84, 38), QColor(186, 128, 58),
      QColor(226, 174, 92), QColor(248, 214, 142), QColor(255, 242, 204)],
     [QColor(140, 18, 8), QColor(206, 30, 12), QColor(246, 48, 14),
      QColor(255, 78, 20), QColor(255, 126, 38), QColor(255, 186, 88)]),
    ("cyber", QColor(6, 10, 15),
     [QColor(24, 46, 54), QColor(36, 82, 94), QColor(52, 126, 144),
      QColor(80, 182, 200), QColor(140, 234, 246), QColor(220, 252, 255)],
     [QColor(12, 56, 92), QColor(20, 98, 150), QColor(30, 152, 208),
      QColor(68, 210, 248), QColor(148, 242, 255), QColor(224, 253, 255)]),
    ("matrix", QColor(3, 10, 4),
     [QColor(12, 42, 14), QColor(18, 76, 22), QColor(28, 120, 32),
      QColor(52, 178, 62), QColor(110, 234, 120), QColor(206, 255, 212)],
     [QColor(14, 62, 18), QColor(26, 118, 32), QColor(44, 176, 54),
      QColor(96, 240, 108), QColor(172, 255, 180), QColor(230, 255, 232)]),
]

SYLLABLES = ("qn", "dp", "bb", "aa", "hh", "mn", "xv", "YJ", "0m", "ll",
             "UQ", "tn", "vs", "Xz", "LL", "tm", "rr", "cv", "nn", "vv",
             "ux", "zX", "cC", "jJ", "Q0", "08", "L0", "UC", "Yy", "Zz")
PUNCT = ("(", ")", "{", "}", "/", "\\", "*", "+", "=", ";", ":", "[", "]")
UPPER_STREAM = "XZYUVLCJQO08"

rand = random.Random()


class AsciiEyeWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("代码之眼  ·  ASCII Eye  (PySide6)")
        self.setMinimumSize(900, 560)
        self.setCursor(Qt.BlankCursor)
        self.setMouseTracking(True)

        self.font = QFont("Consolas")
        self.font.setStyleHint(QFont.Monospace)
        self.font.setPointSize(15)          # 参考图一屏约 60 列 x 25 行
        fm = QFontMetricsF(self.font)
        self.cw = fm.horizontalAdvance('M')
        self.ch = fm.height() * 1.02
        self.grid_w = self.grid_h = 0

        self.tokens = self._make_tokens()
        self.row_text = []
        self.row_phase = []
        self.row_speed = []
        self.phase = []
        self.speed = []
        self.gap = []                 # 每格是否留空 (虹膜内稀疏感)

        self.pupil = QPointF(0.0, 0.0)
        self.target = QPointF(0.0, 0.0)
        self.mouse_pos = None
        self.blink = 1.0
        self.blink_t = -1.0
        self.auto_wander_t = 0.0
        self.next_blink_at = rand.uniform(1.5, 4.0)
        self.elapsed = 0.0

        self.palette_idx = 0
        self.paused = False
        self.last_mouse_time = -10.0
        self._last = 0.0

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(33)

    # ---------------------------------------------------------- 伪代码
    @staticmethod
    def _make_tokens(n=48):
        pool = []
        for _ in range(n):
            parts = [rand.choice(SYLLABLES) for _ in range(rand.randint(2, 5))]
            pool.append(''.join(parts))
        return pool

    def _build_row(self, width, stream=False):
        if stream:
            return ''.join(rand.choice(UPPER_STREAM) for _ in range(width + 40))
        out = []
        while len(out) < width + 40:
            out.extend(self.tokens[rand.randrange(len(self.tokens))])
            if rand.random() < 0.45:
                out.append(rand.choice(PUNCT))
            out.append(' ')
        return ''.join(out)

    # ---------------------------------------------------------- 网格
    def _ensure_grid(self):
        w = max(10, int(self.width() / self.cw))
        h = max(10, int(self.height() / self.ch))
        if (w, h) == (self.grid_w, self.grid_h):
            return
        self.grid_w, self.grid_h = w, h
        n = w * h
        self.phase = [rand.uniform(0, math.tau) for _ in range(n)]
        self.speed = [rand.uniform(1.0, 4.0) for _ in range(n)]
        self.gap = [rand.random() for _ in range(n)]
        self.row_phase = [rand.uniform(0, math.tau) for _ in range(h)]
        self.row_speed = [rand.uniform(2.0, 7.0) for _ in range(h)]
        self.row_text = [
            self._build_row(w, stream=(gy < h * 0.20 or gy > h * 0.80))
            for gy in range(h)
        ]

    # ---------------------------------------------------------- 动画
    def tick(self):
        import time
        now = time.monotonic()
        dt = 0.033 if self._last == 0 else min(0.1, now - self._last)
        self._last = now
        if not self.paused:
            self.elapsed += dt

        if (self.mouse_pos is not None
                and self.elapsed - self.last_mouse_time < 3.0):
            cx, cy = self.width() / 2, self.height() / 2
            tx = (self.mouse_pos.x() - cx) / max(1.0, cx) * 1.6
            ty = (self.mouse_pos.y() - cy) / max(1.0, cy) * 1.2
            self.target = QPointF(max(-1, min(1, tx)), max(-1, min(1, ty)))
        else:
            self.auto_wander_t += dt
            t = self.auto_wander_t
            self.target = QPointF(
                0.75 * math.sin(t * 0.9) * math.sin(t * 0.37 + 1.0),
                0.45 * math.sin(t * 0.61 + 0.8))

        k = 1.0 - math.exp(-dt * 7.0)
        self.pupil += (self.target - self.pupil) * k

        if self.blink_t >= 0.0:
            self.blink_t += dt
            p = self.blink_t / 0.28
            if p >= 1.0:
                self.blink_t = -1.0
                self.blink = 1.0
            else:
                self.blink = 1.0 - math.sin(min(1.0, p) * math.pi)
        else:
            self.next_blink_at -= dt
            if self.next_blink_at <= 0:
                self.start_blink()

        if not self.paused and rand.random() < 0.10:
            gy = rand.randrange(max(1, self.grid_h))
            stream = (gy < self.grid_h * 0.20 or gy > self.grid_h * 0.80)
            self.row_text[gy] = self._build_row(self.grid_w, stream=stream)

        self.update()

    def start_blink(self):
        self.blink_t = 0.0
        self.next_blink_at = rand.uniform(2.0, 6.0)

    def mouseMoveEvent(self, e):
        self.mouse_pos = e.position()
        self.last_mouse_time = self.elapsed

    def mousePressEvent(self, e):
        self.start_blink()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()
        elif e.key() == Qt.Key_Space:
            self.start_blink()
        elif e.key() == Qt.Key_C:
            self.palette_idx = (self.palette_idx + 1) % len(PALETTES)
        elif e.key() == Qt.Key_P:
            self.paused = not self.paused

    # ---------------------------------------------------------- 绘制
    def paintEvent(self, _):
        self._ensure_grid()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setFont(self.font)

        _, bg, code_ramp, iris_ramp = PALETTES[self.palette_idx]
        p.fillRect(self.rect(), bg)

        W, H = self.grid_w, self.grid_h
        cx, cy = W / 2.0, H / 2.0

        # 大杏仁眼形 (暗区) + 中央正圆橙红虹膜环
        eye_rx = max(3.0, (self.width() * 0.40) / self.cw)
        eye_ry = max(2.0, (self.height() * 0.30) / self.ch * self.blink)
        iris_R = self.height() * 0.155
        px = self.pupil.x() * (iris_R / self.cw) * 0.20
        py = self.pupil.y() * (iris_R / self.ch) * 0.20

        t = self.elapsed
        LEVELS = 20
        code_colors = self._ramp_colors(code_ramp, LEVELS)
        iris_colors = self._ramp_colors(iris_ramp, LEVELS)
        code_buckets = [[] for _ in range(LEVELS)]
        iris_buckets = [[] for _ in range(LEVELS)]

        for gy in range(H):
            y = gy + 0.5
            base_y = (gy + 1) * self.ch
            text = self.row_text[gy]
            offset = int(t * self.row_speed[gy] + self.row_phase[gy] * 3) % 8
            band = abs((gy / max(1, H - 1)) - 0.5) * 2.0
            row_base = 0.56 + 0.16 * band

            for gx in range(W):
                x = gx + 0.5
                idx = gy * W + gx
                ph = self.phase[idx]
                ch = text[offset + gx] if offset + gx < len(text) else ' '
                if ch == ' ':
                    ch = UPPER_STREAM[int(ph * 13.0) % len(UPPER_STREAM)]

                flick = 0.5 + 0.5 * math.sin(t * self.speed[idx] + ph)
                v = row_base * (0.74 + 0.42 * flick)
                buckets = code_buckets

                # ---- 大杏仁眼形 (内部暗) + 中央正圆虹膜 (橙红环)
                ix, iy = x - (cx + px), y - (cy + py)
                nx = ix / eye_rx
                if abs(nx) < 1.0:
                    bulge = math.sqrt(max(0.0, 1.0 - nx * nx))
                    top = -eye_ry * bulge
                    bot = +eye_ry * bulge
                    in_eye = top <= iy <= bot
                    height = max(0.001, bot - top)
                    rim = (iy - top) / height
                else:
                    in_eye = False
                    rim = 0.0

                # 中央正圆虹膜 (屏幕像素正圆)
                dx_px, dy_px = ix * self.cw, iy * self.ch
                d_iris = math.hypot(dx_px, dy_px) / iris_R

                if d_iris < 0.46:
                    # 瞳孔: 完全挖空, 纯黑
                    continue
                elif d_iris < 1.0:
                    # 虹膜: 橙红放射环 (参考图里唯一亮橙的部分)
                    ang = math.atan2(dy_px, dx_px)
                    ray = 0.5 + 0.5 * math.sin(ang * 20.0 + t * 0.9)
                    spokes = 0.5 + 0.5 * math.sin(ang * 44.0 - t * 0.5)
                    v = 0.84 + 0.16 * ray * (0.65 + 0.35 * spokes)
                    ring = (d_iris - 0.46) / 0.54
                    if ring < 0.18 or ring > 0.86:
                        v = 1.0
                    buckets = iris_buckets
                elif in_eye:
                    # 眼窝: 连续暗弧 (上下眼睑最空, 中间略留微光)
                    arc = abs(rim - 0.5) * 2.0          # 中心0 边缘1
                    keep = 0.16 * (1.0 - arc) + 0.01
                    if self.gap[idx] > keep:
                        continue
                    v *= 0.24
                elif abs(nx) < 1.06:
                    # 眼形外缘: 轻微亮描边
                    bulge = math.sqrt(max(0.0, 1.0 - min(1.0, abs(nx)) ** 2))
                    if abs(iy) <= eye_ry * bulge + 1.0:
                        v = 1.0

                v = max(0.0, min(1.0, v))
                L = min(LEVELS - 1, int(v * LEVELS))
                buckets[L].append((gx, base_y, ch))

        for L in range(LEVELS):
            for buckets, colors in ((code_buckets, code_colors),
                                    (iris_buckets, iris_colors)):
                cells = buckets[L]
                if not cells:
                    continue
                p.setPen(colors[L])
                for gx, base_y, ch in cells:
                    p.drawText(gx * self.cw, base_y, ch)

        p.setPen(QColor(150, 120, 80, 170))
        tip_font = QFont(self.font)
        tip_font.setPointSize(8)
        p.setFont(tip_font)
        name = PALETTES[self.palette_idx][0]
        p.drawText(QRectF(10, self.height() - 30, self.width() - 20, 24),
                   Qt.AlignLeft,
                   f"ESC 退出 · 空格/点击 眨眼 · C 换配色({name}) · "
                   f"P 暂停 · 移动鼠标控制瞳孔")
        p.end()

    @staticmethod
    def _ramp_colors(ramp, levels):
        out = []
        nc = len(ramp) - 1
        for L in range(levels):
            li = (L + 0.5) / levels * nc
            i0 = int(li)
            i1 = min(nc, i0 + 1)
            f = li - i0
            c0, c1 = ramp[i0], ramp[i1]
            out.append(QColor(
                int(c0.red() + (c1.red() - c0.red()) * f),
                int(c0.green() + (c1.green() - c0.green()) * f),
                int(c0.blue() + (c1.blue() - c0.blue()) * f)))
        return out


def main():
    app = QApplication(sys.argv)
    app.setFont(QFont("Consolas"))
    screen = QGuiApplication.primaryScreen().geometry()
    w = AsciiEyeWidget()
    w.resize(min(1100, screen.width() - 80),
             min(680, screen.height() - 80))
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
