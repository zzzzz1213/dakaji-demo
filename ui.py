"""ui.py —— 打卡机的全部界面绘制。main.py 只管流程，这里只管好不好看。

    ui.init()                       # 加载字体（main.py 启动时调一次）
    ui.live(img, s)                 # 取景页：s 是本轮界面状态
    ui.countdown(img, left_ms, total_ms)
    ui.thinking(img, dots)
    ui.result(img, s)
    ui.wall(img, s)
    ui.bar(img, buttons)            # 底部按钮条

颜色和圆角都集中在这里，想换风格只改这个文件。
"""

import math

from maix import image

W, H = 640, 480
FONT_PATH = "/maixapp/share/font/SourceHanSansCN-Regular.otf"

# ---------------- 配色 ----------------
CREAM = image.Color.from_rgb(250, 245, 236)
CARD = image.Color.from_rgb(255, 255, 255)
INK = image.Color.from_rgb(44, 40, 36)
MUTED = image.Color.from_rgb(150, 142, 132)
LINE = image.Color.from_rgb(232, 224, 212)
ACCENT = image.Color.from_rgb(244, 132, 45)
ACCENT_DEEP = image.Color.from_rgb(208, 100, 24)
GREEN = image.Color.from_rgb(60, 168, 96)
DARK = image.Color.from_rgb(38, 34, 30)
RED = image.Color.from_rgb(214, 76, 66)
WHITE = image.COLOR_WHITE

# 字号
F_TINY, F_SMALL, F_BODY, F_MID, F_BIG, F_HUGE = "t12", "t18", "t22", "t30", "t40", "t92"
SIZES = {F_TINY: 12, F_SMALL: 18, F_BODY: 22, F_MID: 30, F_BIG: 40, F_HUGE: 92}

_circle_ok = True


def init():
    for name, size in SIZES.items():
        image.load_font(name, FONT_PATH, size=size)
    image.set_default_font(F_BODY)


# ---------------- 基础图形 ----------------
def tw(s, font=F_BODY):
    return image.string_size(s, font=font).width()


def th(s, font=F_BODY):
    return image.string_size(s, font=font).height()


def text(img, x, y, s, color=INK, font=F_BODY):
    img.draw_string(int(x), int(y), s, color, font=font)


def text_center(img, cx, y, s, color=INK, font=F_BODY):
    text(img, cx - tw(s, font) // 2, y, s, color, font)


def text_right(img, rx, y, s, color=INK, font=F_BODY):
    text(img, rx - tw(s, font), y, s, color, font)


def round_rect(img, x, y, w, h, r, color, thickness=-1):
    """圆角矩形。没有 draw_circle 的固件就退化成直角，不至于画不出来。"""
    global _circle_ok
    x, y, w, h = int(x), int(y), int(w), int(h)
    r = max(0, min(int(r), w // 2, h // 2))
    if r == 0:
        img.draw_rect(x, y, w, h, color, thickness=thickness)
        return
    if thickness == -1:
        if w - 2 * r > 0:
            img.draw_rect(x + r, y, w - 2 * r, h, color, thickness=-1)
        if h - 2 * r > 0:
            img.draw_rect(x, y + r, w, h - 2 * r, color, thickness=-1)
        if _circle_ok:
            for cx, cy in ((x + r, y + r), (x + w - r - 1, y + r),
                           (x + r, y + h - r - 1), (x + w - r - 1, y + h - r - 1)):
                try:
                    img.draw_circle(cx, cy, r, color, thickness=-1)
                except Exception:
                    _circle_ok = False
                    break
    else:
        round_rect(img, x, y, w, h, r, color, -1)
        round_rect(img, x + thickness, y + thickness, w - 2 * thickness, h - 2 * thickness,
                   max(0, r - thickness), color)


def pill(img, x, y, w, h, color, label=None, color_text=WHITE, font=F_SMALL, pad=14):
    round_rect(img, x, y, w, h, h // 2, color)
    if label:
        text_center(img, x + w // 2, y + (h - th(label, font)) // 2, label, color_text, font)


def soft_pill(img, cx, y, label, color=WHITE, font=F_SMALL, bg=DARK, padx=18, h=36):
    """居中的小提示条：深色底、浅色字。"""
    w = tw(label, font) + padx * 2
    pill(img, cx - w // 2, y, w, h, bg, label, color, font)
    return w


def brackets(img, x, y, w, h, color, size=20, thick=4):
    """四个角的直角折线，比整圈方框干净。坐标是框的外沿。"""
    x, y, w, h = int(x), int(y), int(w), int(h)
    s = max(6, min(size, w // 2, h // 2))
    for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        cx = x if dx > 0 else x + w - s          # 横条左端
        cy = y if dy > 0 else y + h - thick      # 竖条上端
        img.draw_rect(cx, cy, s, thick, color, thickness=-1)
        vx = x if dx > 0 else x + w - thick
        img.draw_rect(vx, y if dy > 0 else y + h - s, thick, s, color, thickness=-1)


def divider(img, x, y, w, color=LINE):
    img.draw_rect(int(x), int(y), int(w), 2, color, thickness=-1)


# ---------------- 按钮 ----------------
def button(img, b, pressed=False):
    x, y, w, h, label, kind = b[:6]
    if kind == "primary":
        round_rect(img, x, y, w, h, h // 2, ACCENT_DEEP if pressed else ACCENT)
        color, font = WHITE, F_BODY
    elif kind == "ghost":
        round_rect(img, x, y, w, h, h // 2, image.Color.from_rgb(70, 64, 58))
        color, font = WHITE, F_BODY
    elif kind == "quiet":
        round_rect(img, x, y, w, h, h // 2, image.Color.from_rgb(56, 51, 46))
        color, font = image.Color.from_rgb(226, 218, 208), F_SMALL
    else:                                        # "round"：圆形的小按钮（音量）
        round_rect(img, x, y, w, h, min(w, h) // 2, image.Color.from_rgb(56, 51, 46))
        color, font = WHITE, F_BODY
    text_center(img, x + w // 2, y + (h - th(label, font)) // 2, label, color, font)


def bar(img, buttons, y=396, h=72, pad=12, touched=None):
    """底部动作条：整条深色圆角卡片，按钮嵌在里面。buttons 由 main.py 给出。"""
    if not buttons:
        return
    round_rect(img, pad, y, W - pad * 2, h, 24, DARK)
    for b in buttons:
        x, y2, w, h2 = b[:4]
        hit = touched is not None and x <= touched[0] < x + w and y2 <= touched[1] < y2 + h2
        button(img, b, pressed=hit)


# ---------------- 各页面 ----------------
def top_status(img, count, volume, ready, status):
    """取景页顶部的两个小胶囊：左边今日人数，右边音量。"""
    pill(img, 12, 12, 132, 40, DARK, "今日 %d 人" % count, ORANGE_TEXT(), F_SMALL)
    pill(img, W - 12 - 108, 12, 108, 40, DARK, "音量 %d" % volume, WHITE, F_SMALL)
    if status:
        w = tw(status, F_SMALL) + 28
        pill(img, 12, 60, w, 34, DARK, status, GREEN if ready else RED, F_SMALL)


def ORANGE_TEXT():
    return image.Color.from_rgb(255, 190, 120)


def live(img, s):
    top_status(img, s["count"], s["volume"], s["ready"], s["status"])
    for x, y, w, h, is_v in s["boxes"]:
        brackets(img, x - 4, y - 4, w + 8, h + 8, GREEN if is_v else WHITE)
    hint = s["hint"]
    if hint:
        soft_pill(img, W // 2, 336, hint, WHITE, F_BODY, DARK, padx=22, h=44)
    bar(img, s["buttons"], touched=s.get("touched"))


def countdown(img, left_ms, total_ms):
    prog = 1.0 - max(0.0, left_ms) / float(total_ms)
    n = str(max(1, (left_ms + 999) // 1000))
    cx, cy = W // 2, 250
    round_rect(img, cx - 92, cy - 92, 184, 184, 92, image.Color.from_rgb(26, 23, 20))
    _ring(img, cx, cy, 104, 10, image.Color.from_rgb(70, 64, 58))
    _ring(img, cx, cy, 104, 10, ACCENT, prog)
    text_center(img, cx, cy - th(n, F_HUGE) // 2 - 10, n, WHITE, F_HUGE)
    soft_pill(img, cx, 60, "看镜头，比个剪刀手！", WHITE, F_MID, DARK, padx=30, h=56)


def _ring(img, cx, cy, r, thick, color, frac=1.0):
    """画一段圆弧（用一圈小圆点拼，MaixPy 没有画弧的接口）。"""
    steps = max(8, int(2 * math.pi * r / 6))
    for i in range(int(steps * frac)):
        a = -math.pi / 2 + 2 * math.pi * i / steps
        x, y = int(cx + r * math.cos(a)), int(cy + r * math.sin(a))
        try:
            img.draw_circle(x, y, thick // 2, color, thickness=-1)
        except Exception:
            return


def thinking(img, dots=1):
    round_rect(img, 140, 180, 360, 108, 28, DARK)
    text_center(img, W // 2, 198, "小松果正在看你", WHITE, F_BODY)
    for i in range(3):
        color = ACCENT if i < dots % 4 else image.Color.from_rgb(90, 84, 76)
        cx = W // 2 - 24 + i * 24
        try:
            img.draw_circle(cx, 252, 6, color, thickness=-1)
        except Exception:
            pass


def result(img, s):
    img.draw_rect(0, 0, W, H, CREAM, thickness=-1)
    round_rect(img, 12, 12, W - 24, 292, 26, CARD)
    # 照片
    photo = s["photo"]
    if photo is not None:
        img.draw_image(28, 28, photo)
    # 第几位
    text(img, 340, 28, "第 %d 位" % s["number"], ACCENT, F_BIG)
    text_right(img, W - 28, 34, s["time"], MUTED, F_SMALL)
    # 画面描述（模型看到了什么）
    y = 92
    lines = s["sign_lines"][:2] or ["（没看清画面）"]
    for line in lines:
        text(img, 340, y, line, INK, F_BIG)
        y += 52
    divider(img, 340, 220, W - 28 - 340)
    if s["style"]:
        text(img, 340, 232, s["style"], MUTED, F_SMALL)
    # 字幕
    sub = s["subtitle_lines"][-2:]
    for i, line in enumerate(sub):
        text(img, 24, 316 + i * 34, line, GREEN, F_BODY)
    bar(img, s["buttons"], touched=s.get("touched"))


def wall(img, s):
    img.draw_rect(0, 0, W, H, CREAM, thickness=-1)
    text(img, 20, 14, "今日打卡墙", INK, F_MID)
    text_right(img, W - 20, 20, "共 %d 人" % s["count"], ACCENT, F_SMALL)
    if not s["thumbs"]:
        text_center(img, W // 2, 210, "还没有人打卡，快来当第一个！", MUTED, F_BODY)
    for i, (num, thumb) in enumerate(s["thumbs"][:6]):
        x = 20 + (i % 3) * 202
        y = 62 + (i // 3) * 160
        round_rect(img, x, y, 190, 148, 18, CARD)
        if thumb is not None:
            img.draw_image(x + 8, y + 8, thumb)
        pill(img, x + 8, y + 118, 62, 24, ACCENT, "No.%d" % num, WHITE, F_TINY, pad=4)
    bar(img, s["buttons"], touched=s.get("touched"))


def volume_popup(img, volume):
    round_rect(img, 200, 150, 240, 108, 26, DARK)
    text_center(img, W // 2, 162, "音量", MUTED, F_SMALL)
    text_center(img, W // 2, 186, str(volume), WHITE, F_BIG)
