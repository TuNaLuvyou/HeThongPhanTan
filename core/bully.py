# core/bully.py - Thành viên 2 (macOS ARM)
"""Giải thuật Bully để bầu coordinator cho mạng 6 node.

Ý tưởng: node có ID lớn nhất còn sống sẽ là coordinator.

Mỗi node nằm ở một trong ba trạng thái:
    IDLE        - node bình thường, đang theo một coordinator.
    ELECTING    - đang chạy bầu chọn, chờ ANSWER từ các node ID lớn hơn.
    COORDINATOR - node này đang giữ vai trò coordinator.

Các gói tin Bully dùng trong file này:
    ELECTION      : node bắt đầu bầu cử gửi cho các node ID lớn hơn.
    ANSWER        : node ID lớn hơn trả lời "tao còn sống".
    COORDINATOR   : node thắng cử thông báo cho toàn mạng.
    HEARTBEAT     : coordinator gửi định kỳ để chứng minh còn sống.
    HEARTBEAT_ACK : node phụ trả lời heartbeat.

Tài liệu tham chiếu: docs/TECHS.md (mục 2, 6, 8), docs/FLOWS.md (mục 1, 2, 3).
"""

import threading
import time
from typing import Optional

from core.network import (
    ClientConnection,
    NetworkServer,
    log_event,
)

# Tên các loại gói tin Bully.
ELECTION = "ELECTION"
ANSWER = "ANSWER"
COORDINATOR = "COORDINATOR"
HEARTBEAT = "HEARTBEAT"
HEARTBEAT_ACK = "HEARTBEAT_ACK"

# ---------------------------------------------------------------------------
# Tham số thời gian (đơn vị: giây) - thuộc mục 9b trong docs/TECHS.md.
# ---------------------------------------------------------------------------

# Chờ tối đa bao lâu để nhận ANSWER từ các node ID lớn hơn.
ELECTION_ANSWER_TIMEOUT = 5.0

# Khoảng cách gửi lại ELECTION cho một node ID lớn hơn đã gửi thất bại trong lúc
# đang bầu. Nhờ này node tắt rồi mở lại giữa cuộc bầu vẫn được hỏi, không bị coi
# là đã chết mãi mãi.
ELECTION_RETRY_INTERVAL = 1.0

# Chu kỳ coordinator gửi HEARTBEAT và chu kỳ vòng canh kiểm tra.
HEARTBEAT_INTERVAL = 2.0

# Peer không trả HEARTBEAT_ACK quá lâu thì coi là offline (chỉ để ghi log).
HEARTBEAT_TIMEOUT = 3.0

# Coordinator im lặng quá lâu thì node phụ bầu lại (FLOWS mục 2a).
COORDINATOR_SILENCE_TIMEOUT = 6.0


class Bully:
    """Giải thuật Bully cho một node.

    Các hàm module khác được dùng:
        start()             - bật vòng canh và bầu coordinator lần đầu.
        stop()              - tắt vòng canh, không nhận vai trò nữa.
        is_coordinator()    - node này có đang là coordinator không.
        trigger_election()  - chủ động bầu lại khi phát hiện coordinator lỗi.
        handle_message()    - xử lý một gói tin Bully nhận từ mạng.
        coordinator_id      - ID coordinator hiện tại (None nếu chưa biết).
        state               - trạng thái hiện tại của node.
    """

    def __init__(self, server: NetworkServer, node_id: int):
        self.server = server
        self.node_id = node_id

        self.coordinator_id: Optional[int] = None
        self.state = "IDLE"  # IDLE | ELECTING | COORDINATOR

        # Các node ID lớn hơn đã trả ANSWER trong cuộc bầu cử đang chạy.
        self._election_answers: dict = {}

        # Thời điểm nhận HEARTBEAT_ACK gần nhất của từng peer.
        self._last_heartbeat_ack: dict = {}

        # Chuỗi peer còn sống lần trước, dùng để tránh ghi log lặp lại.
        self._liveness_logged = ""

        # Bảo vệ các biến trạng thái được nhiều thread cùng đọc/ghi.
        self._election_lock = threading.Lock()

        self._loop_thread: Optional[threading.Thread] = None
        self._running = False
        self._stopped = False

        # Lần gần nhất thấy dấu hiệu coordinator còn sống
        # (nhận HEARTBEAT hoặc COORDINATOR).
        self._last_coordinator_seen = time.monotonic()

    # ------------------------------------------------------------------
    # API cho các module khác
    # ------------------------------------------------------------------

    def start(self) -> bool:
        """Bật vòng canh nền và bắt đầu bầu coordinator lần đầu."""
        with self._election_lock:
            if self._stopped:
                return False
            if self._running:
                return True
            self._running = True
            # Thời gian kết nối peer không được tính là coordinator im lặng.
            self._last_coordinator_seen = time.monotonic()
            self._loop_thread = threading.Thread(target=self._main_loop, daemon=True)
            self._loop_thread.start()

        self._start_election("STARTUP")
        return True

    def stop(self) -> None:
        """Tắt vòng canh và đánh dấu node đã chủ động rời mạng."""
        with self._election_lock:
            self._running = False
            self._stopped = True
            # Đã rời mạng thì không giữ vai trò nào nữa, nếu không giao diện
            # vẫn báo "Điều phối viên" và node vẫn được tính là đang điều phối.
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

    # ------------------------------------------------------------------
    # Bầu chọn
    # ------------------------------------------------------------------

    def _peer_ids(self) -> list:
        """Chỉ bầu chọn giữa các thành viên đã được phát hiện."""
        return self.server.peer_ids()

    def on_peer_joined(self, peer_id: int) -> None:
        """So ID khi gặp thành viên, giữ vai trò cho tới khi có công bố mới."""
        if self._stopped or peer_id == self.node_id:
            return
        if self.is_coordinator():
            message_type = COORDINATOR if peer_id < self.node_id else ELECTION
            self.server.send(peer_id, {"type": message_type, "from": self.node_id})
        elif self.coordinator_id is None:
            # Không chặn luồng nhận ANSWER/COORDINATOR trên cùng socket.
            threading.Thread(target=self._start_election, args=("PEER_JOINED",), daemon=True).start()
        elif peer_id > self.coordinator_id:
            self.server.send(peer_id, {"type": ELECTION, "from": self.node_id})

    def _start_election(self, reason: str = "") -> None:
        """Chạy một cuộc bầu cử theo giải thuật Bully.

        Quy tắc (FLOWS mục 1.5, 1.6 và 2.3):
        - Gửi ELECTION cho mọi node có ID lớn hơn đã phát hiện.
        - Trong lúc chờ, node ID lớn hơn mới xuất hiện cũng được gửi ELECTION.
        - Nếu có node trả ANSWER: dừng lại, chờ node đó công bố COORDINATOR.
        - Nếu không ai trả lời trong ELECTION_ANSWER_TIMEOUT: tự làm coordinator.
        """
        if self._stopped:
            # Người dùng đã đóng cửa sổ: node coi như đã rời mạng.
            log_event(self.node_id, "IGNORE_AFTER_STOP", "Bỏ qua yêu cầu bầu chọn vì nút đã dừng")
            return

        with self._election_lock:
            if self.state in ("ELECTING", "COORDINATOR"):
                # Đang có cuộc bầu cử khác chạy, hoặc mình đã là coordinator.
                return
            self.state = "ELECTING"
            self.coordinator_id = None
            self._election_answers = {}

        self._last_coordinator_seen = time.monotonic()
        reason_text = {
            "STARTUP": "khởi động nút",
            "PEER_JOINED": "phát hiện thành viên mới",
            "WATCHDOG": "không nhận được phản hồi từ điều phối viên",
            "REQUEST_NO_REPLY": "yêu cầu xin quyền không được phản hồi",
            "REQUEST_SEND_FAIL": "không gửi được yêu cầu xin quyền",
            "MANUAL": "yêu cầu thủ công",
        }.get(reason, reason)
        if reason.startswith("ELECTION_FROM_"):
            reason_text = f"nhận yêu cầu bầu chọn từ nút {reason.removeprefix('ELECTION_FROM_')}"
        log_event(self.node_id, "ELECTION_START", f"Nút {self.node_id}; lý do: {reason_text}")

        # Danh sách ID cao hơn được quét lại mỗi vòng thay vì chốt một lần:
        # nút ID cao hơn có thể vừa mở lại sau khi cuộc bầu chọn bắt đầu, và nếu
        # bỏ qua thì hai node cùng tự nhận điều phối viên (FLOWS mục 1.6).
        elected_at = time.monotonic()
        contacted_higher: set = set()
        last_attempt_at: dict = {}
        last_contact_at = elected_at
        answered_peer_ids = []

        while True:
            with self._election_lock:
                if self._stopped or self.state != "ELECTING":
                    # Một node khác đã công bố COORDINATOR trong lúc mình chờ.
                    return

                answered_peer_ids = []
                for peer_id, answered in self._election_answers.items():
                    if answered:
                        answered_peer_ids.append(peer_id)
                answered_peer_ids.sort()

                if answered_peer_ids:
                    self.state = "IDLE"
                    self._last_coordinator_seen = time.monotonic()

            if answered_peer_ids:
                log_event(self.node_id, "ELECTION_YIELD", f"Các nút ID cao hơn đang hoạt động: {answered_peer_ids}")
                return

            now = time.monotonic()
            higher_peer_ids = [p for p in self._peer_ids() if p > self.node_id]
            for peer_id in higher_peer_ids:
                if peer_id in contacted_higher:
                    continue
                if now - last_attempt_at.get(peer_id, 0.0) < ELECTION_RETRY_INTERVAL:
                    continue
                last_attempt_at[peer_id] = now
                payload = {"type": ELECTION, "from": self.node_id}
                if not self.server.send(peer_id, payload):
                    # Gửi không tới: để nguyên chưa liên hệ, nút đó mở lại sẽ được
                    # hỏi lại ở các vòng sau thay vì bị loại vĩnh viễn khỏi cuộc bầu.
                    log_event(self.node_id, "ELECTION_SEND_FAIL", f"Nút nhận: {peer_id}")
                    continue
                contacted_higher.add(peer_id)
                last_contact_at = time.monotonic()

            if contacted_higher or higher_peer_ids:
                # Đã hỏi (hoặc đã thử hỏi) node ID cao hơn: chờ trọn một chu kỳ trả lời.
                deadline = max(last_contact_at, elected_at) + ELECTION_ANSWER_TIMEOUT
            else:
                # Không phát hiện node ID cao hơn nào: nhận vai trò ngay (mục 1.3).
                deadline = now

            if time.monotonic() >= deadline:
                break

            time.sleep(0.05)

        with self._election_lock:
            if self._stopped or self.state != "ELECTING":
                return
            self.coordinator_id = self.node_id
            self.state = "COORDINATOR"
            self._last_coordinator_seen = time.monotonic()
            self._last_heartbeat_ack = {}

        log_event(self.node_id, "BECOME_COORDINATOR", f"Điều phối viên mới: nút {self.node_id}")
        self._broadcast_coordinator()

    def _broadcast_coordinator(self) -> None:
        """Thông báo cho tất cả các node biết mình là coordinator."""
        for peer_id in self._peer_ids():
            payload = {"type": COORDINATOR, "from": self.node_id}
            self.server.send(peer_id, payload)

    # ------------------------------------------------------------------
    # Vòng canh nền
    # ------------------------------------------------------------------

    def _main_loop(self) -> None:
        """Vòng lặp chạy suốt thời gian node hoạt động.

        - Nếu là coordinator: gửi HEARTBEAT định kỳ.
        - Nếu là node phụ: theo dõi xem coordinator còn sống không.
        - Nếu đang bầu cử: không làm gì, để cuộc bầu cử tự chạy.
        """
        while self._running:
            if self.state == "COORDINATOR":
                self._send_heartbeats()
            elif self.state != "ELECTING":
                self._watch_coordinator()

            time.sleep(HEARTBEAT_INTERVAL)

    def _send_heartbeats(self) -> None:
        """Coordinator gửi HEARTBEAT cho từng peer để chứng minh còn sống."""
        for peer_id in self._peer_ids():
            # Peer không trả lời chỉ có nghĩa node đó offline, không phải lỗi
            # của coordinator, nên không được bầu lại từ đây.
            payload = {"type": HEARTBEAT, "from": self.node_id}
            self.server.send(peer_id, payload)

        self._log_liveness()

    def _log_liveness(self) -> None:
        """Ghi log danh sách peer còn phản hồi heartbeat.

        Chỉ ghi khi danh sách thay đổi, tránh spam log mỗi 2 giây.
        """
        now = time.monotonic()
        alive_peer_ids = []

        for peer_id in self._peer_ids():
            last_ack = self._last_heartbeat_ack.get(peer_id, 0.0)
            if now - last_ack <= HEARTBEAT_TIMEOUT:
                alive_peer_ids.append(peer_id)

        alive_peer_ids.sort()
        snapshot = ",".join(str(peer_id) for peer_id in alive_peer_ids)

        if snapshot == self._liveness_logged:
            return

        self._liveness_logged = snapshot
        log_event(
            self.node_id,
            "PEERS_ALIVE",
            f"Điều phối viên: {self.node_id}; các nút phản hồi: [{snapshot}]",
        )

    def _watch_coordinator(self) -> None:
        """Phát hiện coordinator chết vì im lặng quá lâu (FLOWS mục 2a)."""
        if self.state == "COORDINATOR":
            return

        silence_duration = time.monotonic() - self._last_coordinator_seen
        if silence_duration <= COORDINATOR_SILENCE_TIMEOUT:
            return

        if self.coordinator_id is not None:
            log_event(
                self.node_id,
                "COORDINATOR_FAIL",
                f"Không nhận phản hồi từ điều phối viên {self.coordinator_id}",
            )
        else:
            log_event(
                self.node_id,
                "NO_COORDINATOR",
                "Đã nhường bầu chọn nhưng chưa nhận thông báo điều phối viên",
            )

        self._start_election("WATCHDOG")

    # ------------------------------------------------------------------
    # Xử lý gói tin nhận từ mạng
    # ------------------------------------------------------------------

    def handle_message(
        self,
        node_id: int,
        message: dict,
        peer_id: Optional[int],
        conn: ClientConnection,
    ) -> None:
        """Nhận một gói tin từ NetworkServer và chuyển tới hàm xử lý phù hợp."""
        message_type = message.get("type")

        sender_id = peer_id
        if sender_id is None:
            sender_id = message.get("from")
        if sender_id is not None:
            sender_id = int(sender_id)

        if self._stopped:
            # Node đã đóng cửa sổ mà kết nối còn hở (peer chưa nhận ra là đã tắt)
            # thì không trả lời bất kỳ gói tin Bully nào. Trả ANSWER/COORDINATOR
            # lúc này làm các node đang sống nhường quyền cho một nút đã rời mạng.
            log_event(
                self.node_id, "IGNORE_AFTER_STOP",
                f"Bỏ qua gói tin {message_type} từ nút {sender_id}",
            )
            return

        if message_type == ELECTION:
            self._on_election(sender_id, conn)
        elif message_type == ANSWER:
            self._on_answer(sender_id)
        elif message_type == COORDINATOR:
            self._on_coordinator_announce(sender_id)
        elif message_type == HEARTBEAT:
            self._on_heartbeat(sender_id, conn)
        elif message_type == HEARTBEAT_ACK:
            self._on_heartbeat_ack(sender_id)

    def _on_election(self, sender_id: Optional[int], conn: ClientConnection) -> None:
        """Xử lý ELECTION theo luật Bully: chỉ node ID lớn hơn mới trả ANSWER.

        Ba trường hợp:
        - Node gửi có ID nhỏ hơn mình: trả ANSWER, rồi tự bầu cử tiếp nếu
          chưa có coordinator đang phản hồi; nếu có thì nhờ xác nhận lại.
          Nếu mình đang là coordinator thì gửi thêm COORDINATOR để node kia
          theo lại ngay, tránh hai coordinator cùng tồn tại.
        - Node gửi có ID lớn hơn mình: không cần trả lời.
        - Không xác định được node gửi: bỏ qua.
        """
        if sender_id is None or sender_id >= self.node_id:
            return

        conn.send({"type": ANSWER, "from": self.node_id, "to": sender_id})

        if self.state == "COORDINATOR":
            conn.send({"type": COORDINATOR, "from": self.node_id})
            return

        if (self.coordinator_id is not None
                and time.monotonic() - self._last_coordinator_seen <= COORDINATOR_SILENCE_TIMEOUT):
            # Thành viên mới ID thấp hơn đang hỏi: coordinator còn sống thì
            # nhờ xác nhận lại, không xoá coordinator và đơn xin khoá đang chờ.
            self.server.send(self.coordinator_id, {"type": ELECTION, "from": self.node_id})
            return

        # Cuộc bầu chọn tiếp theo chờ ANSWER tới ELECTION_ANSWER_TIMEOUT, nên chạy
        # ở luồng riêng: gọi trực tiếp sẽ chặn luôn luồng đang đọc socket này và
        # làm nghẽn các gói tin kế tiếp từ cùng một thành viên.
        threading.Thread(
            target=self._start_election,
            args=(f"ELECTION_FROM_{sender_id}",),
            daemon=True,
        ).start()

    def _on_answer(self, sender_id: Optional[int]) -> None:
        """Ghi nhận một node ID lớn hơn còn sống trong cuộc bầu cử hiện tại."""
        if sender_id is None or sender_id <= self.node_id:
            return

        with self._election_lock:
            if self.state == "ELECTING":
                self._election_answers[sender_id] = True

    def _on_coordinator_announce(self, sender_id: Optional[int]) -> None:
        """Nhận thông báo COORDINATOR từ node thắng cử.

        Chỉ chấp nhận node có ID lớn hơn mình (ID lớn hơn thắng).
        """
        if sender_id is None or sender_id <= self.node_id:
            return

        was_coordinator = self.state == "COORDINATOR"

        with self._election_lock:
            # Công bố từ vòng gia nhập trước có thể tới trễ trên socket khác.
            # Đã theo ID cao hơn thì không quay lại coordinator thấp hơn.
            if self.coordinator_id is not None and sender_id < self.coordinator_id:
                return
            self.coordinator_id = sender_id
            self.state = "IDLE"
            self._last_coordinator_seen = time.monotonic()

        if was_coordinator:
            event = "STEP_DOWN"
        else:
            event = "FOLLOW_COORDINATOR"
        log_event(self.node_id, event, f"Điều phối viên hiện tại: nút {sender_id}")

    def _on_heartbeat(self, sender_id: Optional[int], conn: ClientConnection) -> None:
        """Node phụ trả HEARTBEAT_ACK và ghi nhận coordinator còn sống.

        HEARTBEAT chỉ do node đang tự nhận là coordinator gửi, nên nó cũng là
        bằng chứng "node ID cao hơn đang điều phối". Dùng nó để nhường/theo khi
        công bố COORDINATOR một lần đã bị gửi lúc chưa phát hiện thành viên nào,
        và không lấy nhịp tim của node khác để gỡ nhầm cho coordinator đang theo.
        """
        if sender_id is None or sender_id <= self.node_id:
            return

        if sender_id != self.coordinator_id:
            if self.state == "COORDINATOR" or self.coordinator_id is None:
                self._on_coordinator_announce(sender_id)
            return

        self._last_coordinator_seen = time.monotonic()
        conn.send({"type": HEARTBEAT_ACK, "from": self.node_id, "to": sender_id})

    def _on_heartbeat_ack(self, sender_id: Optional[int]) -> None:
        """Coordinator ghi nhận một peer còn phản hồi heartbeat."""
        if sender_id is None or self.state != "COORDINATOR":
            return

        self._last_heartbeat_ack[sender_id] = time.monotonic()
