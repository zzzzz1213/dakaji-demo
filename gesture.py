"""gesture.py —— 用手部关键点判断「剪刀手」。

不依赖 maix，可以在电脑上直接跑自测：python3 gesture.py

MaixPy 的 nn.HandLandmarks 对每只手返回 obj.points：
  前 8 个数是手外框四个角的 x, y；
  后 63 个数是 21 个关键点的 x, y, z（z 是相对手掌的深度，这里不用）。

21 个关键点编号（MediaPipe 标准）：
  0 手腕
  拇指 1-4，食指 5-8，中指 9-12，无名指 13-16，小指 17-20
  每根手指的最后一个编号是指尖（4, 8, 12, 16, 20），倒数第二个关节是 PIP（6, 10, 14, 18）。
"""

import math

WRIST = 0
# 手指：(指尖, 中间关节)
INDEX = (8, 6)
MIDDLE = (12, 10)
RING = (16, 14)
PINKY = (20, 18)


def keypoints(points):
    """从 obj.points 取出 21 个关键点的 (x, y)。"""
    base = 8
    return [(points[base + i * 3], points[base + i * 3 + 1]) for i in range(21)]


def _dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


# 远一点时关键点会抖，判据比早期版本松一档（真机 1.5 米实测）。想更严就调小 ratio。
EXTEND_RATIO = 1.10
CURL_RATIO = 1.10
SPREAD_RATIO = 0.18


def finger_extended(kp, finger, ratio=EXTEND_RATIO):
    """指尖离手腕的距离明显大于中间关节离手腕的距离 → 手指伸直。

    用「离手腕的距离」而不是「指尖在关节上方」来判断，
    手斜着举、倒着举也能用。
    """
    tip, pip = finger
    return _dist(kp[tip], kp[WRIST]) > _dist(kp[pip], kp[WRIST]) * ratio


def finger_curled(kp, finger, ratio=CURL_RATIO):
    tip, pip = finger
    return _dist(kp[tip], kp[WRIST]) < _dist(kp[pip], kp[WRIST]) * ratio


def is_v_sign(points):
    """食指、中指伸直并且分开，无名指、小指弯曲 → 剪刀手。拇指不管。"""
    kp = keypoints(points)
    if not (finger_extended(kp, INDEX) and finger_extended(kp, MIDDLE)):
        return False
    if not (finger_curled(kp, RING) and finger_curled(kp, PINKY)):
        return False
    # 两指要张开成 V：指尖间距至少是手掌长度（手腕到中指根部）的 0.18 倍
    palm = _dist(kp[WRIST], kp[9]) or 1.0
    return _dist(kp[8], kp[12]) > palm * SPREAD_RATIO


class Stable:
    """连续 n 帧都满足才算数，过滤偶尔一帧的误判。"""

    def __init__(self, n=4):
        self.n = n
        self.count = 0

    def update(self, ok):
        self.count = self.count + 1 if ok else 0
        return self.count >= self.n


def _hand(index, middle, ring, pinky, spread=30):
    """自测用：造一只手。四个参数分别是这根手指是否伸直。手腕在 (0, 0)，手指朝上（y 为负）。"""
    pts = [(0.0, 0.0)] * 21
    pts[9] = (0.0, -100.0)                                # 中指根部，手掌长度 100
    xs = {INDEX: -spread / 2, MIDDLE: spread / 2, RING: 40.0, PINKY: 60.0}
    for finger, up in ((INDEX, index), (MIDDLE, middle), (RING, ring), (PINKY, pinky)):
        tip, pip = finger
        x = xs[finger]
        pts[pip] = (x, -140.0)
        pts[tip] = (x, -200.0) if up else (x * 0.8, -110.0)
    flat = [0.0] * 8
    for x, y in pts:
        flat += [x, y, 0.0]
    return flat


if __name__ == "__main__":
    assert is_v_sign(_hand(True, True, False, False, spread=40))       # 剪刀手
    assert is_v_sign(_hand(True, True, False, False, spread=22))       # 张得窄一点也算
    assert not is_v_sign(_hand(True, True, False, False, spread=5))    # 两指并拢
    assert not is_v_sign(_hand(True, True, True, True))                # 张开手掌
    assert not is_v_sign(_hand(False, False, False, False))            # 拳头
    assert not is_v_sign(_hand(True, False, False, False))             # 只伸食指
    s = Stable(3)
    assert [s.update(x) for x in (True, True, False, True, True, True)] == [False, False, False, False, False, True]
    print("gesture.py 自测通过")
