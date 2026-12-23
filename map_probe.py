"""map_probe.py —— 测面壁开放平台 MiniCPM-o-4.5-Realtime 的「一问一答」模式（mode=chat）能不能撑起打卡机。

只适用于 4.5：5.5 不支持一问一答，测 5.5 请用 map_probe_duplex.py。

在哪运行：板子（SSH 到设备，在打卡机目录里运行；要和 wsclient.py 放在同一个文件夹）
前置：个人 API Key（platform.modelbest.cn 申请），放进 /root/.minicpm_key，或环境变量 MAP_API_KEY

    python3 -u map_probe.py                   # 用摄像头拍一张，举着牌子对准镜头
    python3 -u map_probe.py /root/sign.jpg    # 用现成的照片
    python3 -u map_probe.py --no-play         # 不出声，只看数字
    python3 -u map_probe.py --volume=30       # 调音量 0–100，默认 40

一共测两件事，每件一个独立会话：
  A. 看图写 JSON（不要语音）：牌子上的字认得准不准、多久回来
  B. 看图说一句欢迎语（要语音）：语音有没有、第一段声音多久到、音质如何
     （如果第一次没有语音，会自动换 use_tts_template、omni_mode 再试）
最后打印一张汇总表。把整段输出发回来就行。

协议见 https://minicpmo45.modelbest.cn/docs/zh/realtime-api/chat/
"""

import base64
import json
import os
import subprocess
import sys
import threading
import time
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wsclient import WebSocket, ssl_context, f32_b64_to_pcm16, volume_gain   # 复用打卡机里现成的 WebSocket 客户端

HOST = os.environ.get("MAP_HOST", "wss://api.modelbest.cn")
MODEL = os.environ.get("MAP_MODEL", "MiniCPM-o-4.5-Realtime")   # 一问一答只有 4.5 支持
URL = "%s/v1/realtime?mode=chat&model=%s" % (HOST, MODEL)
KEY_FILE = "/root/.minicpm_key"
OUT_RATE = 24000
TIMEOUT = 60
# 音量：0–100，和打卡机同一条曲线（50 约为原始音量的三分之一）。命令行 --volume=30 或环境变量 MAP_VOLUME
VOLUME = int(next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--volume=")),
                  os.environ.get("MAP_VOLUME", "40")))
GAIN = volume_gain(VOLUME)

PROMPT_JSON = """这是活动打卡机拍的照片。请找出照片里【被人拿在手上、举起来的纸质或板子手举牌】，读出上面的文字。
只输出一个 JSON 对象，不要任何别的内容：
{"has_sign": true或false, "text": "牌子上的文字，原样照抄", "style": "牌子的样式，15字以内", "comment": "一句热情俏皮的打卡欢迎语，20字以内，呼应牌子内容"}
要求：
- 电脑屏幕、手机屏幕、墙上海报、背景里的文字都不算手举牌，不要读。
- 能认出几个字就写几个字，不要编牌子上没有的字。
- 只描述牌子，不要评价人的长相。
- 没有手举牌时 has_sign 写 false，text 写空字符串，comment 写一句邀请对方举牌的话。"""

PROMPT_SPEAK = """你是活动现场的打卡机主持人。照片里可能有人举着一块手举牌（屏幕和背景里的文字不算）。
请用一两句口语化的中文：先念出牌子上的字，再热情俏皮地欢迎他；没有牌子就邀请他举起牌子。不超过40个字，不要输出任何符号或格式。"""

# C：卡片先出来，再把卡片里的话（不带图）念出来，保证屏幕和喇叭说的是同一句
PROMPT_READ = "请用热情、口语化的语气，原样念出下面这句话，一个字都不要增减：\n{line}"


def now_ms(t0):
    return int((time.time() - t0) * 1000)


def read_key():
    k = os.environ.get("MAP_API_KEY", "").strip()
    if not k and os.path.exists(KEY_FILE):
        k = open(KEY_FILE).read().strip()
    if not k:
        sys.exit("没找到 Key：echo '你的Key' > %s，或 export MAP_API_KEY=..." % KEY_FILE)
    return k


def get_image(path):
    if path:
        return open(path, "rb").read(), path
    from maix import camera, time as mtime   # 只在板子上需要
    cam = camera.Camera(640, 480)
    print("3 秒后拍照，请把牌子举到镜头前……")
    for _ in range(30):                     # 前几帧曝光还没稳，多读几帧
        cam.read()
        mtime.sleep_ms(100)
    img = cam.read()
    img.save("/tmp/map_probe.jpg", quality=90)
    del cam
    return open("/tmp/map_probe.jpg", "rb").read(), "/tmp/map_probe.jpg"


def run_turn(key, jpeg, prompt, tts, extra=None, label=""):
    """开一个会话、问一次、收完、关掉。返回统计字典。"""
    r = {"label": label, "ok": False, "events": [], "text": "", "audio": b"", "err": ""}
    t0 = time.time()
    try:
        ws = WebSocket.connect(URL, {"Authorization": "Bearer " + key}, timeout=15)
    except Exception as e:
        r["err"] = "连接失败：%s" % e
        return r
    r["ws_ready_ms"] = now_ms(t0)
    ws.timeout = TIMEOUT

    def give_up():                          # 收不到东西时 recv 会一直等，到点直接关连接
        r["err"] = "超过 %d 秒没收完，放弃" % TIMEOUT
        ws.close()
    dog = threading.Timer(TIMEOUT, give_up)
    dog.daemon = True
    dog.start()
    try:
        inp = {
            "messages": [{"role": "user", "content": ([
                {"type": "image", "data": base64.b64encode(jpeg).decode()},
                {"type": "text", "text": prompt},
            ] if jpeg else prompt)}],
            "streaming": True,
            "generation": {"max_new_tokens": 200},
            "image": {"max_slice_nums": 1},
            "tts": {"enabled": tts},
            "enable_thinking": False,
        }
        if extra:
            for k, v in extra.items():
                if isinstance(v, dict) and isinstance(inp.get(k), dict):
                    inp[k].update(v)
                else:
                    inp[k] = v
        while True:
            raw = ws.recv()
            if raw is None:
                r["err"] = r["err"] or "服务端关闭了连接"
                break
            msg = json.loads(raw)
            typ = msg.get("type", "?")
            kind = msg.get("kind", "")
            ms = now_ms(t0)
            if typ != "response.output.delta":
                brief = {k: v for k, v in msg.items() if k not in ("audio",)}
                r["events"].append("%6d ms  %s" % (ms, json.dumps(brief, ensure_ascii=False)[:200]))
            if typ in ("session.queued", "session.queue_update"):
                print("  排队中：第 %s 位，预计 %s 秒" % (msg.get("position"), msg.get("estimated_wait_s")))
            elif typ == "session.queue_done":
                r["queue_done_ms"] = ms
                ws.send_text(json.dumps({"type": "session.init", "payload": {}}))
            elif typ == "session.created":
                r["created_ms"] = ms
                r["send_ms"] = ms
                ws.send_text(json.dumps({"type": "input.append", "input": inp}))
            elif typ == "response.output.delta":
                if kind == "text":
                    r.setdefault("first_text_ms", ms)
                    r["text"] += msg.get("text") or ""
                elif kind == "audio" and msg.get("audio"):
                    r.setdefault("first_audio_ms", ms)
                    r["audio"] += f32_b64_to_pcm16(msg["audio"], GAIN)
                    r["audio_chunks"] = r.get("audio_chunks", 0) + 1
            elif typ == "response.done":
                r["done_ms"] = ms
                if msg.get("text") and not r["text"]:
                    r["text"] = msg["text"]
                if msg.get("audio") and not r["audio"]:
                    r.setdefault("first_audio_ms", ms)
                    r["audio"] = f32_b64_to_pcm16(msg["audio"], GAIN)
                r["ok"] = True
                break
            elif typ == "error":
                r["err"] = json.dumps(msg.get("error"), ensure_ascii=False)
                break
            elif typ == "session.closed":
                r["err"] = r["err"] or "会话被关闭：%s" % msg.get("reason")
                break
    except Exception as e:
        r["err"] = "%s: %s" % (e.__class__.__name__, e)
    finally:
        dog.cancel()
        try:
            ws.send_text(json.dumps({"type": "session.close", "reason": "turn_done"}))
        except Exception:
            pass
        ws.close()
    return r


def save_wav(pcm, path):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(OUT_RATE)
        w.writeframes(pcm)


def show(r):
    print("\n==== %s ====" % r["label"])
    for line in r["events"]:
        print("  " + line)
    if r["err"]:
        print("  !! 出错：" + r["err"])
    print("  文字：" + (r["text"] or "（没有）"))
    if r["audio"]:
        print("  语音：%.1f 秒，%d 段" % (len(r["audio"]) / 2.0 / OUT_RATE, r.get("audio_chunks", 1)))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    play = "--no-play" not in sys.argv
    key = read_key()
    ssl_context()
    jpeg, src = get_image(args[0] if args else None)
    print("端点：%s\n照片：%s（%d KB）\n音量：%d（×%.2f）" % (URL, src, len(jpeg) // 1024, VOLUME, GAIN))

    results = []

    # A. 看图写 JSON
    a = run_turn(key, jpeg, PROMPT_JSON, tts=False, label="A 看图写 JSON（无语音）")
    show(a)
    try:
        t = a["text"].strip()
        j = json.loads(t[t.index("{"):t.rindex("}") + 1])
        print("  JSON 解析成功：", j)
        a["json"] = "成功"
    except Exception:
        a["json"] = "失败"
        print("  JSON 解析失败")
    results.append(a)

    # C. 只发文字：把 A 的卡片念出来（打卡机准备用的做法）
    j = locals().get("j")
    if a["json"] == "成功" and j:
        line = ("牌子上写着：%s。%s" % (j.get("text"), j.get("comment"))) if j.get("has_sign") and j.get("text") \
            else (j.get("comment") or "")
        if line:
            print("\n要念的这句：" + line)
            c = run_turn(key, None, PROMPT_READ.format(line=line), tts=True, label="C 念卡片（纯文字→语音）")
            show(c)
            results.append(c)
            if c["audio"]:
                save_wav(c["audio"], "/tmp/map_probe_card.wav")
                print("  已存 /tmp/map_probe_card.wav")
                if play:
                    subprocess.call(["aplay", "-q", "-D", "plughw:0,1", "/tmp/map_probe_card.wav"])

    # B. 看图说欢迎语（要语音），没语音就换参数再试
    variants = [("默认", None), ("use_tts_template", {"use_tts_template": True})]
    variants.append(("omni_mode", {"omni_mode": True, "use_tts_template": True}))
    for name, extra in variants:
        b = run_turn(key, jpeg, PROMPT_SPEAK, tts=True, extra=extra, label="B 看图说话（语音，%s）" % name)
        show(b)
        results.append(b)
        if b["audio"]:
            save_wav(b["audio"], "/tmp/map_probe_reply.wav")
            print("  已存 /tmp/map_probe_reply.wav")
            if play:
                subprocess.call(["aplay", "-q", "-D", "plughw:0,1", "/tmp/map_probe_reply.wav"])
            break

    # 汇总
    print("\n==== 汇总（毫秒，从开始连接算起）====")
    print("%-28s %6s %6s %6s %6s %6s %6s  %s" % ("测试", "建连", "排队完", "首字", "首音", "完成", "语音秒", "结果"))
    for r in results:
        sec = "%.1f" % (len(r["audio"]) / 2.0 / OUT_RATE) if r["audio"] else "-"
        res = r["err"] or ("JSON " + r["json"] if "json" in r else ("有语音" if r["audio"] else "无语音"))
        print("%-28s %6s %6s %6s %6s %6s %6s  %s" % (
            r["label"][:28], r.get("ws_ready_ms", "-"), r.get("queue_done_ms", "-"),
            r.get("first_text_ms", "-"), r.get("first_audio_ms", "-"), r.get("done_ms", "-"), sec, res[:60]))


if __name__ == "__main__":
    main()
