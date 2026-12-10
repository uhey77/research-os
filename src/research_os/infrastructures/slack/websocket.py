import base64
import hashlib
import os
import socket
import ssl
import struct
from urllib.parse import urlsplit

from research_os.domain.models.errors import ResearchError

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 4 * 1024 * 1024


class Closed(Exception):
    """接続が閉じられた。再接続は呼び出し側が判断する。"""


class WebSocket:
    """Slack Socket Mode用の最小限のWebSocketクライアント（RFC 6455、標準ライブラリのみ）。

    テキストフレームの送受信・ping/pong・closeだけに対応する。拡張（圧縮）やサブプロトコルは
    要求しないため、サーバーから届くフレームも非圧縮である前提で扱う。
    """

    def __init__(self, url, *, timeout=30, connect=None):
        parts = urlsplit(url)
        if parts.scheme != "wss" or not parts.hostname:
            raise ResearchError("Socket ModeのURLはwss://が必要です")
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        port = parts.port or 443
        if connect is None:
            raw = socket.create_connection((parts.hostname, port), timeout=timeout)
            self.sock = ssl.create_default_context().wrap_socket(
                raw, server_hostname=parts.hostname
            )
        else:
            # テストでは平文ソケットを差し込む。
            self.sock = connect(parts.hostname, port)
        self.buffer = b""
        self._handshake(parts.hostname, path)

    def _handshake(self, host, path):
        key = base64.b64encode(os.urandom(16))
        request = (
            f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key.decode()}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode()
        self.sock.sendall(request)
        while b"\r\n\r\n" not in self.buffer:
            self._fill()
            if len(self.buffer) > 64 * 1024:
                raise ResearchError("WebSocketの応答ヘッダーが大きすぎます")
        head, self.buffer = self.buffer.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        if not lines[0].startswith("HTTP/1.1 101"):
            raise ResearchError("WebSocketの接続が拒否されました")
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        expected = base64.b64encode(hashlib.sha1(key + GUID).digest()).decode()
        if headers.get("sec-websocket-accept") != expected:
            raise ResearchError("WebSocketの応答キーが一致しません")

    def _fill(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise Closed("接続が閉じられました")
        self.buffer += chunk

    def _take(self, size):
        while len(self.buffer) < size:
            self._fill()
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data

    def settimeout(self, seconds):
        self.sock.settimeout(seconds)

    def send_frame(self, opcode, payload=b""):
        # クライアントからのフレームは必ずマスクする（RFC 6455 5.3）。
        header = bytes([0x80 | opcode])
        size = len(payload)
        if size < 126:
            header += bytes([0x80 | size])
        elif size < 1 << 16:
            header += bytes([0x80 | 126]) + struct.pack("!H", size)
        else:
            header += bytes([0x80 | 127]) + struct.pack("!Q", size)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def send_text(self, text):
        self.send_frame(0x1, text.encode())

    def receive(self):
        """次のテキストメッセージを返す。ping には自動で pong を返す。"""
        parts, opcode_of_message = [], None
        while True:
            first, second = self._take(2)
            final, opcode = first & 0x80, first & 0x0F
            if first & 0x70:
                raise ResearchError("未対応のWebSocket拡張フレームです")
            size = second & 0x7F
            if size == 126:
                size = struct.unpack("!H", self._take(2))[0]
            elif size == 127:
                size = struct.unpack("!Q", self._take(8))[0]
            if size > MAX_MESSAGE:
                raise ResearchError("WebSocketのメッセージが大きすぎます")
            mask = self._take(4) if second & 0x80 else None
            payload = self._take(size)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x9:
                self.send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x8:
                try:
                    self.send_frame(0x8, payload[:2])
                finally:
                    raise Closed("サーバーが接続を閉じました")
            if opcode in {0x1, 0x2}:
                opcode_of_message = opcode
                parts = [payload]
            elif opcode == 0x0 and opcode_of_message is not None:
                parts.append(payload)
            else:
                raise ResearchError("WebSocketのフレーム順序が不正です")
            if sum(map(len, parts)) > MAX_MESSAGE:
                raise ResearchError("WebSocketのメッセージが大きすぎます")
            if final:
                data = b"".join(parts)
                return data.decode() if opcode_of_message == 0x1 else data

    def close(self):
        try:
            self.send_frame(0x8, struct.pack("!H", 1000))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
