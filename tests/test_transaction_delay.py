"""Kiểm tra Critical Section, Idle Timeout Lease (15s trượt), Fencing Token và hiển thị số dư."""

import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import main as app_main
from core.bank import BankService, StaleFencingTokenError
from test_lock_flow import Cluster, wait_until


class TransactionDelayTest(unittest.TestCase):
    def setUp(self):
        for target in ("main.log_event", "core.bank.lock_manager.log_event", "core.bank.service.log_event"):
            patcher = mock.patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.clock = 100.0
        self.writes = []
        self.balance = 1000
        self.update_rowcount = 1
        self.conn = mock.MagicMock()
        cursor = self.conn.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = lambda: (self.balance,)

        def execute(sql, params=None):
            normalized = " ".join(sql.split())
            if normalized.startswith("UPDATE fund SET balance"):
                cursor.rowcount = self.update_rowcount
                if self.update_rowcount > 0:
                    self.writes.append((normalized, params, self.clock))
            elif normalized.startswith("INSERT INTO transactions"):
                cursor.rowcount = 1
                self.writes.append((normalized, params, self.clock))
            else:
                cursor.rowcount = 1

        cursor.execute.side_effect = execute

        self.cluster = Cluster()
        self.addCleanup(self.cluster.stop)

        self.coordinator = self.cluster.add_runtime(5, coordinator=5, config={}, transaction_delay=None)
        bank = BankService(database_url="test-only", lease_seconds=15.0)
        bank._conn = self.conn
        bank._schema_ensured = True
        self.node = self.cluster.add_runtime(
            3, coordinator=5, config={}, bank=bank, transaction_delay=None,
        )

    def _enter_critical_section(self, node_runtime=None):
        runtime = node_runtime or self.node
        runtime.request_lock_access()
        self.assertEqual("GRANTED", runtime._lock_state)
        return runtime._fencing_token

    def test_consecutive_transactions_in_critical_section_execute_immediately_without_release(self):
        token = self._enter_critical_section()
        self.assertEqual(1, token)
        self.assertEqual(3, self.coordinator.bank._lock_holder)

        with mock.patch.object(self.node._stop_event, "wait") as wait_spy, \
                mock.patch.object(self.node.bank, "get_balance", side_effect=[1500, 1300, 1400]), \
                mock.patch.object(self.node, "release_lock") as release_spy:
            for tx_type, amount, expected_balance in (
                ("DEPOSIT", 500, 1500),
                ("WITHDRAW", 200, 1300),
                ("DEPOSIT", 100, 1400),
            ):
                self.node._transaction_running = True
                self.node._do_transaction(tx_type, amount, token)
                self.balance = expected_balance

        wait_spy.assert_not_called()
        release_spy.assert_not_called()
        self.assertEqual(6, len(self.writes))
        update_sqls = [sql for sql, _, _ in self.writes if sql.startswith("UPDATE fund")]
        self.assertEqual(3, len(update_sqls))
        self.assertTrue(all("fencing_token <= %s" in sql for sql in update_sqls))
        self.assertEqual("GRANTED", self.node._lock_state)
        self.assertEqual(3, self.coordinator.bank._lock_holder)
        self.assertFalse(self.node._transaction_running)

    def test_sliding_renewal_on_valid_and_rejected_transactions_without_background_renew(self):
        with mock.patch.object(app_main, "time", SimpleNamespace(monotonic=lambda: self.clock)):
            self._enter_critical_section()
            initial_expires = self.coordinator.bank._lock_expires_at
            self.assertEqual(115.0, self.node._lease_deadline)

            # Sau 10s nhàn rỗi: chỉ cập nhật đếm ngược còn 5s, không tự gửi RENEW_LOCK.
            self.clock = 110.0
            self.node.server.sent.clear()
            self.node._check_local_lease_expiry()
            self.assertIn(("lease_remaining", 5), self.node.app.events)
            self.assertFalse(any(p.get("type") == "RENEW_LOCK" for _, p in self.node.server.sent))
            self.assertEqual(initial_expires, self.coordinator.bank._lock_expires_at)

            # Giao dịch hợp lệ gia hạn lease trượt thêm 15s (đến t=125).
            self.node.app.events.clear()
            self.node.server.sent.clear()
            with mock.patch.object(self.node.bank, "get_balance", return_value=1100):
                self.node._do_transaction("DEPOSIT", 100)
            self.assertIn((5, {"type": "RENEW_LOCK", "from": 3}), self.node.server.sent)
            self.assertEqual(125.0, self.node._lease_deadline)
            self.assertIn(("lease_remaining", 15), self.node.app.events)
            self.assertGreaterEqual(self.coordinator.bank._lock_expires_at, initial_expires)

            # Rút tiền thất bại do thiếu số dư vẫn gia hạn lease trượt (đến t=135), không broadcast.
            self.clock = 120.0
            self.writes.clear()
            self.node.app.events.clear()
            self.node.server.sent.clear()
            with mock.patch.object(self.node, "refresh_balance_async") as refresh_spy, \
                    mock.patch.object(self.node, "_broadcast_balance_changed") as broadcast_spy:
                self.node._do_transaction("WITHDRAW", 5000)

            self.assertEqual([], self.writes)
            refresh_spy.assert_not_called()
            broadcast_spy.assert_not_called()
            self.assertIn((5, {"type": "RENEW_LOCK", "from": 3}), self.node.server.sent)
            self.assertEqual(135.0, self.node._lease_deadline)
            self.assertIn(("lease_remaining", 15), self.node.app.events)
            self.assertEqual("GRANTED", self.node._lock_state)

    def test_local_idle_timeout_revokes_lock_hides_balance_and_grants_next_fifo(self):
        node4 = self.cluster.add_runtime(4, coordinator=5, config={}, transaction_delay=None)
        with mock.patch.object(app_main, "time", SimpleNamespace(monotonic=lambda: self.clock)):
            self._enter_critical_section()
            node4.request_lock_access()
            self.assertEqual("QUEUED", node4._lock_state)
            self.assertEqual([4], self.coordinator.bank._lock_queue)

            self.node.app.events.clear()
            self.clock = 115.0
            self.node._check_local_lease_expiry()

        self.assertEqual("IDLE", self.node._lock_state)
        self.assertIsNone(self.node._fencing_token)
        self.assertIsNone(self.node._lease_deadline)
        self.assertIn(("lock_state", "IDLE"), self.node.app.events)
        self.assertIn(("balance_hidden", None), self.node.app.events)
        self.assertIn(
            ("transaction_status", "Hết thời gian nhàn rỗi (15s), đã tự rời miền găng"),
            self.node.app.events,
        )
        self.assertEqual(4, self.coordinator.bank._lock_holder)
        self.assertEqual("GRANTED", node4._lock_state)

    def test_coordinator_expire_stale_lock_revokes_silent_holder_and_grants_next_fifo(self):
        self.coordinator.bank.lease_seconds = 0.05
        node4 = self.cluster.add_runtime(4, coordinator=5, config={}, transaction_delay=None)

        self._enter_critical_section()
        node4.request_lock_access()
        self.assertEqual([4], self.coordinator.bank._lock_queue)

        time.sleep(0.08)
        expired = self.coordinator.bank.expire_stale_lock()
        self.assertEqual((3, 4), expired)
        self.coordinator._deliver_next(*expired)

        self.assertEqual(4, self.coordinator.bank._lock_holder)
        self.assertEqual(2, self.coordinator.bank.current_fencing_token())
        self.assertEqual("GRANTED", node4._lock_state)
        self.assertEqual(2, node4._fencing_token)

        # Coordinator tự giữ khóa và hết hạn -> _handle_local_lease_expired(call_release=False) đưa về IDLE.
        node4.release_lock_access()
        self.coordinator.request_lock_access()
        self.assertEqual("GRANTED", self.coordinator._lock_state)
        time.sleep(0.08)
        expired_self = self.coordinator.bank.expire_stale_lock()
        self.assertEqual((5, None), expired_self)
        self.coordinator._handle_local_lease_expired(call_release=False)
        self.assertEqual("IDLE", self.coordinator._lock_state)
        self.assertIn(("balance_hidden", None), self.coordinator.app.events)

    def test_stale_fencing_token_clears_lock_hides_balance_and_skips_renew_or_broadcast(self):
        token = self._enter_critical_section()
        self.node.app.events.clear()
        self.node.server.sent.clear()
        self.update_rowcount = 0

        with mock.patch.object(self.node, "refresh_balance_async") as refresh_spy, \
                mock.patch.object(self.node, "_broadcast_balance_changed") as broadcast_spy:
            self.node._transaction_running = True
            self.node._do_transaction("DEPOSIT", 100, token)

        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()
        self.assertEqual("IDLE", self.node._lock_state)
        self.assertIsNone(self.node._fencing_token)
        self.assertIsNone(self.node._lease_deadline)
        self.assertFalse(self.node._transaction_running)
        self.assertIn(("lock_state", "IDLE"), self.node.app.events)
        self.assertIn(("balance_hidden", None), self.node.app.events)
        self.assertIn(
            ("transaction_status", "Mất quyền miền găng do hết hạn lease"),
            self.node.app.events,
        )
        self.assertIn(("transaction_busy", False), self.node.app.events)
        self.assertFalse(any(p.get("type") in ("RENEW_LOCK", "BALANCE_CHANGED")
                             for _, p in self.node.server.sent))
        refresh_spy.assert_not_called()
        broadcast_spy.assert_not_called()

    def test_explicit_release_lock_hides_balance_and_advances_fifo_queue(self):
        node4 = self.cluster.add_runtime(4, coordinator=5, config={}, transaction_delay=None)
        self._enter_critical_section()
        node4.request_lock_access()
        self.assertEqual([4], self.coordinator.bank._lock_queue)

        self.node.app.events.clear()
        with mock.patch.object(node4.bank, "get_balance", return_value=2500):
            self.node.release_lock_access()
            self.assertTrue(wait_until(lambda: ("balance", "2,500") in node4.app.events))

        self.assertEqual("IDLE", self.node._lock_state)
        self.assertIn(("lock_state", "IDLE"), self.node.app.events)
        self.assertIn(("balance_hidden", None), self.node.app.events)
        self.assertIn(("transaction_status", "Bạn chưa vào miền găng"), self.node.app.events)
        self.assertEqual(4, self.coordinator.bank._lock_holder)
        self.assertEqual("GRANTED", node4._lock_state)

    def test_balance_visibility_hidden_outside_and_shown_inside_critical_section(self):
        node4 = self.cluster.add_runtime(4, coordinator=5, config={}, transaction_delay=None)

        # Ngoài miền găng (IDLE / REQUESTING / QUEUED): không đọc DB và luôn ẩn số dư.
        for state in ("IDLE", "REQUESTING", "QUEUED"):
            self.node._lock_state = state
            self.node.app.events.clear()
            with mock.patch.object(self.node.bank, "get_balance", return_value=9999) as get_bal:
                self.node._refresh_balance()
                self.node.on_message({"type": "BALANCE_CHANGED", "from": 4}, 4, None)
            get_bal.assert_not_called()
            self.assertIn(("balance_hidden", None), self.node.app.events)
            self.assertFalse(any(k == "balance" for k, _ in self.node.app.events))

        # Khi nhận GRANT vào miền găng -> tải và hiển thị số dư.
        self.node._lock_state = "REQUESTING"
        self.node.app.events.clear()
        with mock.patch.object(self.node.bank, "get_balance", return_value=1000):
            self.node._handle_grant_lock(fencing_token=1)
            self.assertTrue(wait_until(lambda: ("balance", "1,000") in self.node.app.events))

        # Giao dịch thành công trong miền găng -> cập nhật hiển thị số dư mới.
        self.node.app.events.clear()
        with mock.patch.object(self.node.bank, "get_balance", return_value=1500):
            self.node._do_transaction("DEPOSIT", 500, 1)
            self.assertTrue(wait_until(lambda: ("balance", "1,500") in self.node.app.events))

        # BALANCE_CHANGED trong miền găng -> làm mới số dư.
        self.node.app.events.clear()
        with mock.patch.object(self.node.bank, "get_balance", return_value=2000):
            self.node.on_message({"type": "BALANCE_CHANGED", "from": node4.node_id}, node4.node_id, None)
            self.assertTrue(wait_until(lambda: ("balance", "2,000") in self.node.app.events))


class RuntimeConcurrentRequestsTest(unittest.TestCase):
    def setUp(self):
        for target in ("main.log_event", "core.bank.lock_manager.log_event", "core.bank.service.log_event"):
            patcher = mock.patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cluster = Cluster()
        self.addCleanup(self.cluster.stop)

    def test_duplicate_grant_and_concurrent_transaction_during_running_tx_ignored(self):
        coordinator = self.cluster.add(5, 5)
        node = self.cluster.add(3, 5)
        node.app.on_request_lock()
        self.assertTrue(wait_until(lambda: node.runtime._lock_state == "GRANTED"))

        gate = threading.Event()
        self.addCleanup(gate.set)
        node.bank.gate = gate
        node.app.on_deposit(100)
        self.assertTrue(wait_until(lambda: node.runtime._transaction_running))

        # GRANT trùng token và click Nạp lần 2 khi đang chạy giao dịch đều bị bỏ qua.
        token = node.runtime._fencing_token
        node.dispatch({"type": "GRANT", "from": 5, "fencing_token": token}, 5)
        node.app.on_deposit(200)
        self.assertEqual([], node.bank.tx)

        gate.set()
        self.assertTrue(wait_until(lambda: node.bank.tx == [("DEPOSIT", 3, 100)]
                                  and not node.runtime._transaction_running))
        self.assertEqual(3, coordinator.bank._lock_holder)
        self.assertEqual("GRANTED", node.runtime._lock_state)

        node.app.on_release_lock()
        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder is None))

    def test_simultaneous_lock_requests_serialize_and_show_queued_state(self):
        coordinator = self.cluster.add(5, 5)
        first = self.cluster.add(3, 5)
        second = self.cluster.add(4, 5)
        barrier = threading.Barrier(2)

        def click_enter(node):
            barrier.wait(timeout=3)
            node.app.on_request_lock()

        workers = [threading.Thread(target=click_enter, args=(first,)),
                   threading.Thread(target=click_enter, args=(second,))]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(3)
            self.assertFalse(worker.is_alive())

        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder in (3, 4)
                                  and len(coordinator.bank._lock_queue) == 1))
        holder_id = coordinator.bank._lock_holder
        waiting_id = coordinator.bank._lock_queue[0]
        holder = self.cluster.nodes[holder_id]
        waiting = self.cluster.nodes[waiting_id]

        self.assertEqual("GRANTED", holder.runtime._lock_state)
        self.assertEqual("QUEUED", waiting.runtime._lock_state)
        self.assertIn(("lock_state", "QUEUED"), waiting.app.events)
        self.assertIn(("transaction_status", "Đang xếp hàng chờ vào miền găng…"), waiting.app.events)

        holder.app.on_deposit(100)
        self.assertTrue(wait_until(lambda: holder.bank.tx == [("DEPOSIT", holder_id, 100)]
                                  and not holder.runtime._transaction_running))
        holder.app.on_release_lock()

        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder == waiting_id
                                  and waiting.runtime._lock_state == "GRANTED"))
        waiting.app.on_withdraw(50)
        self.assertTrue(wait_until(lambda: waiting.bank.tx == [("WITHDRAW", waiting_id, 50)]
                                  and not waiting.runtime._transaction_running))
        waiting.app.on_release_lock()
        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder is None))
        self.assertEqual([], coordinator.bank._lock_queue)
