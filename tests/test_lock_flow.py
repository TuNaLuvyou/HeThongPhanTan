# tests/test_lock_flow.py - Kiem thu dong Request/Grant/Release va cach main.py phan ung khi doi coordinator.
# Dung that main.py (khong mo cua so, khong cham DB): Tkinter, Bully, Bank va Network deu duoc gia lap.
# Chay: python -m unittest discover -s tests

import threading
import time
import unittest
from unittest import mock

import main as app_main
from core.bank import BankService

NODE_IDS = (3, 4, 5, 6)  # 6 dung cho kich ban bau lai coordinator trong test doi coordinator
CONFIG = {"nodes": [{"id": i, "ip": "127.0.0.1", "port": 3000 + i} for i in NODE_IDS]}


class FakeBank(BankService):
    """BankService that rieng logic hang doi khoa, bo qua DB."""

    def __init__(self):
        BankService.__init__(self, database_url="postgresql://khong-co-that")
        self.tx = []
        self.gate = None
        self.fail = False

    def _connect(self):
        raise AssertionError("Test khong duoc phep cham DB")

    def deposit(self, node_id, amount, fencing_token=None):
        self._record("DEPOSIT", node_id, amount)
        return not self.fail

    def withdraw(self, node_id, amount, fencing_token=None):
        self._record("WITHDRAW", node_id, amount)
        return not self.fail

    def _record(self, kind, node_id, amount):
        if self.gate is not None:
            self.gate.wait(5)
        self.tx.append((kind, node_id, amount))

    def get_balance(self):
        return 1000


class FakeRoot:
    def protocol(self, name, callback):
        pass

    def mainloop(self):
        pass


class FakeTk:
    def Tk(self):
        return FakeRoot()


class FakeAppWindow:
    def __init__(self, root=None, node_id=0):
        self.events = []
        self.on_deposit = None
        self.on_withdraw = None
        self.on_request_lock = None
        self.on_release_lock = None

    def post_event(self, kind, payload=None):
        self.events.append((kind, payload))

    def logs(self):
        return [payload for kind, payload in self.events if kind == "log"]


class FakeBully:
    """Bully that chi dong vai tro va hanh vi ha/len coordinator."""

    def __init__(self, node_id, coordinator):
        self.node_id = node_id
        self.coordinator_id = coordinator
        self.elections = []

    def start(self):
        return True

    def stop(self):
        pass

    def is_coordinator(self):
        return self.coordinator_id == self.node_id

    def trigger_election(self, reason=""):
        self.elections.append(reason)

    def handle_message(self, message, peer_id, conn):
        if message.get("type") == "COORDINATOR" and peer_id is not None:
            self.coordinator_id = int(peer_id)


class FakeServer:
    def __init__(self, node_id, cluster):
        self.node_id = node_id
        self.cluster = cluster
        self.sent = []
        self.handler = None
        self.down_peers = set()

    def set_message_handler(self, handler):
        self.handler = handler

    def send(self, peer_id, payload):
        self.sent.append((peer_id, payload))
        if peer_id in self.down_peers:
            return False
        peer = self.cluster.nodes.get(peer_id)
        if peer is not None and peer.server.handler is not None:
            peer.server.handler(payload, self.node_id, None)
        return True

    def connect_to_peer(self, peer_id):
        return True

    def is_connected(self, peer_id):
        return peer_id in self.cluster.nodes and peer_id not in self.down_peers

    def connect_configured_peer(self, node_config):
        return self.connect_to_peer(int(node_config["id"]))

    def peer_ids(self):
        return sorted(nid for nid in self.cluster.nodes if nid != self.node_id)


class Cluster:
    def __init__(self):
        self.nodes = {}
        self.runtimes = []

    def stop(self):
        for runtime in self.runtimes:
            runtime._stop_event.set()
            runtime.bully.stop()

    def add_runtime(self, node_id, coordinator, *, config=CONFIG, bank=None):
        """Tao NodeRuntime gan FakeServer/FakeAppWindow/FakeBank/FakeBully khong bat luong nen."""
        server = FakeServer(node_id, self)
        app = FakeAppWindow(FakeRoot(), node_id)
        bank = FakeBank() if bank is None else bank
        bully = FakeBully(node_id, coordinator=coordinator)
        runtime = app_main.NodeRuntime(
            FakeRoot(), node_id, config, server, app, bank, bully,
        )
        server.set_message_handler(runtime.on_message)
        self.runtimes.append(runtime)
        self.nodes[node_id] = _Node(node_id, server, app, bank, bully)
        return runtime

    def add(self, node_id, coordinator, bully_factory=None):
        server = FakeServer(node_id, self)
        app_holder = {}

        def make_app(root, nid):
            app = FakeAppWindow(root, nid)
            app_holder["app"] = app
            return app

        bank = FakeBank()
        bully = (bully_factory or (lambda srv, nid: FakeBully(nid, coordinator)))(server, node_id)

        with mock.patch.multiple(
            app_main,
            load_config=lambda path="config.json": CONFIG,
            start_node=lambda nid, *args, **kwargs: server,
            tk=FakeTk(),
            AppWindow=make_app,
            Bully=lambda srv, nid, cluster_size=None: bully,
            BankService=lambda: bank,
            log_event=lambda *args, **kwargs: None,
        ):
            with mock.patch.object(app_main.sys, "argv", ["main.py", "--id", str(node_id)]):
                app_main.main()

        node = _Node(node_id, server, app_holder["app"], bank, bully, server.handler.__self__)
        self.runtimes.append(node.runtime)
        self.nodes[node_id] = node
        return node


class _Node:
    def __init__(self, node_id, server, app, bank, bully, runtime=None):
        self.node_id = node_id
        self.server = server
        self.app = app
        self.bank = bank
        self.bully = bully
        self.runtime = runtime

    def dispatch(self, payload, from_id):
        """Gui mot goi tin den node nay nhu the NetworkServer vua nhan duoc."""
        self.server.handler(payload, from_id, None)


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class LockFlowTest(unittest.TestCase):
    def make_cluster(self):
        cluster = Cluster()
        self.addCleanup(cluster.stop)
        return cluster

    def setUp(self):
        # DONG thoi gian cho de check_pending_timeout chay duoc trong test.
        patcher = mock.patch.object(app_main, "REQUEST_REPLY_TIMEOUT", 0.1)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_coordinator_releases_its_own_lock(self):
        """Coordinator vao mien gang, giao dich giu khoa, roi moi tra khoa khi roi mien gang."""
        cluster = self.make_cluster()
        coordinator = cluster.add(5, coordinator=5)

        coordinator.app.on_request_lock()
        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder == 5
                                  and coordinator.runtime._lock_state == "GRANTED"))

        coordinator.app.on_deposit(50000)
        self.assertTrue(wait_until(lambda: coordinator.bank.tx == [("DEPOSIT", 5, 50000)]
                                  and not coordinator.runtime._transaction_running))
        # Sau giao dịch vẫn giữ khóa cho tới khi bấm Rời miền găng.
        self.assertEqual(5, coordinator.bank._lock_holder)
        self.assertEqual("GRANTED", coordinator.runtime._lock_state)

        coordinator.app.on_release_lock()
        self.assertIsNone(coordinator.bank._lock_holder)
        self.assertEqual("IDLE", coordinator.runtime._lock_state)

        # Node khác phải xin được quyền sau khi coordinator rời miền găng.
        coordinator.dispatch({"type": "REQUEST", "from": 3}, 3)
        self.assertTrue(
            any(
                dst == 3 and msg.get("type") == "GRANT" and msg.get("from") == 5
                for dst, msg in coordinator.server.sent
            )
        )

    def test_lock_moves_between_two_nodes(self):
        """Quy trình 2 pha: on_request_lock -> GRANT -> giao dịch (giữ khóa) -> on_release_lock."""
        cluster = self.make_cluster()
        coordinator = cluster.add(5, coordinator=5)
        node3 = cluster.add(3, coordinator=5)

        node3.app.on_request_lock()
        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder == 3
                                  and node3.runtime._lock_state == "GRANTED"))

        node3.app.on_deposit(1000)
        self.assertTrue(wait_until(lambda: node3.bank.tx == [("DEPOSIT", 3, 1000)]
                                  and not node3.runtime._transaction_running))
        self.assertEqual(3, coordinator.bank._lock_holder)
        self.assertEqual("GRANTED", node3.runtime._lock_state)
        self.assertEqual([], coordinator.bank.tx)

        node3.app.on_release_lock()
        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder is None))
        self.assertEqual("IDLE", node3.runtime._lock_state)

    def test_second_node_waits_in_fifo_queue(self):
        """Node 4 xin vào miền găng khi node 3 đang giữ: nhận QUEUED, rồi được GRANT theo FIFO."""
        cluster = self.make_cluster()
        coordinator = cluster.add(5, coordinator=5)
        node3 = cluster.add(3, coordinator=5)
        node4 = cluster.add(4, coordinator=5)

        node3.app.on_request_lock()
        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder == 3
                                  and node3.runtime._lock_state == "GRANTED"))

        node4.app.on_request_lock()
        self.assertTrue(wait_until(lambda: coordinator.bank._lock_queue == [4]
                                  and node4.runtime._lock_state == "QUEUED"))
        self.assertIn((4, {"type": "QUEUED", "from": 5}), coordinator.server.sent)
        self.assertIn(("lock_state", "QUEUED"), node4.app.events)

        node3.app.on_deposit(100)
        self.assertTrue(wait_until(lambda: node3.bank.tx == [("DEPOSIT", 3, 100)]
                                  and not node3.runtime._transaction_running))
        self.assertEqual(3, coordinator.bank._lock_holder)
        self.assertEqual([4], coordinator.bank._lock_queue)

        node3.app.on_release_lock()
        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder == 4
                                  and node4.runtime._lock_state == "GRANTED"))
        self.assertEqual([], coordinator.bank._lock_queue)

        node4.app.on_deposit(200)
        self.assertTrue(wait_until(lambda: node4.bank.tx == [("DEPOSIT", 4, 200)]
                                  and not node4.runtime._transaction_running))
        node4.app.on_release_lock()
        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder is None))
        self.assertEqual([], coordinator.bank._lock_queue)

    def test_rejected_withdraw_keeps_lock_until_explicit_release(self):
        """Rút vượt số dư bị từ chối vẫn giữ quyền miền găng cho tới khi tự rời hoặc hết lease."""
        cluster = self.make_cluster()
        coordinator = cluster.add(5, coordinator=5)
        node3 = cluster.add(3, coordinator=5)
        node3.bank.fail = True

        node3.app.on_request_lock()
        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder == 3
                                  and node3.runtime._lock_state == "GRANTED"))

        node3.app.on_withdraw(999999)
        self.assertTrue(wait_until(lambda: node3.bank.tx == [("WITHDRAW", 3, 999999)]
                                  and not node3.runtime._transaction_running))
        self.assertEqual(3, coordinator.bank._lock_holder)
        self.assertEqual("GRANTED", node3.runtime._lock_state)

        node3.app.on_release_lock()
        self.assertTrue(wait_until(lambda: coordinator.bank._lock_holder is None))
        self.assertEqual("IDLE", node3.runtime._lock_state)

        coordinator.dispatch({"type": "REQUEST", "from": 4}, 4)
        self.assertTrue(
            any(
                dst == 4 and msg.get("type") == "GRANT" and msg.get("from") == 5
                for dst, msg in coordinator.server.sent
            )
        )

    def test_transaction_blocked_outside_critical_section(self):
        """Bấm Nạp/Rút khi chưa vào miền găng không gửi REQUEST và không chạy giao dịch."""
        cluster = self.make_cluster()
        cluster.add(5, coordinator=5)
        node3 = cluster.add(3, coordinator=5)

        node3.app.on_deposit(100)
        self.assertEqual([], node3.bank.tx)
        self.assertEqual("IDLE", node3.runtime._lock_state)
        self.assertFalse(any(msg.get("type") == "REQUEST" for _, msg in node3.server.sent))
        self.assertIn(("transaction_status", "Bạn chưa vào miền găng"), node3.app.events)

    def test_demoted_coordinator_clears_lock_state(self):
        """FLOWS muc 3: mat vai tro coordinator thi hang doi cu phai bi xoa sach."""
        cluster = self.make_cluster()
        coordinator = cluster.add(5, coordinator=5)
        coordinator.bank._lock_holder = 3
        coordinator.bank._lock_queue = [4]

        # Node 6 (ID lon hon) vua cong bo minh la coordinator moi.
        coordinator.dispatch({"type": "COORDINATOR", "from": 6}, 6)

        self.assertFalse(coordinator.bully.is_coordinator())
        self.assertIsNone(coordinator.bank._lock_holder)
        self.assertEqual([], coordinator.bank._lock_queue)

    def test_pending_request_resends_on_coordinator_change(self):
        """Khi đổi coordinator lúc đang REQUESTING hoặc QUEUED, node gửi lại REQUEST tới coordinator mới."""
        # Test này kiểm tra đổi coordinator, không kiểm tra timeout của REQUEST.
        # Tránh để timeout 0.1s ở setUp kích hoạt bầu chọn giữa hai bước xác nhận.
        timeout_patcher = mock.patch.object(app_main, "REQUEST_REPLY_TIMEOUT", 5.0)
        timeout_patcher.start()
        self.addCleanup(timeout_patcher.stop)
        for initial_silent in (False, True):
            with self.subTest(initial_state="REQUESTING" if initial_silent else "QUEUED"):
                cluster = self.make_cluster()
                coordinator = cluster.add(5, coordinator=5)
                coordinator6 = cluster.add(6, coordinator=6)
                node3 = cluster.add(3, coordinator=5)
                self.assertTrue(wait_until(lambda: ("coordinator", "5") in node3.app.events))

                coordinator.bank._lock_holder = 4
                coordinator6.bank._lock_holder = 4
                if initial_silent:
                    coordinator.server.handler = None

                node3.app.on_request_lock()
                if initial_silent:
                    self.assertEqual("REQUESTING", node3.runtime._lock_state)
                else:
                    self.assertTrue(wait_until(lambda: coordinator.bank._lock_queue == [3]
                                              and node3.runtime._lock_state == "QUEUED"))

                node3.bully.coordinator_id = 6
                self.assertTrue(
                    wait_until(
                        lambda: any("gửi lại yêu cầu xin quyền" in line for line in node3.app.logs()),
                        timeout=8.0,
                    )
                )
                self.assertTrue(wait_until(lambda: coordinator6.bank._lock_queue == [3]
                                          and node3.runtime._lock_state == "QUEUED"))
                self.assertEqual("QUEUED", node3.runtime._lock_state)
                self.assertEqual([], node3.bank.tx)

    def test_pending_sent_to_new_coordinator_not_cancelled(self):
        """Xin vào miền găng ngay sau khi bầu coordinator mới, trước vòng periodic kế tiếp."""
        cluster = self.make_cluster()
        cluster.add(5, coordinator=5)
        coordinator6 = cluster.add(6, coordinator=6)
        node3 = cluster.add(3, coordinator=5)
        self.assertTrue(wait_until(lambda: ("coordinator", "5") in node3.app.events))

        node3.bully.coordinator_id = 6  # bầu lại xong nhưng periodic chưa chạy tiếp
        coordinator6.bank._lock_holder = 9  # node khác đang giữ quyền -> đơn của 3 xếp hàng
        node3.app.on_request_lock()
        self.assertTrue(wait_until(lambda: coordinator6.bank._lock_queue == [3]
                                  and node3.runtime._lock_state == "QUEUED"))

        # Chờ chắc chắn ít nhất một vòng periodic chạy xong với coordinator mới.
        self.assertTrue(wait_until(lambda: ("coordinator", "6") in node3.app.events))
        self.assertEqual("QUEUED", node3.runtime._lock_state)

        coordinator6.dispatch({"type": "RELEASE", "from": 9}, 9)
        self.assertTrue(wait_until(lambda: node3.runtime._lock_state == "GRANTED"))
        node3.app.on_deposit(100)
        self.assertTrue(wait_until(lambda: node3.bank.tx == [("DEPOSIT", 3, 100)]))

    def test_orphan_grant_releases_lock_immediately(self):
        """Coordinator cấp quyền khi node đang IDLE thì node phải trả ngay để không kẹt FIFO."""
        cluster = self.make_cluster()
        coordinator = cluster.add(5, coordinator=5)
        node3 = cluster.add(3, coordinator=5)
        coordinator.bank._lock_holder = 3
        coordinator.bank._lock_queue = [4]

        node3.dispatch({"type": "GRANT", "from": 5, "fencing_token": 1}, 5)

        self.assertIn((5, {"type": "RELEASE", "from": 3}), node3.server.sent)
        self.assertEqual(4, coordinator.bank._lock_holder)
        self.assertTrue(
            any(
                dst == 4 and msg.get("type") == "GRANT" and msg.get("from") == 5
                for dst, msg in coordinator.server.sent
            )
        )

    def test_unreachable_coordinator_triggers_election(self):
        """Gửi REQUEST thất bại (coordinator đã tắt) thì phải bầu lại."""
        cluster = self.make_cluster()
        cluster.add(5, coordinator=5)
        node3 = cluster.add(3, coordinator=5)
        node3.server.down_peers.add(5)

        node3.app.on_request_lock()
        self.assertEqual(["REQUEST_SEND_FAIL"], node3.bully.elections)

    def test_silent_coordinator_triggers_election(self):
        """FLOWS muc 2b: REQUEST không có phản hồi thì bầu lại."""
        cluster = self.make_cluster()
        coordinator = cluster.add(5, coordinator=5)
        node3 = cluster.add(3, coordinator=5)
        coordinator.server.handler = None

        node3.app.on_request_lock()
        self.assertTrue(wait_until(lambda: "REQUEST_NO_REPLY" in node3.bully.elections, timeout=8.0))
        self.assertTrue(any("không phản hồi" in line for line in node3.app.logs()))


if __name__ == "__main__":
    unittest.main()
