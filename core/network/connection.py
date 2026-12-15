# core/network/connection.py
"""Kết nối TCP gửi/nhận gói tin JSON theo dòng ('\n')."""

import json
import socket
import threading
from typing import Optional

MESSAGE_DELIMITER = b"\n"
BUFFER_SIZE = 4096


class ClientConnection:
    """Một kết nối TCP tới peer, gom byte theo dấu phân cách '\n'."""

    def __init__(self, timeout: float = 5.0):
        self.timeout = timeout
        self._socket: Optional[socket.socket] = None
        self._buffer = b""
        self._closed = False
        self._send_lock = threading.Lock()

    def attach(self, sock: socket.socket) -> None:
        """Gắn socket có sẵn vào kết nối (dùng cho kết nối do server accept)."""
        self._socket = sock

    def connect(self, host: str, port: int) -> bool:
        """Chủ động mở kết nối tới host:port. Trả về False nếu thất bại."""
        try:
            self._socket = socket.create_connection((host, port), timeout=self.timeout)
            self._socket.settimeout(self.timeout)
            return True
        except OSError:
            self._socket = None
            return False

    def close(self) -> None:
        """Đánh dấu đã đóng và giải phóng socket."""
        self._closed = True
        if self._socket is None:
            return
        try:
            self._socket.close()
        except OSError:
            pass
        self._socket = None

    def send(self, payload: dict) -> bool:
        """Gửi một dict dưới dạng JSON kèm '\n'. Trả về False nếu lỗi."""
        if self._closed or self._socket is None:
            return False

        try:
            data = (json.dumps(payload) + "\n").encode("utf-8")
            with self._send_lock:
                sock = self._socket
                if self._closed or sock is None:
                    return False
                sock.sendall(data)
            return True
        except OSError:
            self.close()
            return False

    def receive(self) -> Optional[dict]:
        """Nhận một gói tin JSON; trả về None nếu lỗi hoặc kết nối đóng."""
        if self._closed or self._socket is None:
            return None

        while MESSAGE_DELIMITER not in self._buffer:
            sock = self._socket
            if self._closed or sock is None:
                return None

            try:
                sock.settimeout(self.timeout)
                chunk = sock.recv(BUFFER_SIZE)
            except socket.timeout:
                continue
            except OSError:
                return None

            if not chunk:
                return None

            self._buffer += chunk

        raw_line, self._buffer = self._buffer.split(MESSAGE_DELIMITER, 1)
        raw_line = raw_line.strip()
        if not raw_line:
            return None

        try:
            return json.loads(raw_line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
