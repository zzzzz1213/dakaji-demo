"""audio_out.py —— 喇叭输出：一条连续的音频流，声音才不会一段一段地断。

之前每收到一小段模型语音就调用一次 maix 的 Player.play()，每段都重新起播，
段与段之间就有缝，听起来一顿一顿。这里的做法是起一个 aplay 子进程，
把 PCM 一直往它的管道里写，由它连续播。

    out = open_out()          # 有 aplay 用 aplay，没有退回 maix Player
    out.push(pcm)             # 立刻返回，排队等着播
    out.playing               # 还在响吗（按写进去的音频时长估算）
    out.flush()               # 立刻停，丢掉还没播的
    out.stop()

音量不在这里做：模型语音在解码成 PCM16 时已经乘过音量（见 wsclient.volume_gain）。
"""

import os
import queue
import shutil
import subprocess
import threading
import time

DEVICE = "plughw:0,1"          # 松果CAM 板载喇叭
RATE = 24000


class AplayOut:
    def __init__(self, device=DEVICE, rate=RATE):
        self.device = device
        self.rate = rate
        self.note = "aplay 连续流"
        self._q = queue.Queue()
        self._lock = threading.Lock()
        self._end = 0.0            # 估计播到什么时候（time.time()）
        self._proc = None
        self._stop = False
        self._start()
        threading.Thread(target=self._loop, daemon=True).start()

    # -- 子进程 --
    def _start(self):
        self._proc = subprocess.Popen(
            ["aplay", "-q", "-D", self.device, "-r", str(self.rate),
             "-f", "S16_LE", "-c", "1", "-t", "raw"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            bufsize=0)

    def _kill(self):
        p, self._proc = self._proc, None
        if p is None:
            return
        try:
            p.kill()
            p.wait(timeout=1)
        except Exception:
            pass

    # -- 对外 --
    def push(self, pcm):
        if pcm:
            self._q.put(pcm)

    def flush(self):
        """打断：丢掉还没播的，从头起一条新流（aplay 的缓冲也一起清掉）。"""
        with self._lock:
            try:
                while True:
                    self._q.get_nowait()
            except queue.Empty:
                pass
            self._end = 0.0
            self._kill()
            if not self._stop:
                self._start()

    @property
    def playing(self, tail=0.35):
        """还在响吗。tail 是留的余量：写进管道不等于已经播完。"""
        return time.time() < self._end + tail

    def quiet_for(self):
        """估计已经安静了多少秒（还在响时是负数）。回声门用。"""
        return 1e6 if self._end == 0.0 else time.time() - self._end

    def stop(self):
        self._stop = True
        self.flush()
        self._kill()

    # -- 写线程 --
    def _loop(self):
        while not self._stop:
            try:
                pcm = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            with self._lock:
                proc = self._proc
            if proc is None:
                continue
            now = time.time()
            self._end = max(now, self._end) + len(pcm) / 2.0 / self.rate
            try:
                proc.stdin.write(pcm)      # 管道满了会阻塞，正好按播放速度走
                proc.stdin.flush()
            except Exception as e:
                with self._lock:
                    if self._proc is not proc:   # flush() 已经换了新进程，是正常打断
                        continue
                    print("[喇叭] 写入失败（%s），重起 aplay" % e)
                    self._kill()
                    if not self._stop:
                        self._start()


class MaixOut:
    """兜底：板子上没有 aplay 时用 maix 的 Player（每段单独起播，可能不如 aplay 连贯）。"""

    def __init__(self, rate=RATE):
        from maix import audio
        self.rate = rate
        self.note = "maix Player（兜底）"
        self.player = audio.Player(sample_rate=rate)
        self.player.volume(80)
        self._q = queue.Queue()
        self._end = 0.0
        self._stop = False
        threading.Thread(target=self._loop, daemon=True).start()

    def push(self, pcm):
        if pcm:
            self._q.put(pcm)

    def flush(self):
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass
        self._end = 0.0

    @property
    def playing(self, tail=0.35):
        return time.time() < self._end + tail

    def quiet_for(self):
        return 1e6 if self._end == 0.0 else time.time() - self._end

    def stop(self):
        self._stop = True

    def _loop(self):
        while not self._stop:
            try:
                pcm = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            self._end = max(time.time(), self._end) + len(pcm) / 2.0 / self.rate
            try:
                self.player.play(pcm)
            except Exception as e:
                print("[喇叭] 播放失败：", e)


def open_out():
    backend = os.environ.get("CHECKIN_SPK_BACKEND", "").strip()
    if backend != "maix" and shutil.which("aplay"):
        try:
            return AplayOut()
        except Exception as e:
            print("[喇叭] aplay 不可用，退回 maix Player：", e)
    return MaixOut()
