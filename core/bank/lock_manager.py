# core/bank/lock_manager.py
"""Quản lý khoá loại trừ tương hỗ, Lock Lease, Fencing Token và Persistent Lock Queue."""

import json
import threading
import time
from typing import Optional

import psycopg2

from core.network import log_event

# Thời hạn thuê khoá mặc định (giây) để tránh deadlock nếu holder chết.
LOCK_LEASE_SECONDS = 15.0

# Kết quả trả về của request_lock().
GRANTED = "GRANTED"
QUEUED = "QUEUED"


class LockManagerMixin:
    """Mixin quản lý hàng đợi khoá FIFO, lease, fencing token và đồng bộ DB."""

    def _init_lock_state(self, lease_seconds: float = LOCK_LEASE_SECONDS) -> None:
        self.lease_seconds = float(lease_seconds)
        self._lock_conn = None
        self._lock_db_retry_at: Optional[float] = None
        self._lock_holder: Optional[int] = None
        self._lock_queue: list = []
        self._fencing_token: int = 0
        self._lock_expires_at: Optional[float] = None
        # Chỉ giữ mutex khi đổi trạng thái cấp quyền, không giữ lúc giao dịch.
        self._access_mutex = threading.Lock()

    # ------------------------------------------------------------------
    # Persistent Lock Queue (DB)
    # ------------------------------------------------------------------

    def _connect_lock_db(self):
        """Kết nối riêng cho lock_state để không xung đột giao dịch trên _conn."""
        if not self._allows_lock_db():
            return None
        if self._lock_db_retry_at is not None and time.monotonic() < self._lock_db_retry_at:
            return None
        if self._is_connection_open(self._lock_conn):
            return self._lock_conn
        try:
            self._lock_conn = psycopg2.connect(self.database_url)
            self._ensure_schema(self._lock_conn)
            self._lock_db_retry_at = None
            return self._lock_conn
        except (psycopg2.Error, OSError, RuntimeError):
            self._lock_conn = None
            self._lock_db_retry_at = time.monotonic() + 5.0
            return None

    def _persist_lock_state_locked(self) -> None:
        """Lưu trạng thái khoá hiện tại xuống bảng lock_state (gọi khi đang giữ _access_mutex)."""
        conn = self._connect_lock_db()
        if conn is None:
            return
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO lock_state (id, holder_id, queue_json, fencing_token, lease_expires_at, updated_at)
                    VALUES (1, %s, %s, %s, %s, now())
                    ON CONFLICT (id) DO UPDATE SET
                        holder_id = EXCLUDED.holder_id,
                        queue_json = EXCLUDED.queue_json,
                        fencing_token = EXCLUDED.fencing_token,
                        lease_expires_at = EXCLUDED.lease_expires_at,
                        updated_at = now()
                    """,
                    (
                        self._lock_holder,
                        json.dumps(self._lock_queue),
                        self._fencing_token,
                        self._lock_expires_at,
                    ),
                )
            conn.commit()
        except (psycopg2.Error, OSError):
            self._safe_rollback(conn)
            self._lock_conn = None

    def sync_from_db(self) -> None:
        """Khôi phục trạng thái khoá (holder, queue, fencing_token, lease) từ DB."""
        self._lock_db_retry_at = None
        conn = self._connect_lock_db()
        if conn is None:
            return
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT holder_id, queue_json, fencing_token, lease_expires_at FROM lock_state WHERE id = 1"
                )
                row = cursor.fetchone()
                cursor.execute("SELECT fencing_token FROM fund WHERE id = 1")
                fund_row = cursor.fetchone()
            conn.commit()
        except (psycopg2.Error, OSError):
            self._safe_rollback(conn)
            self._lock_conn = None
            return

        fund_token = int(fund_row[0]) if fund_row and fund_row[0] is not None else 0
        if row is None:
            with self._access_mutex:
                self._fencing_token = max(self._fencing_token, fund_token)
            return

        holder_id, queue_json, db_token, expires_at = row
        try:
            parsed_queue = [int(x) for x in json.loads(queue_json or "[]")]
        except (ValueError, TypeError):
            parsed_queue = []

        with self._access_mutex:
            self._lock_holder = int(holder_id) if holder_id is not None else None
            self._lock_queue = parsed_queue
            self._fencing_token = max(
                self._fencing_token,
                int(db_token) if db_token is not None else 0,
                fund_token,
            )
            self._lock_expires_at = float(expires_at) if expires_at is not None else None

    load_lock_state = sync_from_db

    # ------------------------------------------------------------------
    # Khoá loại trừ & Lock Lease
    # ------------------------------------------------------------------

    def _advance_lock_locked(self) -> Optional[int]:
        """Chuyển quyền cho node kế tiếp trong hàng đợi FIFO và lưu DB."""
        next_holder = self._lock_queue.pop(0) if self._lock_queue else None
        self._lock_holder = next_holder
        if next_holder is not None:
            self._fencing_token += 1
            self._lock_expires_at = time.time() + self.lease_seconds
        else:
            self._lock_expires_at = None
        self._persist_lock_state_locked()
        return next_holder

    def request_lock(self, node_id: int) -> str:
        """Node xin quyền truy cập số dư (GRANTED ngay nếu rảnh, ngược lại QUEUED)."""
        with self._access_mutex:
            lock_is_free = self._lock_holder is None
            if lock_is_free or self._lock_holder == node_id:
                self._lock_holder = node_id
                if lock_is_free:
                    self._fencing_token += 1
                self._lock_expires_at = time.time() + self.lease_seconds
                result = GRANTED
            else:
                # Tránh thêm trùng lặp khi node gửi lại REQUEST sau khi đổi coordinator.
                if node_id not in self._lock_queue:
                    self._lock_queue.append(node_id)
                result = QUEUED
            self._persist_lock_state_locked()
            holder = self._lock_holder
            queue_snapshot = list(self._lock_queue)

        if result == GRANTED:
            log_event(node_id, "GRANTED", f"Nút giữ quyền: {holder}")
            return GRANTED
        log_event(node_id, "QUEUED", f"Nút giữ quyền: {holder}; hàng đợi: {queue_snapshot}")
        return QUEUED

    def release_lock(self, holder_id: int) -> Optional[int]:
        """Node đang giữ khoá trả quyền; cấp cho node kế tiếp trong hàng đợi FIFO."""
        with self._access_mutex:
            if self._lock_holder != holder_id:
                return None
            next_holder = self._advance_lock_locked()
        if next_holder is None:
            return None
        log_event(next_holder, "GRANTED", f"Nút giữ quyền: {next_holder}")
        return next_holder

    def renew_lock(self, node_id: int) -> bool:
        """Gia hạn lease cho node đang giữ khoá; trả về False nếu không còn giữ khoá."""
        with self._access_mutex:
            if self._lock_holder != node_id:
                return False
            self._lock_expires_at = time.time() + self.lease_seconds
            self._persist_lock_state_locked()
            return True

    def expire_stale_lock(self) -> Optional[tuple[int, Optional[int]]]:
        """Thu hồi khoá nếu quá hạn lease; trả về (expired_holder, next_holder) hoặc None."""
        with self._access_mutex:
            if self._lock_holder is None or self._lock_expires_at is None:
                return None
            if time.time() < self._lock_expires_at:
                return None
            expired_holder = self._lock_holder
            next_holder = self._advance_lock_locked()

        log_event(
            expired_holder,
            "LOCK_EXPIRED",
            f"Khoá hết hạn của nút {expired_holder}; nút kế tiếp: {next_holder}",
        )
        if next_holder is not None:
            log_event(next_holder, "GRANTED", f"Nút giữ quyền: {next_holder}")
        return (expired_holder, next_holder)

    def reset_lock(self) -> None:
        """Xoá toàn bộ trạng thái khoá khi node không còn là coordinator."""
        with self._access_mutex:
            if self._lock_holder is None and not self._lock_queue:
                return
            old_holder = self._lock_holder
            old_queue = list(self._lock_queue)
            self._lock_holder = None
            self._lock_queue = []
            self._lock_expires_at = None
            self._persist_lock_state_locked()

        log_event(
            -1,
            "ACCESS_RESET",
            f"Nút giữ quyền cũ: {old_holder}; hàng đợi cũ: {old_queue}",
        )

    # ------------------------------------------------------------------
    # Fencing Token & Lock State Introspection
    # ------------------------------------------------------------------

    def current_fencing_token(self) -> int:
        """Trả về fencing token hiện tại."""
        with self._access_mutex:
            return self._fencing_token

    def get_lock_state(self) -> dict:
        """Trả về snapshot trạng thái khoá hiện tại."""
        with self._access_mutex:
            return {
                "holder": self._lock_holder,
                "queue": list(self._lock_queue),
                "fencing_token": self._fencing_token,
                "expires_at": self._lock_expires_at,
            }
