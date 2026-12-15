# core/bank/service.py
"""Quỹ chung: đọc/ghi số dư trong DB và giữ khoá loại trừ tương hỗ."""

import os
from pathlib import Path
from typing import Callable, Optional

import psycopg2

from core.bank.lock_manager import LOCK_LEASE_SECONDS, LockManagerMixin
from core.network import log_event

# Số dư ban đầu, dùng khi bảng fund chưa có dòng nào.
INITIAL_BALANCE = 10000000


class StaleFencingTokenError(RuntimeError):
    """Lỗi khi giao dịch sử dụng fencing token đã hết hạn hoặc lỗi thời."""


def _database_url_from_env_file() -> Optional[str]:
    """Đọc DATABASE_URL từ .env ở gốc dự án, không phụ thuộc thư mục chạy."""
    env_path = Path(__file__).resolve().parent.parent.parent / ".env"
    if not env_path.is_file():
        return None

    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.strip().partition("=")
        if separator and key.strip() == "DATABASE_URL":
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            return value or None
    return None


class BankService(LockManagerMixin):
    """Quản lý số dư trong DB và hàng đợi cấp quyền của coordinator."""

    def __init__(
        self,
        database_url: Optional[str] = None,
        lease_seconds: float = LOCK_LEASE_SECONDS,
    ):
        if database_url is not None:
            self.database_url = database_url
        else:
            self.database_url = os.getenv("DATABASE_URL") or _database_url_from_env_file()

        self._conn = None
        self._schema_ensured = False
        self._init_lock_state(lease_seconds=lease_seconds)

    # ------------------------------------------------------------------
    # Kết nối & Schema DB
    # ------------------------------------------------------------------

    def _require_database_url(self) -> str:
        """Kiểm tra và trả về DATABASE_URL, báo lỗi nếu chưa cấu hình."""
        if not self.database_url:
            raise RuntimeError(
                "Thiếu DATABASE_URL. Vui lòng điền DATABASE_URL trong .env"
            )
        return self.database_url

    @staticmethod
    def _is_connection_open(conn) -> bool:
        """Kiểm tra kết nối còn mở (tương thích cả MagicMock trong unit test)."""
        if conn is None:
            return False
        closed = getattr(conn, "closed", 0)
        if isinstance(closed, int) and closed != 0:
            return False
        return True

    @staticmethod
    def _safe_rollback(conn) -> None:
        try:
            conn.rollback()
        except (psycopg2.Error, OSError):
            pass

    def _ensure_schema(self, conn) -> None:
        """Tự động bổ sung cột fencing_token và bảng lock_state nếu DB chưa có."""
        if self._schema_ensured:
            return
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "ALTER TABLE fund ADD COLUMN IF NOT EXISTS fencing_token BIGINT NOT NULL DEFAULT 0"
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS lock_state (
                        id INT PRIMARY KEY DEFAULT 1,
                        holder_id INT,
                        queue_json TEXT NOT NULL DEFAULT '[]',
                        fencing_token BIGINT NOT NULL DEFAULT 0,
                        lease_expires_at DOUBLE PRECISION,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                    """
                )
            conn.commit()
            self._schema_ensured = True
        except psycopg2.Error:
            self._safe_rollback(conn)

    def _allows_lock_db(self) -> bool:
        """Kiểm tra có được phép mở kết nối lock_state hay không (bỏ qua nếu subclass chặn _connect)."""
        return bool(self.database_url) and type(self)._connect is BankService._connect

    def _connect(self):
        """Mở kết nối tới DB nếu chưa có hoặc đã đóng, rồi trả về kết nối đó."""
        if self._is_connection_open(self._conn):
            return self._conn

        self._conn = psycopg2.connect(self._require_database_url())
        self._ensure_schema(self._conn)
        return self._conn

    def close(self) -> None:
        """Đóng các kết nối DB nếu đang mở."""
        for attr in ("_conn", "_lock_conn"):
            conn = getattr(self, attr)
            if conn is not None:
                conn.close()
                setattr(self, attr, None)

    # ------------------------------------------------------------------
    # Số dư & Giao dịch
    # ------------------------------------------------------------------

    def get_balance(self) -> int:
        """Đọc số dư bằng kết nối riêng, không dùng chung phiên đang ghi."""
        conn = psycopg2.connect(self._require_database_url())
        try:
            with conn:
                with conn.cursor() as cursor:
                    return self._read_balance(cursor, INITIAL_BALANCE)
        finally:
            conn.close()

    def _apply_transaction(
        self,
        node_id: int,
        tx_type: str,
        amount: int,
        before_write: Optional[Callable[[], None]] = None,
        fencing_token: Optional[int] = None,
    ) -> Optional[int]:
        """Đọc số dư, kiểm tra điều kiện, chạy before_write rồi ghi giao dịch."""
        default_balance = INITIAL_BALANCE if tx_type == "DEPOSIT" else 0
        conn = self._connect()
        with conn.cursor() as cursor:
            # Cố ý đọc rồi tính rồi ghi, KHÔNG dùng "balance = balance + x".
            # Cách này để lộ mất cập nhật nếu khoá loại trừ bị tắt, phục vụ demo.
            balance = self._read_balance(cursor, default_balance)
            if tx_type == "WITHDRAW" and balance < amount:
                log_event(
                    node_id,
                    "WITHDRAW_REJECT",
                    f"Yêu cầu rút: {amount:,}; số dư hiện tại: {balance:,}",
                )
                return None

            new_balance = balance + amount if tx_type == "DEPOSIT" else balance - amount
            if before_write is not None:
                try:
                    before_write()
                except Exception:
                    conn.rollback()
                    raise

            if fencing_token is not None:
                cursor.execute(
                    "UPDATE fund SET balance = %s, fencing_token = %s, updated_at = now() "
                    "WHERE id = 1 AND fencing_token <= %s",
                    (new_balance, fencing_token, fencing_token),
                )
                if cursor.rowcount == 0:
                    conn.rollback()
                    log_event(
                        node_id,
                        "STALE_FENCING_TOKEN",
                        f"Từ chối giao dịch do fencing token lỗi thời: {fencing_token}",
                    )
                    raise StaleFencingTokenError(
                        f"Fencing token lỗi thời: {fencing_token}"
                    )
            else:
                cursor.execute(
                    "UPDATE fund SET balance = %s, updated_at = now() WHERE id = 1",
                    (new_balance,),
                )
            cursor.execute(
                "INSERT INTO transactions (node_id, type, amount, created_at) VALUES (%s, %s, %s, now())",
                (node_id, tx_type, amount),
            )

        conn.commit()
        return new_balance

    def _execute_balance_change(
        self,
        node_id: int,
        tx_type: str,
        amount: int,
        before_write: Optional[Callable[[], None]],
        fencing_token: Optional[int],
    ) -> bool:
        if not self._is_valid_amount(amount):
            log_event(node_id, f"{tx_type}_INVALID", f"Số tiền không hợp lệ: {amount}")
            return False

        new_balance = self._apply_transaction(
            node_id, tx_type, amount, before_write, fencing_token=fencing_token
        )
        if new_balance is None:
            return False
        verb = "Nạp" if tx_type == "DEPOSIT" else "Rút"
        log_event(node_id, f"{tx_type}_OK", f"{verb} {amount:,}; số dư mới: {new_balance:,}")
        return True

    def deposit(
        self,
        node_id: int,
        amount: int,
        before_write: Optional[Callable[[], None]] = None,
        fencing_token: Optional[int] = None,
    ) -> bool:
        """Nạp tiền vào quỹ: balance += amount, ghi một dòng DEPOSIT."""
        return self._execute_balance_change(node_id, "DEPOSIT", amount, before_write, fencing_token)

    def withdraw(
        self,
        node_id: int,
        amount: int,
        before_write: Optional[Callable[[], None]] = None,
        fencing_token: Optional[int] = None,
    ) -> bool:
        """Rút tiền khỏi quỹ nếu đủ số dư, ghi một dòng WITHDRAW."""
        return self._execute_balance_change(node_id, "WITHDRAW", amount, before_write, fencing_token)

    # ------------------------------------------------------------------
    # Hàm phụ
    # ------------------------------------------------------------------

    @staticmethod
    def _read_balance(cursor, default_balance: int) -> int:
        """Đọc số dư từ bảng fund, trả về `default_balance` nếu chưa có dòng."""
        cursor.execute("SELECT balance FROM fund WHERE id = 1")
        row = cursor.fetchone()

        if row is None:
            return default_balance

        return int(row[0])

    @staticmethod
    def _is_valid_amount(amount: int) -> bool:
        """Số tiền phải là số nguyên dương."""
        return isinstance(amount, int) and amount > 0
