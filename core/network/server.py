# core/network/server.py
"""Quản lý lắng nghe TCP, kết nối peer và định tuyến gói tin của một node."""

import json
import socket
import threading
from typing import Callable, Optional

from core.network.connection import ClientConnection
from core.network.logger import log_event

# --- Hằng số & Cấu hình (Config) ---

CONFIG_PATH = "config.json"
DEFAULT_HOST = "0.0.0.0"


def load_config(path: str = CONFIG_PATH) -> dict:
    """Đọc toàn bộ file config.json của dự án."""
    with open(path, "r", encoding="utf-8") as config_file:
        return json.load(config_file)


def find_node_config(config: dict, node_id: int) -> Optional[dict]:
    """Tìm phần cấu hình của node theo id. Trả về None nếu không có."""
    return next((n for n in config.get("nodes", []) if n.get("id") == node_id), None)


# --- Quản lý mạng P2P (NetworkServer) ---

class NetworkServer:
    """Quản lý lắng nghe TCP, kết nối peer và định tuyến gói tin của một node."""

    def __init__(self, node_id: int, host: str, port: int, timeout: float = 5.0):
        self.node_id = node_id
        self.host = host
        self.port = port
        self.timeout = timeout
        self._running = False
        self._server_socket = None
        self._clients: dict = {}
        self._connections: set = set()
        self._lock = threading.Lock()
        self._handler = None
        self._peers: dict = {}  # Thành viên đã trao đổi JOIN (không lấy từ config).
        self._connecting: set = set()

    # -- Thành viên & Khám phá peer --

    def peer_ids(self) -> list:
        """Các ID đã được phát hiện trong lúc chạy."""
        with self._lock:
            return sorted(self._peers)

    def _membership(self) -> list:
        with self._lock:
            return [dict(peer) for peer in self._peers.values()]

    def _join_message(self, message_type: str) -> dict:
        return {
            "type": message_type,
            "from": self.node_id,
            "node": {"id": self.node_id, "ip": self.host, "port": self.port},
            "peers": self._membership(),
        }

    def is_connected(self, peer_id: int) -> bool:
        """Kiểm tra đã có kết nối TCP đang mở tới peer chưa."""
        with self._lock:
            conn = self._clients.get(peer_id)
            return conn is not None and not conn._closed

    def connect_configured_peer(self, node_config: dict) -> bool:
        """Mở TCP tới peer theo địa chỉ cấu hình."""
        peer_id = int(node_config["id"])
        if peer_id == self.node_id:
            return False
        return self._connect_address(
            node_config.get("ip", DEFAULT_HOST),
            int(node_config.get("port", 3000 + peer_id)),
            peer_id,
        )

    def set_message_handler(self, handler: Callable) -> None:
        """Đăng ký hàm xử lý gói tin: handler(message, peer_id, conn)."""
        self._handler = handler

    # -- Vòng đời server --

    def start(self) -> bool:
        """Bind port và bắt đầu lắng nghe. Trả về False nếu bind thất bại."""
        try:
            server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server_socket.bind((self.host, self.port))
            server_socket.listen(10)
            self.port = server_socket.getsockname()[1]
            server_socket.settimeout(1.0)

            self._server_socket = server_socket
            self._running = True
            log_event(self.node_id, "SERVER_STARTED", f"Địa chỉ: {self.host}:{self.port}")
            threading.Thread(target=self._accept_loop, daemon=True).start()
            return True
        except OSError as exc:
            log_event(self.node_id, "SERVER_FAILED", str(exc))
            return False

    def stop(self) -> None:
        """Dừng server và đóng toàn bộ kết nối client."""
        self._running = False
        if self._server_socket is not None:
            try:
                self._server_socket.close()
            except OSError:
                pass

        with self._lock:
            for conn in self._connections:
                conn.close()
            self._connections.clear()
            self._clients.clear()

    # -- Kết nối & Gửi gói tin --

    def _start_listen_thread(self, peer_id: Optional[int], conn: ClientConnection) -> None:
        threading.Thread(target=self._listen_loop, args=(peer_id, conn), daemon=True).start()

    def _cleanup_connection(self, conn: ClientConnection, peer_id: Optional[int] = None) -> None:
        """Gỡ kết nối khỏi tập quản lý; chỉ xoá đúng instance `conn` khỏi `_clients`."""
        with self._lock:
            self._connections.discard(conn)
            if peer_id is not None:
                if self._clients.get(peer_id) is conn:
                    self._clients.pop(peer_id, None)
                return
            for client_id, client in list(self._clients.items()):
                if client is conn:
                    self._clients.pop(client_id, None)

    def _get_or_connect(self, peer_id: int) -> Optional[ClientConnection]:
        with self._lock:
            conn = self._clients.get(peer_id)
        if conn is not None:
            return conn
        if not self.connect_to_peer(peer_id):
            return None
        with self._lock:
            return self._clients.get(peer_id)

    def connect_to_peer(self, peer_id: int) -> bool:
        """Kết nối lại tới thành viên đã phát hiện khi cần gửi thông điệp."""
        with self._lock:
            if peer_id in self._clients:
                return True
            peer_config = self._peers.get(peer_id)
        if peer_config is None:
            return False
        return self._connect_address(peer_config["ip"], peer_config["port"], peer_id)

    def _connect_address(self, host: str, port: int, peer_id=None) -> bool:
        address = (host, port)
        with self._lock:
            if not self._running or address in self._connecting:
                return False
            if peer_id in self._clients:
                return True
            self._connecting.add(address)
        try:
            return self._open_connection(host, port, peer_id)
        finally:
            with self._lock:
                self._connecting.discard(address)

    def _open_connection(self, host: str, port: int, peer_id) -> bool:
        conn = ClientConnection(timeout=self.timeout)
        if not conn.connect(host, port):
            log_event(self.node_id, "CONNECT_FAILED", f"Không kết nối được tới {host}:{port}")
            return False

        with self._lock:
            if not self._running:
                conn.close()
                return False
            if peer_id is not None:
                self._clients.setdefault(peer_id, conn)
            self._connections.add(conn)

        if not conn.send(self._join_message("JOIN")):
            conn.close()
            self._cleanup_connection(conn, peer_id)
            return False

        self._start_listen_thread(peer_id, conn)
        log_event(self.node_id, "CLIENT_CONNECTED", f"Kết nối tới {host}:{port}")
        return True

    def send(self, peer_id: int, payload: dict) -> bool:
        """Gửi một gói tin tới peer theo id. Trả về False nếu không gửi được."""
        conn = self._get_or_connect(peer_id)
        if conn is None:
            return False
        if conn.send(payload):
            return True

        # Kết nối cũ đã chết: gỡ bỏ và thử mở lại một lần.
        with self._lock:
            if self._clients.get(peer_id) is conn:
                self._clients.pop(peer_id, None)
        if not self.connect_to_peer(peer_id):
            return False
        with self._lock:
            replacement = self._clients.get(peer_id)
        return replacement is not None and replacement.send(payload)

    def _handle_join(self, message: dict, conn: ClientConnection) -> None:
        """Trao địa chỉ thành viên, rồi nối tới các thành viên chưa gặp."""
        node = message.get("node", {})
        if node.get("id") != message.get("from"):
            raise ValueError("ID trong JOIN không khớp người gửi")

        to_connect = []
        with self._lock:
            for member in [node] + message.get("peers", []):
                member_id = int(member["id"])
                host, port = str(member["ip"]), int(member["port"])
                if not host or not 0 < port < 65536:
                    raise ValueError("Địa chỉ JOIN không hợp lệ")
                if member_id == self.node_id:
                    continue
                self._peers[member_id] = {"id": member_id, "ip": host, "port": port}
                if member_id not in self._clients:
                    to_connect.append(member_id)

        if message["type"] == "JOIN":
            conn.send(self._join_message("JOIN_ACK"))
        for member_id in to_connect:
            threading.Thread(target=self.connect_to_peer, args=(member_id,), daemon=True).start()

    # -- Vòng lặp lắng nghe nội bộ --

    def _accept_loop(self) -> None:
        """Chờ và nhận kết nối mới từ các node khác."""
        while self._running:
            try:
                sock, addr = self._server_socket.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            conn = ClientConnection(timeout=self.timeout)
            conn.attach(sock)
            with self._lock:
                if not self._running:
                    conn.close()
                    break
                self._connections.add(conn)

            log_event(self.node_id, "CLIENT_CONNECTED", f"Nhận kết nối từ {addr[0]}:{addr[1]}")
            self._start_listen_thread(None, conn)

    def _listen_loop(self, peer_id: Optional[int], conn: ClientConnection) -> None:
        """Đọc gói tin trên một kết nối và chuyển cho handler."""
        try:
            while self._running:
                message = conn.receive()
                if message is None:
                    break

                sender_id = message.get("from")
                if sender_id is not None:
                    try:
                        peer_id = int(sender_id)
                        # Ghi nhận chiều nhận để gửi ngược lại trên cùng socket.
                        with self._lock:
                            if peer_id != self.node_id:
                                self._clients.setdefault(peer_id, conn)
                    except (TypeError, ValueError):
                        pass

                # Luôn xử lý JOIN/JOIN_ACK trước khi handler được gắn từ main.py.
                try:
                    if message.get("type") in ("JOIN", "JOIN_ACK"):
                        self._handle_join(message, conn)
                    if self._handler is not None:
                        self._handler(message, peer_id, conn)
                except Exception as exc:
                    log_event(self.node_id, "HANDLER_ERROR", str(exc))
        finally:
            conn.close()
            self._cleanup_connection(conn)


# --- Khởi động mạng (Entry Helper) ---

def start_node(node_id: int, host: str, port: int) -> Optional[NetworkServer]:
    """Tạo và chạy NetworkServer tại (host, port). Trả về None nếu bind thất bại."""
    server = NetworkServer(node_id=node_id, host=host, port=port)
    if not server.start():
        log_event(node_id, "NODE_START_FAILED", f"Địa chỉ: {host}:{port}")
        return None

    log_event(node_id, "NODE_READY", f"Địa chỉ: {host}:{port}")
    return server
