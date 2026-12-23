"""map_chat.py —— 面壁开放平台 MiniCPM-o 的最小客户端：问一次、收完、关掉。

    r = map_chat.ask(key, "这是什么？", image=jpeg_bytes)             # 只要文字
    r = map_chat.ask(key, "念出：你好", tts=True, on_audio=out.push)   # 边收边播语音
    r["text"], r["first_audio_ms"], r["done_ms"]

按模型自动选接法（也可以用环境变量 MAP_MODE=chat / duplex 强制）：

■ MiniCPM-o-5.5（默认）：实时会话（mode=video 带图 / mode=audio 不带图）
  5.5 不支持一问一答，回答「This service only supports realtime audio/video sessions」。
  实时会话里没有「发一个问题」这一步，所以把问题放进 session.init 的 system_prompt，
  前面加一句「会话一开始，不要等对方说话，立刻……」，然后每秒送一个 Unit（1 秒静音，带图时再加一张 JPEG），
  模型自己开口；它回到 listen 就算答完。
  真机实测（2026-12-23，map_probe_duplex.py）：建好会话后约 0.5 秒出第一段文字，
  再约 0.3 秒出第一段语音；语音是 24 kHz float32，每秒一段，跟着 Unit 的节奏来。
  注意：tts_enabled=False 时服务端照样会发语音，这里直接丢掉。

■ MiniCPM-o-4.5-Realtime：一问一答（mode=chat）
  https://minicpmo45.modelbest.cn/docs/zh/realtime-api/chat/
  连上 → session.queue_done → session.init → session.created → input.append（图片和文字）
  → response.output.delta（text / audio）→ response.done 结束

实时会话的帧格式参考官方 Python SDK openbmb-realtime 0.2.0 的 protocol.py。
只用标准库（有 numpy 时解码语音更快）。WebSocket 客户端在 wsclient.py。
"""

import base64
import json
import os
import threading
import time

from wsclient import WebSocket, f32_b64_to_pcm16, ssl_context

VERSION = "2026-12-23b"    # 改了接法就改这里，启动时会打印，方便确认板子上是不是新代码
HOST = os.environ.get("MAP_HOST", "wss://api.modelbest.cn")
MODEL = os.environ.get("MAP_MODEL", "MiniCPM-o-5.5")
KEY_FILE = "/root/.minicpm_key"
OUT_RATE = 24000          # 模型语音：24 kHz 单声道
IN_RATE = 16000           # 实时会话上行：16 kHz 单声道 float32，每个 Unit 一秒

# 一问一答只有 4.5 支持；其他模型（5.5）走实时会话
_mode = os.environ.get("MAP_MODE", "").strip().lower()
USE_CHAT = _mode == "chat" or (_mode != "duplex" and "4.5" in MODEL)

# 实时会话：开场引导语（实测少了这句模型会一直 listen，等人说话）
DUPLEX_LEAD = "会话一开始，不要等对方说话，立刻按下面的要求回答，答完就停。\n"
_SILENCE = None


def _silence_b64():
    global _SILENCE
    if _SILENCE is None:
        _SILENCE = base64.b64encode(b"\x00" * (IN_RATE * 4)).decode()    # float32 的 0.0 就是 4 个 0 字节
    return _SILENCE


def _headers(key):
    return {"Authorization": "Bearer " + key, "Sec-WebSocket-Protocol": "map.realtime"}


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
        max_new_tokens=200, timeout=30, on_queue=None, json_keys=None):
    """问一次。image 是 JPEG 字节（可选）；tts=True 时边收边把 PCM16 交给 on_audio。
    返回 {"text", "audio_s", "ws_ms", "first_text_ms", "first_audio_ms", "done_ms"}；出错抛 MapError。"""
    fn = _ask_chat if USE_CHAT else _ask_duplex
    return fn(key, prompt, image=image, tts=tts, on_text=on_text, on_audio=on_audio, gain=gain,
              max_new_tokens=max_new_tokens, timeout=timeout, on_queue=on_queue, json_keys=json_keys)


def _looks_like_full_json(text, keys):
    """看图出卡片时：JSON 已经完整就不用再等模型回到 listen。
    真机实测（2026-12-23）：5.5 第一段就把字段全发完了，只差最后的 }，要再等约 3 秒才补上 } 并回到 listen。
    所以 keys 里的字段都齐了、只差 } 也算完整。keys 为空时只认带 } 的完整 JSON。"""
    t = text.strip()
    if "{" not in t:
        return False
    t = t[t.index("{"):]
    for cand in (t[:t.rindex("}") + 1] if "}" in t else None, t + "}" if keys else None):
        if not cand:
            continue
        try:
            obj = json.loads(cand)
        except ValueError:
            continue
        if isinstance(obj, dict) and all(k in obj for k in (keys or ())):
            return True
    return False


def _ask_duplex(key, prompt, image=None, tts=False, on_text=None, on_audio=None, gain=1.0,
                max_new_tokens=200, timeout=30, on_queue=None, json_keys=None):
    """实时会话版：问题放 system_prompt，每秒送一个 Unit，模型回到 listen 就算答完。"""
    mode = "video" if image else "audio"
    url = "%s/v1/realtime?mode=%s&model=%s" % (HOST, mode, MODEL)
    init = {"type": "session.init", "payload": {
        "system_prompt": DUPLEX_LEAD + prompt,
        "config": {"tts_enabled": bool(tts), "max_tokens": max_new_tokens},
        "max_slice_nums": 1,
    }}
    unit = {"audio": _silence_b64()}
    if image:
        unit["video_frames"] = [base64.b64encode(image).decode()]
    unit_frame = json.dumps({"type": "input.append", "input": unit})

    r = {"text": "", "audio_s": 0.0}
    t0 = time.time()
    ms = lambda: int((time.time() - t0) * 1000)
    ssl_context()
    try:
        ws = WebSocket.connect(url, _headers(key), timeout=15)
    except Exception as e:
        raise MapError("连不上模型：%s" % e)
    r["ws_ms"] = ms()
    stop = threading.Event()
    err = []

    def sender():                       # 每秒一个 Unit，模型靠它推进；答完或出错就停
        while not stop.is_set():
            try:
                ws.send_text(unit_frame)
            except Exception as e:
                if not stop.is_set():
                    err.append("发送失败：%s" % e)
                    ws.close()
                return
            stop.wait(1.0)

    def give_up():
        if not stop.is_set():
            err.append("超过 %d 秒没答完" % timeout)
            stop.set()
            ws.close()
    dog = threading.Timer(timeout, give_up)
    dog.daemon = True
    dog.start()
    try:
        while True:
            raw = ws.recv()
            if raw is None:
                if r["text"] and err and err[0].startswith("超过"):
                    break                                   # 超时但已经有字：用已有的
                raise MapError(err[0] if err else "模型断开了连接")
            msg = json.loads(raw)
            typ = msg.get("type")
            kind = msg.get("kind")
            if typ in ("session.queued", "session.queue_update"):
                if on_queue:
                    on_queue(msg.get("position"), msg.get("estimated_wait_s"))
            elif typ in ("session.queue_done", "queue_done"):
                ws.send_text(json.dumps(init, ensure_ascii=False))
            elif typ == "session.created":
                threading.Thread(target=sender, daemon=True).start()
            elif typ == "response.output.delta" and kind == "text":
                piece = msg.get("text") or ""
                if piece:
                    r.setdefault("first_text_ms", ms())
                    r["text"] += piece
                    r.setdefault("pieces", []).append((ms(), piece))
                    if on_text:
                        on_text(piece)
                    if not tts and _looks_like_full_json(r["text"], json_keys):
                        break
            elif typ == "response.output.delta" and kind == "audio":
                if tts and msg.get("audio"):
                    r.setdefault("first_audio_ms", ms())
                    pcm = f32_b64_to_pcm16(msg["audio"], gain)
                    r["audio_s"] += len(pcm) / 2.0 / OUT_RATE
                    if on_audio:
                        on_audio(pcm)
            elif typ == "response.output.delta" and kind == "listen":
                if r["text"] or r["audio_s"]:
                    break                                   # 说完了，回到听
            elif typ == "error":
                e = msg.get("error") or {}
                if isinstance(e, dict):
                    raise MapError("%s：%s" % (e.get("code", "error"), e.get("message", "")))
                raise MapError(str(e))
            elif typ == "session.closed":
                if r["text"]:
                    break
                raise MapError("会话被关闭：%s" % msg.get("reason"))
            # response.done 只是「这一秒的 Unit 结束」，模型后面还会接着说，不当结束
        r["done_ms"] = ms()
        return r
    except MapError:
        raise
    except Exception as e:
        if r["text"] and err and err[0].startswith("超过"):    # 超时但已经有字：用已有的
            r["done_ms"] = ms()
            return r
        raise MapError(err[0] if err else "%s: %s" % (e.__class__.__name__, e))
    finally:
        stop.set()
        dog.cancel()
        try:
            ws.send_text(json.dumps({"type": "session.close", "reason": "user_stop"}))
        except Exception:
            pass
        ws.close()


def _ask_chat(key, prompt, image=None, tts=False, on_text=None, on_audio=None, gain=1.0,
              max_new_tokens=200, timeout=30, on_queue=None, json_keys=None):
    """一问一答版（4.5）。"""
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
    url = "%s/v1/realtime?mode=%s&model=%s" % (HOST, "chat" if USE_CHAT else "audio", MODEL)
    t0 = time.time()
    ssl_context()
    try:
        ws = WebSocket.connect(url, _headers(key), timeout=timeout)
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
