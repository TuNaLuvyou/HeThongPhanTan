# core/bully/heartbeat.py
"""Heartbeat, liveness tracking, and quorum-loss watchdog for Bully."""

import time
from typing import Optional

from core.network import ClientConnection, log_event

HEARTBEAT = "HEARTBEAT"
HEARTBEAT_ACK = "HEARTBEAT_ACK"

HEARTBEAT_INTERVAL = 2.0
HEARTBEAT_TIMEOUT = 3.0
COORDINATOR_SILENCE_TIMEOUT = 6.0
QUORUM_LOSS_CHECKS = 2


class HeartbeatMixin:
    """Mixin cung cấp vòng canh heartbeat và phát hiện mất quorum/coordinator."""

    def _main_loop(self) -> None:
        """Vòng lặp nền: gửi HEARTBEAT nếu là coordinator, hoặc canh coordinator."""
        while self._running:
            if self.state == "COORDINATOR":
                self._send_heartbeats()
                self._check_coordinator_quorum()
            elif self.state != "ELECTING":
                self._watch_coordinator()
            time.sleep(HEARTBEAT_INTERVAL)

    def _send_heartbeats(self) -> None:
        """Coordinator gửi HEARTBEAT định kỳ cho các peer."""
        payload = {"type": HEARTBEAT, "from": self.node_id, "epoch": self.epoch}
        for peer_id in self._peer_ids():
            if not self.server.send(peer_id, payload):
                self._last_heartbeat_ack.pop(peer_id, None)

        self._heartbeat_rounds += 1
        self._log_liveness()

    def _check_coordinator_quorum(self) -> None:
        """Hạ vai trò nếu coordinator mất quorum qua nhiều vòng liên tiếp."""
        if self.cluster_size is None or self.cluster_size <= 0 or self.has_quorum():
            self._quorum_miss_count = 0
            return

        self._quorum_miss_count += 1
        if self._quorum_miss_count < QUORUM_LOSS_CHECKS:
            return

        with self._election_lock:
            if self._stopped or self.state != "COORDINATOR":
                return
            self.state = "IDLE"
            self.coordinator_id = None
            self._last_coordinator_seen = time.monotonic()
            self._quorum_miss_count = 0

        log_event(
            self.node_id,
            "QUORUM_LOST",
            f"Mất quorum ({self._alive_count()}/{self.quorum_size()}), tự động rời vai trò điều phối viên",
        )

    def _log_liveness(self) -> None:
        """Ghi log danh sách peer còn phản hồi heartbeat (chỉ ghi khi thay đổi)."""
        now = time.monotonic()
        alive_ids = sorted(
            peer_id for peer_id in self._peer_ids()
            if now - self._last_heartbeat_ack.get(peer_id, 0.0) <= HEARTBEAT_TIMEOUT
        )
        snapshot = ",".join(str(pid) for pid in alive_ids)
        if snapshot == self._liveness_logged:
            return

        self._liveness_logged = snapshot
        log_event(
            self.node_id,
            "PEERS_ALIVE",
            f"Điều phối viên: {self.node_id}; các nút phản hồi: [{snapshot}]",
        )

    def _watch_coordinator(self) -> None:
        """Phát hiện coordinator im lặng quá lâu và khởi động bầu lại."""
        if time.monotonic() - self._last_coordinator_seen <= COORDINATOR_SILENCE_TIMEOUT:
            return

        if self.coordinator_id is not None:
            log_event(self.node_id, "COORDINATOR_FAIL", f"Không nhận phản hồi từ điều phối viên {self.coordinator_id}")
        else:
            log_event(self.node_id, "NO_COORDINATOR", "Đã nhường bầu chọn nhưng chưa nhận thông báo điều phối viên")

        self._start_election("WATCHDOG")

    def _on_heartbeat(
        self,
        sender_id: Optional[int],
        conn: ClientConnection,
        epoch: Optional[int] = None,
    ) -> None:
        """Node phụ trả HEARTBEAT_ACK và ghi nhận coordinator còn sống."""
        if sender_id is None or sender_id <= self.node_id:
            return

        if sender_id != self.coordinator_id:
            if self.state == "COORDINATOR" or self.coordinator_id is None:
                self._on_coordinator_announce(sender_id, epoch)
            return

        self._adopt_epoch(epoch)
        self._last_coordinator_seen = time.monotonic()
        conn.send({"type": HEARTBEAT_ACK, "from": self.node_id, "to": sender_id})

    def _on_heartbeat_ack(self, sender_id: Optional[int]) -> None:
        """Coordinator ghi nhận peer còn phản hồi heartbeat."""
        if sender_id is None or self.state != "COORDINATOR":
            return
        self._last_heartbeat_ack[sender_id] = time.monotonic()
