# core/network/logger.py
"""Ghi log sự kiện ra màn hình và file logs/node_<id>.log."""

import sys
import time
from pathlib import Path

LOG_DIR = "logs"

# Dùng UTF-8 trên Windows để log tiếng Việt không làm dừng luồng mạng.
if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

EVENT_LABELS = {
    "NODE_START": "Khởi động nút",
    "NODE_READY": "Nút sẵn sàng",
    "NODE_START_FAILED": "Khởi động nút thất bại",
    "SERVER_STARTED": "Đã mở cổng lắng nghe",
    "SERVER_FAILED": "Không mở được cổng lắng nghe",
    "CLIENT_CONNECTED": "Đã kết nối",
    "CONNECT_FAILED": "Kết nối thất bại",
    "HANDLER_ERROR": "Lỗi xử lý gói tin",
    "ELECTION_START": "Bắt đầu bầu chọn",
    "ELECTION_SEND_FAIL": "Không gửi được yêu cầu bầu chọn",
    "ELECTION_YIELD": "Nhường cho nút có ID cao hơn",
    "BECOME_COORDINATOR": "Trở thành điều phối viên",
    "PEERS_ALIVE": "Các nút đang phản hồi",
    "COORDINATOR_FAIL": "Điều phối viên không phản hồi",
    "NO_COORDINATOR": "Chưa có điều phối viên",
    "IGNORE_AFTER_STOP": "Bỏ qua thông báo sau khi dừng",
    "STEP_DOWN": "Nhường vai trò điều phối viên",
    "FOLLOW_COORDINATOR": "Đã nhận điều phối viên",
    "GRANTED": "Đã cấp quyền",
    "QUEUED": "Đang xếp hàng chờ quyền",
    "ACCESS_RESET": "Đã xoá trạng thái khoá",
    "DEPOSIT_INVALID": "Số tiền nạp không hợp lệ",
    "DEPOSIT_OK": "Nạp tiền thành công",
    "WITHDRAW_INVALID": "Số tiền rút không hợp lệ",
    "WITHDRAW_REJECT": "Từ chối rút vì không đủ số dư",
    "WITHDRAW_OK": "Rút tiền thành công",
    "STOP_ERROR": "Lỗi khi dừng nút",
    "PERIODIC_ERROR": "Lỗi cập nhật trạng thái",
    "UI": "Thông báo",
}


def log_event(node_id: int, event: str, detail: str = "") -> None:
    """Ghi một sự kiện ra màn hình và file logs/node_<id>.log."""
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    event_text = EVENT_LABELS.get(event, event)
    line = f"[{timestamp}] Nút {node_id} | {event_text} | {detail}"
    print(line, flush=True)

    log_dir = Path(LOG_DIR)
    log_dir.mkdir(parents=True, exist_ok=True)
    with (log_dir / f"node_{node_id}.log").open("a", encoding="utf-8") as log_file:
        log_file.write(line + "\n")
