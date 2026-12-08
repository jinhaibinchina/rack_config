# -*- coding: utf-8 -*-
"""
伪3D 竞技场战斗  ——  PySide6 手绘版（精修版）
参考《Brawlhalla》风格：斜俯视圆形石砖竞技场 / 双角色对战
  近战斩击 · GUST 疾风击退 · 回旋镖(飞出返回) · HOP 跳跃

运行：  python3.11 pseudo3d_battle.py
操作：
    W A S D      移动
    鼠标移动     瞄准
    J / 左键     近战斩击
    Q / 中键     GUST 疾风击退（吹飞敌人，并改变回旋镖轨迹）
    E / 右键     回旋镖（飞出后返回）
    Shift        跳跃 HOP
    R            重新开始
"""
import math
import random
import sys
import time

from PySide6.QtCore import Qt, QTimer, QPointF, QRectF
from PySide6.QtGui import (
    QPainter, QColor, QBrush, QPen, QFont, QPolygonF, QPainterPath, QPixmap,
    QLinearGradient, QRadialGradient, QCursor
)
from PySide6.QtWidgets import QApplication, QWidget

# ----------------------------------------------------------------------------
# 配置
# ----------------------------------------------------------------------------
WIN_W, WIN_H = 1280, 800
CX, CY = 640, 430
ARENA_R = 405
TILT = 0.56
RIM = 30

GRAVITY = 950.0
FONT = "Noto Sans CJK SC"

# 配色
CREAM = QColor("#efdfc2")
CREAM_D = QColor("#c9b28b")
BRICK_LINE = QColor("#7d6a4f")
GOLD = QColor("#e8bc62")
GOLD_D = QColor("#a67c2c")
ROPE = QColor("#c8a35a")
RED = QColor("#9e2f2b")
RED_D = QColor("#5e1c1a")
STONE = QColor("#4b4a52")
PLAYER_C = QColor("#3fa4e6")
PLAYER_CD = QColor("#1d5f92")
ENEMY_C = QColor("#e8a93c")
ENEMY_CD = QColor("#8a5f1c")


def clamp(v, a, b):
    return a if v < a else (b if v > b else b)


def lerp(a, b, t):
    return a + (b - a) * t


def rgba(c, a):
    c = QColor(c)
    c.setAlpha(int(clamp(a, 0, 1) * 255))
    return c


def project(x, y, z=0.0):
    return CX + x * 1.0, CY + y * TILT - z


def angdiff(a, b):
    d = (a - b) % (math.tau)
    return min(d, math.tau - d)


# ----------------------------------------------------------------------------
# 特效实体
# ----------------------------------------------------------------------------
class Particle:
    __slots__ = ("x", "y", "z", "vx", "vy", "vz", "life", "max_life",
                 "color", "size", "kind", "grav", "drag")

    def __init__(self, x, y, z, vx, vy, vz, life, color, size, kind="spark",
                 grav=0.0, drag=1.6):
        self.x, self.y, self.z = x, y, z
        self.vx, self.vy, self.vz = vx, vy, vz
        self.life = self.max_life = life
        self.color = color
        self.size = size
        self.kind = kind
        self.grav = grav
        self.drag = drag

    def update(self, dt):
        self.life -= dt
        self.x += self.vx * dt
        self.y += self.vy * dt
        self.z += self.vz * dt
        self.vz -= self.grav * dt
        d = math.exp(-self.drag * dt)
        self.vx *= d
        self.vy *= d
        if self.z < 0:
            self.z, self.vz = 0, 0


class RingFX:
    """风环 / 冲击波特效"""
    __slots__ = ("x", "y", "z", "life", "max_life", "color", "r0", "r1", "width")

    def __init__(self, x, y, z, color, r0, r1, life=0.5, width=5):
        self.x, self.y, self.z = x, y, z
        self.life = self.max_life = life
        self.color = color
        self.r0, self.r1 = r0, r1
        self.width = width

    def update(self, dt):
        self.life -= dt


class DamageText:
    __slots__ = ("x", "y", "z", "text", "life", "color")

    def __init__(self, x, y, z, text, color):
        self.x, self.y, self.z = x, y, z
        self.text = text
        self.life = 1.0
        self.color = color

    def update(self, dt):
        self.life -= dt
        self.z += 60 * dt


class Boomerang:
    __slots__ = ("x", "y", "z", "vx", "vy", "owner", "life", "spin",
                 "returning", "hit_set", "trail", "bent")

    def __init__(self, owner, ang):
        self.x, self.y = owner.x, owner.y
        self.z = 30
        sp = 560
        self.vx, self.vy = math.cos(ang) * sp, math.sin(ang) * sp
        self.owner = owner
        self.life, self.spin = 1.4, 0.0
        self.returning, self.bent = False, False
        self.hit_set = set()
        self.trail = []

    def bend(self):
        """被疾风吹歪：立刻转向并返回，速度提升"""
        self.bent = True
        self.returning = True

    def update(self, dt, game):
        self.life -= dt
        self.spin += 26 * dt
        if self.returning:
            dx = self.owner.x - self.x
            dy = self.owner.y - self.y
            d = math.hypot(dx, dy) or 1
            sp = 760 if not self.bent else 900
            self.vx, self.vy = dx / d * sp, dy / d * sp
            if d < 20:
                self.life = 0
        else:
            self.vx *= math.exp(-1.0 * dt)
            self.vy *= math.exp(-1.0 * dt)
            if self.life < 0.72:
                self.returning = True

        self.x += self.vx * dt
        self.y += self.vy * dt

        self.trail.append((self.x, self.y, self.z))
        if len(self.trail) > 16:
            self.trail.pop(0)

        for f in game.fighters:
            if f.team == self.owner.team or f.hp <= 0 or id(f) in self.hit_set:
                continue
            if math.hypot(f.x - self.x, f.y - self.y) < 32 and abs(f.z - self.z) < 50:
                self.hit_set.add(id(f))
                game.deal_damage(f, 16, math.atan2(self.vy, self.vx),
                                 knock=300, lift=110, color=GOLD)
                self.returning = True
                for _ in range(14):
                    a = random.random() * math.tau
                    game.particles.append(Particle(
                        self.x, self.y, self.z, math.cos(a) * 180, math.sin(a) * 180,
                        random.uniform(20, 160), 0.45, GOLD, random.uniform(2, 4)))


# ----------------------------------------------------------------------------
# 角色
# ----------------------------------------------------------------------------
class Fighter:
    def __init__(self, x, y, team, is_player=False, name=""):
        self.x, self.y, self.z = x, y, 0.0
        self.vx, self.vy, self.vz = 0.0, 0.0, 0.0
        self.team = team
        self.is_player = is_player
        self.name = name
        self.max_hp = 100.0
        self.hp = self.max_hp
        self.facing = 0.0
        self.move_speed = 225 if is_player else 150
        self.radius = 22
        self.cd = {"melee": 0.0, "gust": 0.0, "boom": 0.0, "hop": 0.0}
        self.cd_max = {"melee": 0.38, "gust": 4.0, "boom": 3.0, "hop": 1.6}
        self.anim = {"melee": 0.0, "gust": 0.0}
        self.hit_flash = 0.0
        self.stun = 0.0
        self.invuln = 0.0
        self.walk = 0.0
        self.ai_timer = random.uniform(0.6, 1.3)
        self.dead_t = 0.0
        self.afterimage = 0.0

    @property
    def main(self):
        return PLAYER_C if self.is_player else ENEMY_C

    @property
    def dark(self):
        return PLAYER_CD if self.is_player else ENEMY_CD

    def move(self, dx, dy, dt, game):
        n = math.hypot(dx, dy)
        if n < 0.001:
            return
        dx, dy = dx / n, dy / n
        sp = self.move_speed
        self.x += dx * sp * dt
        self.y += dy * sp * dt
        self.walk += sp * dt * 0.05
        self.afterimage = 0.12
        if not self.is_player:
            self.facing = math.atan2(dy, dx)

    def knock(self, ang, force, lift):
        self.vx += math.cos(ang) * force
        self.vy += math.sin(ang) * force
        if lift:
            self.vz += lift
            self.z = max(self.z, 1)

    def update(self, dt, game):
        for k in self.cd:
            if self.cd[k] > 0:
                self.cd[k] -= dt
        for k in self.anim:
            if self.anim[k] > 0:
                self.anim[k] -= dt
        if self.hit_flash > 0:
            self.hit_flash -= dt
        if self.stun > 0:
            self.stun -= dt
        if self.invuln > 0:
            self.invuln -= dt
        if self.afterimage > 0:
            self.afterimage -= dt

        self.x += self.vx * dt
        self.y += self.vy * dt
        d = math.exp(-4.2 * dt)
        self.vx *= d
        self.vy *= d

        if self.z > 0 or self.vz > 0:
            self.vz -= GRAVITY * dt
            self.z += self.vz * dt
            if self.z <= 0:
                self.z, self.vz = 0, 0

        dist = math.hypot(self.x, self.y)
        lim = ARENA_R - self.radius
        if dist > lim:
            self.x = self.x / dist * lim
            self.y = self.y / dist * lim
            self.vx *= 0.3
            self.vy *= 0.3

        if self.hp <= 0:
            self.z = max(0, self.z - 130 * dt)
            self.dead_t += dt

        if not self.is_player and self.hp > 0 and self.stun <= 0:
            self.ai(dt, game)

    def ai(self, dt, game):
        p = game.player
        dx, dy = p.x - self.x, p.y - self.y
        dist = math.hypot(dx, dy)
        self.facing = math.atan2(dy, dx)
        self.ai_timer -= dt
        if dist > 88:
            self.move(dx, dy, dt, game)
        elif dist < 56:
            self.move(-dx, -dy, dt, game)
        if self.ai_timer <= 0 and dist < 160:
            self.ai_timer = random.uniform(0.8, 1.5)
            r = random.random()
            if dist < 92 and r < 0.6:
                self.melee(game)
            elif r < 0.8:
                self.gust(game)
            else:
                self.boomerang(game)

    # ---- 技能 ----
    def melee(self, game):
        if self.cd["melee"] > 0 or self.stun > 0 or self.hp <= 0:
            return
        self.cd["melee"] = self.cd_max["melee"]
        self.anim["melee"] = 0.28
        self.do_hit(game, 82, math.radians(60), 10, 130, 30, GOLD)
        game.show_skill("J" if self.is_player else "", "斩击", "SLASH",
                        "快速挥击面前的敌人", self.is_player)
        for _ in range(8):
            a = self.facing + random.uniform(-0.6, 0.6)
            game.particles.append(Particle(
                self.x + math.cos(a) * 46, self.y + math.sin(a) * 46, 26,
                math.cos(a) * 160, math.sin(a) * 160, 40, 0.3, GOLD, 3, "spark"))

    def gust(self, game):
        if self.cd["gust"] > 0 or self.stun > 0 or self.hp <= 0:
            return
        self.cd["gust"] = self.cd_max["gust"]
        self.anim["gust"] = 0.55
        self.do_hit(game, 170, math.radians(58), 5, 600, 230, PLAYER_C)
        game.show_skill("Q" if self.is_player else "", "疾风", "GUST",
                        "吹飞敌人，并使回旋镖转向", self.is_player)
        game.shake = max(game.shake, 8)
        game.rings.append(RingFX(self.x, self.y, 20, rgba(PLAYER_C, 0.85), 20, 170, 0.55, 6))
        for b in game.boomerangs:
            if b.owner is not self:
                b.bend()
        for i in range(38):
            a = self.facing + random.uniform(-0.62, 0.62)
            sp = random.uniform(240, 480)
            game.particles.append(Particle(
                self.x + math.cos(a) * 26, self.y + math.sin(a) * 26, 20,
                math.cos(a) * sp, math.sin(a) * sp, random.uniform(-20, 90),
                random.uniform(0.3, 0.7), QColor("#bfe9ff"), random.uniform(2, 5),
                "wind", drag=0.7))

    def boomerang(self, game):
        if self.cd["boom"] > 0 or self.stun > 0 or self.hp <= 0:
            return
        self.cd["boom"] = self.cd_max["boom"]
        game.boomerangs.append(Boomerang(self, self.facing))
        game.show_skill("E" if self.is_player else "", "回旋镖", "BOOMERANG",
                        "掷出飞刃，命中后返回手中", self.is_player)

    def hop(self, game):
        if self.cd["hop"] > 0 or self.z > 0 or self.hp <= 0:
            return
        self.cd["hop"] = self.cd_max["hop"]
        self.vz = 440
        self.z = 1
        game.show_skill("⇧" if self.is_player else "", "跳跃", "HOP",
                        "借助风筝跃向空中", self.is_player)

    def do_hit(self, game, reach, half, dmg, knock, lift, color):
        hit = False
        for t in game.fighters:
            if t.team == self.team or t.hp <= 0:
                continue
            d = math.hypot(t.x - self.x, t.y - self.y)
            if d > reach or abs(t.z - self.z) > 56:
                continue
            a = math.atan2(t.y - self.y, t.x - self.x)
            if angdiff(a, self.facing) <= half:
                game.deal_damage(t, dmg, self.facing, knock, lift, color)
                hit = True
        if hit:
            game.shake = max(game.shake, 5)

    # ---- 绘制 ----
    def draw(self, p, game):
        sx, sy = project(self.x, self.y, self.z)
        sc = 1.32 + (self.y / ARENA_R) * 0.16
        dead = self.hp <= 0

        # 地面影子（不随高度移动）
        gx, gy = project(self.x, self.y, 0)
        sa = clamp(0.52 - self.z * 0.0022, 0.08, 0.52)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(14, 12, 10, int(sa * 255)))
        sw = (27 - min(self.z * 0.05, 12)) * sc
        # 原作聚光下有清晰拉长的投影：向右下方偏移
        p.drawEllipse(QRectF(gx - sw + 5, gy - sw * TILT * 0.8 + 4,
                             sw * 2, sw * 2 * TILT * 0.8))

        # 选中圈
        if not dead:
            pulse = 0.5 + 0.5 * math.sin(game.time * 4)
            ring = QColor(PLAYER_C if self.is_player else ENEMY_C)
            ring.setAlpha(int(150 + pulse * 80))
            p.setPen(QPen(ring, 3))
            p.setBrush(Qt.NoBrush)
            rw = 28 * sc
            p.drawEllipse(QRectF(gx - rw, gy - rw * TILT * 0.82, rw * 2, rw * 2 * TILT * 0.82))
            p.setPen(Qt.NoPen)

        # 残影
        if self.afterimage > 0 and not dead:
            p.setOpacity(self.afterimage * 1.6)
            self.draw_body(p, sx, sy, sc, game, ghost=True)
            p.setOpacity(1.0)

        p.save()
        p.translate(sx, sy)
        p.scale(sc, sc)
        if dead:
            p.setOpacity(clamp(1 - self.dead_t * 0.9, 0, 1))
            p.rotate(min(self.dead_t * 110, 80))
        if self.hit_flash > 0:
            p.setOpacity(0.75 + 0.25 * math.sin(self.hit_flash * 60))
        self.draw_body(p, 0, 0, 1.0, game)
        p.restore()

        # 原作血量显示在屏幕顶部 HUD，角色头顶不画血条

    # ---- 图片素材（AI 生成，贴近原作画风）----
    _sprites = {}

    @classmethod
    def _load_sprite(cls, key):
        if key in cls._sprites:
            return cls._sprites[key]
        import os
        name = "sprite_hero_blue.png" if key == "blue" else "sprite_hero_gold.png"
        base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
        fp = os.path.join(base, name)
        pm = QPixmap(fp) if os.path.exists(fp) else QPixmap()
        if pm.isNull():
            # 回退：尝试未裁剪版本
            fp2 = os.path.join(base, "hero_blue.png" if key == "blue" else "hero_gold.png")
            if os.path.exists(fp2):
                pm = QPixmap(fp2)
        cls._sprites[key] = pm
        return pm

    def draw_body(self, p, ox, oy, sc, game, ghost=False):
        """用 AI 生成的角色立绘贴图绘制，保留朝向/行走/攻击/受击等动态。"""
        p.save()
        p.translate(ox, oy)
        face = 1 if math.cos(self.facing) >= 0 else -1
        p.scale(face, 1)

        # 尺寸：脚底对齐原点，身体向上；随深度 sc 缩放
        # 金甲角色姿态更紧凑，单独放大以匹配蓝衣角色的视觉体量
        H = (118 if self.is_player else 132) * sc
        pm = self._load_sprite("blue" if self.is_player else "gold")
        if pm.isNull() or pm.height() <= 0:
            # 素材缺失时仍按程序化角色绘制，避免 H / 0 崩溃
            W = H * 0.62
        else:
            W = pm.width() * (H / pm.height())

        bob = math.sin(self.walk) * (1.6 if not ghost else 0)
        # 攻击时轻微前冲 + 缩放脉冲
        atk_scale = 1.0
        if self.anim["melee"] > 0:
            t = 1 - self.anim["melee"] / 0.28
            pulse = math.sin(t * math.pi)
            atk_scale = 1.0 + pulse * 0.10
            p.translate(pulse * 5, 0)
        if ghost:
            p.setOpacity(0.35)

        # 贴图：脚底在原点 -> 顶部在 -H
        p.translate(-W / 2, -H + bob)
        p.scale(atk_scale, atk_scale)
        if atk_scale != 1.0:
            p.translate(-W / 2 * (1 - 1 / atk_scale), -(-H + bob) * (1 - 1 / atk_scale))
        target = QRectF(0, 0, W, H)
        if pm.isNull() or pm.height() <= 0:
            self._draw_fallback_body(p, W, H)
        else:
            p.drawPixmap(target, pm, QRectF(0, 0, pm.width(), pm.height()))
        p.restore()

    def _draw_fallback_body(self, p, W, H):
        """无贴图时的程序化角色：脚底对齐原点，身体向上。"""
        p.save()
        main = QColor(self.main)
        dark = QColor(self.dark)
        skin = QColor("#f0c79b")

        # 披风/背后轮廓
        cape = QPolygonF([
            QPointF(W * 0.18, H * 0.38), QPointF(W * 0.82, H * 0.38),
            QPointF(W * 0.94, H * 0.88), QPointF(W * 0.50, H * 0.98),
            QPointF(W * 0.06, H * 0.88),
        ])
        p.setPen(Qt.NoPen)
        p.setBrush(rgba(dark, 0.85))
        p.drawPolygon(cape)

        # 双腿
        p.setBrush(dark)
        p.drawRoundedRect(QRectF(W * 0.30, H * 0.68, W * 0.14, H * 0.30), W * 0.06, W * 0.06)
        p.drawRoundedRect(QRectF(W * 0.56, H * 0.68, W * 0.14, H * 0.30), W * 0.06, W * 0.06)
        p.setBrush(QColor("#2b2b31"))
        p.drawRoundedRect(QRectF(W * 0.26, H * 0.92, W * 0.20, H * 0.08), W * 0.04, W * 0.04)
        p.drawRoundedRect(QRectF(W * 0.54, H * 0.92, W * 0.20, H * 0.08), W * 0.04, W * 0.04)

        # 身体与腰带
        body = QLinearGradient(0, H * 0.28, 0, H * 0.72)
        body.setColorAt(0, main)
        body.setColorAt(1, dark)
        p.setBrush(body)
        p.drawRoundedRect(QRectF(W * 0.22, H * 0.30, W * 0.56, H * 0.42), W * 0.18, W * 0.14)
        p.setBrush(GOLD)
        p.drawRect(QRectF(W * 0.22, H * 0.63, W * 0.56, H * 0.05))

        # 手臂
        arm = QPen(QColor(self.dark), max(2.0, W * 0.10), Qt.SolidLine, Qt.RoundCap)
        p.setPen(arm)
        p.drawLine(QPointF(W * 0.28, H * 0.40), QPointF(W * 0.12, H * 0.60))
        p.drawLine(QPointF(W * 0.72, H * 0.40), QPointF(W * 0.90, H * 0.56))

        # 头部
        p.setPen(Qt.NoPen)
        p.setBrush(skin)
        p.drawEllipse(QRectF(W * 0.33, H * 0.06, W * 0.34, H * 0.26))
        p.setBrush(dark)
        p.drawEllipse(QRectF(W * 0.31, H * 0.045, W * 0.38, H * 0.12))
        p.setBrush(QColor("#202028"))
        p.drawEllipse(QRectF(W * 0.44, H * 0.16, W * 0.045, H * 0.045))
        p.drawEllipse(QRectF(W * 0.56, H * 0.16, W * 0.045, H * 0.045))

        # 武器：蓝方持盾，金方持剑
        if self.is_player:
            p.setBrush(rgba(main, 0.9))
            p.setPen(QPen(GOLD, max(1.5, W * 0.035)))
            p.drawEllipse(QRectF(W * 0.02, H * 0.50, W * 0.22, H * 0.20))
        else:
            p.setPen(QPen(QColor("#d8dde6"), max(2.0, W * 0.05)))
            p.drawLine(QPointF(W * 0.88, H * 0.56), QPointF(W * 1.06, H * 0.16))
            p.setPen(QPen(GOLD, max(2.0, W * 0.07)))
            p.drawLine(QPointF(W * 0.84, H * 0.58), QPointF(W * 0.92, H * 0.54))
        p.restore()

    def draw_healthbar(self, p, x, y, w):
        h = 5
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 180))
        p.drawRoundedRect(QRectF(x - w / 2 - 2, y - 2, w + 4, h + 4), 3, 3)
        r = clamp(self.hp / self.max_hp, 0, 1)
        g = QLinearGradient(x - w / 2, 0, x + w / 2, 0)
        g.setColorAt(0, self.dark)
        g.setColorAt(1, self.main)
        p.setBrush(g)
        if r > 0:
            p.drawRoundedRect(QRectF(x - w / 2, y, w * r, h), 2, 2)


# ----------------------------------------------------------------------------
# 游戏
# ----------------------------------------------------------------------------
class Game(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(WIN_W, WIN_H)
        self.setWindowTitle("伪3D 竞技场战斗 · Brawlhalla 风格")
        self.setMouseTracking(True)
        self.f = QFont(FONT, 12)
        self.fb = QFont(FONT, 17, QFont.Bold)
        self.ft = QFont(FONT, 42, QFont.Bold)
        self.keys = set()
        self.mouse = QPointF(WIN_W / 2, WIN_H / 2)
        self.state = "title"
        self.time = 0.0
        self.shake = 0.0
        self.result = ""
        self.skill_ui = None
        self.reset()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(16)
        self.last = time.perf_counter()

    def reset(self):
        self.player = Fighter(-130, 80, "blue", True, "你")
        self.enemy = Fighter(140, -70, "red", False, "影武者")
        self.fighters = [self.player, self.enemy]
        self.particles, self.rings, self.texts, self.boomerangs = [], [], [], []
        self.shake = 0.0
        self.result = ""
        self.skill_ui = None
        # 预生成的砖缝随机偏移（每圈错位）
        random.seed(7)
        self.brick_seed = [random.random() for _ in range(20)]

    def show_skill(self, key, cn, en, desc, important):
        self.skill_ui = {"key": key, "cn": cn, "en": en, "desc": desc,
                         "life": 2.6, "max": 2.6, "important": important}

    # ---- 输入 ----
    def keyPressEvent(self, e):
        k = e.key()
        self.keys.add(k)
        if k == Qt.Key_R:
            self.reset()
            self.state = "playing"
            return
        if self.state == "title":
            self.state = "playing"
            return
        if self.state != "playing":
            return
        if k in (Qt.Key_J,):
            self.player.melee(self)
        elif k in (Qt.Key_Q, Qt.Key_K):
            self.player.gust(self)
        elif k in (Qt.Key_E, Qt.Key_L):
            self.player.boomerang(self)
        elif k in (Qt.Key_Shift,):
            self.player.hop(self)

    def keyReleaseEvent(self, e):
        self.keys.discard(e.key())

    def mouseMoveEvent(self, e):
        self.mouse = QPointF(e.position())

    def mousePressEvent(self, e):
        if self.state == "title":
            self.state = "playing"
            return
        if self.state == "over":
            self.reset()
            self.state = "playing"
            return
        if self.state == "playing":
            if e.button() == Qt.LeftButton:
                self.player.melee(self)
            elif e.button() == Qt.RightButton:
                self.player.boomerang(self)
            elif e.button() == Qt.MiddleButton:
                self.player.gust(self)

    def tick(self):
        now = time.perf_counter()
        dt = min(now - self.last, 0.05)
        self.last = now
        self.time += dt
        if self.state == "playing":
            self.update_world(dt)
        else:
            for p in self.particles:
                p.update(dt)
        if self.skill_ui:
            self.skill_ui["life"] -= dt
            if self.skill_ui["life"] <= 0:
                self.skill_ui = None
        if self.shake > 0:
            self.shake = max(0, self.shake - dt * 28)
        self.update()

    def update_world(self, dt):
        p = self.player
        dx = dy = 0
        if Qt.Key_A in self.keys or Qt.Key_Left in self.keys:
            dx -= 1
        if Qt.Key_D in self.keys or Qt.Key_Right in self.keys:
            dx += 1
        if Qt.Key_W in self.keys or Qt.Key_Up in self.keys:
            dy -= 1
        if Qt.Key_S in self.keys or Qt.Key_Down in self.keys:
            dy += 1
        if dx or dy and p.stun <= 0:
            p.move(dx, dy, dt, self)

        wx = self.mouse.x() - CX
        wy = (self.mouse.y() - CY) / TILT
        if math.hypot(wx - p.x, wy - p.y) > 8:
            p.facing = math.atan2(wy - p.y, wx - p.x)

        for f in self.fighters:
            f.update(dt, self)
        for b in self.boomerangs[:]:
            b.update(dt, self)
            if b.life <= 0:
                self.boomerangs.remove(b)
        for pa in self.particles[:]:
            pa.update(dt)
            if pa.life <= 0:
                self.particles.remove(pa)
        for r in self.rings[:]:
            r.update(dt)
            if r.life <= 0:
                self.rings.remove(r)
        for t in self.texts[:]:
            t.update(dt)
            if t.life <= 0:
                self.texts.remove(t)

        # 行走尘土
        if dx or dy and p.z == 0 and random.random() < 0.4:
            self.particles.append(Particle(
                p.x, p.y, 4, random.uniform(-30, 30), random.uniform(-30, 30), 20,
                0.35, rgba(CREAM, 0.9), 3, "spark", grav=120))

        if self.enemy.hp <= 0 and self.enemy.dead_t > 1.2:
            self.state, self.result = "over", "胜  利"
        elif self.player.hp <= 0 and self.player.dead_t > 1.2:
            self.state, self.result = "over", "败  北"

    def deal_damage(self, target, dmg, ang=0, knock=0, lift=0, color=None):
        if target.hp <= 0 or target.invuln > 0:
            return
        target.hp = max(0, target.hp - dmg)
        target.hit_flash = 0.14
        target.stun = 0.16
        target.knock(ang, knock, lift)
        self.texts.append(DamageText(target.x, target.y, target.z + 78,
                                     f"-{int(dmg)}", color or QColor("#ffffff")))
        self.rings.append(RingFX(target.x, target.y, target.z + 20,
                                 rgba(color or QColor("#ffffff"), 0.8), 6, 46, 0.35, 4))
        for _ in range(10):
            a = random.random() * math.tau
            sp = random.uniform(70, 230)
            self.particles.append(Particle(
                target.x, target.y, target.z + 32, math.cos(a) * sp, math.sin(a) * sp,
                random.uniform(50, 200), 0.45, color or QColor("#ffffff"),
                random.uniform(2, 4), "spark", grav=520))

    # ================= 绘制 =================
    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing)
            p.setFont(self.f)
            if self.shake > 0:
                p.translate(random.uniform(-self.shake, self.shake),
                            random.uniform(-self.shake, self.shake))

            self.build_static_scene()   # 构建/复用静态场景缓存
            p.drawPixmap(0, 0, self.static_scene)
            # 背景素材已内置聚光与暗场氛围
            # 火焰已包含在背景素材中

            drawables = []
            for f in self.fighters:
                drawables.append((f.y, 0, lambda p, f=f: f.draw(p, self)))
            for b in self.boomerangs:
                drawables.append((b.y, 1, lambda p, b=b: self.draw_boomerang(p, b)))
            for r in self.rings:
                drawables.append((r.y, 2, lambda p, r=r: self.draw_ring(p, r)))
            for pa in self.particles:
                drawables.append((pa.y, 3, lambda p, pa=pa: self.draw_particle(p, pa)))
            drawables.sort(key=lambda d: (d[0], d[1]))
            for _, _, fn in drawables:
                fn(p)

            for t in self.texts:
                self.draw_damage_text(p, t)

            self.draw_hud(p)
            self.draw_skill_ui(p)
            if self.state == "title":
                self.draw_title(p)
            elif self.state == "over":
                self.draw_over(p)
        finally:
            # 即使绘制中途抛异常，也必须结束 painter，否则 Qt 会报
            # "QBackingStore::endPaint() called with active painter"
            if p.isActive():
                p.end()

    # ================= 光照（暗场 + 聚光灯） =================
    def draw_lighting(self, p):
        """原作氛围：暗场，一束暖色聚光灯打在场地中央，四周压暗。
        角色/特效在光之后绘制，因此保持明亮清晰。"""
        # 聚光中心：两角色中点，略偏场地上方（原作聚光打在战斗区）
        if self.fighters:
            ax, ay = self.fighters[0].x, self.fighters[0].y
            bx, by = self.fighters[1].x, self.fighters[1].y
            mx, my = (ax + bx) / 2, (ay + by) / 2 - 30
        else:
            mx, my = 0, -30
        lx, ly = project(mx, my, 0)

        p.save()
        # 1) 聚光：中性偏暖白，聚焦光斑
        lr = ARENA_R * 0.92
        warm = QRadialGradient(QPointF(lx, ly), lr)
        warm.setColorAt(0.00, QColor(255, 248, 228, 92))
        warm.setColorAt(0.38, QColor(250, 238, 208, 54))
        warm.setColorAt(0.74, QColor(220, 205, 175, 14))
        warm.setColorAt(1.00, QColor(150, 140, 120, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(warm)
        p.drawEllipse(QRectF(lx - lr, ly - lr * TILT, lr * 2, lr * 2 * TILT))

        # 2) 暗角：光斑之外明显压暗，场地边缘进入柔和暗部
        dark = QRadialGradient(QPointF(lx, ly), ARENA_R * 1.4)
        dark.setColorAt(0.00, QColor(10, 12, 22, 0))
        dark.setColorAt(0.26, QColor(10, 12, 22, 8))
        dark.setColorAt(0.42, QColor(8, 10, 20, 72))
        dark.setColorAt(0.62, QColor(6, 8, 16, 152))
        dark.setColorAt(1.00, QColor(4, 6, 12, 212))
        p.setBrush(dark)
        p.drawRect(QRectF(0, 0, WIN_W, WIN_H))

        # 3) 屏幕四角再压一层暗角
        vg = QRadialGradient(QPointF(WIN_W / 2, WIN_H / 2), WIN_W * 0.72)
        vg.setColorAt(0.0, QColor(0, 0, 0, 0))
        vg.setColorAt(0.65, QColor(0, 0, 0, 0))
        vg.setColorAt(1.0, QColor(0, 0, 0, 150))
        p.setBrush(vg)
        p.drawRect(QRectF(0, 0, WIN_W, WIN_H))
        p.restore()

    # ================= 静态场景（QPixmap 缓存） =================
    def build_static_scene(self):
        if getattr(self, "static_scene", None) is not None:
            return
        import os
        fp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "arena_bg.png")
        bg = QPixmap(fp)
        pm = QPixmap(WIN_W, WIN_H)
        pm.fill(Qt.black)
        if not bg.isNull():
            p = QPainter(pm)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            # 缩放铺满窗口（保持宽高比，居中裁切）
            br = bg.width() / bg.height()
            wr = WIN_W / WIN_H
            if br > wr:
                h = WIN_H; w = int(h * br)
            else:
                w = WIN_W; h = int(w / br)
            p.drawPixmap(QRectF((WIN_W - w) / 2, (WIN_H - h) / 2, w, h), bg,
                         QRectF(0, 0, bg.width(), bg.height()))
            p.end()
        else:
            # 回退到手绘场景
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.setFont(self.f)
            self.draw_venue(p)
            self.draw_arena(p)
            self.draw_rope(p)
            self.draw_braziers_static(p)
            p.end()
        self.static_scene = pm

    def draw_venue(self, p):
        # 深蓝黑色环境（竞技场外的地面/虚空）
        g = QLinearGradient(0, 0, 0, WIN_H)
        g.setColorAt(0, QColor("#181c2b"))
        g.setColorAt(0.5, QColor("#121624"))
        g.setColorAt(1, QColor("#0a0d16"))
        p.setPen(Qt.NoPen)
        p.fillRect(QRectF(0, 0, WIN_W, WIN_H), g)

        # 地面石板暗纹（竞技场外的深色地砖，隐约可见）
        rng = random.Random(21)
        p.setPen(QPen(QColor(45, 52, 72, 55), 1))
        p.setBrush(Qt.NoBrush)
        for gy in range(70, WIN_H, 66):
            for gx in range(-40, WIN_W + 40, 96):
                ox = (gy // 66 % 2) * 48
                p.drawRect(QRectF(gx + ox, gy, 94, 62))
        p.setPen(Qt.NoPen)

        # 顶部一段段独立帘幕
        self.draw_curtain(p)
        # 右侧石质看台
        self.draw_balcony(p)

        # 竞技场落地阴影（投在深蓝黑地面上）
        sh = QRadialGradient(QPointF(CX, CY + 30), ARENA_R * 1.35)
        sh.setColorAt(0, QColor(0, 0, 0, 200))
        sh.setColorAt(1, QColor(0, 0, 0, 0))
        p.setBrush(sh)
        p.drawEllipse(QRectF(CX - ARENA_R - 60, CY - ARENA_R * TILT,
                             (ARENA_R + 60) * 2, ARENA_R * TILT * 2 + 80))

    def draw_curtain(self, p):
        """顶部一段段独立的红色帘幕（带金边流苏），段间露出深色地面"""
        seg_w = 168
        gap = 14
        x = -30
        idx = 0
        while x < WIN_W + 40:
            cw = seg_w + (idx % 3 - 1) * 22
            drop = 74 + (idx % 2) * 12
            # 帘幕主体
            g = QLinearGradient(x, 0, x, drop)
            g.setColorAt(0, QColor("#521217"))
            g.setColorAt(0.5, QColor("#8e2529"))
            g.setColorAt(1, QColor("#63191d"))
            p.setPen(Qt.NoPen)
            p.setBrush(g)
            path = QPainterPath()
            path.moveTo(x, 0)
            path.lineTo(x + cw, 0)
            path.lineTo(x + cw, drop - 10)
            # 底缘波浪
            folds = 5
            for k in range(folds, -1, -1):
                fx = x + cw * k / folds
                fy = drop - 10 + (7 if k % 2 == 0 else 0)
                path.lineTo(fx, fy)
            path.closeSubpath()
            p.drawPath(path)

            # 垂直褶皱明暗
            for k in range(folds):
                fx = x + cw * k / folds
                fg = QLinearGradient(fx, 0, fx + cw / folds, 0)
                fg.setColorAt(0, rgba("#380b0f", 0.7))
                fg.setColorAt(0.5, rgba("#b03a3c", 0.22))
                fg.setColorAt(1, rgba("#380b0f", 0.7))
                p.setBrush(fg)
                p.drawRect(QRectF(fx, 0, cw / folds, drop - 8))

            # 金色装饰带
            p.setBrush(QColor("#7a5a22"))
            p.drawRect(QRectF(x, drop - 20, cw, 6))
            p.setBrush(GOLD_D)
            p.drawRect(QRectF(x, drop - 20, cw, 2))
            p.setBrush(GOLD)
            for gx in range(int(x) + 8, int(x + cw), 22):
                p.drawPolygon(QPolygonF([
                    QPointF(gx, drop - 19), QPointF(gx + 4, drop - 17),
                    QPointF(gx, drop - 15), QPointF(gx - 4, drop - 17)
                ]))

            # 厚流苏束
            for tx in range(int(x) + 3, int(x + cw), 11):
                p.setBrush(QColor("#a97c2e"))
                p.drawRect(QRectF(tx - 4, drop - 14, 8, 5))
                for k in range(3):
                    p.setBrush(QColor("#c99a3f") if k != 1 else GOLD)
                    p.drawRect(QRectF(tx - 4 + k * 3, drop - 9, 2.2, 16 + (k % 2) * 3))
                    p.drawEllipse(QRectF(tx - 4 + k * 3, drop + 6 + (k % 2) * 3, 2.6, 3))

            x += cw + gap
            idx += 1

    def draw_balcony(self, p):
        x0 = 946
        w = WIN_W - x0

        # 石质看台主体（暖灰石材，带纵向渐变）
        sg = QLinearGradient(x0, 0, WIN_W, 0)
        sg.setColorAt(0, QColor("#5a534b"))
        sg.setColorAt(0.5, QColor("#46403a"))
        sg.setColorAt(1, QColor("#38332e"))
        p.setPen(Qt.NoPen)
        p.setBrush(sg)
        p.drawRect(QRectF(x0, 96, w, 320))

        # 水平线脚（分层）
        for y, hh in ((96, 12), (150, 8), (250, 9), (350, 12), (400, 10)):
            p.setBrush(QColor("#6a6057"))
            p.drawRect(QRectF(x0, y, w, hh))
            p.setBrush(QColor("#2e2925"))
            p.drawRect(QRectF(x0, y + hh, w, 4))

        # 壁柱
        col_xs = [x0 + 6, x0 + 100, x0 + 200, x0 + 300]
        for cx in col_xs:
            cg = QLinearGradient(cx, 0, cx + 18, 0)
            cg.setColorAt(0, QColor("#4a443e"))
            cg.setColorAt(0.5, QColor("#72685e"))
            cg.setColorAt(1, QColor("#3d3833"))
            p.setBrush(cg)
            p.drawRect(QRectF(cx, 96, 18, 320))
            # 柱头柱础
            p.setBrush(QColor("#7a7066"))
            p.drawRect(QRectF(cx - 5, 96, 28, 12))
            p.drawRect(QRectF(cx - 5, 404, 28, 10))

        # 两层拱龛（每层在壁柱之间）
        rng = random.Random(3)
        for row, (ay, ah) in enumerate(((162, 84), (262, 84))):
            for ci in range(3):
                ax = x0 + 22 + ci * 100
                aw = 76
                # 拱龛凹入（深蓝黑）
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#161428"))
                arch = QPainterPath()
                arch.moveTo(ax, ay + ah)
                arch.lineTo(ax, ay + 30)
                arch.arcTo(QRectF(ax, ay - 6, aw, 60), 180, 180)
                arch.lineTo(ax + aw, ay + ah)
                arch.closeSubpath()
                p.drawPath(arch)
                # 拱顶红色小帷幔
                p.setBrush(QColor("#7a2024"))
                val = QPainterPath()
                val.moveTo(ax, ay + 6)
                val.quadTo(ax + aw * 0.25, ay + 20, ax + aw * 0.5, ay + 8)
                val.quadTo(ax + aw * 0.75, ay + 20, ax + aw, ay + 6)
                val.lineTo(ax + aw, ay - 4)
                val.lineTo(ax, ay - 4)
                val.closeSubpath()
                p.drawPath(val)
                p.setBrush(GOLD_D)
                p.drawRect(QRectF(ax, ay + 6, aw, 2))
                # 观众剪影（蓝紫，举手欢呼）
                for r in range(2):
                    for c in range(5):
                        px = ax + 7 + c * 13 + (r % 2) * 4
                        py = ay + 30 + r * 24
                        tone = rng.choice(["#34314f", "#3d3a5c", "#2c2a44", "#464268"])
                        p.setBrush(QColor(tone))
                        p.drawEllipse(QRectF(px, py, 8, 8))                 # 头
                        p.drawPolygon(QPolygonF([                            # 身体
                            QPointF(px + 1, py + 7), QPointF(px + 9, py + 7),
                            QPointF(px + 11, py + 20), QPointF(px - 1, py + 20)
                        ]))
                        if rng.random() < 0.5:                               # 举手
                            p.setPen(QPen(QColor(tone), 3))
                            p.drawLine(QPointF(px + 2, py + 11),
                                       QPointF(px - 3 + rng.random() * 4, py - 4))
                            p.setPen(Qt.NoPen)
                # 拱龛石边框
                p.setPen(QPen(QColor("#61594f"), 4))
                p.setBrush(Qt.NoBrush)
                p.drawPath(arch)
                p.setPen(Qt.NoPen)

        # 青铜烛台（墙上）
        self.draw_candle_static(p, x0 + 96, 140)
        self.draw_candle_static(p, x0 + 196, 240)
        self.draw_candle_static(p, WIN_W - 22, 140)

    def draw_candle_static(self, p, x, y):
        # 壁座
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#6b5a34"))
        p.drawEllipse(QRectF(x - 6, y + 12, 12, 8))
        p.setBrush(GOLD_D)
        p.drawRect(QRectF(x - 2, y, 4, 14))
        # 横臂
        p.drawRect(QRectF(x - 13, y - 2, 26, 3))
        # 三支蜡烛
        for dx in (-12, 0, 12):
            p.setBrush(QColor("#d8cba8"))
            p.drawRect(QRectF(x + dx - 2, y - 9, 4, 8))

    def draw_arena(self, p):
        def er(cyo, r):
            return QRectF(CX - r, CY + cyo - r * TILT, r * 2, r * 2 * TILT)

        # 落地阴影
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 130))
        p.drawEllipse(er(RIM + 14, ARENA_R + 18))

        # 底座石雕
        self.draw_pedestal(p)

        # 侧壁：双色石砖砌筑
        self.draw_side_wall(p, er)

        # 顶面底色
        top = QRadialGradient(QPointF(CX - 70, CY - 70), ARENA_R * 1.3)
        top.setColorAt(0, QColor("#f7ecd4"))
        top.setColorAt(0.65, CREAM)
        top.setColorAt(1, CREAM_D)
        p.setBrush(top)
        p.setPen(QPen(QColor("#7d6a4f"), 2))
        p.drawEllipse(er(0, ARENA_R))

        # 逐块绘制放射状梯形石砖
        self.draw_floor_tiles(p)

        # 聚光（左上偏亮）
        glow = QRadialGradient(QPointF(CX - 90, CY - 80), ARENA_R * 1.15)
        glow.setColorAt(0, QColor(255, 248, 222, 40))
        glow.setColorAt(0.6, QColor(255, 248, 222, 10))
        glow.setColorAt(1, QColor(255, 248, 222, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(er(0, ARENA_R - 2))

        # 边缘暗角
        vig = QRadialGradient(QPointF(CX, CY), ARENA_R)
        vig.setColorAt(0.82, QColor(60, 45, 25, 0))
        vig.setColorAt(1, QColor(60, 45, 25, 55))
        p.setBrush(vig)
        p.drawEllipse(er(0, ARENA_R - 1))

    def draw_floor_tiles(self, p):
        """逐块绘制石砖：色差 + 深砖缝 + 边缘高光/阴影"""
        rng = random.Random(11)
        rings = 10
        r_in = 44
        for ri in range(rings):
            r0 = r_in + (ARENA_R - r_in) * ri / rings
            r1 = r_in + (ARENA_R - r_in) * (ri + 1) / rings
            n = max(10, int(math.tau * (r0 + r1) * 0.5 / 46))
            offset = (ri % 2) * 0.5
            gap = 0.006
            for j in range(n):
                a0 = math.tau * (j + offset) / n + gap
                a1 = math.tau * (j + 1 + offset) / n - gap
                # 构造梯形砖块（弧边用 3 段近似）
                pts = []
                for k in range(4):
                    a = lerp(a0, a1, k / 3)
                    pts.append(project(math.cos(a) * r1, math.sin(a) * r1))
                for k in range(3, -1, -1):
                    a = lerp(a0, a1, k / 3)
                    pts.append(project(math.cos(a) * r0, math.sin(a) * r0))
                poly = QPolygonF([QPointF(x, y) for x, y in pts])

                # 每块砖细微色差（暖米色）
                v = rng.randint(-10, 8)
                base = QColor(239 + v, 226 + v, 198 + v)
                p.setPen(Qt.NoPen)
                p.setBrush(base)
                p.drawPolygon(poly)

                # 深砖缝
                p.setPen(QPen(QColor(122, 102, 74, 170), 1.1))
                p.setBrush(Qt.NoBrush)
                p.drawPolygon(poly)

                # 内弧高光（靠中心一侧受光）
                hi_pts = []
                lo_pts = []
                for k in range(4):
                    a = lerp(a0, a1, k / 3)
                    hi_pts.append(QPointF(*project(math.cos(a) * r0, math.sin(a) * r0)))
                    lo_pts.append(QPointF(*project(math.cos(a) * r1, math.sin(a) * r1)))
                p.setPen(QPen(rgba("#fffaf0", 0.42), 1.1))
                p.drawPolyline(QPolygonF(hi_pts))
                p.setPen(QPen(rgba("#7a6544", 0.32), 1.1))
                p.drawPolyline(QPolygonF(lo_pts))

        # 中心密集小同心圆
        p.setBrush(Qt.NoBrush)
        for i in range(1, 4):
            p.setPen(QPen(QColor(122, 102, 74, 160), 1.1))
            r = 44 * i / 4
            p.drawEllipse(QRectF(CX - r, CY - r * TILT, r * 2, r * 2 * TILT))
        p.setPen(QPen(rgba(GOLD, 0.55), 1.4))
        p.drawEllipse(QRectF(CX - 16, CY - 16 * TILT, 32, 32 * TILT))

    def draw_side_wall(self, p, er):
        # 底层椭圆（深色）
        side = QLinearGradient(0, CY, 0, CY + ARENA_R * TILT + RIM + 20)
        side.setColorAt(0, QColor("#8f7f64"))
        side.setColorAt(1, QColor("#4a3e2c"))
        p.setPen(Qt.NoPen)
        p.setBrush(side)
        p.drawEllipse(er(RIM + 4, ARENA_R))

        # 两层石砖（沿椭圆边缘逐块）
        rng = random.Random(5)
        for layer in range(2):
            cyo = RIM * (layer + 1) / 2.4
            r = ARENA_R - 1
            n = 96
            for i in range(n):
                if math.sin(math.tau * i / n) > 0.12:  # 只画可见的前半圈
                    continue
                a0 = math.tau * i / n + 0.003
                a1 = math.tau * (i + 1) / n - 0.003
                x0 = CX + math.cos(a0) * r
                x1 = CX + math.cos(a1) * r
                y0 = CY + math.sin(a0) * r * TILT + cyo
                y1 = CY + math.sin(a1) * r * TILT + cyo
                v = rng.randint(-12, 10)
                c = QColor(122 + v, 108 + v, 86 + v) if layer == 0 else QColor(104 + v, 92 + v, 72 + v)
                p.setBrush(c)
                p.setPen(QPen(QColor(58, 48, 34), 0.9))
                p.drawPolygon(QPolygonF([
                    QPointF(x0, y0 - RIM / 2.6), QPointF(x1, y1 - RIM / 2.6),
                    QPointF(x1, y1 + RIM / 2.6), QPointF(x0, y0 + RIM / 2.6)
                ]))

        # 檐口压顶（顶面边缘一圈浅色厚边）
        p.setPen(QPen(QColor("#6b5a42"), 2))
        p.setBrush(QColor("#cbb894"))
        p.drawEllipse(er(0, ARENA_R))
        p.setPen(QPen(rgba("#fff6e0", 0.5), 2))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(er(0, ARENA_R - 3))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#a8977a"))
        p.drawEllipse(er(5, ARENA_R - 2))


    def draw_pedestal(self, p):
        """底座：一排紧密排列的卷发人面石雕 + 托举的巨型石手臂"""
        cy = CY + ARENA_R * TILT + 12
        # 底座主体暗带
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#403a30"))
        p.drawEllipse(QRectF(CX - ARENA_R + 20, cy - 6,
                             (ARENA_R - 20) * 2, 54))

        # 一排卷发人面石雕（沿弧线排列）
        n = 15
        for i in range(n):
            a = math.pi * (i + 0.5) / n          # 下半圈 0..pi
            px = CX + math.cos(a) * (ARENA_R - 26)
            py = cy + 4 + math.sin(a) * 15
            self.draw_stone_mask(p, px, py, 1.0 - abs(math.cos(a)) * 0.12)

        # 托举竞技场的巨型石手臂（左右两侧）
        self.draw_stone_arm(p, CX - ARENA_R + 14, cy + 20, -1)
        self.draw_stone_arm(p, CX + ARENA_R - 14, cy + 20, 1)

    def draw_stone_mask(self, p, x, y, s):
        """卷发人面石雕头像"""
        # 卷发（一圈发卷）
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#8d8271"))
        for i in range(10):
            a = math.tau * i / 10
            cx = x + math.cos(a) * 15 * s
            cy = y + math.sin(a) * 13 * s
            p.drawEllipse(QRectF(cx - 6 * s, cy - 6 * s, 12 * s, 12 * s))
        # 面部
        p.setBrush(QColor("#a29887"))
        p.drawEllipse(QRectF(x - 12 * s, y - 10 * s, 24 * s, 24 * s))
        # 眉骨/眼窝阴影
        p.setBrush(QColor("#7d7364"))
        p.drawEllipse(QRectF(x - 10 * s, y - 4 * s, 8 * s, 5 * s))
        p.drawEllipse(QRectF(x + 2 * s, y - 4 * s, 8 * s, 5 * s))
        p.setBrush(QColor("#3c352c"))
        p.drawEllipse(QRectF(x - 7 * s, y - 3 * s, 3 * s, 3 * s))
        p.drawEllipse(QRectF(x + 4 * s, y - 3 * s, 3 * s, 3 * s))
        # 鼻、嘴
        p.setBrush(QColor("#867c6c"))
        p.drawPolygon(QPolygonF([
            QPointF(x, y - 2 * s), QPointF(x - 3 * s, y + 6 * s),
            QPointF(x + 3 * s, y + 6 * s)
        ]))
        p.setBrush(QColor("#4a4238"))
        p.drawEllipse(QRectF(x - 5 * s, y + 9 * s, 10 * s, 3 * s))

    def draw_stone_arm(self, p, x, y, side):
        """托举竞技场的巨型石手臂（手掌握住边缘，臂向下延伸）"""
        # 前臂
        p.setPen(Qt.NoPen)
        ag = QLinearGradient(x - 20, 0, x + 20, 0)
        ag.setColorAt(0, QColor("#5c5446"))
        ag.setColorAt(0.5, QColor("#8b806d"))
        ag.setColorAt(1, QColor("#4e4739"))
        p.setBrush(ag)
        arm = QPainterPath()
        arm.moveTo(x - 16, y + 10)
        arm.quadTo(x - 20, y + 40, x - 12, y + 70)
        arm.lineTo(x + 14, y + 70)
        arm.quadTo(x + 18, y + 38, x + 14, y + 6)
        arm.closeSubpath()
        p.drawPath(arm)
        # 手掌（握住竞技场边缘）
        p.setBrush(QColor("#948a76"))
        p.drawEllipse(QRectF(x - 17, y - 14, 34, 30))
        # 手指（弯曲扣住边缘）
        for i in range(4):
            fx = x - 13 + i * 8
            p.setBrush(QColor("#a19580"))
            p.drawEllipse(QRectF(fx - 2, y - 20 + (i % 2) * 3, 7, 16))
        # 肌肉线条
        p.setPen(QPen(QColor("#6a6151"), 2))
        p.setBrush(Qt.NoBrush)
        p.drawLine(QPointF(x - 6, y + 22), QPointF(x - 9, y + 44))
        p.drawLine(QPointF(x + 6, y + 24), QPointF(x + 8, y + 44))
        p.setPen(Qt.NoPen)

    def draw_rope(self, p):
        ang = math.radians(34)
        ex, ey = math.cos(ang) * ARENA_R, math.sin(ang) * ARENA_R
        x1, y1 = project(-ex, -ey, 2)
        x2, y2 = project(ex, ey, 2)

        # 绳索阴影
        p.setPen(QPen(QColor(60, 48, 28, 110), 12))
        p.drawLine(QPointF(x1, y1 + 3), QPointF(x2, y2 + 3))
        # 麻绳主体（粗）
        p.setPen(QPen(QColor("#9a7b42"), 10))
        p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        p.setPen(QPen(ROPE, 7))
        p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        # 绞纹
        p.setPen(QPen(QColor("#7a5f30"), 2))
        steps = 90
        for i in range(steps + 1):
            t = i / steps
            px = lerp(x1, x2, t)
            py = lerp(y1, y2, t) + math.sin(t * math.tau * 30) * 4
            if i > 0:
                ppx = lerp(x1, x2, (i - 1) / steps)
                ppy = lerp(y1, y2, (i - 1) / steps) + math.sin((i - 1) / steps * math.tau * 30) * 4
                p.drawLine(QPointF(ppx, ppy), QPointF(px, py))
        # 两端绞盘
        for x, y in ((x1, y1), (x2, y2)):
            p.setPen(QPen(GOLD_D, 2))
            p.setBrush(QColor("#6b5426"))
            p.drawEllipse(QRectF(x - 15, y - 9, 30, 18))
            p.setBrush(GOLD)
            p.drawEllipse(QRectF(x - 11, y - 6, 22, 12))
            p.setBrush(GOLD_D)
            p.drawEllipse(QRectF(x - 4, y - 3, 8, 6))

    def draw_braziers_static(self, p):
        for a in (math.radians(22), math.radians(158),
                  math.radians(202), math.radians(338)):
            wx, wy = math.cos(a) * (ARENA_R - 18), math.sin(a) * (ARENA_R - 18)
            x, y = project(wx, wy, 0)
            # 支架
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#4a3a20"))
            p.drawPolygon(QPolygonF([
                QPointF(x - 3, y - 6), QPointF(x + 3, y - 6),
                QPointF(x + 9, y + 6), QPointF(x - 9, y + 6)
            ]))
            # 金色桶盆
            bg = QLinearGradient(x - 12, 0, x + 12, 0)
            bg.setColorAt(0, GOLD_D)
            bg.setColorAt(0.5, GOLD)
            bg.setColorAt(1, GOLD_D)
            p.setBrush(bg)
            p.setPen(QPen(QColor("#6b4f1c"), 1))
            p.drawEllipse(QRectF(x - 13, y - 16, 26, 12))
            p.setBrush(QColor("#7a5a24"))
            p.drawEllipse(QRectF(x - 10, y - 17, 20, 7))
            # 桶箍
            p.setPen(QPen(GOLD_D, 1.5))
            p.drawLine(QPointF(x - 12, y - 9), QPointF(x + 12, y - 9))

    def draw_fires(self, p):
        # 火盆火焰
        for a in (math.radians(22), math.radians(158),
                  math.radians(202), math.radians(338)):
            wx, wy = math.cos(a) * (ARENA_R - 18), math.sin(a) * (ARENA_R - 18)
            x, y = project(wx, wy, 0)
            self.draw_flame(p, x, y - 18, 1.0, a)
        # 烛台火焰
        for x, y in ((946 + 96, 140), (946 + 196, 240), (WIN_W - 22, 140)):
            for dx in (-12, 0, 12):
                self.draw_flame(p, x + dx, y - 10, 0.45, x + dx)

    def draw_flame(self, p, x, y, scale, seed):
        f = (7 + math.sin(self.time * 9 + seed * 2) * 2.5) * scale
        g = QRadialGradient(QPointF(x, y - 3), f + 10 * scale)
        g.setColorAt(0, rgba("#fff6c0", 0.98))
        g.setColorAt(0.35, rgba("#ffc447", 0.9))
        g.setColorAt(0.7, rgba("#ff7a22", 0.6))
        g.setColorAt(1, rgba("#ff4a15", 0))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawEllipse(QRectF(x - f - 8 * scale, y - 6 - f - 8 * scale,
                             (f + 8 * scale) * 2, (f + 8 * scale) * 2))
        # 火苗尖端
        p.setBrush(rgba("#ffd75e", 0.85))
        p.drawPolygon(QPolygonF([
            QPointF(x - 3 * scale, y - 2),
            QPointF(x, y - 10 * scale - math.sin(self.time * 12 + seed) * 3),
            QPointF(x + 3 * scale, y - 2)
        ]))


    def draw_boomerang(self, p, b):
        for i, (tx, ty, tz) in enumerate(b.trail):
            sx, sy = project(tx, ty, tz)
            a = i / len(b.trail)
            p.setPen(Qt.NoPen)
            p.setBrush(rgba(GOLD, a * 0.55))
            p.drawEllipse(QRectF(sx - 5, sy - 3, 10, 6))
        sx, sy = project(b.x, b.y, b.z)
        p.save()
        p.translate(sx, sy)
        p.rotate(math.degrees(b.spin))
        p.scale(1.3, 1.3)
        Fighter.draw_boomerang_shape(p)
        p.restore()

    def draw_ring(self, p, r):
        t = 1 - r.life / r.max_life
        radius = lerp(r.r0, r.r1, t)
        sx, sy = project(r.x, r.y, r.z)
        a = (1 - t) * 0.9
        p.setPen(QPen(rgba(r.color, a), r.width * (1 - t * 0.5)))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QRectF(sx - radius, sy - radius * TILT,
                             radius * 2, radius * 2 * TILT))

    def draw_particle(self, p, pa):
        sx, sy = project(pa.x, pa.y, pa.z)
        a = clamp(pa.life / pa.max_life, 0, 1)
        if pa.kind == "wind":
            p.setPen(QPen(rgba(pa.color, a * 0.85), 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QRectF(sx - pa.size, sy - pa.size * 0.6,
                                 pa.size * 2, pa.size * 1.2))
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(rgba(pa.color, a))
            p.drawEllipse(QRectF(sx - pa.size, sy - pa.size, pa.size * 2, pa.size * 2))

    def draw_damage_text(self, p, t):
        sx, sy = project(t.x, t.y, t.z)
        a = clamp(t.life, 0, 1)
        f = QFont(FONT, 19, QFont.Bold)
        p.setFont(f)
        p.setPen(QPen(QColor(0, 0, 0, int(a * 200)), 3))
        p.drawText(QRectF(sx - 40, sy - 24, 80, 32), Qt.AlignCenter, t.text)
        p.setPen(rgba(t.color, a))
        p.drawText(QRectF(sx - 40, sy - 24, 80, 32), Qt.AlignCenter, t.text)
        p.setFont(self.f)

    # ---- HUD ----
    def draw_hud(self, p):
        # 顶部血条
        self.bar(p, 36, 32, 320, "你  ·  蓝衣武者", self.player, PLAYER_CD, PLAYER_C, False)
        self.bar(p, WIN_W - 356, 32, 320, "影武者  ·  金甲战士", self.enemy, ENEMY_CD, ENEMY_C, True)

        # 底部技能栏
        skills = [
            ("斩", "J", PLAYER_CD, "左键"),
            ("风", "Q", PLAYER_CD, "中键"),
            ("镖", "E", PLAYER_CD, "右键"),
            ("跃", "⇧", PLAYER_CD, "Shift"),
        ]
        cds = [self.player.cd["melee"], self.player.cd["gust"],
               self.player.cd["boom"], self.player.cd["hop"]]
        cdms = [self.player.cd_max[k] for k in ("melee", "gust", "boom", "hop")]
        bw, gap = 54, 18
        x0 = (WIN_W - (len(skills) * bw + (len(skills) - 1) * gap)) / 2
        y0 = WIN_H - 88
        for i, (label, key, c, mk) in enumerate(skills):
            x = x0 + i * (bw + gap)
            cd = cds[i]
            ready = cd <= 0
            p.setPen(QPen(rgba(PLAYER_C, 0.8) if ready else QColor(90, 100, 115), 2))
            p.setBrush(QColor(20, 24, 32, 225))
            p.drawRoundedRect(QRectF(x, y0, bw, bw), 9, 9)
            f = QFont(FONT, 20, QFont.Bold)
            p.setFont(f)
            p.setPen(PLAYER_C if ready else QColor(110, 120, 135))
            p.drawText(QRectF(x, y0 + 3, bw, 30), Qt.AlignCenter, label)
            p.setFont(QFont(FONT, 9))
            p.setPen(QColor(180, 190, 205))
            p.drawText(QRectF(x, y0 + 34, bw, 16), Qt.AlignCenter, key + " " + mk)
            if not ready:
                ratio = clamp(cd / cdms[i], 0, 1)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(10, 12, 16, 160))
                p.drawRoundedRect(QRectF(x + 1, y0 + 1, bw - 2, (bw - 2) * ratio), 8, 8)
                p.setFont(QFont(FONT, 13, QFont.Bold))
                p.setPen(Qt.white)
                p.drawText(QRectF(x, y0 + 16, bw, 22), Qt.AlignCenter, f"{cd:.1f}")
            p.setFont(self.f)

        p.setPen(QColor(150, 165, 185))
        p.setFont(QFont(FONT, 11))
        p.drawText(QRectF(0, WIN_H - 18, WIN_W, 16), Qt.AlignCenter,
                   "WASD 移动  ·  鼠标瞄准  ·  J/左键 斩击  ·  Q 疾风  ·  E 回旋镖  ·  Shift 跳跃  ·  R 重开")
        p.setFont(self.f)

    def bar(self, p, x, y, w, name, f, dark, light, right):
        h = 18
        p.setFont(self.fb)
        p.setPen(QColor(235, 240, 248))
        p.drawText(QRectF(x, y - 26, w, 24), Qt.AlignRight if right else Qt.AlignLeft, name)
        p.setFont(self.f)
        p.setPen(QPen(QColor(90, 100, 120), 2))
        p.setBrush(QColor(18, 22, 30, 220))
        p.drawRoundedRect(QRectF(x, y, w, h), 5, 5)
        r = clamp(f.hp / f.max_hp, 0, 1)
        bw = (w - 6) * r
        bx = x + w - 3 - bw if right else x + 3
        g = QLinearGradient(bx, 0, bx + max(bw, 1), 0)
        g.setColorAt(0, dark)
        g.setColorAt(1, light)
        p.setPen(Qt.NoPen)
        if bw > 0:
            p.setBrush(g)
            p.drawRoundedRect(QRectF(bx, y + 3, bw, h - 6), 3, 3)
        p.setPen(QColor(240, 244, 250))
        p.drawText(QRectF(x, y, w, h), Qt.AlignCenter, f"{int(f.hp)} / {int(f.max_hp)}")

    def draw_skill_ui(self, p):
        s = self.skill_ui
        if not s:
            return
        a = clamp(s["life"] / 0.5, 0, 1)
        y = WIN_H - 210
        x = 40
        # 按键圆标
        p.setPen(QPen(rgba(PLAYER_C, a), 2))
        p.setBrush(QColor(18, 26, 40, int(200 * a)))
        p.drawEllipse(QRectF(x, y + 8, 46, 46))
        p.setFont(QFont(FONT, 18, QFont.Bold))
        p.setPen(rgba(PLAYER_C, a))
        p.drawText(QRectF(x, y + 8, 46, 46), Qt.AlignCenter, s["key"])
        # 标题
        p.setFont(QFont(FONT, 34, QFont.Bold))
        p.setPen(QPen(QColor(0, 0, 0, int(180 * a)), 4))
        p.drawText(QRectF(x + 62, y, 460, 44), Qt.AlignVCenter, s["en"])
        p.setPen(rgba(QColor("#f2e6c8"), a))
        p.drawText(QRectF(x + 62, y, 460, 44), Qt.AlignVCenter, s["en"])
        # 中文 + 说明
        p.setFont(QFont(FONT, 15))
        p.setPen(rgba(QColor("#d8e2ee"), a))
        p.drawText(QRectF(x + 64, y + 44, 460, 24), Qt.AlignVCenter,
                   s["cn"] + "  ·  " + s["desc"])
        # 进度条
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, int(40 * a)))
        p.drawRect(QRectF(x + 64, y + 76, 360, 3))
        p.setBrush(rgba(PLAYER_C, a))
        p.drawRect(QRectF(x + 64, y + 76, 360 * clamp(s["life"] / s["max"], 0, 1), 3))
        p.setFont(self.f)

    def draw_title(self, p):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(6, 8, 13, 175))
        p.drawRect(QRectF(0, 0, WIN_W, WIN_H))
        p.setFont(self.ft)
        p.setPen(QPen(QColor(0, 0, 0, 160), 5))
        p.drawText(QRectF(0, 200, WIN_W, 64), Qt.AlignCenter, "伪 3D 竞 技 场")
        p.setPen(QColor("#f5e6c0"))
        p.drawText(QRectF(0, 200, WIN_W, 64), Qt.AlignCenter, "伪 3D 竞 技 场")
        p.setFont(self.fb)
        p.setPen(GOLD)
        p.drawText(QRectF(0, 266, WIN_W, 40), Qt.AlignCenter, "—  决 战 影 武 者  —")
        p.setFont(self.f)
        p.setPen(QColor(210, 220, 235))
        lines = [
            "WASD 移动     鼠标瞄准     左键 / J 近战斩击",
            "Q 疾风击退（吹飞敌人、改变回旋镖轨迹）     E 回旋镖（飞出后返回）     Shift 跳跃",
            "击败影武者即可获胜  ·  注意走位与技能冷却",
        ]
        for i, line in enumerate(lines):
            p.drawText(QRectF(0, 340 + i * 32, WIN_W, 28), Qt.AlignCenter, line)
        pulse = 0.5 + 0.5 * math.sin(self.time * 4)
        p.setFont(self.fb)
        p.setPen(QColor(255, 255, 255, int(120 + pulse * 135)))
        p.drawText(QRectF(0, 470, WIN_W, 44), Qt.AlignCenter, "点击鼠标 或 按任意键  开始")

    def draw_over(self, p):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(6, 8, 13, 165))
        p.drawRect(QRectF(0, 0, WIN_W, WIN_H))
        win = self.result == "胜  利"
        p.setFont(self.ft)
        p.setPen(GOLD if win else ENEMY_C)
        p.drawText(QRectF(0, 280, WIN_W, 80), Qt.AlignCenter, self.result)
        p.setFont(self.fb)
        p.setPen(QColor(220, 228, 240))
        p.drawText(QRectF(0, 370, WIN_W, 40), Qt.AlignCenter, "点击鼠标 或 按 R  再战一场")


def main():
    app = QApplication(sys.argv)
    g = Game()
    g.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
