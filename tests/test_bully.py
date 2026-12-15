# tests/test_bully.py - Kiem thu giai thuat Bully tren mesh gia lap (khong dung socket).
# Chay: python -m unittest discover -s tests

import threading
import time
import unittest
from unittest import mock

import core.bully.election as bully_election_module
import core.bully.heartbeat as bully_heartbeat_module
from core.bully import Bully


class FakeConn:
    """Ket noi gia lap: message gui tren nay di toi node `dst` cua mesh."""

    def __init__(self, mesh, src, dst):
        self.mesh = mesh
        self.src = src
        self.dst = dst

    def send(self, payload):
        return self.mesh.deliver(self.dst, payload, self.src)


class FakeNode:
    def __init__(self, node_id, mesh):
        self.node_id = node_id
        self.mesh = mesh
        self.online = True
        self.bully = None

    def send_to(self, peer_id, payload):
        if not self.online:
            return False
        return self.mesh.deliver(peer_id, payload, self.node_id)

    def receive(self, payload, from_id):
        if self.bully is None:
            return
        #Nhu NetworkServer that: peer_id lay tu truong `from` cua goi tin (TECHS muc 5).
        conn = FakeConn(self.mesh, self.node_id, from_id)
        self.bully.handle_message(payload, payload.get("from"), conn)


class _ServerShim:
    """Doi tuong thay cho NetworkServer trong test."""

    def __init__(self, node):
        self.node = node

    def send(self, peer_id, payload):
        return self.node.send_to(peer_id, payload)

    def peer_ids(self):
        return sorted(nid for nid in self.node.mesh.nodes if nid != self.node.node_id)


class FakeMesh:
    def __init__(self, node_ids):
        self.nodes = {nid: FakeNode(nid, self) for nid in node_ids}
        for node in self.nodes.values():
            node.bully = Bully(_ServerShim(node), node.node_id)

    def deliver(self, dst_id, payload, from_id):
        dst = self.nodes.get(dst_id)
        if dst is None or not dst.online:
            return False
        dst.receive(payload, from_id)
        return True


class BullyTest(unittest.TestCase):
    def setUp(self):
        self.logs = []
        patches = [
            mock.patch.object(
                bully_election_module, "log_event", lambda nid, event, detail="": self.logs.append((nid, event, detail))
            ),
            mock.patch.object(
                bully_heartbeat_module, "log_event", lambda nid, event, detail="": self.logs.append((nid, event, detail))
            ),
            mock.patch.object(bully_election_module, "ELECTION_ANSWER_TIMEOUT", 0.2),
            mock.patch.object(bully_election_module, "ELECTION_RETRY_INTERVAL", 0.05),
            mock.patch.object(bully_heartbeat_module, "HEARTBEAT_INTERVAL", 0.05),
            mock.patch.object(bully_heartbeat_module, "COORDINATOR_SILENCE_TIMEOUT", 0.3),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def events(self, name):
        return [row for row in self.logs if row[1] == name]

    def settle(self, mesh, timeout=3.0):
        """Cho den khi khong con cuoc bau nao chay.

        _on_election khoi dong bau cua o thread rieng (de not chan luong doc
        socket), nen trang thai coordinator chi on dinh sau mot vai vong lap.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            electing = [n for n in mesh.nodes.values() if n.online and n.bully.state == "ELECTING"]
            if not electing:
                return True
            time.sleep(0.01)
        return False

    def converge(self, mesh):
        """Kich hoat bau chon o moi node dang online va cho den khi hoi tu."""
        for node in mesh.nodes.values():
            if node.online:
                node.bully._start_election("TEST")
        self.assertTrue(self.settle(mesh), "bau cua khong ket thuc duoc")

    # ------------------------------------------------------------------ BAU CU

    def test_highest_alive_node_becomes_coordinator(self):
        mesh = FakeMesh((0, 1, 2))
        self.converge(mesh)
        self.assertTrue(mesh.nodes[2].bully.is_coordinator())
        for nid in (0, 1):
            self.assertEqual("IDLE", mesh.nodes[nid].bully.state)
            self.assertEqual(2, mesh.nodes[nid].bully.coordinator_id)
        self.assertEqual(1, len([nid for nid in (0, 1, 2) if mesh.nodes[nid].bully.is_coordinator()]))

    def test_offline_higher_node_does_not_win(self):
        mesh = FakeMesh((0, 1, 2))
        mesh.nodes[2].online = False
        self.converge(mesh)
        self.assertTrue(mesh.nodes[1].bully.is_coordinator())
        self.assertEqual(1, mesh.nodes[0].bully.coordinator_id)

    def test_coordinator_steps_down_when_higher_node_joins(self):
        """FLOWS muc 3: node ID cao hon bat len thi coordinator cu ha vai tro."""
        mesh = FakeMesh((0, 1, 2))
        mesh.nodes[2].online = False
        self.converge(mesh)
        self.assertTrue(mesh.nodes[1].bully.is_coordinator())

        mesh.nodes[2].online = True
        mesh.nodes[2].bully._start_election("JOIN")

        self.assertTrue(mesh.nodes[2].bully.is_coordinator())
        self.assertFalse(mesh.nodes[1].bully.is_coordinator())
        self.assertEqual(2, mesh.nodes[1].bully.coordinator_id)
        stepped_down = [(nid, detail) for nid, _, detail in self.events("STEP_DOWN")]
        self.assertEqual([(1, "Điều phối viên hiện tại: nút 2")], stepped_down)

    def test_coordinator_survives_election_from_lower_id(self):
        """Node ID thap hon bau lai khong duoc lam phat vai tro cua coordinator dang tai."""
        mesh = FakeMesh((0, 1, 2))
        self.converge(mesh)
        self.logs.clear()
        mesh.nodes[2].bully.handle_message(
            {"type": "ELECTION", "from": 0}, 0, FakeConn(mesh, 2, 0)
        )
        self.assertTrue(mesh.nodes[2].bully.is_coordinator())
        self.assertEqual([], self.events("STEP_DOWN"))
        self.assertEqual(2, mesh.nodes[0].bully.coordinator_id)

    def test_higher_id_node_answers_election(self):
        """Node cao hon phai tra ANSWER, neu khong node khoi dong tu phong minh la coordinator."""
        mesh = FakeMesh((0, 1, 2))
        mesh.nodes[0].bully._start_election("TEST")
        self.assertFalse(mesh.nodes[0].bully.is_coordinator())
        self.assertEqual("IDLE", mesh.nodes[0].bully.state)
        self.assertTrue(mesh.nodes[2].bully.is_coordinator())

    def test_answer_from_lower_id_is_ignored(self):
        mesh = FakeMesh((0, 1, 2))
        bully2 = mesh.nodes[2].bully
        bully2.state = "ELECTING"
        bully2.handle_message({"type": "ANSWER", "from": 1}, 1, FakeConn(mesh, 2, 1))
        self.assertEqual({}, bully2._election_answers)

    def test_late_lower_coordinator_announcement_does_not_replace_higher_one(self):
        mesh = FakeMesh((0, 1, 2))
        follower = mesh.nodes[0].bully
        follower._on_coordinator_announce(2)
        follower._on_coordinator_announce(1)
        self.assertEqual(2, follower.coordinator_id)

    def test_election_does_not_start_twice_at_once(self):
        mesh = FakeMesh((0, 1, 2))
        bully1 = mesh.nodes[1].bully
        bully1.state = "ELECTING"
        before = len(self.logs)
        bully1._start_election("TEST")
        self.assertEqual(before, len(self.logs))

    # ---------------------------------------------------------------- HEARTBEAT

    def test_coordinator_heartbeats_and_tracks_peers(self):
        mesh = FakeMesh((0, 1, 2))
        self.converge(mesh)
        self.logs.clear()
        mesh.nodes[2].bully._send_heartbeats()
        alive = self.events("PEERS_ALIVE")
        self.assertEqual(1, len(alive))
        self.assertIn("các nút phản hồi: [0,1]", alive[0][2])

    def test_silent_peer_does_not_make_coordinator_reelect(self):
        """Peer khong phan hoi chi la node offline, khong phai coordinator loi."""
        mesh = FakeMesh((0, 1, 2))
        self.converge(mesh)
        coordinator = mesh.nodes[2].bully
        mesh.nodes[0].online = False
        coordinator._last_coordinator_seen = time.monotonic() - 5
        before = len(self.events("ELECTION_START"))

        def stop_after_one_tick(_interval):
            coordinator._running = False

        coordinator._running = True
        with mock.patch.object(bully_heartbeat_module.time, "sleep", side_effect=stop_after_one_tick):
            coordinator._main_loop()

        self.assertTrue(coordinator.is_coordinator())
        self.assertEqual(before, len(self.events("ELECTION_START")))

    def test_coordinator_reasserts_itself_to_lower_node(self):
        """Node ID thap hon bau lai thi coordinator tra COORDINATOR cho dung lai, tranh hai coordinator."""
        mesh = FakeMesh((1, 2))
        self.converge(mesh)
        follower = mesh.nodes[1].bully
        follower.state = "ELECTING"  # dang nghi coordinator chet nen tu bau lai
        follower.coordinator_id = None

        mesh.nodes[2].bully.handle_message({"type": "ELECTION", "from": 1}, 1, FakeConn(mesh, 2, 1))

        self.assertEqual("IDLE", follower.state)
        self.assertEqual(2, follower.coordinator_id)
        self.assertTrue(mesh.nodes[2].bully.is_coordinator())

    def test_follower_detects_silent_coordinator(self):
        """FLOWS muc 2a: coordinator im lang qua thoi gian thi node phu bau lai."""
        mesh = FakeMesh((1, 2))
        self.converge(mesh)
        follower = mesh.nodes[1].bully
        self.assertEqual(2, follower.coordinator_id)
        self.logs.clear()

        mesh.nodes[2].online = False
        follower._last_coordinator_seen = time.monotonic() - 5
        follower._watch_coordinator()

        self.assertTrue(follower.is_coordinator())
        self.assertEqual(1, self.events("COORDINATOR_FAIL")[0][0])

    def test_heartbeat_from_coordinator_postpones_reelection(self):
        mesh = FakeMesh((1, 2))
        self.converge(mesh)
        follower = mesh.nodes[1].bully
        follower._last_coordinator_seen = time.monotonic() - 5
        follower.handle_message({"type": "HEARTBEAT", "from": 2}, 2, FakeConn(mesh, 1, 2))
        # ACK phai di duoc mot vong ve coordinator, va node phu phai ngung dem thoi gian im lang.
        self.assertIsNotNone(mesh.nodes[2].bully._last_heartbeat_ack.get(1))
        follower._watch_coordinator()
        self.assertFalse(follower.is_coordinator())

    def test_no_coordinator_yet_triggers_reelection(self):
        """Node da yield nhung node thang chet truoc khi kip cong bo -> khong duoc ket máy."""
        mesh = FakeMesh((0, 1, 2))
        # Node 1 va 2 offline thi node 0 moi hop le tu phong minh khi khong co ANSWER nao.
        mesh.nodes[1].online = False
        mesh.nodes[2].online = False
        follower = mesh.nodes[0].bully
        follower.state = "IDLE"
        follower.coordinator_id = None
        follower._last_coordinator_seen = time.monotonic() - 5
        follower._watch_coordinator()
        self.assertTrue(follower.is_coordinator())
        self.assertEqual(1, len(self.events("NO_COORDINATOR")))

    def test_watchdog_thread_keeps_heartbeating_in_background(self):
        """Hoi truoc day vong canh thoat ngay khi chua la coordinator nen khong phat hien duoc loi nao.

        O nay ca hai node deu start(): node 2 gui HEARTBEAT dinh ky, node 1 ACK va khong bau lai.
        """
        mesh = FakeMesh((1, 2))
        for node in mesh.nodes.values():
            node.bully.start()
            self.addCleanup(node.bully.stop)
        mesh.nodes[2].bully.trigger_election("MANUAL")
        time.sleep(0.3)

        coordinators = [nid for nid in (1, 2) if mesh.nodes[nid].bully.is_coordinator()]
        self.assertEqual([2], coordinators)
        self.assertTrue(mesh.nodes[1].bully._loop_thread.is_alive())
        self.assertEqual(2, mesh.nodes[1].bully.coordinator_id)
        # Node phai van gui duoc tin nhan (HEARTBEAT_ACK) sau 0.3s vong canh chay nen.
        self.assertIsNotNone(mesh.nodes[2].bully._last_heartbeat_ack.get(1))

    def test_stopped_node_does_not_take_roles_again(self):
        mesh = FakeMesh((1, 2))
        follower = mesh.nodes[1].bully
        follower.start()
        follower.stop()
        follower.handle_message({"type": "COORDINATOR", "from": 2}, 2, FakeConn(mesh, 1, 2))
        self.assertEqual([], self.events("FOLLOW_COORDINATOR"))
        self.assertEqual("IDLE", follower.state)
        # Node da roi mang thi khong duoc tu khoi dong bau cua lai.
        follower.trigger_election("MANUAL")
        self.assertEqual([], self.events("ELECTION_START"))
        self.assertTrue(self.events("IGNORE_AFTER_STOP"))

    # --------------------------------------------- LOI TRAO DOI NHAT QUAN (split-brain)

    def test_higher_node_restarted_mid_election_is_asked_again(self):
        """FLOWS muc 1.6: nut ID cao hon mo lai DUNG LUC dang bau thi van phai duoc hoi lai.

        Cuoc bau cua nut thap hon luu ket qua gui that bai tam thoi, nen no phai thu
        lai cho den het ELECTION_ANSWER_TIMEOUT; neu khong nut mo muon bi bo qua va
        nut thap hon tu phong minh thanh coordinator.
        """
        mesh = FakeMesh((1, 2))
        mesh.nodes[2].online = False
        bully1 = mesh.nodes[1].bully
        finished = threading.Event()

        def elect():
            bully1._start_election("WATCHDOG")
            finished.set()

        threading.Thread(target=elect, daemon=True).start()
        time.sleep(0.05)
        mesh.nodes[2].online = True  # Mo lai ngay trong cua so cho ANSWER cua nut 1.

        self.assertTrue(finished.wait(3), "cuoc bau cua nut 1 khong bao gio ket thuc")
        self.assertTrue(self.settle(mesh), "co cuoc bau khong bao gio ket thuc")
        self.assertTrue(self.events("ELECTION_SEND_FAIL"))
        self.assertTrue(mesh.nodes[2].bully.is_coordinator(), "nut 2 phai thang")
        self.assertFalse(bully1.is_coordinator(), "khong duoc ton tai hai coordinator")
        self.assertEqual(2, bully1.coordinator_id)

    def test_heartbeat_from_higher_coordinator_resolves_double_coordinator(self):
        """Hai coordinator cung ton tai: HEARTBEAT cua node ID cao hon du de node thap nhuong.

        Truoc day node dang COORDINATOR bo qua HEARTBEAT cua node khac, nen sau khi
        coordinator cu mo lai hai ben khong con cach nao phat hien nhau.
        """
        mesh = FakeMesh((1, 2))
        lower = mesh.nodes[1].bully
        upper = mesh.nodes[2].bully
        lower.state = "COORDINATOR"
        lower.coordinator_id = 1
        upper.state = "COORDINATOR"
        upper.coordinator_id = 2

        upper._send_heartbeats()

        self.assertTrue(upper.is_coordinator())
        self.assertFalse(lower.is_coordinator())
        self.assertEqual(2, lower.coordinator_id)
        self.assertEqual(
            [(1, "Điều phối viên hiện tại: nút 2")],
            [(nid, detail) for nid, _, detail in self.events("STEP_DOWN")],
        )

    def test_heartbeat_from_other_node_does_not_hide_dead_coordinator(self):
        """HEARTBEAT cua node khong phai coordinator khong duoc xoa thoi gian im lang."""
        mesh = FakeMesh((0, 1, 2))
        self.converge(mesh)
        follower = mesh.nodes[0].bully
        mesh.nodes[2].online = False
        follower._last_coordinator_seen = time.monotonic() - 5
        stale_seen = follower._last_coordinator_seen
        before = len(self.events("COORDINATOR_FAIL"))

        follower.handle_message({"type": "HEARTBEAT", "from": 1}, 1, FakeConn(mesh, 0, 1))
        self.assertEqual(stale_seen, follower._last_coordinator_seen)

        follower._watch_coordinator()
        self.assertEqual(before + 1, len(self.events("COORDINATOR_FAIL")))
        self.settle(mesh)

    def test_stop_clears_role_and_coordinator_claim(self):
        """Node dung vong canh thi khong con giu vai tro nao trong giao dien."""
        mesh = FakeMesh((1, 2))
        coordinator = mesh.nodes[2].bully
        coordinator.state = "COORDINATOR"
        coordinator.coordinator_id = 2

        coordinator.stop()

        self.assertEqual("IDLE", coordinator.state)
        self.assertIsNone(coordinator.coordinator_id)
        self.assertFalse(coordinator.is_coordinator())

    def test_stopped_node_does_not_answer_election(self):
        """Node da stop khong duoc tra ANSWER, neu khong node khac nhuong quyen voi ma."""
        mesh = FakeMesh((1, 2))
        upper = mesh.nodes[2].bully
        upper.state = "COORDINATOR"
        upper.coordinator_id = 2
        upper.stop()
        lower = mesh.nodes[1].bully
        lower.state = "ELECTING"

        upper.handle_message({"type": "ELECTION", "from": 1}, 1, FakeConn(mesh, 2, 1))

        self.assertEqual({}, lower._election_answers)
        self.assertTrue(self.events("IGNORE_AFTER_STOP"))


if __name__ == "__main__":
    unittest.main()
