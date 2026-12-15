# main.py - Trưởng nhóm (macOS ARM)
"""Điểm khởi động của một node trong Hệ thống Quỹ chung Phân tán.

Ghép 4 module: ui/app_window.py, core/network/, core/bully/, core/bank/.
Chạy: python main.py --id 0
"""

import argparse
import math
import sys
import threading
import time
import tkinter as tk
from typing import Optional

from core.bank import GRANTED, QUEUED, BankService
from core.bully import (
    ANSWER,
    COORDINATOR,
    ELECTION,
    HEARTBEAT,
    HEARTBEAT_ACK,
    Bully,
)
from core.network import find_node_config, load_config, log_event, start_node
from ui.app_window import AppWindow

BULLY_MESSAGE_TYPES = (
    ELECTION,
    ANSWER,
    COORDINATOR,
    HEARTBEAT,
    HEARTBEAT_ACK,
)

REQUEST_REPLY_TIMEOUT = 10.0
STATUS_UPDATE_INTERVAL = 2.0
TRANSACTION_DELAY = 5.0
NETWORK_RETRY_INTERVAL = 5.0
LEASE_RENEW_INTERVAL = 5.0


class NodeRuntime:
    """Ghép UI, mạng, Bully và ngân hàng cho một node."""

    def __init__(
        self,
        root: tk.Tk,
        node_id: int,
        config: dict,
        server,
        app: AppWindow,
        bank: BankService,
        bully: Bully,
        transaction_delay=None,
    ):
        self.root = root
        self.node_id = node_id
        self.config = config
        self.server = server
        self.app = app
        self.bank = bank
        self.bully = bully
        self.transaction_delay = max(
            0.0,
            float(TRANSACTION_DELAY if transaction_delay is None else transaction_delay),
        )

        self._pending_lock = threading.Lock()
        self._balance_refresh_lock = threading.Lock()
        self._balance_sync_lock = threading.Lock()
        self._stop_event = threading.Event()

        self._pending_type: Optional[str] = None
        self._pending_amount: int = 0
        self._pending_sent_at: Optional[float] = None
        self._pending_fencing_token: Optional[int] = None
        self._transaction_running: bool = False

        self._balance_version: int = 0
        self._pending_balance_notifications: set[int] = set()
        self._has_synced_balance: bool = False

        self._last_coordinator_id: Optional[int] = None
        self._was_coordinator: bool = self.bully.is_coordinator()

    # --- Lifecycle ---

    def start(self) -> None:
        """Bật Bully ngay; tự kết nối TCP theo cấu hình trong nền."""
        self.app.on_deposit = lambda amount: self.request_transaction("DEPOSIT", amount)
        self.app.on_withdraw = lambda amount: self.request_transaction("WITHDRAW", amount)
        self.server.set_message_handler(self.on_message)

        threading.Thread(target=self._start_services, daemon=True).start()
        threading.Thread(target=self._periodic_update, daemon=True).start()

    def shutdown(self) -> None:
        """Dừng mọi dịch vụ và đóng cửa sổ."""
        self._stop_event.set()
        self._ui_log("Đang dừng nút...")
        try:
            self.bully.stop()
            self.server.stop()
            self.bank.close()
        except Exception as exc:
            log_event(self.node_id, "STOP_ERROR", str(exc))
        self.root.destroy()

    def _start_services(self) -> None:
        """Khởi động Bully và mở worker kết nối tới từng peer trong nền."""
        if self._stop_event.is_set():
            return
        self.bully.start()
        if self._stop_event.is_set():
            return
        self.update_status()
        self.refresh_balance_async()
        for node_config in self.config.get("nodes", []):
            if self._stop_event.is_set():
                return
            if int(node_config["id"]) != self.node_id:
                threading.Thread(
                    target=self._maintain_peer_connection,
                    args=(dict(node_config),),
                    daemon=True,
                ).start()

    def _maintain_peer_connection(self, node_config: dict) -> None:
        """Duy trì kết nối tới một peer (mỗi peer một thread để không chặn nhau)."""
        peer_id = int(node_config["id"])
        while not self._stop_event.is_set():
            try:
                if not self.server.is_connected(peer_id):
                    self.server.connect_configured_peer(node_config)
            except Exception as exc:
                self._ui_log(f"[Mạng] Lỗi kết nối tới nút {peer_id}: {exc}")
            if self._stop_event.wait(NETWORK_RETRY_INTERVAL):
                return

    def _periodic_update(self) -> None:
        """Vòng nền kiểm tra lease hết hạn, cập nhật UI và timeout REQUEST."""
        while not self._stop_event.wait(STATUS_UPDATE_INTERVAL):
            try:
                if self.bully.is_coordinator():
                    expired = self.bank.expire_stale_lock()
                    if expired is not None:
                        expired_holder, next_holder = expired
                        self._ui_log(f"[Khoá] Thu hồi khoá quá hạn của nút {expired_holder}")
                        self._deliver_next(expired_holder, next_holder)
                self.update_status()
                self._check_pending_timeout()
            except Exception as exc:
                log_event(self.node_id, "PERIODIC_ERROR", str(exc))

    def _ui_log(self, message: str) -> None:
        """Ghi log ra file/UI và broadcast tới các peer đang kết nối."""
        log_event(self.node_id, "UI", message)
        self.app.post_event("log", f"[Nút {self.node_id}] {message}")
        payload = {"type": "ACTIVITY_LOG", "from": self.node_id, "message": message}
        for peer_id in self.server.peer_ids():
            try:
                self.server.send(peer_id, payload)
            except Exception:
                pass

    def update_status(self) -> None:
        """Đồng bộ vai trò coordinator, cập nhật UI và xử lý khi đổi coordinator."""
        is_coordinator = self.bully.is_coordinator()
        self._sync_coordinator_role(is_coordinator)

        self.app.post_event("role", "Điều phối viên" if is_coordinator else "Nút bình thường")
        coordinator_id = self.bully.coordinator_id
        self.app.post_event(
            "coordinator",
            "chưa xác định" if coordinator_id is None else str(coordinator_id),
        )

        self._handle_pending_on_coordinator_change(coordinator_id, is_coordinator)
        if coordinator_id is not None:
            self._last_coordinator_id = coordinator_id

    def _sync_coordinator_role(self, is_coordinator: bool) -> None:
        """Khôi phục hàng đợi từ DB khi lên coordinator, hoặc xoá RAM khi hạ vai trò."""
        if self._was_coordinator and not is_coordinator:
            self.bank.reset_lock()
            self._ui_log("[Khoá] Xoá trạng thái khoá vì không còn là điều phối viên")
        elif not self._was_coordinator and is_coordinator:
            self.bank.sync_from_db()
            lock_state = self.bank.get_lock_state()
            self._ui_log(
                f"[Khoá] Đã đồng bộ hàng đợi khoá từ DB "
                f"(holder={lock_state.get('holder')}, queue={lock_state.get('queue', [])})"
            )
        self._was_coordinator = is_coordinator

    def _handle_pending_on_coordinator_change(
        self,
        coordinator_id: Optional[int],
        is_coordinator: bool,
    ) -> None:
        """Giữ chỗ và gửi lại REQUEST sạch sẽ nếu coordinator đổi khi đang chờ."""
        with self._pending_lock:
            is_waiting = self._pending_type is not None and not self._transaction_running
        coordinator_changed = (
            self._last_coordinator_id is not None
            and coordinator_id is not None
            and self._last_coordinator_id != coordinator_id
        )
        if not (is_waiting and coordinator_changed):
            return

        self._ui_log(
            f"[Khoá] Điều phối viên đổi từ {self._last_coordinator_id} sang {coordinator_id}, "
            "gửi lại yêu cầu xin quyền"
        )
        with self._pending_lock:
            self._pending_sent_at = time.monotonic()
        if is_coordinator:
            result = self.bank.request_lock(self.node_id)
            self._on_lock_request(self.node_id, result)
        else:
            self.server.send(coordinator_id, {"type": "REQUEST", "from": self.node_id})

    # --- Lock & Lease ---

    def _mark_acknowledged(self) -> None:
        """Coordinator đã phản hồi: ngừng đếm timeout cho REQUEST."""
        with self._pending_lock:
            self._pending_sent_at = None

    def _check_pending_timeout(self) -> None:
        """Phát hiện coordinator im lặng khi REQUEST quá hạn không được trả lời."""
        with self._pending_lock:
            is_waiting = self._pending_type is not None
            sent_at = self._pending_sent_at
        if not is_waiting or sent_at is None:
            return
        if time.monotonic() - sent_at < REQUEST_REPLY_TIMEOUT:
            return

        self._mark_acknowledged()
        self._ui_log("Điều phối viên không phản hồi, bắt đầu bầu chọn")
        self.bully.trigger_election("REQUEST_NO_REPLY")

    def _on_lock_request(self, requester: int, result: str) -> None:
        """Coordinator xử lý kết quả request_lock (GRANTED hoặc QUEUED)."""
        result_text = {GRANTED: "được cấp quyền", QUEUED: "đang xếp hàng"}.get(
            result, "đang xếp hàng"
        )
        self._ui_log(f"[Khoá] Nút {requester} xin quyền: {result_text}")

        if result == GRANTED:
            self._grant_to(requester)
            return
        if requester == self.node_id:
            self._mark_acknowledged()
            self.app.post_event("transaction_status", "Đang xếp hàng chờ quyền giao dịch…")
        else:
            self.server.send(requester, {"type": "QUEUED", "from": self.node_id})

    def _grant_to(self, requester: int) -> None:
        """Cấp quyền (kèm fencing token); nếu gửi thất bại thì thu hồi và chuyển tiếp."""
        token = self.bank.current_fencing_token()
        if requester == self.node_id:
            self._handle_grant_lock(token)
            return

        payload = {"type": "GRANT", "from": self.node_id, "fencing_token": token}
        if not self.server.send(requester, payload):
            self._ui_log(
                f"[Khoá] Không gửi được GRANT tới nút {requester}, thu hồi và chuyển tiếp"
            )
            next_holder = self.bank.release_lock(requester)
            self._deliver_next(requester, next_holder)

    def _renew_lock(self) -> None:
        """Gia hạn lease khoá trong lúc giao dịch đang chờ ghi."""
        if self.bully.is_coordinator():
            self.bank.renew_lock(self.node_id)
            return
        coordinator_id = self.bully.coordinator_id
        if coordinator_id is not None:
            self.server.send(coordinator_id, {"type": "RENEW_LOCK", "from": self.node_id})

    def release_lock(self) -> None:
        """Trả quyền truy cập số dư về cho coordinator."""
        if self.bully.is_coordinator():
            next_holder = self.bank.release_lock(self.node_id)
            self._deliver_next(self.node_id, next_holder)
            return

        coordinator_id = self.bully.coordinator_id
        if coordinator_id is None:
            return
        if not self.server.send(coordinator_id, {"type": "RELEASE", "from": self.node_id}):
            self._ui_log("Không trả được quyền, điều phối viên có thể đã tắt")

    def _deliver_next(self, holder: int, next_holder) -> None:
        """Coordinator ghi nhận trả khoá và cấp tiếp cho node kế trong hàng đợi FIFO."""
        self._ui_log(
            f"[Khoá] Nút {holder} trả quyền; "
            f"{'hàng đợi trống' if next_holder is None else f'cấp tiếp cho nút {next_holder}'}"
        )
        if next_holder is not None:
            self._grant_to(int(next_holder))

    # --- Transactions & Fencing ---

    @staticmethod
    def _tx_label(tx_type: str) -> str:
        return "nạp" if tx_type == "DEPOSIT" else "rút"

    def request_transaction(self, tx_type: str, amount: int) -> None:
        """Người dùng bấm Nạp/Rút: gửi REQUEST tới coordinator."""
        coordinator_id = self.bully.coordinator_id
        if coordinator_id is None:
            self._ui_log("Chưa xác định điều phối viên, không thể xin quyền")
            return

        with self._pending_lock:
            if self._pending_type is not None:
                self._ui_log("Đang chờ quyền cho giao dịch trước, vui lòng đợi")
                return
            self._pending_type = tx_type
            self._pending_amount = amount
            self._pending_sent_at = time.monotonic()

        self._last_coordinator_id = coordinator_id
        action = self._tx_label(tx_type)
        self.app.post_event("transaction_busy", True)
        self.app.post_event("transaction_status", f"Đang chờ quyền {action} {amount:,} VND…")
        self._ui_log(
            f"Gửi yêu cầu xin quyền tới điều phối viên {coordinator_id} ({action} {amount:,})"
        )

        if self.bully.is_coordinator():
            result = self.bank.request_lock(self.node_id)
            self._on_lock_request(self.node_id, result)
            return

        if not self.server.send(coordinator_id, {"type": "REQUEST", "from": self.node_id}):
            self._ui_log("Không gửi được yêu cầu xin quyền, bắt đầu bầu chọn")
            self.bully.trigger_election("REQUEST_SEND_FAIL")

    def _handle_grant_lock(self, fencing_token: Optional[int] = None) -> None:
        """Nhận GRANT: chạy giao dịch đang chờ trong thread nền."""
        self._mark_acknowledged()
        with self._pending_lock:
            if self._transaction_running:
                return
            tx_type = self._pending_type
            amount = self._pending_amount
            if tx_type:
                self._transaction_running = True
                self._pending_fencing_token = fencing_token

        if not tx_type:
            self._ui_log("[Khoá] Nhận quyền nhưng không còn giao dịch chờ, trả quyền ngay")
            self.release_lock()
            return

        self._ui_log(f"[Khoá] Được cấp quyền, thực hiện {self._tx_label(tx_type)} {amount:,}")
        self.app.post_event("transaction_status", "Đã được cấp quyền, đang đọc số dư…")
        threading.Thread(
            target=self._do_transaction,
            args=(tx_type, amount, fencing_token),
            daemon=True,
        ).start()

    def _wait_transaction_delay(self, tx_type: str, amount: int) -> None:
        """Đếm ngược trước khi ghi DB và gia hạn lease định kỳ."""
        action = self._tx_label(tx_type)
        deadline = time.monotonic() + self.transaction_delay
        lease_seconds = getattr(self.bank, "lease_seconds", LEASE_RENEW_INTERVAL)
        renew_interval = min(LEASE_RENEW_INTERVAL, max(1.0, lease_seconds / 3.0))
        last_renew = time.monotonic()

        while True:
            if self._stop_event.is_set():
                raise RuntimeError("Nút đã dừng, huỷ giao dịch trước khi ghi")
            now = time.monotonic()
            if now - last_renew >= renew_interval:
                self._renew_lock()
                last_renew = now
            remaining = deadline - now
            if remaining <= 0:
                break
            self.app.post_event(
                "transaction_status",
                f"Đang {action} {amount:,} VND — còn {math.ceil(remaining)} giây",
            )
            self._stop_event.wait(min(1.0, remaining))

        self.app.post_event(
            "transaction_status",
            f"Đang {action} {amount:,} VND — còn 0 giây, đang ghi dữ liệu…",
        )

    def _do_transaction(
        self,
        tx_type: str,
        amount: int,
        fencing_token: Optional[int] = None,
    ) -> None:
        """Thực hiện giao dịch kèm fencing_token rồi trả khoá và phát BALANCE_CHANGED."""
        succeeded = False
        action = self._tx_label(tx_type).capitalize()
        if fencing_token is None:
            with self._pending_lock:
                fencing_token = self._pending_fencing_token

        def before_write() -> None:
            self._wait_transaction_delay(tx_type, amount)

        try:
            bank_fn = self.bank.deposit if tx_type == "DEPOSIT" else self.bank.withdraw
            kwargs = {"before_write": before_write}
            if fencing_token is not None:
                kwargs["fencing_token"] = fencing_token
            succeeded = bank_fn(self.node_id, amount, **kwargs)

            failure_detail = (
                ""
                if tx_type == "DEPOSIT"
                else " (số dư không đủ, số tiền không hợp lệ hoặc fencing token cũ)"
            )
            message = (
                f"{action} {amount:,} thành công"
                if succeeded
                else f"{action} {amount:,} thất bại{failure_detail}"
            )
            self._ui_log(f"[Giao dịch] {message}")
            self.app.post_event("transaction_status", message)
        except Exception as exc:
            self._ui_log(f"[Giao dịch] Lỗi giao dịch: {exc}")
            self.app.post_event("transaction_status", f"Giao dịch thất bại: {exc}")
        finally:
            # Xoá đơn trước khi trả khoá để tránh nhận lại quyền ngay lập tức cho cùng đơn.
            with self._pending_lock:
                self._pending_type = None
                self._pending_amount = 0
                self._pending_sent_at = None
                self._pending_fencing_token = None
                self._transaction_running = False
            try:
                self.release_lock()
            finally:
                self.app.post_event("transaction_busy", False)
                self.refresh_balance_async()

        if succeeded:
            self._broadcast_balance_changed()

    # --- Balance Sync & Replay ---

    def refresh_balance_async(self) -> None:
        """Đọc số dư trong thread nền rồi cập nhật lên UI."""
        threading.Thread(target=self._refresh_balance, daemon=True).start()

    def _refresh_balance(self) -> None:
        with self._balance_refresh_lock:
            try:
                balance = self.bank.get_balance()
                self.app.post_event("balance", f"{balance:,}")
            except Exception as exc:
                self._ui_log(f"[CSDL] Lỗi đọc số dư: {exc}")

    def _broadcast_balance_changed(self) -> None:
        """Báo các nút đọc lại DB sau commit; ghi nhận peer offline để phát lại."""
        with self._balance_sync_lock:
            self._balance_version += 1
            version = self._balance_version
        payload = {"type": "BALANCE_CHANGED", "from": self.node_id, "version": version}

        for peer_id in self.server.peer_ids():
            try:
                if not self.server.send(peer_id, payload):
                    with self._balance_sync_lock:
                        self._pending_balance_notifications.add(peer_id)
                    self._ui_log(f"[Số dư] Chưa gửi được thông báo tới nút {peer_id}")
            except Exception as exc:
                with self._balance_sync_lock:
                    self._pending_balance_notifications.add(peer_id)
                self._ui_log(f"[Số dư] Lỗi gửi thông báo tới nút {peer_id}: {exc}")

    def _replay_pending_balance(self, peer_id: int) -> None:
        """Phát lại BALANCE_CHANGED cho peer vừa kết nối lại nếu trước đó gửi thất bại."""
        with self._balance_sync_lock:
            if peer_id not in self._pending_balance_notifications:
                return
            version = self._balance_version
        payload = {"type": "BALANCE_CHANGED", "from": self.node_id, "version": version}
        try:
            if self.server.send(peer_id, payload):
                with self._balance_sync_lock:
                    self._pending_balance_notifications.discard(peer_id)
        except Exception:
            pass

    # --- Message Routing ---

    def on_message(self, message: dict, peer_id, conn) -> None:
        """Định tuyến gói tin nhận từ NetworkServer."""
        message_type = message.get("type")

        if message_type == "ACTIVITY_LOG":
            sender = message.get("from")
            text = message.get("message")
            if sender is not None and sender != self.node_id and text:
                self.app.post_event("log", f"[Nút {sender}] {text}")
            return

        if message_type == "BALANCE_CHANGED":
            sender = message.get("from")
            if sender != self.node_id and sender in self.server.peer_ids():
                with self._balance_sync_lock:
                    self._has_synced_balance = True
                self._ui_log(f"[Số dư] Nút {sender} vừa giao dịch, đang cập nhật số dư")
                self.refresh_balance_async()
            return

        if message_type in ("JOIN", "JOIN_ACK"):
            member = message.get("node", {})
            self._ui_log(
                f"[Mạng] Đã kết nối với nút {peer_id} "
                f"({member.get('ip')}:{member.get('port')})"
            )
            self.bully.on_peer_joined(int(peer_id))
            self.update_status()
            if peer_id is not None:
                self._replay_pending_balance(int(peer_id))
            with self._balance_sync_lock:
                should_refresh = not self._has_synced_balance
                self._has_synced_balance = True
            if should_refresh:
                self.refresh_balance_async()
            return

        if message_type in BULLY_MESSAGE_TYPES:
            self.bully.handle_message(message, peer_id, conn)
            self.update_status()
            if message_type in (HEARTBEAT, HEARTBEAT_ACK) and peer_id is not None:
                self._replay_pending_balance(int(peer_id))
            return

        if message_type == "REQUEST" and self.bully.is_coordinator():
            requester = message.get("from")
            if requester is not None:
                result = self.bank.request_lock(int(requester))
                self._on_lock_request(int(requester), result)
            return

        if message_type == "RENEW_LOCK" and self.bully.is_coordinator():
            holder = message.get("from")
            if holder is not None:
                self.bank.renew_lock(int(holder))
            return

        if message_type == "RELEASE" and self.bully.is_coordinator():
            holder = message.get("from")
            if holder is not None:
                next_holder = self.bank.release_lock(int(holder))
                self._deliver_next(int(holder), next_holder)
            return

        if message_type == "GRANT":
            self._handle_grant_lock(message.get("fencing_token"))
            return

        if message_type == "QUEUED":
            self._mark_acknowledged()
            with self._pending_lock:
                is_waiting = self._pending_type is not None and not self._transaction_running
            if is_waiting:
                self.app.post_event("transaction_status", "Đang xếp hàng chờ quyền giao dịch…")
            self._ui_log(
                f"[Khoá] Điều phối viên {message.get('from')} đã nhận đơn, đang xếp hàng chờ quyền"
            )


def main() -> None:
    """Khởi động một node từ tham số dòng lệnh --id."""
    parser = argparse.ArgumentParser(
        description="Chạy một nút trong Hệ thống Quỹ chung Phân tán"
    )
    parser.add_argument("--id", type=int, required=True, help="ID của nút (0-5)")
    node_id = parser.parse_args().id

    config = load_config()
    node_config = find_node_config(config, node_id)
    if node_config is None:
        print(f"Không tìm thấy nút id={node_id} trong config.json", file=sys.stderr)
        sys.exit(1)

    host = node_config.get("ip", "0.0.0.0")
    port = int(node_config.get("port", 3000 + node_id))
    log_event(node_id, "NODE_START", f"Nút {node_id}, địa chỉ {host}:{port}")

    server = start_node(node_id, host=host, port=port)
    if server is None:
        print(
            f"Nút {node_id} không mở được cổng tại {host}:{port}. "
            "Kiểm tra cổng đang bị chiếm hoặc IP trong config.json "
            "không phải IP của máy này.",
            file=sys.stderr,
        )
        sys.exit(1)

    root = tk.Tk()
    app = AppWindow(root, node_id)
    app.post_event("log", f"Nút {node_id} khởi động tại {host}:{port}")

    bank = BankService()
    bully = Bully(server, node_id, cluster_size=len(config.get("nodes", [])))

    runtime = NodeRuntime(
        root=root,
        node_id=node_id,
        config=config,
        server=server,
        app=app,
        bank=bank,
        bully=bully,
    )
    runtime.start()

    root.protocol("WM_DELETE_WINDOW", runtime.shutdown)
    root.mainloop()


if __name__ == "__main__":
    main()
