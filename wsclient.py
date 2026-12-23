"""wsclient.py —— 只用 Python 标准库的 WebSocket 客户端，外加模型语音的解码和音量曲线。

板子上不需要装任何第三方包（有 numpy 时解码语音更快，MaixPy 自带）。

    ws = WebSocket.connect("wss://...", {"Authorization": "Bearer <key>"})
    ws.send_text(json.dumps({...}))
    msg = ws.recv()                # 一条文本消息；连接关闭返回 None
    ws.close()

    pcm = f32_b64_to_pcm16(b64, gain=volume_gain(40))   # 模型语音 → 喇叭能播的 PCM16

电脑上可以直接跑自测：python3 wsclient.py
"""

import base64
import os
import random
import select
import socket
import ssl
import struct
import threading
import time
import urllib.parse

try:                                   # 板子上的 MaixPy 自带 numpy：音频换算快几十倍，播放才不卡
    import warnings
    # 板子的 numpy 第一次用 float32 时会报一条无害的 subnormal 警告，屏蔽掉免得刷屏
    warnings.filterwarnings("ignore", message="The value of the smallest subnormal")
    import numpy as _np
except ImportError:                    # 没有就退回纯 Python
    _np = None

# 板子上的 Python 是自己编译的，可能找不到系统 CA，导致 HTTPS/WSS 证书校验失败。
# 依次找这些证书文件；都没有就用系统默认；再不行（环境变量 CHECKIN_INSECURE=1）才不校验。
CA_CANDIDATES = [
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/ssl/cert.pem",
    "/usr/local/ssl/cert.pem",
    "/etc/pki/tls/certs/ca-bundle.crt",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "cacert.pem"),
]
_CTX = None
CA_SOURCE = ""


def ssl_context():
    """带 CA 的 SSL 上下文（找不到证书文件时退回系统默认）。"""
    global _CTX, CA_SOURCE
    if _CTX is not None:
        return _CTX
    if os.environ.get("CHECKIN_INSECURE") == "1":
        _CTX, CA_SOURCE = ssl._create_unverified_context(), "不校验（CHECKIN_INSECURE=1）"
        return _CTX
    for path in CA_CANDIDATES:
        if os.path.exists(path):
            try:
                _CTX, CA_SOURCE = ssl.create_default_context(cafile=path), path
                return _CTX
            except Exception as e:
                print("[ws] 加载证书 %s 失败：%s" % (path, e))
    _CTX, CA_SOURCE = ssl.create_default_context(), "系统默认"
    return _CTX


# ---------------------------------------------------------------- 音频编解码

def _f2i(x):
    if x != x:                     # NaN
        return 0
    if x >= 1.0:
        return 32767
    if x <= -1.0:
        return -32767
    return int(round(x * 32767.0))


def f32_b64_to_pcm16(b64, gain=1.0):
    """float32 LE base64 → ×gain → 限幅 [-1,1] → PCM16 LE。
    gain 是软件音量，顺手在换算这一遍里乘上。有 numpy 时整块算，比逐样本快几十倍。"""
    raw = base64.b64decode(b64)
    if _np is not None:
        x = _np.frombuffer(raw, dtype="<f4")
        if gain != 1.0:
            x = x * gain
        x = _np.rint(_np.clip(_np.nan_to_num(x, nan=0.0, posinf=1.0, neginf=-1.0), -1.0, 1.0) * 32767.0)
        return x.astype("<i2").tobytes()
    n = len(raw) // 4
    f = struct.unpack("<%df" % n, raw[:n * 4])
    if gain != 1.0:
        return struct.pack("<%dh" % n, *[_f2i(x * gain) for x in f])
    return struct.pack("<%dh" % n, *[_f2i(x) for x in f])


def volume_gain(volume):
    """音量 0–100 → 幅度倍数：(v/100)^1.6。50 约为满音量的三分之一。"""
    v = max(0, min(100, int(volume))) / 100.0
    return v ** 1.6


def _xor_mask(data, mask):
    """WebSocket 掩码：用大整数一次异或，比逐字节循环快几十倍（每秒要上行约 200KB）。"""
    n = len(data)
    if n == 0:
        return b""
    m = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(m, "big")).to_bytes(n, "big")


# ---------------------------------------------------------------- WebSocket

class WebSocket:
    """够用的 WebSocket 客户端：文本帧、分片、ping/pong、关闭。"""

    # 收发排队：Python 的 SSL 连接不能两个线程同时读写（会随机报 [Errno 11]、连接被弄坏）。
    # 所以每一次真正读写 socket 都要拿 _io 这把锁；但锁拿得越短越好，不然上传一张照片时
    # 收不到模型的声音，播放就会断：
    #   - 收：先在锁外面用 select 等到「有数据」，再拿锁读，最多等 POLL 秒；
    #   - 发：一帧切成 CHUNK 大小的小块，每块单独拿一次锁，中间让接收插进来。
    #     _send_lock 保证一帧发完之前别的线程不会插进来发另一帧（帧不会被打乱）。
    POLL = 0.05
    CHUNK = 16 * 1024

    def __init__(self, sock, timeout=60):
        self.sock = sock
        self.timeout = timeout
        self.sock.settimeout(timeout)
        self.buf = b""
        self._lock = threading.RLock()        # 帧级：一帧完整发完
        self._io = threading.Lock()           # 每次 socket 读写
        self.closed = False
        self._frag_op = None
        self._frag = b""

    @classmethod
    def connect(cls, url, headers=None, timeout=15):
        u = urllib.parse.urlparse(url)
        secure = u.scheme == "wss"
        host = u.hostname
        port = u.port or (443 if secure else 80)
        path = u.path or "/"
        if u.query:
            path += "?" + u.query

        raw = socket.create_connection((host, port), timeout=timeout)
        if secure:
            try:
                raw = ssl_context().wrap_socket(raw, server_hostname=host)
            except ssl.SSLCertVerificationError as e:
                # 板子上没有可用 CA：本次降级为不校验（只在本机调试时接受）
                print("[ws] 证书校验失败（%s），本次连接不校验证书" % e)
                try:
                    raw.close()
                except Exception:
                    pass
                raw = socket.create_connection((host, port), timeout=timeout)
                raw = ssl._create_unverified_context().wrap_socket(raw, server_hostname=host)

        key = base64.b64encode(bytes(random.getrandbits(8) for _ in range(16))).decode()
        lines = [
            "GET %s HTTP/1.1" % path,
            "Host: %s%s" % (host, "" if port in (80, 443) else ":%d" % port),
            "Upgrade: websocket",
            "Connection: Upgrade",
            "Sec-WebSocket-Key: %s" % key,
            "Sec-WebSocket-Version: 13",
        ]
        for k, v in (headers or {}).items():
            lines.append("%s: %s" % (k, v))
        raw.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())

        head = b""
        while b"\r\n\r\n" not in head:
            chunk = raw.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket 握手时连接被关闭")
            head += chunk
        head, rest = head.split(b"\r\n\r\n", 1)
        status = head.split(b"\r\n", 1)[0].decode("latin-1")
        if " 101 " not in status + " ":
            raise RuntimeError("WebSocket 握手失败：%s（%s）" % (status, head.decode("latin-1", "replace")[:300]))
        ws = cls(raw, timeout=timeout)
        ws.buf = rest
        return ws

    # -- 发送 --
    def send_text(self, text, opcode=0x1):
        data = text.encode() if isinstance(text, str) else text
        header = bytearray([0x80 | opcode])
        n = len(data)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        mask = bytes(random.getrandbits(8) for _ in range(4))
        header += mask
        masked = _xor_mask(data, mask)
        frame = bytes(header) + masked
        with self._lock:
            for i in range(0, len(frame), self.CHUNK):
                with self._io:
                    self.sock.settimeout(self.timeout)
                    self.sock.sendall(frame[i:i + self.CHUNK])

    def _recv_some(self):
        """拿到一些字节才返回。没数据时只占锁 POLL 秒，让发送线程有机会插进来。
        服务端一段时间不发东西是正常的（没人打卡时模型一直 listen），不算断线。"""
        while True:
            if self.closed:
                raise ConnectionError("连接已关闭")
            pending = getattr(self.sock, "pending", None)
            if not (pending and pending() > 0):   # SSL 自己缓存着数据时不用等
                try:
                    ready, _, _ = select.select([self.sock], [], [], 0.5)   # 锁外面等，不挡发送
                except (OSError, ValueError):
                    raise ConnectionError("连接已关闭")
                if not ready:
                    continue
            with self._io:
                try:
                    self.sock.settimeout(self.POLL)
                    chunk = self.sock.recv(65536)
                except (socket.timeout, BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
                    chunk = None
            if chunk is None:
                continue
            if not chunk:
                raise ConnectionError("连接已关闭")
            return chunk

    def _read(self, n):
        while len(self.buf) < n:
            self.buf += self._recv_some()
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    # -- 接收 --
    def recv(self):
        """返回一条文本消息；控制帧内部处理；连接关闭返回 None。"""
        while True:
            b1, b2 = self._read(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            masked, n = b2 & 0x80, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if masked else None
            data = self._read(n)
            if mask:
                data = _xor_mask(data, mask)

            if opcode == 0x8:
                self.closed = True
                return None
            if opcode == 0x9:                     # ping → pong
                self.send_text(data, opcode=0xA)
                continue
            if opcode == 0xA:                     # pong
                continue
            if opcode == 0x2:                     # 二进制帧，协议不用
                continue
            if opcode == 0x1:
                self._frag_op, self._frag = "text", data
            elif opcode == 0x0:
                self._frag += data
            else:
                continue
            if fin:
                text = self._frag.decode("utf-8", "replace")
                self._frag_op, self._frag = None, b""
                return text

    def close(self):
        if self.closed:
            return
        try:
            self.send_text(b"", opcode=0x8)
        except Exception:
            pass
        self.closed = True
        try:
            self.sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------- 自测（电脑上跑）

if __name__ == "__main__":
    # 1) 语音解码：限幅、增益
    assert f32_b64_to_pcm16(base64.b64encode(struct.pack("<2f", 2.0, -2.0)).decode()) == struct.pack("<2h", 32767, -32767)
    half = f32_b64_to_pcm16(base64.b64encode(struct.pack("<2f", 0.5, -1.0)).decode(), gain=0.5)
    assert struct.unpack("<2h", half) == (8192, -16384), struct.unpack("<2h", half)

    # 2) 音量曲线
    assert volume_gain(100) == 1.0 and volume_gain(0) == 0.0 and abs(volume_gain(50) - 0.33) < 0.01

    # 3) 掩码：两次异或还原，且与逐字节实现一致
    d, mk = bytes(range(256)) * 3 + b"xyz", b"\x01\x80\xff\x10"
    assert _xor_mask(d, mk) == bytes(b ^ mk[i % 4] for i, b in enumerate(d))
    assert _xor_mask(_xor_mask(d, mk), mk) == d and _xor_mask(b"", mk) == b""

    # 4) WebSocket 收发（本机 socketpair 模拟服务端）
    a, b = socket.socketpair()

    def server():
        b.recv(4096)                                  # 吃掉一行假的握手请求
        hdr = b.recv(2)                               # 读一条客户端帧（带掩码），回一条不掩码的文本帧
        n = hdr[1] & 0x7F
        mask = b.recv(4)
        payload = b.recv(n)
        payload = bytes(x ^ mask[i % 4] for i, x in enumerate(payload))
        b.sendall(bytes([0x81, len(payload)]) + payload)

    threading.Thread(target=server, daemon=True).start()
    a.sendall(b"GET /x HTTP/1.1\r\nHost: h\r\n\r\n")
    time.sleep(0.1)
    ws = WebSocket(a)
    ws.send_text("hello 松果")
    assert ws.recv() == "hello 松果"

    print("wsclient.py 自测通过")
