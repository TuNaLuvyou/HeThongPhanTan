# core/bully/election.py
"""Giải thuật Bully (kèm Quorum & Election Epoch) để bầu coordinator."""

import threading
import time
from typing import Optional

from core.bully.heartbeat import (
    COORDINATOR_SILENCE_TIMEOUT,
    HEARTBEAT,
    HEARTBEAT_ACK,
    HEARTBEAT_INTERVAL,
    HEARTBEAT_TIMEOUT,
    HeartbeatMixin,
)
from core.network import ClientConnection, NetworkServer, log_event

# --- Hằng số gói tin & tham số bầu chọn ---

ELECTION = "ELECTION"
ANSWER = "ANSWER"
COORDINATOR = "COORDINATOR"

ELECTION_ANSWER_TIMEOUT = 5.0
ELECTION_RETRY_INTERVAL = 1.0

_ELECTION_REASONS = {
    "PEER_JOINED": "phát hiện thành viên mới",
    "WATCHDOG": "không nhận được phản hồi từ điều phối viên",
    "REQUEST_NO_REPLY": "yêu cầu xin quyền không được phản hồi",
    "REQUEST_SEND_FAIL": "không gửi được yêu cầu xin quyền",
    "MANUAL": "yêu cầu thủ công",
}


class Bully(HeartbeatMixin):
    """Giải thuật Bully cho một node với bảo vệ Split-Brain (Quorum & Epoch)."""

    def __init__(
        self,
        server: NetworkServer,
        node_id: int,
        cluster_size: Optional[int] = None,
    ):
        self.server = server
        self.node_id = node_id
        self.cluster_size = cluster_size

        self.coordinator_id: Optional[int] = None
        self.state = "IDLE"  # IDLE | ELECTING | COORDINATOR
        self.epoch: int = 0

        self._election_answers: dict = {}
        self._election_contacted: set = set()
        self._last_heartbeat_ack: dict = {}
        self._heartbeat_rounds: int = 0
        self._quorum_miss_count: int = 0
        self._liveness_logged = ""

        self._election_lock = threading.Lock()
        self._loop_thread: Optional[threading.Thread] = None
        self._running = False
        self._stopped = False
        self._last_coordinator_seen = time.monotonic()

    # --- Vòng đời & API công khai ---

    def start(self) -> bool:
        """Bật vòng canh nền; bầu chọn chạy khi phát hiện peer hoặc hết thời gian chờ."""
        with self._election_lock:
            if self._stopped:
                return False
            if self._running:
                return True
            self._running = True
            self._last_coordinator_seen = time.monotonic()
            self._loop_thread = threading.Thread(target=self._main_loop, daemon=True)
            self._loop_thread.start()
        return True

    def stop(self) -> None:
        """Tắt vòng canh và đánh dấu node đã rời mạng."""
        with self._election_lock:
            self._running = False
            self._stopped = True
            self.state = "IDLE"
            self.coordinator_id = None
            self._election_answers = {}

        if self._loop_thread is not None:
            self._loop_thread.join(timeout=HEARTBEAT_INTERVAL)

    def is_coordinator(self) -> bool:
        """Trả về True nếu node này đang là coordinator."""
        return self.state == "COORDINATOR"

    def trigger_election(self, reason: str = "MANUAL") -> None:
        """Bầu lại khi module khác phát hiện coordinator không phản hồi."""
        self._start_election(reason)

    def on_peer_joined(self, peer_id: int) -> None:
        """So ID khi gặp thành viên mới, giữ vai trò cho tới khi có công bố mới."""
        if self._stopped or peer_id == self.node_id:
            return
        if self.is_coordinator():
            msg_type = COORDINATOR if peer_id < self.node_id else ELECTION
            self.server.send(peer_id, {"type": msg_type, "from": self.node_id, "epoch": self.epoch})
        elif self.coordinator_id is None:
            threading.Thread(target=self._start_election, args=("PEER_JOINED",), daemon=True).start()
        elif peer_id > self.coordinator_id:
            self.server.send(peer_id, {"type": ELECTION, "from": self.node_id, "epoch": self.epoch})

    # --- Quorum & Epoch ---

    def quorum_size(self) -> int:
        """Số node tối thiểu (tính cả bản thân) để được phép làm coordinator."""
        if self.cluster_size is None or self.cluster_size <= 0:
            return 1
        return self.cluster_size // 2 + 1

    def has_quorum(self) -> bool:
        """Trả về True nếu cụm đạt đủ quorum (hoặc không cấu hình cluster_size)."""
        if self.cluster_size is None or self.cluster_size <= 0:
            return True
        return self._alive_count() >= self.quorum_size()

    def _alive_count(self) -> int:
        """Đếm số node còn sống/kết nối được (tính cả bản thân)."""
        now = time.monotonic()
        alive_peers = {
            peer_id
            for peer_id, last_ack in list(self._last_heartbeat_ack.items())
            if peer_id != self.node_id and now - last_ack <= HEARTBEAT_TIMEOUT
        }

        if self.state != "COORDINATOR" or self._heartbeat_rounds == 0:
            alive_peers.update(p for p in self._election_contacted if p != self.node_id)
            if hasattr(self.server, "is_connected"):
                alive_peers.update(
                    p for p in self._peer_ids()
                    if p != self.node_id and self.server.is_connected(p)
                )

        return 1 + len(alive_peers)

    def _adopt_epoch(self, epoch: Optional[int]) -> None:
        """Cập nhật epoch nếu nhận được epoch cao hơn từ mạng."""
        if epoch is not None and epoch > self.epoch:
            with self._election_lock:
                if epoch > self.epoch:
                    self.epoch = epoch

    # --- Bầu chọn Bully ---

    def _peer_ids(self) -> list:
        """Danh sách peer đã phát hiện từ NetworkServer."""
        return self.server.peer_ids()

    @staticmethod
    def _format_election_reason(reason: str) -> str:
        if reason.startswith("ELECTION_FROM_"):
            return f"nhận yêu cầu bầu chọn từ nút {reason.removeprefix('ELECTION_FROM_')}"
        return _ELECTION_REASONS.get(reason, reason)

    def _start_election(self, reason: str = "") -> None:
        """Chạy một cuộc bầu cử theo giải thuật Bully kèm kiểm tra quorum."""
        if self._stopped:
            log_event(self.node_id, "IGNORE_AFTER_STOP", "Bỏ qua yêu cầu bầu chọn vì nút đã dừng")
            return

        with self._election_lock:
            if self.state in ("ELECTING", "COORDINATOR"):
                return
            self.state = "ELECTING"
            self.coordinator_id = None
            self._election_answers = {}
            self._election_contacted = set()
            self.epoch += 1
            election_epoch = self.epoch

        self._last_coordinator_seen = time.monotonic()
        log_event(self.node_id, "ELECTION_START", f"Nút {self.node_id}; lý do: {self._format_election_reason(reason)}")

        if not self._wait_for_higher_answers(election_epoch):
            return
        if not self._probe_quorum_peers(election_epoch):
            return

        with self._election_lock:
            if self._stopped or self.state != "ELECTING":
                return
            self.coordinator_id = self.node_id
            self.state = "COORDINATOR"
            self._last_coordinator_seen = time.monotonic()
            self._last_heartbeat_ack = {}
            self._heartbeat_rounds = 0
            self._quorum_miss_count = 0

        log_event(self.node_id, "BECOME_COORDINATOR", f"Điều phối viên mới: nút {self.node_id}")
        self._broadcast_coordinator()

    def _wait_for_higher_answers(self, election_epoch: int) -> bool:
        """Gửi ELECTION tới các node ID cao hơn và chờ ANSWER. Trả về True nếu không ai thắng."""
        contacted_higher: set = set()
        last_attempt_at: dict = {}
        last_contact_at = time.monotonic()

        while True:
            with self._election_lock:
                if self._stopped or self.state != "ELECTING":
                    return False
                answered_ids = sorted(pid for pid, ok in self._election_answers.items() if ok)
                if answered_ids:
                    self.state = "IDLE"
                    self._last_coordinator_seen = time.monotonic()

            if answered_ids:
                log_event(self.node_id, "ELECTION_YIELD", f"Các nút ID cao hơn đang hoạt động: {answered_ids}")
                return False

            now = time.monotonic()
            higher_ids = [p for p in self._peer_ids() if p > self.node_id]
            for peer_id in higher_ids:
                if peer_id in contacted_higher or now - last_attempt_at.get(peer_id, 0.0) < ELECTION_RETRY_INTERVAL:
                    continue
                last_attempt_at[peer_id] = now
                if not self.server.send(peer_id, {"type": ELECTION, "from": self.node_id, "epoch": election_epoch}):
                    log_event(self.node_id, "ELECTION_SEND_FAIL", f"Nút nhận: {peer_id}")
                    continue
                contacted_higher.add(peer_id)
                self._election_contacted.add(peer_id)
                last_contact_at = time.monotonic()

            if not (contacted_higher or higher_ids):
                return True
            if time.monotonic() >= last_contact_at + ELECTION_ANSWER_TIMEOUT:
                return True
            time.sleep(0.05)

    def _probe_quorum_peers(self, election_epoch: int) -> bool:
        """Kiểm tra đủ quorum trước khi nhận vai trò coordinator."""
        if self.cluster_size is None or self.cluster_size <= 0:
            return True

        for peer_id in self._peer_ids():
            if peer_id in self._election_contacted:
                continue
            if hasattr(self.server, "is_connected") and self.server.is_connected(peer_id):
                self._election_contacted.add(peer_id)
            elif self.server.send(peer_id, {"type": ELECTION, "from": self.node_id, "epoch": election_epoch}):
                self._election_contacted.add(peer_id)

        if self.has_quorum():
            return True

        with self._election_lock:
            if not self._stopped and self.state == "ELECTING":
                self.state = "IDLE"
                self.coordinator_id = None
                self._last_coordinator_seen = time.monotonic()
        log_event(
            self.node_id,
            "QUORUM_NOT_MET",
            f"Không đủ quorum ({self._alive_count()}/{self.quorum_size()}) để làm điều phối viên",
        )
        return False

    def _broadcast_coordinator(self) -> None:
        """Thông báo cho toàn mạng biết mình là coordinator."""
        payload = {"type": COORDINATOR, "from": self.node_id, "epoch": self.epoch}
        for peer_id in self._peer_ids():
            self.server.send(peer_id, payload)

    # --- Xử lý gói tin mạng ---

    def handle_message(
        self,
        message: dict,
        peer_id: Optional[int],
        conn: ClientConnection,
    ) -> None:
        """Phân phối gói tin Bully nhận từ NetworkServer."""
        message_type = message.get("type")
        raw_sender = peer_id if peer_id is not None else message.get("from")
        sender_id = int(raw_sender) if raw_sender is not None else None

        if self._stopped:
            log_event(self.node_id, "IGNORE_AFTER_STOP", f"Bỏ qua gói tin {message_type} từ nút {sender_id}")
            return

        raw_epoch = message.get("epoch")
        msg_epoch = int(raw_epoch) if raw_epoch is not None else None

        if message_type == ELECTION:
            self._on_election(sender_id, conn, msg_epoch)
        elif message_type == ANSWER:
            self._on_answer(sender_id)
        elif message_type == COORDINATOR:
            self._on_coordinator_announce(sender_id, msg_epoch)
        elif message_type == HEARTBEAT:
            self._on_heartbeat(sender_id, conn, msg_epoch)
        elif message_type == HEARTBEAT_ACK:
            self._on_heartbeat_ack(sender_id)

    def _on_election(
        self,
        sender_id: Optional[int],
        conn: ClientConnection,
        epoch: Optional[int] = None,
    ) -> None:
        """Xử lý ELECTION: chỉ node ID lớn hơn mới trả ANSWER."""
        if sender_id is None or sender_id >= self.node_id:
            return

        self._adopt_epoch(epoch)
        conn.send({"type": ANSWER, "from": self.node_id, "to": sender_id})

        if self.state == "COORDINATOR":
            conn.send({"type": COORDINATOR, "from": self.node_id, "epoch": self.epoch})
            return

        if (self.coordinator_id is not None
                and time.monotonic() - self._last_coordinator_seen <= COORDINATOR_SILENCE_TIMEOUT):
            self.server.send(self.coordinator_id, {"type": ELECTION, "from": self.node_id, "epoch": self.epoch})
            return

        threading.Thread(
            target=self._start_election,
            args=(f"ELECTION_FROM_{sender_id}",),
            daemon=True,
        ).start()

    def _on_answer(self, sender_id: Optional[int]) -> None:
        """Ghi nhận node ID lớn hơn còn sống trong cuộc bầu cử hiện tại."""
        if sender_id is None or sender_id <= self.node_id:
            return
        with self._election_lock:
            if self.state == "ELECTING":
                self._election_answers[sender_id] = True
                self._election_contacted.add(sender_id)

    def _on_coordinator_announce(
        self,
        sender_id: Optional[int],
        epoch: Optional[int] = None,
    ) -> None:
        """Nhận thông báo COORDINATOR từ node ID lớn hơn thắng cử."""
        if sender_id is None or sender_id <= self.node_id:
            return

        was_coordinator = self.state == "COORDINATOR"
        with self._election_lock:
            if self.coordinator_id is not None and sender_id < self.coordinator_id:
                return
            if epoch is not None and epoch > self.epoch:
                self.epoch = epoch
            self.coordinator_id = sender_id
            self.state = "IDLE"
            self._last_coordinator_seen = time.monotonic()

        event = "STEP_DOWN" if was_coordinator else "FOLLOW_COORDINATOR"
        log_event(self.node_id, event, f"Điều phối viên hiện tại: nút {sender_id}")
