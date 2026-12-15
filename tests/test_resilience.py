# tests/test_resilience.py - Kiem thu Lock Lease, Quorum/Epoch, Fencing Token, Persistent Queue va BALANCE_CHANGED replay.
# Chay: venv\Scripts\python.exe -m unittest tests/test_resilience.py -v

import json
import time
import unittest
from unittest import mock

import core.bank.lock_manager as lock_manager_module
import core.bank.service as bank_module
import core.bully.election as bully_election_module
import core.bully.heartbeat as bully_heartbeat_module
from core.bank import GRANTED, QUEUED, BankService
from core.bully import Bully


class _DummyCursor:
    def __init__(self, balance=1000, update_rowcount=1, lock_row=None, fund_row=(0,)):
        self.balance = balance
        self.update_rowcount = update_rowcount
        self.lock_row = lock_row
        self.fund_row = fund_row
        self.rowcount = 0
        self.executed = []
        self._last_result = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        normalized = " ".join(sql.split())
        if normalized.startswith("SELECT balance FROM fund"):
            self._last_result = (self.balance,)
        elif normalized.startswith("SELECT holder_id, queue_json"):
            self._last_result = self.lock_row
        elif normalized.startswith("SELECT fencing_token FROM fund"):
            self._last_result = self.fund_row
        elif normalized.startswith("UPDATE fund SET balance"):
            self.rowcount = self.update_rowcount
        else:
            self.rowcount = 1

    def fetchone(self):
        return self._last_result


class _DummyConn:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = 0
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self._cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = 1


class LockLeaseAndFencingTest(unittest.TestCase):
    def setUp(self):
        self.logs = []
        for target_mod in (bank_module, lock_manager_module):
            p = mock.patch.object(
                target_mod,
                "log_event",
                lambda nid, event, detail="": self.logs.append((nid, event, detail)),
            )
            p.start()
            self.addCleanup(p.stop)

    def test_lease_renewal_and_expiration_handoff(self):
        bank = BankService(database_url="", lease_seconds=0.12)

        self.assertEqual(GRANTED, bank.request_lock(1))
        self.assertEqual(1, bank.current_fencing_token())
        self.assertEqual(QUEUED, bank.request_lock(2))

        # Renew by non-holder fails; renew by holder extends lease.
        self.assertFalse(bank.renew_lock(2))
        self.assertIsNone(bank.expire_stale_lock())
        time.sleep(0.07)
        self.assertTrue(bank.renew_lock(1))
        time.sleep(0.07)
        # Still valid because it was renewed.
        self.assertIsNone(bank.expire_stale_lock())

        # Wait past renewed lease -> expires and hands off to node 2.
        time.sleep(0.14)
        expired = bank.expire_stale_lock()
        self.assertEqual((1, 2), expired)
        state = bank.get_lock_state()
        self.assertEqual(2, state["holder"])
        self.assertEqual([], state["queue"])
        self.assertEqual(2, state["fencing_token"])
        self.assertTrue(any(ev == "LOCK_EXPIRED" and nid == 1 for nid, ev, _ in self.logs))

        # Wait again -> node 2 expires, queue empty.
        time.sleep(0.14)
        self.assertEqual((2, None), bank.expire_stale_lock())
        self.assertIsNone(bank.get_lock_state()["holder"])

    def test_stale_fencing_token_rejected_and_fresh_token_accepted(self):
        stale_cursor = _DummyCursor(balance=1000, update_rowcount=0)
        stale_conn = _DummyConn(stale_cursor)
        bank = BankService(database_url="postgresql://fake")
        bank._conn = stale_conn
        bank._schema_ensured = True

        self.assertFalse(bank.deposit(3, 500, fencing_token=1))
        self.assertEqual(1, stale_conn.rollbacks)
        self.assertEqual(0, stale_conn.commits)
        self.assertTrue(any(ev == "STALE_FENCING_TOKEN" for _, ev, _ in self.logs))

        fresh_cursor = _DummyCursor(balance=1000, update_rowcount=1)
        fresh_conn = _DummyConn(fresh_cursor)
        bank._conn = fresh_conn
        self.assertTrue(bank.withdraw(3, 200, fencing_token=2))
        self.assertEqual(1, fresh_conn.commits)
        self.assertEqual(0, fresh_conn.rollbacks)

    def test_connect_reconnects_when_closed_nonzero(self):
        closed_conn = _DummyCursor()
        old_conn = _DummyConn(closed_conn)
        old_conn.closed = 1
        new_conn = _DummyConn(_DummyCursor())

        bank = BankService(database_url="postgresql://fake")
        bank._conn = old_conn
        bank._schema_ensured = True

        with mock.patch.object(bank_module.psycopg2, "connect", return_value=new_conn) as mock_conn:
            conn = bank._connect()
            self.assertIs(conn, new_conn)
            mock_conn.assert_called_once_with("postgresql://fake")

    def test_sync_from_db_restores_holder_queue_and_fencing_token(self):
        row = (4, json.dumps([5, 6]), 7, time.time() + 10.0)
        cursor = _DummyCursor(lock_row=row, fund_row=(9,))
        conn = _DummyConn(cursor)
        bank = BankService(database_url="postgresql://fake")
        bank._lock_conn = conn
        bank._schema_ensured = True

        bank.sync_from_db()
        state = bank.get_lock_state()
        self.assertEqual(4, state["holder"])
        self.assertEqual([5, 6], state["queue"])
        self.assertEqual(9, state["fencing_token"])


class _QuorumServerShim:
    def __init__(self, node_id, mesh):
        self.node_id = node_id
        self.mesh = mesh

    def send(self, peer_id, payload):
        return self.mesh.deliver(peer_id, payload, self.node_id)

    def peer_ids(self):
        return sorted(nid for nid in self.mesh.nodes if nid != self.node_id)

    def is_connected(self, peer_id):
        return self.mesh.can_reach(self.node_id, peer_id)


class _QuorumFakeConn:
    def __init__(self, mesh, src, dst):
        self.mesh = mesh
        self.src = src
        self.dst = dst

    def send(self, payload):
        return self.mesh.deliver(self.dst, payload, self.src)


class _QuorumMesh:
    def __init__(self, node_ids, cluster_size):
        self.nodes = {}
        self.partitions = None  # None = all connected; else list of sets
        self.sent_messages = []
        for nid in node_ids:
            self.nodes[nid] = Bully(_QuorumServerShim(nid, self), nid, cluster_size=cluster_size)

    def can_reach(self, src, dst):
        if self.partitions is None:
            return True
        for group in self.partitions:
            if src in group and dst in group:
                return True
        return False

    def deliver(self, dst_id, payload, from_id):
        self.sent_messages.append((from_id, dst_id, dict(payload)))
        if not self.can_reach(from_id, dst_id):
            return False
        dst = self.nodes.get(dst_id)
        if dst is None:
            return False
        dst.handle_message(payload, from_id, _QuorumFakeConn(self, dst_id, from_id))
        return True


class BullyQuorumAndEpochTest(unittest.TestCase):
    def setUp(self):
        self.logs = []
        patches = [
            mock.patch.object(
                bully_election_module, "log_event", lambda nid, event, detail="": self.logs.append((nid, event, detail))
            ),
            mock.patch.object(
                bully_heartbeat_module, "log_event", lambda nid, event, detail="": self.logs.append((nid, event, detail))
            ),
            mock.patch.object(bully_election_module, "ELECTION_ANSWER_TIMEOUT", 0.1),
            mock.patch.object(bully_election_module, "ELECTION_RETRY_INTERVAL", 0.03),
            mock.patch.object(bully_heartbeat_module, "HEARTBEAT_INTERVAL", 0.05),
            mock.patch.object(bully_heartbeat_module, "HEARTBEAT_TIMEOUT", 0.15),
            mock.patch.object(bully_heartbeat_module, "COORDINATOR_SILENCE_TIMEOUT", 0.3),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_quorum_size_calculation(self):
        b6 = Bully(_QuorumServerShim(1, _QuorumMesh((1,), 6)), 1, cluster_size=6)
        b5 = Bully(_QuorumServerShim(1, _QuorumMesh((1,), 5)), 1, cluster_size=5)
        b_none = Bully(_QuorumServerShim(1, _QuorumMesh((1,), None)), 1, cluster_size=None)
        self.assertEqual(4, b6.quorum_size())
        self.assertEqual(3, b5.quorum_size())
        self.assertEqual(1, b_none.quorum_size())

    def test_minority_partition_cannot_elect_coordinator(self):
        mesh = _QuorumMesh((1, 2, 3, 4, 5, 6), cluster_size=6)
        # Partition: {4, 5, 6} (3 nodes < quorum 4) vs {1, 2, 3} (3 nodes < quorum 4)
        mesh.partitions = [{4, 5, 6}, {1, 2, 3}]

        mesh.nodes[6]._start_election("TEST_MINORITY")
        self.assertFalse(mesh.nodes[6].is_coordinator())
        self.assertEqual("IDLE", mesh.nodes[6].state)
        self.assertIsNone(mesh.nodes[6].coordinator_id)
        self.assertTrue(any(ev == "QUORUM_NOT_MET" and nid == 6 for nid, ev, _ in self.logs))

    def test_majority_partition_elects_coordinator_and_loses_quorum_on_split(self):
        mesh = _QuorumMesh((1, 2, 3, 4, 5, 6), cluster_size=6)
        # {3, 4, 5, 6} = 4 nodes >= quorum 4
        mesh.partitions = [{3, 4, 5, 6}, {1, 2}]

        mesh.nodes[6]._start_election("TEST_MAJORITY")
        self.assertTrue(mesh.nodes[6].is_coordinator())
        self.assertGreaterEqual(mesh.nodes[6].epoch, 1)

        # Now isolate node 6 into minority {5, 6} (2 < 4)
        mesh.partitions = [{5, 6}, {1, 2, 3, 4}]
        mesh.nodes[6]._send_heartbeats()
        mesh.nodes[6]._check_coordinator_quorum()
        # First miss shouldn't step down yet (QUORUM_LOSS_CHECKS = 2)
        self.assertTrue(mesh.nodes[6].is_coordinator())

        time.sleep(0.16)  # Expire HEARTBEAT_TIMEOUT so peer 5 acks are stale
        mesh.nodes[6]._last_heartbeat_ack.clear()
        mesh.nodes[6]._check_coordinator_quorum()
        self.assertFalse(mesh.nodes[6].is_coordinator())
        self.assertEqual("IDLE", mesh.nodes[6].state)
        self.assertIsNone(mesh.nodes[6].coordinator_id)
        self.assertTrue(any(ev == "QUORUM_LOST" and nid == 6 for nid, ev, _ in self.logs))

    def test_epoch_increments_and_propagates_in_messages(self):
        mesh = _QuorumMesh((1, 2, 3, 4), cluster_size=4)
        mesh.nodes[4]._start_election("EPOCH_TEST")
        self.assertEqual(1, mesh.nodes[4].epoch)
        coord_msgs = [p for _, _, p in mesh.sent_messages if p.get("type") == "COORDINATOR"]
        self.assertTrue(all(m.get("epoch") == 1 for m in coord_msgs))
        for nid in (1, 2, 3):
            self.assertEqual(1, mesh.nodes[nid].epoch)


class RuntimePersistenceAndReplayTest(unittest.TestCase):
    def _make_cluster(self):
        from tests.test_lock_flow import Cluster

        cluster = Cluster()
        self.addCleanup(cluster.stop)
        return cluster

    def test_new_coordinator_calls_sync_from_db_on_takeover(self):
        cluster = self._make_cluster()
        runtime = cluster.add_runtime(6, coordinator=5)
        synced_calls = []

        def fake_sync():
            synced_calls.append(True)
            runtime.bank._lock_holder = 3
            runtime.bank._lock_queue = [4]

        runtime.bank.sync_from_db = fake_sync
        runtime.bully.coordinator_id = 6  # Node 6 becomes coordinator
        runtime.update_status()

        self.assertEqual([True], synced_calls)
        self.assertEqual(3, runtime.bank._lock_holder)
        self.assertEqual([4], runtime.bank._lock_queue)

    def test_balance_changed_replayed_on_reconnect_and_heartbeat_ack(self):
        cluster = self._make_cluster()
        coord = cluster.add_runtime(5, coordinator=5)
        peer3 = cluster.add_runtime(3, coordinator=5)
        peer4 = cluster.add_runtime(4, coordinator=5)

        # Simulate peer 3 offline during broadcast
        coord.server.down_peers.add(3)
        coord._broadcast_balance_changed()

        self.assertIn(3, coord._pending_balance_notifications)
        self.assertNotIn(4, coord._pending_balance_notifications)
        self.assertTrue(
            any(
                dst == 4 and msg.get("type") == "BALANCE_CHANGED" and msg.get("version") == 1
                for dst, msg in coord.server.sent
            )
        )

        # Peer 3 comes back online and sends JOIN
        coord.server.down_peers.discard(3)
        coord.server.sent.clear()
        coord.bully.on_peer_joined = lambda pid: None
        coord.on_message({"type": "JOIN", "from": 3}, 3, None)

        self.assertNotIn(3, coord._pending_balance_notifications)
        self.assertTrue(
            any(
                dst == 3 and msg.get("type") == "BALANCE_CHANGED" and msg.get("version") == 1
                for dst, msg in coord.server.sent
            )
        )

        # Also verify replay on HEARTBEAT_ACK
        coord.server.down_peers.add(4)
        coord._broadcast_balance_changed()
        self.assertIn(4, coord._pending_balance_notifications)

        coord.server.down_peers.discard(4)
        coord.server.sent.clear()
        coord.on_message({"type": "HEARTBEAT_ACK", "from": 4}, 4, None)
        self.assertNotIn(4, coord._pending_balance_notifications)
        self.assertTrue(
            any(
                dst == 4 and msg.get("type") == "BALANCE_CHANGED" and msg.get("version") == 2
                for dst, msg in coord.server.sent
            )
        )

        # Reconnecting node triggers refresh_balance_async on JOIN_ACK when not yet synced
        refreshed = []
        peer3._has_synced_balance = False
        peer3.refresh_balance_async = lambda: refreshed.append(True)
        peer3.bully.on_peer_joined = lambda pid: None
        peer3.on_message({"type": "JOIN_ACK", "from": 5, "peers": [3, 4, 5]}, 5, None)
        self.assertEqual([True], refreshed)
        self.assertTrue(peer3._has_synced_balance)

    def test_grant_send_failure_releases_lock_and_advances_queue(self):
        cluster = self._make_cluster()
        coord = cluster.add_runtime(5, coordinator=5)
        node4 = cluster.add_runtime(4, coordinator=5)
        # Keep node 4 waiting so it doesn't auto-release the orphan grant
        node4._pending_type = "DEPOSIT"
        node4._pending_amount = 100
        node4._transaction_running = True

        coord.server.down_peers.add(3)
        coord.bank.request_lock(3)
        coord.bank.request_lock(4)

        coord._grant_to(3)
        # Send to dead node 3 failed -> lock released and granted to node 4
        self.assertEqual(4, coord.bank._lock_holder)
        self.assertTrue(
            any(
                dst == 4 and msg.get("type") == "GRANT" and msg.get("from") == 5
                for dst, msg in coord.server.sent
            )
        )


if __name__ == "__main__":
    unittest.main()
