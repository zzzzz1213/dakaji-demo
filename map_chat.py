"""map_chat.py —— 面壁开放平台 MiniCPM-o-4.5-Realtime 的「一问一答」模式（mode=chat），最小客户端。

一次调用 = 开一个会话、问一次、收完、关掉：

    r = map_chat.ask(key, "这是什么？", image=jpeg_bytes)             # 只要文字
    r = map_chat.ask(key, "念出：你好", tts=True, on_audio=out.push)   # 边收边播语音
    r["text"], r["first_audio_ms"], r["done_ms"]

协议：https://minicpmo45.modelbest.cn/docs/zh/realtime-api/chat/
  连上 → 等 session.queue_done → 发 session.init → 等 session.created
  → 发 input.append（messages 里放图片和文字）→ 收 response.output.delta（text / audio）
  → 收到 response.done 就结束 → 发 session.close
只用标准库（有 numpy 时解码语音更快）。WebSocket 客户端在 wsclient.py。
"""

import base64
import json
import os
import threading
import time

from wsclient import WebSocket, f32_b64_to_pcm16, ssl_context

HOST = os.environ.get("MAP_HOST", "wss://api.modelbest.cn")
MODEL = os.environ.get("MAP_MODEL", "MiniCPM-o-4.5-Realtime")
KEY_FILE = "/root/.minicpm_key"
OUT_RATE = 24000          # 模型语音：24 kHz 单声道


def read_key():
    """个人 API Key：环境变量 MAP_API_KEY 优先，其次 /root/.minicpm_key。"""
    k = os.environ.get("MAP_API_KEY", "").strip()
    if not k:
        try:
            with open(KEY_FILE) as f:
                k = f.read().strip()
        except OSError:
            k = ""
    return k


class MapError(Exception):
    pass


def ask(key, prompt, image=None, tts=False, on_text=None, on_audio=None, gain=1.0,
        max_new_tokens=200, timeout=30, on_queue=None):
    """问一次。image 是 JPEG 字节（可选）；tts=True 时边收边把 PCM16 交给 on_audio。
    返回 {"text", "audio_s", "ws_ms", "first_text_ms", "first_audio_ms", "done_ms"}；出错抛 MapError。"""
    url = "%s/v1/realtime?mode=chat&model=%s" % (HOST, MODEL)
    content = prompt
    if image:
        content = [{"type": "image", "data": base64.b64encode(image).decode()},
                   {"type": "text", "text": prompt}]
    inp = {
        "messages": [{"role": "user", "content": content}],
        "streaming": True,
        "generation": {"max_new_tokens": max_new_tokens},
        "image": {"max_slice_nums": 1},
        "tts": {"enabled": bool(tts)},
        "enable_thinking": False,
    }
    r = {"text": "", "audio_s": 0.0}
    t0 = time.time()
    ms = lambda: int((time.time() - t0) * 1000)
    ssl_context()
    try:
        ws = WebSocket.connect(url, {"Authorization": "Bearer " + key}, timeout=15)
    except Exception as e:
        raise MapError("连不上模型：%s" % e)
    r["ws_ms"] = ms()
    err = []

    def give_up():                      # recv 没有总超时，到点直接关连接让它退出
        err.append("超过 %d 秒没答完" % timeout)
        ws.close()
    dog = threading.Timer(timeout, give_up)
    dog.daemon = True
    dog.start()
    try:
        while True:
            raw = ws.recv()
            if raw is None:
                raise MapError(err[0] if err else "模型断开了连接")
            msg = json.loads(raw)
            typ = msg.get("type")
            if typ in ("session.queued", "session.queue_update"):
                if on_queue:
                    on_queue(msg.get("position"), msg.get("estimated_wait_s"))
            elif typ == "session.queue_done":
                ws.send_text(json.dumps({"type": "session.init", "payload": {}}))
            elif typ == "session.created":
                ws.send_text(json.dumps({"type": "input.append", "input": inp}, ensure_ascii=False))
            elif typ == "response.output.delta":
                if msg.get("kind") == "text" and msg.get("text"):
                    r.setdefault("first_text_ms", ms())
                    r["text"] += msg["text"]
                    if on_text:
                        on_text(msg["text"])
                elif msg.get("kind") == "audio" and msg.get("audio"):
                    r.setdefault("first_audio_ms", ms())
                    pcm = f32_b64_to_pcm16(msg["audio"], gain)
                    r["audio_s"] += len(pcm) / 2.0 / OUT_RATE
                    if on_audio:
                        on_audio(pcm)
            elif typ == "response.done":
                if msg.get("text") and not r["text"]:
                    r["text"] = msg["text"]
                if msg.get("audio") and on_audio:      # 非流式时整段音频在这里
                    pcm = f32_b64_to_pcm16(msg["audio"], gain)
                    r["audio_s"] += len(pcm) / 2.0 / OUT_RATE
                    on_audio(pcm)
                r["done_ms"] = ms()
                return r
            elif typ == "error":
                e = msg.get("error") or {}
                raise MapError("%s：%s" % (e.get("code", "error"), e.get("message", "")))
            elif typ == "session.closed":
                raise MapError("会话被关闭：%s" % msg.get("reason"))
    except MapError:
        raise
    except Exception as e:
        raise MapError(err[0] if err else "%s: %s" % (e.__class__.__name__, e))
    finally:
        dog.cancel()
        try:
            ws.send_text(json.dumps({"type": "session.close", "reason": "turn_done"}))
        except Exception:
            pass
        ws.close()


def ping(key, timeout=10):
    """只连上、等到排队完成就关掉，用来启动时确认 Key 和网络没问题。返回毫秒。"""
    url = "%s/v1/realtime?mode=chat&model=%s" % (HOST, MODEL)
    t0 = time.time()
    ssl_context()
    try:
        ws = WebSocket.connect(url, {"Authorization": "Bearer " + key}, timeout=timeout)
    except Exception as e:
        raise MapError("连不上模型：%s" % e)
    dog = threading.Timer(timeout, ws.close)       # 一直排队不放行也别卡死
    dog.daemon = True
    dog.start()
    try:
        while True:
            raw = ws.recv()
            if raw is None:
                raise MapError("模型断开了连接（或 %d 秒没排上）" % timeout)
            msg = json.loads(raw)
            if msg.get("type") == "session.queue_done":
                return int((time.time() - t0) * 1000)
            if msg.get("type") == "error":
                raise MapError(str(msg.get("error")))
    except MapError:
        raise
    except Exception as e:
        raise MapError("%s: %s" % (e.__class__.__name__, e))
    finally:
        dog.cancel()
        try:
            ws.send_text(json.dumps({"type": "session.close", "reason": "ping"}))
        except Exception:
            pass
        ws.close()
