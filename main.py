# 举牌打卡机 —— 比个剪刀手，倒数 3 秒自动拍照，
# MiniCPM-o 看照片：屏幕出卡片（画面描述 + 欢迎语），再用语音念出来，照片存进今天的打卡墙。
#
# 在哪运行：板子。
#     cd /root/checkin_app && python3 -u main.py
# 前置：个人 API Key（platform.modelbest.cn 申请）放进 /root/.minicpm_key；
#      手部关键点模型 /root/models/hand_landmarks.mud（固件自带）
# 模型怎么接：见 map_host.py（开放平台一问一答：先看图出卡片，再念卡片）。
#
# 操作：取景时比剪刀手或按功能键 → 倒数拍照；结果页按功能键或「继续打卡」→ 回到取景
# 界面都在 ui.py，这里只管流程。
import os
from datetime import datetime

from maix import camera, display, image, app, key, touchscreen, nn, time

import checkin
import gesture
import hand
import ui
from map_host import Host, VOLUME_STEP

HAND_MODEL = "/root/models/hand_landmarks.mud"
COUNTDOWN_MS = 3000            # 倒数时长
THINK_TIMEOUT_MS = 15000       # 拍完多久模型还没反应，就按「没回应」处理
RESULT_MIN_MS = 6000           # 结果页至少停留多久
RESULT_MAX_MS = 30000          # 模型一直不说完时，最多等这么久（兜底：判断一直卡在「还在说」也会回到取景）
DETECT_EVERY_MS = 70           # 每隔多久做一次手势检测（其余帧只画不检，省 CPU 给声音）

W, H = 640, 480

ui.init()
cam = camera.Camera(W, H)
disp = display.Display()
ts = touchscreen.TouchScreen()
host = Host()
host.start()

detector = nn.HandLandmarks(model=HAND_MODEL) if os.path.exists(HAND_MODEL) else None
v_stable = gesture.Stable(3)       # 连续 3 次检测到剪刀手就触发
no_v = gesture.Stable(6)           # 连续 6 次没有剪刀手才重新「上膛」，防止一直举着连拍

S = {
    "mode": "live",       # live 取景 / countdown 倒数 / thinking 等模型 / result 结果 / wall 打卡墙
    "armed": True,
    "t0": 0,
    "frozen": None,       # 拍下的照片（image.Image）
    "jpeg": b"",
    "number": 0,
    "shot_time": "",
    "vol_at": -10000,
    "record": None,
    "note": "",
    "count": checkin.today_count(),
    "wall": [],
    "boxes": [],
    "last_detect": 0,
    "touched": None,
    "photo_small": None,  # 结果页用的缩略照片，拍完算一次就缓存
    "canvas": None,       # 结果页/打卡墙复用的画布，别每帧新建
}
shutter = False


def on_key(key_id, state):
    global shutter
    if state == key.State.KEY_PRESSED:
        shutter = True


key_obj = key.Key(on_key)


def goto(mode):
    S["mode"], S["t0"] = mode, time.ticks_ms()


# ---------------- 按钮 ----------------
def vol(step):
    def act():
        host.set_volume(host.volume + step)
        S["vol_at"] = time.ticks_ms()
    return act


def volume_buttons(x, y):
    """音量－ / 音量＋ 两个圆形按钮。"""
    return [(x, y, 56, 52, "−", "round", vol(-VOLUME_STEP)),
            (x + 64, y, 56, 52, "＋", "round", vol(VOLUME_STEP))]


def buttons():
    m = S["mode"]
    if m == "live":
        return [(24, 406, 120, 52, "打卡墙", "ghost", open_wall),
                (152, 406, 186, 52, "按键拍", "primary", start_countdown)] + \
               volume_buttons(346, 406) + \
               [(478, 406, 116, 52, "退出", "quiet", lambda: app.set_exit_flag(True))]
    if m == "result":
        return [(24, 406, 452, 52, "继续打卡", "primary", back_to_live)] + volume_buttons(492, 406)
    if m == "wall":
        return [(24, 406, 592, 52, "继续打卡", "primary", back_to_live)]
    return []


def on_shutter():
    m = S["mode"]
    if m == "live":
        start_countdown()
    elif m in ("result", "wall"):
        back_to_live()


# ---------------- 动作 ----------------
def start_countdown():
    goto("countdown")


def shoot():
    frame = cam.read()
    S["frozen"] = frame.copy()
    frame.save("/tmp/checkin_shot.jpg")
    with open("/tmp/checkin_shot.jpg", "rb") as f:
        S["jpeg"] = f.read()
    S["number"], S["record"], S["note"] = S["count"] + 1, None, ""
    S["shot_time"] = datetime.now().strftime("%H:%M:%S")
    S["photo_small"] = S["frozen"].resize(280, 210)      # 缩放一次，别每帧都缩
    if host.announce(S["jpeg"], S["number"]):
        goto("thinking")
    else:
        S["note"] = "模型没连上（%s），照片已存" % host.status
        finish()
        goto("result")


def finish():
    """这一轮收尾：合成卡片、存照片。只在拍过照的那一轮执行一次。"""
    if S["record"] is not None or not S["jpeg"]:
        return
    t = host.turn or {}
    card = checkin.finish_card(t.get("card"), t.get("spoken", ""))
    try:
        rec = checkin.save(card, S["jpeg"])        # 模型没说清也算打卡成功，照片照样存
    except OSError as e:                          # 磁盘满、只读等：不让主循环崩掉
        print("[存档失败]", e)
        S["note"] = "照片没存上：%s" % e
        rec = dict(card, number=S["number"], time=S["shot_time"])
    S["record"], S["count"] = rec, rec["number"]
    print("[打卡] 第 %d 位：%s" % (rec["number"], rec.get("text") or rec.get("comment")))


def back_to_live():
    if S["mode"] in ("thinking", "result"):   # 只有拍过照的那一轮才存档；从打卡墙回来不存
        finish()
    host.cut()
    host.end_turn()
    S["frozen"], S["jpeg"], S["armed"] = None, b"", False     # 手放下之后才能再次触发
    no_v.count = v_stable.count = 0
    goto("live")


def open_wall():
    thumbs = []
    for rec in checkin.load_today()[-6:][::-1]:          # 最近 6 位，新的在前
        try:
            thumbs.append((rec["number"], image.load(rec["photo"]).resize(174, 116)))
        except Exception:
            pass
    S["wall"] = thumbs
    goto("wall")


# ---------------- 手势检测 ----------------
def detect_v(img):
    """返回 (是否剪刀手, 手外框)。规则在 hand.py：整张图找不到就放大中间再找一次。"""
    return hand.find(detector, img)


# ---------------- 各页面的数据 ----------------
def ui_wrap(s, n):
    return [s[i:i + n] for i in range(0, len(s), n)]


def canvas():
    """复用一块画布（结果页、打卡墙都是重画一整屏）。"""
    if S["canvas"] is None:
        S["canvas"] = image.Image(W, H, bg=ui.CREAM)
    return S["canvas"]


def result_state():
    t = host.turn or {}
    rec = S["record"] or {}
    card = t.get("card") or rec or {}
    spoken = t.get("spoken") or rec.get("spoken") or rec.get("comment") or ""
    return {
        "number": rec.get("number") or S["number"],
        "time": rec.get("time") or S["shot_time"],
        "photo": S["photo_small"],
        "sign_lines": ui_wrap(card.get("text") or "", 6)[:2],
        "style": card.get("style") or "",
        "subtitle_lines": ui_wrap(S["note"] or spoken, 24),
        "buttons": buttons(),
        "touched": S.get("touched"),
    }


# ---------------- 主循环 ----------------
was_pressed = False
frames, fps_t0 = 0, time.ticks_ms()
try:
    while not app.need_exit():
        # 1. 输入
        if shutter:
            shutter = False
            on_shutter()
        tx, ty, pressed = ts.read()
        S["touched"] = (tx, ty) if pressed else None
        if pressed and not was_pressed:
            for x, y, w, h, _, _, action in buttons():
                if x <= tx < x + w and y <= ty < y + h:
                    action()
                    break
        was_pressed = pressed

        # 2. 按状态更新并绘制
        mode = S["mode"]
        now = time.ticks_ms()
        elapsed = now - S["t0"]

        if mode == "live":
            frame = cam.read()
            if now - S["last_detect"] >= DETECT_EVERY_MS:
                S["last_detect"] = now
                v, S["boxes"] = detect_v(frame)
                if not S["armed"] and no_v.update(not v):
                    S["armed"], v_stable.count = True, 0
                if S["armed"] and v_stable.update(v):
                    v_stable.count = 0
                    start_countdown()
            if detector is None:
                hint = "没找到手势模型，请按功能键拍照"
            elif not S["armed"]:
                hint = "先把手放下，再比剪刀手"
            else:
                hint = "比个剪刀手就能打卡"
            ui.live(frame, {"count": S["count"], "volume": host.volume, "ready": host.ready,
                            "status": host.status, "boxes": S["boxes"], "hint": hint,
                            "buttons": buttons(), "touched": S.get("touched")})
        elif mode == "countdown":
            frame = cam.read()
            ui.countdown(frame, COUNTDOWN_MS - elapsed, COUNTDOWN_MS)
            if elapsed >= COUNTDOWN_MS:
                shoot()
        elif mode == "thinking":
            frame = S["frozen"].copy()
            ui.thinking(frame, 1 + int(elapsed // 350) % 3)
            t = host.turn or {}
            if t.get("responded"):                  # 模型开口或调了卡片工具
                goto("result")
            elif elapsed >= THINK_TIMEOUT_MS:
                S["note"] = "模型没回应（%s），照片已存" % host.status
                finish()
                goto("result")
        elif mode == "result":
            frame = canvas()
            ui.result(frame, result_state())
            done = S["record"] is not None or host.turn_done()
            if (done and not host.busy and elapsed >= RESULT_MIN_MS) or elapsed >= RESULT_MAX_MS:
                back_to_live()                      # 自动回到取景，下一位接着打卡
                frame = cam.read()
                ui.live(frame, {"count": S["count"], "volume": host.volume, "ready": host.ready,
                                "status": host.status, "boxes": [], "hint": "",
                                "buttons": buttons(), "touched": None})
        else:
            frame = canvas()
            ui.wall(frame, {"count": S["count"], "thumbs": S["wall"],
                            "buttons": buttons(), "touched": S.get("touched")})

        if time.ticks_ms() - S["vol_at"] < 1200:
            ui.volume_popup(frame, host.volume)

        # 3. 显示
        disp.show(frame)
        frames += 1
        if now - fps_t0 >= 5000:                 # 每 5 秒报一次帧率，真机上好判断卡不卡
            print("[主循环] %.1f fps" % (frames * 1000.0 / (now - fps_t0)))
            frames, fps_t0 = 0, now
finally:
    host.stop()
