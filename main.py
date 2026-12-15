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

from core.bank import (
    GRANTED,
    LOCK_LEASE_SECONDS,
    QUEUED,
    BankService,
    StaleFencingTokenError,
)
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
STATUS_UPDATE_INTERVAL = 1.0
TRANSACTION_DELAY = 0.0
NETWORK_RETRY_INTERVAL = 5.0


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

        self._lock_state: str = "IDLE"
        self._lock_sent_at: Optional[float] = None
        self._fencing_token: Optional[int] = None
        self._lease_deadline: Optional[float] = None
        self._transaction_running: bool = False

        self._balance_version: int = 0
        self._pending_balance_notifications: set[int] = set()
        self._has_synced_balance: bool = False

        self._last_coordinator_id: Optional[int] = None
        self._was_coordinator: bool = self.bully.is_coordinator()

    # --- Lifecycle ---

    def start(self) -> None:
        """Bật Bully ngay; tự kết nối TCP theo cấu hình trong nền."""
        self.app.on_request_lock = self.request_lock_access
        self.app.on_release_lock = self.release_lock_access
        self.app.on_deposit = lambda amount: self.request_transaction("DEPOSIT", amount)
        self.app.on_withdraw = lambda amount: self.request_transaction("WITHDRAW", amount)
        self.server.set_message_handler(self.on_message)

        self.app.post_event("lock_state", "IDLE")
        self.app.post_event("balance_hidden")
        self.app.post_event("transaction_status", "Bạn chưa vào miền găng")

        threading.Thread(target=self._start_services, daemon=True).start()
        threading.Thread(target=self._periodic_update, daemon=True).start()

    def shutdown(self) -> None:
        """Dừng mọi dịch vụ và đóng cửa sổ."""
        self._stop_event.set()
        self._ui_log("Đang dừng nút...")
        with self._pending_lock:
            has_lock = self._lock_state == "GRANTED"
            if has_lock:
                self._clear_lock_state_locked()
        if has_lock:
            try:
                self.release_lock()
            except Exception as exc:
                log_event(self.node_id, "RELEASE_ON_SHUTDOWN_ERROR", str(exc))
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
                        if expired_holder == self.node_id:
                            self._handle_local_lease_expired(call_release=False)
                self.update_status()
                self._check_pending_timeout()
                self._check_local_lease_expiry()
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
            is_waiting = self._lock_state in ("REQUESTING", "QUEUED")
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
            self._lock_state = "REQUESTING"
            self._lock_sent_at = time.monotonic()
        if is_coordinator:
            result = self.bank.request_lock(self.node_id)
            self._on_lock_request(self.node_id, result)
        else:
            if not self.server.send(coordinator_id, {"type": "REQUEST", "from": self.node_id}):
                self._ui_log("Không gửi được yêu cầu xin quyền, bắt đầu bầu chọn")
                self.bully.trigger_election("REQUEST_SEND_FAIL")

    # --- Lock & Lease ---

    def _lease_seconds(self) -> float:
        """Lấy thời hạn lease cấu hình từ BankService (mặc định 15.0s)."""
        return float(getattr(self.bank, "lease_seconds", LOCK_LEASE_SECONDS))

    def _clear_lock_state_locked(self) -> None:
        """Đưa trạng thái khoá cục bộ về IDLE (gọi khi đang giữ _pending_lock)."""
        self._lock_state = "IDLE"
        self._lock_sent_at = None
        self._fencing_token = None
        self._lease_deadline = None

    def _mark_acknowledged(self) -> None:
        """Coordinator đã phản hồi: ngừng đếm timeout cho REQUEST."""
        with self._pending_lock:
            self._lock_sent_at = None

    def _check_pending_timeout(self) -> None:
        """Phát hiện coordinator im lặng khi REQUEST quá hạn không được trả lời."""
        with self._pending_lock:
            is_waiting = self._lock_state == "REQUESTING"
            sent_at = self._lock_sent_at
        if not is_waiting or sent_at is None:
            return
        if time.monotonic() - sent_at < REQUEST_REPLY_TIMEOUT:
            return

        self._mark_acknowledged()
        self._ui_log("Điều phối viên không phản hồi, bắt đầu bầu chọn")
        self.bully.trigger_election("REQUEST_NO_REPLY")

    def _handle_local_lease_expired(self, call_release: bool = True) -> None:
        """Rời miền găng khi hết thời gian nhàn rỗi và cập nhật giao diện về IDLE."""
        with self._pending_lock:
            if self._lock_state != "GRANTED" or self._transaction_running:
                return
            self._clear_lock_state_locked()

        self._ui_log("[Khoá] Hết thời gian nhàn rỗi (15s), đã tự rời miền găng")
        if call_release:
            self.release_lock()
        self.app.post_event("lock_state", "IDLE")
        self.app.post_event("balance_hidden")
        self.app.post_event(
            "transaction_status",
            "Hết thời gian nhàn rỗi (15s), đã tự rời miền găng",
        )

    def _check_local_lease_expiry(self) -> None:
        """Cập nhật đếm ngược lease mỗi giây và tự rời miền găng khi quá hạn nhàn rỗi."""
        expired = False
        remaining_seconds: Optional[int] = None
        with self._pending_lock:
            if self._lock_state != "GRANTED" or self._lease_deadline is None:
                return
            remaining = self._lease_deadline - time.monotonic()
            if remaining <= 0 and not self._transaction_running:
                expired = True
            else:
                remaining_seconds = max(0, math.ceil(remaining))

        if expired:
            should_release = True
            if self.bully.is_coordinator() and hasattr(self.bank, "get_lock_state"):
                should_release = self.bank.get_lock_state().get("holder") == self.node_id
            self._handle_local_lease_expired(call_release=should_release)
        elif remaining_seconds is not None:
            self.app.post_event("lease_remaining", remaining_seconds)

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
            with self._pending_lock:
                if self._lock_state == "REQUESTING":
                    self._lock_state = "QUEUED"
            self.app.post_event("lock_state", "QUEUED")
            self.app.post_event("transaction_status", "Đang xếp hàng chờ vào miền găng…")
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
        """Gia hạn lease khoá cho node đang giữ miền găng."""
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

    def request_lock_access(self) -> None:
        """Người dùng bấm Vào miền găng: gửi REQUEST tới coordinator."""
        coordinator_id = self.bully.coordinator_id
        if coordinator_id is None:
            self._ui_log("Chưa xác định điều phối viên, không thể xin quyền")
            self.app.post_event("transaction_status", "Chưa xác định điều phối viên")
            return

        with self._pending_lock:
            if self._lock_state != "IDLE":
                self._ui_log("Đang chờ hoặc đã vào miền găng, vui lòng đợi")
                return
            self._lock_state = "REQUESTING"
            self._lock_sent_at = time.monotonic()
            self._fencing_token = None
            self._lease_deadline = None

        self._last_coordinator_id = coordinator_id
        self.app.post_event("lock_state", "REQUESTING")
        self.app.post_event("transaction_status", "Đang gửi yêu cầu vào miền găng…")
        self._ui_log(f"Gửi yêu cầu xin vào miền găng tới điều phối viên {coordinator_id}")

        if self.bully.is_coordinator():
            result = self.bank.request_lock(self.node_id)
            self._on_lock_request(self.node_id, result)
            return

        if not self.server.send(coordinator_id, {"type": "REQUEST", "from": self.node_id}):
            self._ui_log("Không gửi được yêu cầu xin quyền, bắt đầu bầu chọn")
            self.bully.trigger_election("REQUEST_SEND_FAIL")

    def release_lock_access(self) -> None:
        """Người dùng bấm Rời miền găng: trả khoá và ẩn số dư."""
        with self._pending_lock:
            if self._lock_state != "GRANTED" or self._transaction_running:
                return
            self._clear_lock_state_locked()

        self._ui_log("[Khoá] Rời miền găng, trả quyền truy cập")
        self.release_lock()
        self.app.post_event("lock_state", "IDLE")
        self.app.post_event("balance_hidden")
        self.app.post_event("transaction_status", "Bạn chưa vào miền găng")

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
        """Người dùng bấm Nạp/Rút trong miền găng: chạy giao dịch ngay."""
        with self._pending_lock:
            if self._lock_state != "GRANTED":
                self._ui_log("Bạn chưa vào miền găng, không thể thực hiện giao dịch")
                self.app.post_event("transaction_status", "Bạn chưa vào miền găng")
                return
            if self._transaction_running:
                self._ui_log("Đang xử lý giao dịch trước, vui lòng đợi")
                return
            self._transaction_running = True
            fencing_token = self._fencing_token

        action = self._tx_label(tx_type)
        self.app.post_event("transaction_busy", True)
        self.app.post_event("transaction_status", f"Đang {action} {amount:,} VND…")
        self._ui_log(f"[Giao dịch] Thực hiện {action} {amount:,} VND")
        threading.Thread(
            target=self._do_transaction,
            args=(tx_type, amount, fencing_token),
            daemon=True,
        ).start()

    def _handle_grant_lock(self, fencing_token: Optional[int] = None) -> None:
        """Nhận GRANT: chuyển sang miền găng nếu đang chờ, ngược lại trả khoá ngay."""
        self._mark_acknowledged()
        lease_seconds = self._lease_seconds()
        with self._pending_lock:
            if self._lock_state == "GRANTED" and fencing_token == self._fencing_token:
                return
            if self._lock_state not in ("REQUESTING", "QUEUED"):
                is_orphan = True
            else:
                is_orphan = False
                self._lock_state = "GRANTED"
                self._fencing_token = fencing_token
                self._lock_sent_at = None
                self._lease_deadline = time.monotonic() + lease_seconds

        if is_orphan:
            self._ui_log("[Khoá] Nhận GRANT nhưng không ở trạng thái chờ, trả quyền ngay")
            self.release_lock()
            return

        self._ui_log("[Khoá] Đã được cấp quyền vào miền găng")
        self.app.post_event("lock_state", "GRANTED")
        self.app.post_event("lease_remaining", math.ceil(lease_seconds))
        self.app.post_event("transaction_status", "Đã vào miền găng, sẵn sàng giao dịch")
        self.refresh_balance_async()

    def _do_transaction(
        self,
        tx_type: str,
        amount: int,
        fencing_token: Optional[int] = None,
    ) -> None:
        """Thực hiện giao dịch ngay với fencing_token và gia hạn lease trượt."""
        succeeded = False
        stale_token = False
        had_error = False
        action = self._tx_label(tx_type).capitalize()
        if fencing_token is None:
            with self._pending_lock:
                fencing_token = self._fencing_token

        try:
            bank_fn = self.bank.deposit if tx_type == "DEPOSIT" else self.bank.withdraw
            kwargs = {}
            if fencing_token is not None:
                kwargs["fencing_token"] = fencing_token
            succeeded = bool(bank_fn(self.node_id, amount, **kwargs))

            failure_detail = (
                ""
                if tx_type == "DEPOSIT"
                else " (số dư không đủ hoặc số tiền không hợp lệ)"
            )
            message = (
                f"{action} {amount:,} thành công"
                if succeeded
                else f"{action} {amount:,} thất bại{failure_detail}"
            )
            self._ui_log(f"[Giao dịch] {message}")
            self.app.post_event("transaction_status", message)
        except StaleFencingTokenError as exc:
            stale_token = True
            with self._pending_lock:
                self._clear_lock_state_locked()
                self._transaction_running = False
            self._ui_log(f"[Giao dịch] Fencing token hết hạn: {exc}")
            self.app.post_event("lock_state", "IDLE")
            self.app.post_event("balance_hidden")
            self.app.post_event(
                "transaction_status",
                "Mất quyền miền găng do hết hạn lease",
            )
        except Exception as exc:
            had_error = True
            self._ui_log(f"[Giao dịch] Lỗi giao dịch: {exc}")
            self.app.post_event("transaction_status", f"Giao dịch thất bại: {exc}")
        finally:
            with self._pending_lock:
                self._transaction_running = False
            self.app.post_event("transaction_busy", False)

        if stale_token or had_error:
            return

        # Gia hạn lease trượt cho cả giao dịch hợp lệ lẫn rút tiền thất bại vì thiếu số dư.
        lease_seconds = self._lease_seconds()
        with self._pending_lock:
            still_granted = self._lock_state == "GRANTED"
            if still_granted:
                self._lease_deadline = time.monotonic() + lease_seconds
        if still_granted:
            self._renew_lock()
            self.app.post_event("lease_remaining", math.ceil(lease_seconds))

        if succeeded:
            self.refresh_balance_async()
            self._broadcast_balance_changed()

    # --- Balance Sync & Replay ---

    def refresh_balance_async(self) -> None:
        """Đọc số dư trong thread nền rồi cập nhật lên UI."""
        threading.Thread(target=self._refresh_balance, daemon=True).start()

    def _refresh_balance(self) -> None:
        with self._balance_refresh_lock:
            with self._pending_lock:
                is_granted = self._lock_state == "GRANTED"
            if not is_granted:
                self.app.post_event("balance_hidden")
                return
            try:
                balance = self.bank.get_balance()
            except Exception as exc:
                self._ui_log(f"[CSDL] Lỗi đọc số dư: {exc}")
                return
            with self._pending_lock:
                still_granted = self._lock_state == "GRANTED"
            if still_granted:
                self.app.post_event("balance", f"{balance:,}")
            else:
                self.app.post_event("balance_hidden")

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
                with self._pending_lock:
                    is_granted = self._lock_state == "GRANTED"
                if is_granted:
                    self._ui_log(f"[Số dư] Nút {sender} vừa giao dịch, đang cập nhật số dư")
                    self.refresh_balance_async()
                else:
                    self._ui_log(f"[Số dư] Nút {sender} vừa giao dịch (vào miền găng để xem số dư)")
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
                with self._pending_lock:
                    is_granted = self._lock_state == "GRANTED"
                if is_granted:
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
                is_waiting = self._lock_state in ("REQUESTING", "QUEUED")
                if self._lock_state == "REQUESTING":
                    self._lock_state = "QUEUED"
            if is_waiting:
                self.app.post_event("lock_state", "QUEUED")
                self.app.post_event("transaction_status", "Đang xếp hàng chờ vào miền găng…")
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
    bully = Bully(server, node_id)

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
