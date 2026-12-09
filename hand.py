"""hand.py —— 在画面里找剪刀手：先看整张图，找不到就把中间那块放大再找一次。

为什么要第二遍：手部模型内部把图缩到 192×192 再算，人站远一点手就只占几十个像素，
关键点抖得厉害，整张图里常常检不到。把中间 62% 的区域（约等于放大 1.6 倍）再送一遍，
同样的人就多占不少像素。人一般站在画面中间举牌子，所以只看中间就够。

    v, boxes = hand.find(detector, img)      # boxes: (x, y, w, h, is_v)，整张图的坐标

main.py 和 preflight.py 都走这里，真机上量到的效果就是打卡机的效果。
"""

import gesture

DOWN = (320, 240)                 # 送进模型前先缩小，省 CPU；模型内部本来也会缩到 192
CONF_TH, IOU_TH, CONF_TH2 = 0.5, 0.45, 0.6   # 比原来（0.7/0.45/0.8）松一点，远一点的手也能检出
ZOOM = 0.62                       # 第二遍取中间 62% 的区域
MIN_HAND_PX = 24                  # 比这还小的框当噪声丢掉（整张图坐标下的像素）


def _detect(detector, img, ox=0, oy=0, full_w=None, full_h=None):
    """在 img 上检测，把框换算回整张图坐标。
    ox/oy 是 img 左上角在整张图里的位置；full_w/full_h 是整张图的大小（第二遍传裁剪图时要给）。"""
    full_w = full_w or img.width()
    full_h = full_h or img.height()
    small = img.resize(*DOWN)
    sx, sy = img.width() / DOWN[0], img.height() / DOWN[1]
    objs = detector.detect(small, conf_th=CONF_TH, iou_th=IOU_TH, conf_th2=CONF_TH2)
    boxes = []
    for o in objs:
        w, h = int(o.w * sx), int(o.h * sy)
        if w < MIN_HAND_PX or h < MIN_HAND_PX:
            continue
        # 取整并夹到整张图范围内：draw_rect 只收整数，模型给的框可能越界甚至为负
        x, y = int(ox + o.x * sx), int(oy + o.y * sy)
        if x < 0:
            w, x = w + x, 0
        if y < 0:
            h, y = h + y, 0
        w, h = min(w, full_w - x), min(h, full_h - y)
        if w <= 0 or h <= 0:            # 完全在画面外，画不出来
            continue
        boxes.append((x, y, w, h, gesture.is_v_sign(o.points)))
    return boxes


def find(detector, img, zoom_fallback=True):
    """返回 (是否剪刀手, 框列表)。框坐标已经换算回整张图。"""
    if detector is None:
        return False, []
    boxes = _detect(detector, img)
    if not boxes and zoom_fallback:
        cw = int(img.width() * ZOOM) // 4 * 4
        ch = int(img.height() * ZOOM) // 4 * 4
        ox, oy = (img.width() - cw) // 2, (img.height() - ch) // 2
        boxes = _detect(detector, img.crop(ox, oy, cw, ch), ox, oy, img.width(), img.height())
    return any(b[4] for b in boxes), boxes
