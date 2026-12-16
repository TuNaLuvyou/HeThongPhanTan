# Hệ thống Quỹ chung Phân tán (Distributed Shared Fund)

Hệ thống Quỹ chung Phân tán áp dụng giải thuật Bully và cơ chế loại trừ tương hỗ tập trung viết bằng Python 3.

---

## Thành viên thực hiện

| STT | Vai trò | Hệ điều hành | Họ tên | File phụ trách | Nhiệm vụ |
|:---:|---|---|---|---|---|
| 1 | Trưởng nhóm | macOS ARM | Trần Hoàng Đạt (N23DCCN009) | main.py, tests/test_startup.py, docs/, repo Git | Quản lý repo Git, thiết kế gói tin JSON (ghi vào docs/TECHS.md); lập trình khung NodeRuntime (main.py), xử lý giao nhau Bully & Loại trừ tương hỗ khi đổi Coordinator. |
| 2 | Thành viên 2 | macOS ARM | Sang Xuân Hùng (N23DCCN159) | core/bully/election.py, tests/test_bully.py | Lập trình lõi giải thuật Bully (ELECTION, ANSWER, COORDINATOR, quản lý Epoch, timeout bầu chọn) và kiểm thử bầu cử. |
| 3 | Thành viên 3 | Linux 1 | Trần Trường Thuận (N23DCCN060) | core/bully/heartbeat.py, core/network/ (server.py, connection.py), tests/test_membership.py | Lập trình tầng mạng TCP & bắt tay JOIN/JOIN_ACK kích hoạt bầu chọn PEER_JOINED; cài đặt HEARTBEAT/HEARTBEAT_ACK và watchdog phát hiện Coordinator lỗi. |
| 4 | Thành viên 4 | Linux 2 | Đặng Văn Thế (N23DCCN058) | core/bank/lock_manager.py, db/schema.sql (lock_state), config.json, tests/test_concurrent_access.py, tests/test_resilience.py | Lập trình Loại trừ tương hỗ phía Coordinator (hàng đợi FIFO, Lock Lease 15s, thu hồi quá hạn, sync_from_db) và cấu hình mạng ZeroTier. |
| 5 | Thành viên 5 | Windows 1 | Phạm Văn Đoàn (N23DCCN010) | ui/app_window.py, đồng bộ số dư & miền găng UI (main.py), tests/test_balance_sync.py | Lập trình giao diện Tkinter, máy trạng thái miền găng phía Client (ẩn số dư, đếm ngược lease) và đồng bộ BALANCE_CHANGED. |
| 6 | Thành viên 6 | Windows 2 | Lê Huy Trường (N23DCCN064) | core/bank/service.py, db/schema.sql (fund, transactions), core/network/logger.py, tests/test_lock_flow.py, tests/test_transaction_delay.py, docs/TESTING.md | Cài đặt bảo vệ DB bằng Fencing Token (StaleFencingTokenError), gia hạn RENEW_LOCK/RELEASE, log sự kiện, kiểm thử 2 pha và tổng hợp báo cáo. |

## 1. Mô tả bài toán
Quỹ dùng chung phân tán giữa 6 máy trạm, áp dụng giải thuật Bully (bầu chọn coordinator) và loại trừ tương hỗ tập trung (coordinator cấp quyền truy cập số dư lưu trong DB).
Trỏ tới thư mục `docs/` để xem chi tiết.

## 2. Cài đặt
- **Yêu cầu môi trường**: Python 3.9+
- **Khởi tạo và kích hoạt môi trường ảo (venv)**:
  - Tạo môi trường ảo:
    ```bash
    python -m venv venv
    ```
  - Kích hoạt môi trường ảo:
    - **Windows (PowerShell)**:
      ```powershell
      .\venv\Scripts\Activate.ps1
      ```
    - **Windows (Command Prompt)**:
      ```cmd
      .\venv\Scripts\activate.bat
      ```
    - **macOS / Linux**:
      ```bash
      source venv/bin/activate
      ```
- **Cài đặt thư viện**:
  ```bash
  pip install -r requirements.txt
  ```
- **Hỗ trợ Tkinter**:
  - Linux: `sudo apt install python3-tk`
  - macOS (dùng Python của Homebrew): `brew install python-tk`
  - Windows: Mặc định Tkinter đã đi kèm với bộ cài Python chính thức.
- **Biến môi trường**:
  - Sao chép `.env.example` thành `.env`
  - Điền `DATABASE_URL` thực tế lấy từ trưởng nhóm.
  - Ứng dụng tự đọc `.env` ở gốc dự án; biến môi trường `DATABASE_URL` của hệ điều hành được ưu tiên nếu đã đặt.
  - Mỗi máy tự tạo `.env`; không đưa thông tin kết nối thật lên Git.
- **Chuẩn bị Supabase**: chạy nội dung `db/schema.sql` trong SQL Editor nếu chưa tạo bảng `fund`, `transactions` và `lock_state` (ứng dụng cũng tự kiểm tra/bổ sung schema khi kết nối). Tất cả các máy kết nối cùng một DB.

## 3. Cách chạy từng node
Chạy lệnh khởi động từng node với tham số ID tương ứng:
```bash
python main.py --id <node_id>
```
Trong đó `<node_id>` từ `0` đến `5`.
Không cần nhập port hay bấm mở server trên UI, hệ thống tự gán port theo ID từ `config.json`.

TCP tự kết nối các IP/port trong `config.json` ở nền ngay khi mở node. Vòng canh Bully chạy ngay (khởi đầu ở trạng thái chờ, không tự bầu ngay khi chưa phát hiện peer; bầu chọn chạy khi nối được peer hoặc sau 6 giây hết thời gian chờ), không chờ thử kết nối xong và không chờ đủ máy. Trên máy thứ hai chỉ cần chạy:

```bash
python main.py --id 2
```

Không cần tham số `--join`. Mỗi peer có một worker kết nối riêng; máy chưa mở hoặc vừa mất kết nối được thử lại sau 5 giây. Kết nối đang hoạt động được giữ lại, không gửi bắt tay lặp mỗi vòng. Khi nối TCP, các node tự trao ID và địa chỉ bằng `JOIN`/`JOIN_ACK`; đây là thông điệp nội bộ.

Khi dùng chung DB, cần chờ các node kết nối và thống nhất điều phối viên trước khi giao dịch. Nếu cấu hình chỉ có địa chỉ của chính mình hoặc các peer không truy cập được, node chưa thể biết các máy khác.

### Thử qua ZeroTier

1. Các máy tham gia cùng mạng ZeroTier và được duyệt thiết bị.
2. Trong `config.json`, điền **IP ZeroTier và port của các máy cần kết nối**, gồm máy đang chạy; dùng cùng danh sách địa chỉ trên các máy. Không điền Network ID hay Public IP. Cho phép Python nhận kết nối qua firewall.
3. Cấu hình hiện tại (bỏ thiết bị ĐạtWindow): nút `0` ĐạtMac (`10.130.28.199:3000`), nút `1` Hùng (`10.130.28.237:3001`), nút `2` Thuận (`10.130.28.64:3002`), nút `3` Thế (`10.130.28.175:3003`), nút `4` Đoàn (`10.130.28.127:3004`), nút `5` Trường (`10.130.28.50:3005`).
4. Có thể mở từ 1 đến 6 nút theo thứ tự bất kỳ; TCP tự kết nối trong nền và nút có ID lớn nhất đang online sẽ làm Coordinator.
5. Khi các nút hoạt động và kết nối thông suốt, giao diện sẽ hiển thị cùng Coordinator (nút có ID cao nhất đang online).

Node bật vòng canh Bully ngay (bầu chọn khi phát hiện peer hoặc sau 6 giây chờ) và tự kết nối TCP theo cấu hình trong nền, không chờ đủ máy. Node có ID lớn nhất trong nhóm đã kết nối làm điều phối viên; node mở sau được nhận biết mà không cần khởi động lại các node cũ.

Giao diện dùng Tkinter/ttk với tiếng Việt có dấu: thẻ **SỐ DƯ QUỸ** (mặc định ẩn `••••••••` khi ở ngoài miền găng), thẻ **VAI TRÒ HIỆN TẠI** (vai trò, điều phối viên và `Trạng thái khóa`), khu vực giao dịch hai pha theo miền găng và nhật ký có thời gian (các log hoạt động gắn tiền tố `[Nút <id>]` và được broadcast qua `ACTIVITY_LOG` tới các node đang kết nối).

Quy trình giao dịch theo **miền găng (Critical Section)** và **Idle Timeout Lease (`15.0s`)**:
1. **Ngoài miền găng (`IDLE`)**: số dư bị ẩn (`••••••••`, `"Vào miền găng để xem số dư"`), ẩn ô nhập tiền và nút Nạp/Rút; giao dịch hiển thị nút **"Vào miền găng"** và dòng `"Bạn chưa vào miền găng"`.
2. **Xin vào miền găng (`REQUEST` → `GRANT` / `QUEUED`)**: bấm **"Vào miền găng"** để gửi `REQUEST`; coordinator cấp quyền theo thứ tự FIFO (`GRANT` kèm `fencing_token` hoặc `QUEUED`).
3. **Trong miền găng (`GRANTED`)**: hiển thị số dư quỹ thực tế, đồng hồ đếm ngược thời gian giữ còn lại (`15s`), ô nhập số tiền và các nút **Nạp tiền**, **Rút tiền**, **Rời miền găng**. Các giao dịch nạp/rút thực hiện ngay, không có bước chờ mô phỏng, và có thể thực hiện nhiều lần liên tiếp. Sau giao dịch thành công hoặc lần rút bị từ chối vì thiếu số dư, node gửi `RENEW_LOCK` để gia hạn lease thêm `15.0s`; lỗi DB hoặc `StaleFencingTokenError` không gia hạn. Sau giao dịch thành công, `BALANCE_CHANGED` được phát tới các node khác (kèm phát lại nếu peer kết nối lại), nhưng chỉ node đang trong miền găng mới đọc và hiển thị số dư.
4. **Rời miền găng (`RELEASE`) hoặc hết hạn nhàn rỗi (`15.0s`)**: bấm **"Rời miền găng"** để trả khoá, hoặc hệ thống tự thu hồi sau `15.0s` không phát sinh giao dịch mới (coordinator kiểm tra `expire_stale_lock()` mỗi `1.0s`), đưa giao diện về lại trạng thái ẩn số dư (`••••••••`). Giao dịch do runtime gọi mang fencing token; câu lệnh ghi DB từ chối token nhỏ hơn token hiện có trong `fund`.

### Kiểm thử

```bash
python -m unittest discover -s tests
```

Trên macOS ngoài venv, dùng `python3`. Bộ test hiện có **78 test**, không yêu cầu DB thật hay mở cửa sổ, gồm tự kết nối TCP theo cấu hình, node mở sau, nhiều luồng xin/trả quyền, miền găng hai pha, gia hạn trượt `15.0s`, fencing token và ẩn số dư ngoài miền găng. Xem [kịch bản kiểm thử](docs/TESTING.md) để thử giao diện, DB và ZeroTier; xem [giao thức](docs/TECHS.md) và [luồng hoạt động](docs/FLOWS.md) để hiểu cách xử lý.

Để chỉ xem giao diện, không kết nối DB hay mạng:

```bash
python -m ui.app_window
```

Chế độ xem riêng giao diện chỉ ghi nhận thao tác mẫu (mặc định ở trạng thái `IDLE` với số dư ẩn `••••••••`), không thực hiện giao dịch thật. Khi chạy thật, lease hết hạn sau `15.0` giây không được gia hạn; coordinator kiểm tra và thu hồi khóa mỗi giây. DB từ chối fencing token cũ khi `fund` đã ghi token mới. Trạng thái khóa trong `lock_state` chỉ được lưu/khôi phục khi DB kết nối được; hệ thống chưa có quorum hoặc DB dự phòng.

### Cấu trúc thư mục

```text
core/bank/        Khoá FIFO, Lock Lease, Fencing Token, lock_state và truy cập DB
core/bully/       Giải thuật Bully, Epoch và Heartbeat watchdog
core/network/     TCP Socket, thành viên mạng (JOIN/JOIN_ACK) và log_event
ui/               Giao diện Tkinter
db/schema.sql     Lược đồ (fund, transactions, lock_state) và dữ liệu khởi tạo
tests/            Kiểm thử tự động (78 test)
docs/             Nghiệp vụ, giao thức, luồng, hướng dẫn kiểm thử và báo cáo
main.py           Khởi động và ghép các module (NodeRuntime)
config.json       Cấu hình 6 node
requirements.txt  Thư viện cần cài
.env.example      Mẫu cấu hình kết nối DB
```

`venv/` là môi trường Python cục bộ. `logs/` và `__pycache__/` tự tạo lại khi chạy và được bỏ qua trong Git.



