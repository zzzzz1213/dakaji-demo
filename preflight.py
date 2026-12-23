# 举牌打卡机 —— 上机前自检。
# 在哪运行：板子。ssh 进去在打卡机目录里 python3 -u preflight.py，
#          或者 MaixVision 打开这个文件点「运行当前文件」（需要同目录的 map_chat.py、wsclient.py、hand.py、gesture.py）。
# 逐项检查并打印耗时，最后给出汇总。全部 OK 再运行 main.py。
#
# 检查项：MaixPy 版本 / 内存 / 设备时间 / 个人 API Key + 模型连通 / 摄像头 / 喇叭
#        / 手势模型 + 检测帧率 + 剪刀手
# 模型看图准不准、多久开口，用 map_probe_duplex.py 测（4.5 用 map_probe.py）。
import math
import os
import struct
import time as pytime

from maix import app, audio, camera, display, image, nn, sys as msys

import map_chat

HAND_MODEL = "/root/models/hand_landmarks.mud"

results = []


def report(name, ok, detail=""):
    results.append((name, ok, detail))
    print("[%s] %s  %s" % ("OK  " if ok else "FAIL", name, detail))


def mem_mb():
    try:
        info = {}
        for line in open("/proc/meminfo"):
            k, v = line.split(":")
            info[k] = int(v.split()[0]) // 1024
        return info.get("MemTotal", 0), info.get("MemAvailable", 0)
    except Exception:
        return 0, 0


# ---------- 1. 基础信息 ----------
try:
    report("MaixPy 版本", True, msys.maixpy_version())
except Exception as e:
    report("MaixPy 版本", False, str(e))

total, avail = mem_mb()
report("内存", avail > 150, "总 %d MB，可用 %d MB" % (total, avail))

year = pytime.localtime().tm_year
report("设备时间", year >= 2025, pytime.strftime("%Y-%m-%d %H:%M:%S") + ("" if year >= 2025 else "  ← 时间不对，HTTPS 会失败，用 date -s 设置"))

# ---------- 2. 模型 ----------
key = map_chat.read_key()
report("个人 API Key", bool(key), ("%s（%d 位）" % (map_chat.KEY_FILE, len(key))) if key
       else "没找到：echo '你的Key' > %s" % map_chat.KEY_FILE)
if key:
    try:
        report("模型连通", True, "%s，建连 %d 毫秒" % (map_chat.MODEL, map_chat.ping(key)))
    except Exception as e:
        report("模型连通", False, str(e)[:120])

# ---------- 3. 摄像头 + 屏幕 ----------
cam = camera.Camera(640, 480)
disp = display.Display()
frame = cam.read()
for _ in range(10):                 # 丢掉前几帧，等自动曝光稳定
    frame = cam.read()
disp.show(frame)
report("摄像头", frame is not None, "%dx%d" % (frame.width(), frame.height()))


# ---------- 4. 喇叭 ----------
try:
    player = audio.Player(sample_rate=24000)
    player.volume(80)
    tone = struct.pack("<%dh" % 12000, *[int(8000 * math.sin(2 * math.pi * 660 * i / 24000)) for i in range(12000)])
    player.play(tone)
    report("喇叭", True, "应该听到「嘀」一声（0.5 秒）")
except Exception as e:
    report("喇叭", False, str(e)[:120])


# ---------- 5. 手势模型：帧率 + 剪刀手 ----------
if os.path.exists(HAND_MODEL):
    try:
        import hand                                    # 和打卡机用同一套找手规则（见 hand.py）
        detector = nn.HandLandmarks(model=HAND_MODEL)

        print("\n>>> 接下来 6 秒，请站到实际打卡的位置（1.5 米左右），比剪刀手 <<<\n")
        n = hands = vs = 0
        t0 = pytime.time()
        while pytime.time() - t0 < 6 and not app.need_exit():
            img = cam.read()
            v, boxes = hand.find(detector, img)
            n += 1
            hands += 1 if boxes else 0
            vs += 1 if v else 0
            for x, y, w, h, is_v in boxes:
                img.draw_rect(int(x), int(y), int(w), int(h),
                              image.Color.from_rgb(0, 200, 0) if is_v else image.COLOR_WHITE, thickness=3)
            img.draw_string(10, 10, "%ds  hands:%d  V:%d" % (6 - int(pytime.time() - t0), hands, vs),
                            image.COLOR_WHITE, scale=2)
            disp.show(img)
        fps = n / max(pytime.time() - t0, 0.01)
        ratio = vs / float(n) if n else 0.0
        report("手势检测帧率", fps >= 15, "%.1f fps（含取景和显示）" % fps)
        report("检测到手", hands > 0, "%d / %d 帧" % (hands, n))
        # 打卡只要连续 3 帧认出来就触发，所以 5% 以上就够用；太低说明太远或阈值偏紧
        report("检测到剪刀手", ratio >= 0.05, "%d / %d 帧（%.0f%%，太低就是太远或阈值偏紧）" % (vs, n, ratio * 100))
        del detector
    except Exception as e:
        report("手势模型", False, str(e)[:120])
else:
    report("手势模型", False, "没有 %s，需要升级 MaixPy 固件" % HAND_MODEL)

# ---------- 汇总 ----------
print("\n========== 自检汇总 ==========")
for name, ok, detail in results:
    print("%s %s：%s" % ("✔" if ok else "✘", name, detail))
print("把上面这段汇总复制给我（或截图）就行。")
