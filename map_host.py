"""map_host.py —— 打卡机的「主持人」：面壁开放平台 MiniCPM-o（默认 5.5，接法见 map_chat.py）+ 喇叭。

每次打卡分两步，都在后台线程里做，不卡界面：
  ① 看图出卡片：照片 + CARD_PROMPT → 模型只回一个 JSON（画面描述、欢迎语）→ 屏幕马上显示
  ② 念卡片：把卡片拼成一句话（checkin.speech_line），只发文字，让模型用语音原样念出来，边收边播
真机实测：4.5 一问一答（2026-12-08）① 约 1.3 秒出卡片，② 再约 1 秒开口；
5.5 实时会话（2026-12-23，map_probe_duplex.py）① 约 1.7 秒出卡片，② 约 1.1 秒开口。屏幕和喇叭说的一定是同一句。

main.py 只用到这些：
    host = Host(); host.start()
    host.status / host.ready / host.volume / host.set_volume(v)
    host.announce(jpeg, number)   # 拍完照调用
    host.turn                     # card（卡片）、spoken（念的那句）、responded（卡片到了）、final（全部结束）
    host.busy / host.turn_done() / host.cut() / host.end_turn() / host.stop()

需要：个人 API Key（platform.modelbest.cn 申请），放 /root/.minicpm_key 或环境变量 MAP_API_KEY。
不需要麦克风，也不需要在板子上装语音模型。每次打卡开一个短会话，现场多台设备各用各的 Key 互不影响。
"""

import math
import os
import struct
import threading
import time

import checkin
import map_chat
import wsclient

PLAY_RATE = 24000
VOLUME_FILE = "/root/.checkin_volume"     # 屏幕上调过的音量存在这里，重启后沿用
DEFAULT_VOLUME = 40                       # 0–100；40 约为满音量的四分之一（2026-12-08 真机试听定的）
VOLUME_STEP = 10


def load_volume():
    """音量来源优先级：环境变量 CHECKIN_VOLUME → /root/.checkin_volume → 默认 40。"""
    v = os.environ.get("CHECKIN_VOLUME", "").strip()
    if v.isdigit():
        return max(0, min(100, int(v)))
    try:
        with open(VOLUME_FILE) as f:
            v = f.read().strip()
        if v.isdigit():
            return max(0, min(100, int(v)))
    except OSError:
        pass
    return DEFAULT_VOLUME


class Host:
    def __init__(self, volume=None):
        self.key = map_chat.read_key()
        self.status = "模型未连接"
        self.turn = None
        self._ok = False
        self._stop = False
        self._worker = None
        import audio_out
        self.out = audio_out.open_out()          # aplay 连续流，见 audio_out.py
        self.volume = load_volume() if volume is None else max(0, min(100, int(volume)))
        print("[主持人] %s（map_chat %s）  模型：%s  音量：%d  喇叭：%s" % (
            "一问一答版" if map_chat.USE_CHAT else "实时会话版", map_chat.VERSION,
            map_chat.MODEL, self.volume, self.out.note))

    # ------------------------------------------------------------ 音量
    @property
    def gain(self):
        return wsclient.volume_gain(self.volume)

    def set_volume(self, v, save=True, beep=True):
        self.volume = max(0, min(100, int(v)))
        if save:
            try:
                with open(VOLUME_FILE, "w") as f:
                    f.write(str(self.volume))
            except OSError as e:
                print("[主持人] 音量没存上：", e)
        if beep and not self.out.playing:
            self.out.push(self._tone())
        print("[主持人] 音量 %d" % self.volume)
        return self.volume

    def volume_up(self):
        return self.set_volume(self.volume + VOLUME_STEP)

    def volume_down(self):
        return self.set_volume(self.volume - VOLUME_STEP)

    def _tone(self, ms=150, hz=880):
        n = PLAY_RATE * ms // 1000
        amp = 12000 * self.gain
        return struct.pack("<%dh" % n, *[int(amp * math.sin(2 * math.pi * hz * i / PLAY_RATE)) for i in range(n)])

    # ------------------------------------------------------------ 生命周期
    def start(self):
        threading.Thread(target=self._check_loop, daemon=True).start()

    def stop(self):
        self._stop = True
        self.turn = None
        self.out.stop()

    @property
    def ready(self):
        return self._ok

    def _check_loop(self):
        """启动时连一下确认 Key 和网络；不通就每 10 秒再试，直到通了为止。"""
        if not self.key:
            self.status = "没找到 Key：/root/.minicpm_key"
            print("[主持人] " + self.status)
            return
        while not self._stop and not self._ok:
            self.status = "模型连接中…"
            try:
                ms = map_chat.ping(self.key)
                self._ok = True
                self.status = "模型已就绪"
                print("[主持人] 模型可用，建连 %d 毫秒" % ms)
            except Exception as e:
                self.status = "模型连不上：%s" % str(e)[:30]
                print("[主持人] 连接检查失败：", e)
                time.sleep(10)

    # ------------------------------------------------------------ 一轮打卡
    def announce(self, jpeg, number):
        """拍完照调用。返回 False 表示没有 Key，这一轮只能存照片。"""
        if not self.key:
            return False
        if self.busy:
            self.cut()
        t = {"number": number, "card": None, "spoken": "", "responded": False, "final": False,
             "t0": time.time(), "error": ""}
        self.turn = t
        self._worker = threading.Thread(target=self._run, args=(t, jpeg), daemon=True)
        self._worker.start()
        return True

    def _run(self, t, jpeg):
        live = lambda: self.turn is t and not self._stop      # 用户已经点了「继续打卡」就别再播了

        # ① 看图出卡片
        try:
            r = map_chat.ask(self.key, checkin.CARD_PROMPT, image=jpeg, max_new_tokens=160,
                             on_queue=self._on_queue, json_keys=checkin.CARD_KEYS)
            card = checkin.parse_card(r["text"])
            print("[模型] 卡片 %.1f 秒（建连 %.1f，首字 %.1f）：%s" % (
                r["done_ms"] / 1000.0, r.get("ws_ms", 0) / 1000.0, r.get("first_text_ms", 0) / 1000.0, r["text"]))
            if r.get("pieces"):
                print("[模型] 卡片分段：" + "  ".join("%.1fs「%s」" % (t / 1000.0, p) for t, p in r["pieces"]))
            if card is None:
                t["error"] = "模型没按格式回答"
            self._ok, self.status = True, "模型已就绪"
        except map_chat.MapError as e:
            card = None
            t["error"] = str(e)
            self.status = "模型出错：%s" % str(e)[:30]
            print("[主持人] 看图失败：", e)
        if not live():
            return
        line = checkin.speech_line(card, t["number"])
        t["card"], t["spoken"], t["responded"] = card, line, True     # 屏幕现在就能出卡片

        # ② 念卡片（只发文字）
        if not t["error"] or card is not None:
            def play(pcm):
                if live():
                    t.setdefault("open_s", time.time() - t["t0"])
                    self.out.push(pcm)
            try:
                r = map_chat.ask(self.key, checkin.READ_PROMPT % line, tts=True,
                                 on_audio=play, gain=self.gain, max_new_tokens=120)
                if "open_s" in t:
                    print("[主持人] 念卡片：语音 %.1f 秒，从拍照算起 %.1f 秒开口" % (r["audio_s"], t["open_s"]))
            except map_chat.MapError as e:
                print("[主持人] 念卡片失败：", e)
        t["final"] = True

    def _on_queue(self, pos, wait):
        self.status = "模型排队中：第 %s 位，约 %s 秒" % (pos, wait)

    def end_turn(self):
        self.turn = None

    def cut(self):
        """停掉正在播的语音（提前点「继续打卡」时用）。"""
        self.out.flush()

    def turn_done(self, quiet=0.3):
        t = self.turn
        return bool(t and t["final"]) and not self.out.playing

    @property
    def busy(self):
        w = self._worker
        return self.out.playing or (w is not None and w.is_alive() and self.turn is not None)
