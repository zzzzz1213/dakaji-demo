"""map_probe_duplex.py —— 测 MiniCPM-o-5.5 的实时会话（mode=video / mode=audio）能不能撑起打卡机。

背景：5.5 不支持一问一答（mode=chat），只支持实时音视频会话。实时会话里没有「发一条文字问题」，
只能在开会话时给 system_prompt，然后每秒送一段音频（+ 一张画面），模型自己决定什么时候开口。
这个脚本把几种可能的接法都试一遍，把服务端发回来的每种事件都打出来，看哪种能用。

在哪运行：板子（和 wsclient.py 放在同一个文件夹）
    python3 -u map_probe_duplex.py                  # 用摄像头拍一张，举着牌子对准镜头
    python3 -u map_probe_duplex.py /root/sign.jpg   # 用现成的照片
    python3 -u map_probe_duplex.py --only=1,3       # 只跑第 1、3 项
    python3 -u map_probe_duplex.py --no-play        # 不出声
把整段输出发回来就行。

协议参考 openbmb-realtime 0.2.0（官方 Python SDK）的 protocol.py / o5_v5.py / session.py。
"""

import base64
import json
import os
import struct
import subprocess
import sys
import threading
import time
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wsclient import WebSocket, ssl_context, f32_b64_to_pcm16, volume_gain

HOST = os.environ.get("MAP_HOST", "wss://api.modelbest.cn")
MODEL = os.environ.get("MAP_MODEL", "MiniCPM-o-5.5")
KEY_FILE = "/root/.minicpm_key"
IN_RATE = 16000            # 上行：16 kHz 单声道 float32，每个 Unit 一秒
OUT_RATE = 24000           # 下行语音：24 kHz
UNITS = 10                 # 每项最多送几秒
GRACE = 4                  # 送完后再等几秒
VOLUME = int(next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--volume=")),
                  os.environ.get("MAP_VOLUME", "40")))
GAIN = volume_gain(VOLUME)

SILENCE = base64.b64encode(struct.pack("<%df" % IN_RATE, *([0.0] * IN_RATE))).decode()

# 第一轮实测：视频会话用「一看到画面就……」的说法，模型一直 listen；
# 音频会话用「会话一开始，不要等对方说话，立刻……」的说法，模型马上开口了。所以都改成后一种说法。
PROMPT_JSON = """你是活动打卡机，你能看到摄像头画面，画面里的人可能举着一块手举牌。
会话一开始，不要等对方说话，立刻看画面，只输出一个 JSON 对象，输出完就停：
{"has_sign": true或false, "text": "牌子上的文字，原样照抄", "style": "牌子的样式，15字以内", "comment": "一句热情俏皮的打卡欢迎语，20字以内，呼应牌子内容"}
屏幕、海报、背景里的文字不算手举牌。不要编牌子上没有的字。只描述牌子，不评价人的长相。"""

PROMPT_SPEAK = """你是活动现场的打卡机主持人，你能看到摄像头画面。会话一开始，不要等对方说话，
立刻用一两句口语化的中文：先念出画面里手举牌上的字，再热情俏皮地欢迎他；没有牌子就邀请他举起牌子。不超过40个字，说完就停。"""

PROMPT_READ = """你是活动打卡机的播报员。会话一开始，不要等对方说话，立刻用热情、口语化的语气，
原样念出下面这句话，一个字都不要增减，念完就停：
牌子上写着：松果CAM 开发者活动。欢迎来打卡，今天也要元气满满！"""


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
    from maix import camera, time as mtime
    cam = camera.Camera(640, 480)
    print("3 秒后拍照，请把牌子举到镜头前……")
    for _ in range(30):
        cam.read()
        mtime.sleep_ms(100)
    img = cam.read()
    img.save("/tmp/map_probe.jpg", quality=80)
    del cam
    return open("/tmp/map_probe.jpg", "rb").read(), "/tmp/map_probe.jpg"


def ordinary_init(prompt, tts, hd=False, slices=1):
    """hd / slices：画面清晰度。默认每张图只有 64 个视觉 token，读小字可能不够。
    vision_hd、max_slice_nums 都是官方 SDK（RealtimeConfig / connect）里的参数。"""
    cfg = {"tts_enabled": tts, "max_tokens": 200}
    if hd:
        cfg["vision_hd"] = True
    return {"type": "session.init", "payload": {
        "system_prompt": prompt,
        "config": cfg,
        "max_slice_nums": slices,
    }}


def ordinary_unit(i, jpeg_b64):
    inp = {"audio": SILENCE}
    if jpeg_b64:
        inp["video_frames"] = [jpeg_b64]
    return {"type": "input.append", "input": inp}


def v5_init(prompt):
    return {"type": "session.init", "payload": {
        "fc_duplex": True,
        "protocol_version": "5",
        "system": {"segments": [{"kind": "text", "text": prompt}], "tools": []},
        "generate_audio": False,
        "config": {"decoding_policy": "constrained_decoding", "auto_execute_tools": False},
    }}


def v5_unit(i, jpeg_b64):
    inp = {"input_id": "input_%06d" % i, "audio_base64": SILENCE, "sample_rate": IN_RATE}
    if jpeg_b64:
        inp["video_frames"] = [jpeg_b64]
        inp["max_slice_nums"] = 1
    return {"type": "input.append", "input": inp}


def brief(msg):
    """事件摘要：去掉大块音频，截断长字段。"""
    out = {}
    for k, v in msg.items():
        if k in ("audio", "delta") and isinstance(v, str) and len(v) > 80:
            out[k] = "<%d 字节 base64>" % len(v)
        else:
            out[k] = v
    return json.dumps(out, ensure_ascii=False)[:300]


def pick_text(msg):
    typ = msg.get("type", "")
    if typ == "response.output.delta" and msg.get("kind") == "text":
        return msg.get("text") or msg.get("delta") or ""
    if typ in ("response.output.delta/text", "response.output_text.delta"):
        return msg.get("text") or msg.get("delta") or ""
    if typ == "response.spoken.delta":
        return "".join(s.get("text", "") for s in (msg.get("steps") or [])
                       if isinstance(s, dict) and s.get("kind") == "text")
    return ""


def pick_audio(msg):
    typ = msg.get("type", "")
    if typ in ("response.output.delta", "response.output.delta/audio", "response.output_audio.delta",
               "response.spoken.delta"):
        if typ == "response.output.delta" and msg.get("kind") != "audio":
            return None
        a = msg.get("audio") or msg.get("delta")
        return a if isinstance(a, str) and a else None
    return None


def is_listen(msg):
    """模型说完、回到听的状态。注意 response.done 只是「这一秒的 Unit 结束」，后面还会接着说，不能当结束。"""
    typ = msg.get("type", "")
    return ((typ == "response.output.delta" and msg.get("kind") == "listen")
            or typ == "response.output.delta/listen"
            or (typ == "response.spoken.end" and msg.get("reason") in ("listen", "turn_eos")))


def run(key, label, mode, init, make_unit, jpeg_b64):
    url = "%s/v1/realtime?mode=%s&model=%s" % (HOST, mode, MODEL)
    r = {"label": label, "text": "", "audio": b"", "chunks": 0, "err": "", "events": [], "seen": {}}
    print("\n==== %s ====\n  %s" % (label, url))
    t0 = time.time()
    ms = lambda: int((time.time() - t0) * 1000)
    try:
        ws = WebSocket.connect(url, {"Authorization": "Bearer " + key,
                                     "Sec-WebSocket-Protocol": "map.realtime"}, timeout=15)
    except Exception as e:
        r["err"] = "连接失败：%s" % e
        print("  !! " + r["err"])
        return r
    stop = threading.Event()
    deadline = [time.time() + 40]

    def sender():
        for i in range(UNITS):
            if stop.is_set():
                return
            try:
                ws.send_text(json.dumps(make_unit(i, jpeg_b64)))
            except Exception as e:
                r["err"] = r["err"] or "发送失败：%s" % e
                return
            r.setdefault("first_unit_ms", ms())
            stop.wait(1.0)
        deadline[0] = min(deadline[0], time.time() + GRACE)

    def watchdog():
        while not stop.is_set():
            if time.time() > deadline[0]:
                stop.set()
                ws.close()
                return
            time.sleep(0.2)
    threading.Thread(target=watchdog, daemon=True).start()

    try:
        while not stop.is_set():
            raw = ws.recv()
            if raw is None:
                r["err"] = r["err"] or "服务端关闭了连接"
                break
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            typ = msg.get("type", "?")
            m = msg.get("metrics")
            if isinstance(m, dict) and m.get("vision_tokens"):
                r["vt"] = "%s tok / %s 片" % (m.get("vision_tokens"), m.get("vision_slices"))
            key_seen = typ + ("/" + msg["kind"] if isinstance(msg.get("kind"), str) else "")
            n = r["seen"].get(key_seen, 0)
            r["seen"][key_seen] = n + 1
            if n < 3:                       # 每种事件只打前 3 条
                line = "%6d ms  %s" % (ms(), brief(msg))
                print("  " + line)

            if typ in ("session.queue_done", "queue_done"):
                ws.send_text(json.dumps(init, ensure_ascii=False))
            elif typ == "session.created":
                r["created_ms"] = ms()
                threading.Thread(target=sender, daemon=True).start()
            elif typ == "error":
                r["err"] = brief(msg)
                break
            elif typ == "session.closed":
                r["err"] = r["err"] or "会话被关闭：%s" % msg.get("reason")
                break

            t = pick_text(msg)
            if t:
                r.setdefault("first_text_ms", ms())
                r["text"] += t
            a = pick_audio(msg)
            if a:
                r.setdefault("first_audio_ms", ms())
                try:
                    r["audio"] += f32_b64_to_pcm16(a, GAIN)
                    r["chunks"] += 1
                except Exception as e:
                    r["err"] = "语音解码失败：%s" % e
            if typ == "response.done" and msg.get("text"):
                print("  %6d ms  [Unit 结束] text=%s" % (ms(), msg.get("text")))
            if (r["text"] or r["audio"]) and is_listen(msg):
                r["done_ms"] = ms()
                break
    except Exception as e:
        if not stop.is_set():
            r["err"] = r["err"] or "%s: %s" % (e.__class__.__name__, e)
    finally:
        stop.set()
        try:
            ws.send_text(json.dumps({"type": "session.close", "reason": "user_stop"}))
        except Exception:
            pass
        ws.close()

    print("  事件种类：%s" % ", ".join("%s×%d" % kv for kv in r["seen"].items()))
    if r.get("vt"):
        print("  画面：%s" % r["vt"])
    if r["err"]:
        print("  !! " + r["err"])
    print("  文字：" + (r["text"] or "（没有）"))
    if r["audio"]:
        print("  语音：%.1f 秒，%d 段" % (len(r["audio"]) / 2.0 / OUT_RATE, r["chunks"]))
    return r


def save_wav(pcm, path):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(OUT_RATE)
        w.writeframes(pcm)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    only = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--only=")), "")
    only = {int(x) for x in only.split(",") if x.strip().isdigit()}
    play = "--no-play" not in sys.argv
    key = read_key()
    ssl_context()
    jpeg, src = get_image(args[0] if args else None)
    jb = base64.b64encode(jpeg).decode()
    print("模型：%s\n照片：%s（%d KB）" % (MODEL, src, len(jpeg) // 1024))

    tests = [
        (1, "1 音频会话·念一句话（要语音）", "audio", ordinary_init(PROMPT_READ, True), ordinary_unit, None),
        (2, "2 视频会话·念一句话（要语音）", "video", ordinary_init(PROMPT_READ, True), ordinary_unit, jb),
        (3, "3 视频会话·看图出 JSON（无语音）", "video", ordinary_init(PROMPT_JSON, False), ordinary_unit, jb),
        (4, "4 视频会话·看图说话（要语音）", "video", ordinary_init(PROMPT_SPEAK, True), ordinary_unit, jb),
        (5, "5 视频会话 v5·看图出 JSON（无语音）", "video", v5_init(PROMPT_JSON), v5_unit, jb),
        # 读不出牌子时测清晰度：同一张图，逐步提高视觉 token
        (6, "6 JSON·vision_hd", "video", ordinary_init(PROMPT_JSON, False, hd=True), ordinary_unit, jb),
        (7, "7 JSON·切 4 片", "video", ordinary_init(PROMPT_JSON, False, slices=4), ordinary_unit, jb),
        (8, "8 JSON·hd+切 4 片", "video", ordinary_init(PROMPT_JSON, False, hd=True, slices=4), ordinary_unit, jb),
    ]
    if not only:
        only = {1, 2, 3, 4}        # v5 第一轮没反应，默认不跑；要跑加 --only=5
    results = []
    for no, label, mode, init, unit, img in tests:
        if only and no not in only:
            continue
        r = run(key, label, mode, init, unit, img)
        results.append(r)
        if r["audio"]:
            path = "/tmp/map_probe_duplex_%d.wav" % no
            save_wav(r["audio"], path)
            print("  已存 %s" % path)
            if play:
                subprocess.call(["aplay", "-q", "-D", "plughw:0,1", path])

    print("\n==== 汇总（毫秒，从开始连接算起）====")
    print("%-26s %6s %6s %6s %6s %6s  %s" % ("测试", "建好", "首字", "首音", "结束", "语音秒", "结果"))
    for r in results:
        sec = "%.1f" % (len(r["audio"]) / 2.0 / OUT_RATE) if r["audio"] else "-"
        res = r["err"] or ("有文字" if r["text"] else "") + (" 有语音" if r["audio"] else "") or "没输出"
        res = ("[%s] " % r["vt"] if r.get("vt") else "") + res
        print("%-26s %6s %6s %6s %6s %6s  %s" % (r["label"][:26], r.get("created_ms", "-"),
              r.get("first_text_ms", "-"), r.get("first_audio_ms", "-"), r.get("done_ms", "-"), sec, res[:80]))


if __name__ == "__main__":
    main()
