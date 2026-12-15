# Kiến trúc Kỹ thuật & Giao thức (TECHS)

## 1. Công nghệ
- Python 3
- Tkinter (desktop, không web)
- Socket TCP, threading
- JSON
- Supabase Postgres
- ZeroTier (mạng ảo giữa các máy)

## 2. Kiến trúc
- Mọi node chạy cùng một mã nguồn, khác nhau ở tham số `--id`.
- Mỗi node vừa là server (lắng nghe) vừa là client (gửi).
- Coordinator không giữ số dư; số dư nằm trong DB, coordinator chỉ cấp quyền truy cập (phương pháp cấp quyền sử dụng).
- `core/network/` (`connection.py`, `server.py`, `logger.py`) vận chuyển JSON qua TCP, quản lý kết nối và trao thông tin thành viên. Dùng được qua LAN hoặc mạng ảo ZeroTier khi các máy truy cập được IP và port của nhau.
- `core/bully/` (`election.py`, `heartbeat.py`) quyết định bầu chọn, Quorum (`>= N//2 + 1`), Epoch và vai trò coordinator; `core/bank/` (`lock_manager.py`, `service.py`) giữ người đang có quyền, hàng đợi FIFO, Lock Lease, Fencing Token và đồng bộ `lock_state`; `main.py` ghép các luồng và xử lý thông điệp.
- Khi nhóm kết nối thông suốt và đạt Quorum, node ID lớn nhất còn hoạt động trong nhóm làm coordinator; phân vùng thiểu số không đạt Quorum sẽ không bầu hoặc tự thoái vị (`QUORUM_LOST`) để chống Split-Brain.

## 3. Module và người phụ trách
- `core/network/`: Thành viên 3 (Linux 1)
- `core/bully/`: Thành viên 2 (macOS ARM)
- `core/bank/` + `db/schema.sql`: Thành viên 4 (Linux 2)
- `ui/app_window.py`: Thành viên 5 (Windows 1)
- `main.py`: Trưởng nhóm (macOS ARM)

## 4. Cấu hình
- `config.json` chứa cấu hình các node (`id`, `ip`, `port`). Mỗi máy dùng mục ID mình để mở server và các mục khác làm địa chỉ tự kết nối TCP ở nền. Có địa chỉ trong cấu hình không có nghĩa node đó đang online.
- Port của node = giá trị trong config theo `--id`, tự bind khi khởi động.
- Bind port thất bại (port đã bị chiếm hoặc IP trong `config.json` không phải IP máy đang chạy) thì `start_node(node_id, host, port)` trả `None` và node thoát ngay kèm thông báo lỗi; không mở giao diện chạy mà không có kết nối.
- Sau khi đăng ký handler và mở UI, node bật vòng canh Bully ngay ở trạng thái `IDLE` (`coordinator_id = None`), không tự bầu ngay lúc khởi động và không chờ kết nối TCP hoàn tất hay chờ đủ máy. Bầu chọn chạy khi phát hiện peer qua `JOIN`/`JOIN_ACK` (`PEER_JOINED`) hoặc sau `COORDINATOR_SILENCE_TIMEOUT` (6 giây) qua `WATCHDOG`.
- Runtime tạo một worker cho mỗi địa chỉ peer trong cấu hình. Worker mở TCP trong nền và thử lại peer chưa kết nối sau `NETWORK_RETRY_INTERVAL = 5.0` giây; không bắt tay lại nếu đường kết nối đang hoạt động. Đóng ứng dụng dừng các vòng thử lại. Không cần và không còn tham số dòng lệnh `--join`.
- `JOIN`/`JOIN_ACK` là bắt tay nội bộ sau khi mở TCP để trao ID, địa chỉ và thành viên đã biết. Các địa chỉ được giới thiệu cũng có thể được dùng để mở thêm kết nối.
- `NetworkServer.peer_ids()` cung cấp ID đã phát hiện; `connect_configured_peer(node_config)` mở TCP theo cấu hình; `is_connected(peer_id)` kiểm tra đường gửi còn mở; `send()` tự kết nối lại tới địa chỉ thành viên đã biết khi cần gửi. Không suy ID từ IP. IP tự công bố phải là địa chỉ các máy khác truy cập được (IP ZeroTier khi chạy nhiều máy).
- Kết nối nhận được định danh bằng `from` cũng được dùng làm đường gửi ngược nếu chưa có đường gửi tới peer, hỗ trợ node tham gia sau khi coordinator đã chạy.

## 5. Giao thức
- Mỗi gói tin là một chuỗi JSON trên một dòng, kết thúc bằng `\n`.
- Mọi gói tin có trường `type` và `from` (ID node gửi).
- `from` là căn cứ định danh node gửi ở tầng mạng: không suy ID từ IP kết nối, kể cả để ghi log. Nhiều node chạy chung một máy có thể có cùng IP. Trường này chưa phải cơ chế xác thực người gửi.

## 6. Các loại gói tin
- `ELECTION`
- `ANSWER`
- `COORDINATOR`
- `HEARTBEAT`
- `HEARTBEAT_ACK`
- `JOIN`, `JOIN_ACK`: khai báo/gia nhập và giới thiệu thành viên.
- `REQUEST`
- `GRANT`
- `QUEUED`
- `RELEASE`
- `RENEW_LOCK`: node đang giữ khoá gửi định kỳ tới coordinator để gia hạn Lock Lease (`15.0s`).
- `BALANCE_CHANGED`: nút vừa giao dịch thành công gửi tới các nút khác (kèm `version`) để cập nhật số dư giao diện; peer offline được lưu để phát lại khi kết nối lại.
- `ACTIVITY_LOG`: phát dòng nhật ký hoạt động (từ `NodeRuntime._ui_log()`) tới các peer đang kết nối để hiển thị trên UI.
- Ba loại thông điệp bầu chọn là `ELECTION`, `ANSWER`, `COORDINATOR`. `ANSWER` tương đương `OK` trong mô tả Bully thường gặp; code dùng tên `ANSWER`. `HEARTBEAT` và `HEARTBEAT_ACK` phục vụ theo dõi hoạt động.
- Coordinator trả `QUEUED` cho node vừa vào FIFO để phân biệt đang xếp hàng với không được phản hồi. `GRANT` và `QUEUED` đều dừng đồng hồ chờ phản hồi của đơn xin quyền.
- Tên thông điệp cấp quyền hiện dùng `REQUEST`, `GRANT`, `RELEASE`, `QUEUED` theo yêu cầu đổi tên. Bảng dưới ghi cấu trúc đang được code gửi; việc duyệt đầy đủ cấu trúc trường của nhóm vẫn nằm ở mục 9a.

| `type` | Cấu trúc gói tin | Ai gửi → ai |
|---|---|---|
| `JOIN` / `JOIN_ACK` | `{"type": "JOIN", "from": 2, "node": {"id": 2, "ip": "10.130.28.127", "port": 3002}, "peers": [{"id": 0, "ip": "10.130.28.199", "port": 3000}]}` | Node kết nối → thành viên đang chạy; bên nhận trả cùng cấu trúc với type `JOIN_ACK`, địa chỉ của mình và các thành viên đã biết |
| `ELECTION` | `{"type": "ELECTION", "from": 2, "epoch": epoch}` | Node bắt đầu bầu cử → các node có ID lớn hơn |
| `ANSWER` | `{"type": "ANSWER", "from": 4, "to": 2, "epoch": epoch}` | Chỉ node có ID lớn hơn node khởi động bầu cử → node khởi động |
| `COORDINATOR` | `{"type": "COORDINATOR", "from": 4, "epoch": epoch}` | Node thắng cử broadcast cho tất cả; coordinator đang tại vị cũng trả riêng cho node ID nhỏ hơn khi nhận `ELECTION` (FLOWS mục 2) |
| `HEARTBEAT` | `{"type": "HEARTBEAT", "from": 4, "epoch": epoch}` | Coordinator → từng peer, mỗi `HEARTBEAT_INTERVAL`. Nhận từ ID cao hơn cũng là bằng chứng điều phối |
| `HEARTBEAT_ACK` | `{"type": "HEARTBEAT_ACK", "from": 2, "to": 4, "epoch": epoch}` | Peer (không phải coordinator) → coordinator |
| `REQUEST` | `{"type": "REQUEST", "from": 2}` | Node có giao dịch → coordinator |
| `GRANT` | `{"type": "GRANT", "from": 4, "fencing_token": token}` | Coordinator → node được cấp quyền (kèm fencing token) |
| `QUEUED` | `{"type": "QUEUED", "from": 4}` | Coordinator → node vừa được đưa vào hàng đợi FIFO |
| `RELEASE` | `{"type": "RELEASE", "from": 2}` | Node đang giữ quyền → coordinator |
| `RENEW_LOCK` | `{"type": "RENEW_LOCK", "from": 2}` | Node đang giữ quyền → coordinator để gia hạn lease |
| `BALANCE_CHANGED` | `{"type": "BALANCE_CHANGED", "from": 2, "version": version}` | Nút vừa commit giao dịch thành công → các thành viên đã phát hiện (phát lại khi peer offline kết nối lại) |
| `ACTIVITY_LOG` | `{"type": "ACTIVITY_LOG", "from": 2, "message": "<text>"}` | Nút ghi log qua `NodeRuntime._ui_log()` → các thành viên đang kết nối (chỉ hiển thị, không phát lại) |

### Đồng bộ số dư giao diện
- Chỉ gửi `BALANCE_CHANGED` sau khi giao dịch thành công và đã trả khoá; giao dịch bị từ chối hoặc phát sinh lỗi không gửi thông báo.
- Nút nhận đọc lại số dư từ DB trong luồng nền và đưa kết quả vào hàng đợi giao diện. Không phát lại thông báo, không thực hiện lại giao dịch, không dùng số dư do nút gửi cung cấp.
- Các lần đọc số dư giao diện dùng kết nối DB riêng và được xử lý tuần tự tại mỗi nút, tránh dùng chung phiên ghi giao dịch và tránh kết quả cũ ghi đè kết quả mới.
- Thông báo gửi tới từng nút; nếu gửi thất bại do peer offline, `peer_id` được lưu vào `_pending_balance_notifications` để phát lại khi peer kết nối lại (`JOIN`/`JOIN_ACK` hoặc `HEARTBEAT`/`HEARTBEAT_ACK`), đồng thời nút vừa vào lại cũng tự gọi `refresh_balance_async()`. Không hoàn tác giao dịch đã commit khi nút khác offline.
- Kết nối TCP tiếp tục chờ qua các lần timeout khi rảnh. Mỗi kết nối tuần tự hoá các lần gửi để heartbeat và thông báo số dư không xen lẫn byte.
- Nội dung log và nhãn giao diện sử dụng tiếng Việt có dấu; mã gói tin, mã sự kiện nội bộ và tên cột DB giữ nguyên.
- Đây là thông báo qua TCP của ứng dụng, không sử dụng Supabase Realtime hay Socket.IO. Các node cần chạy cùng bản mã nguồn để xử lý thông báo mới.

### Trạng thái cấp quyền tập trung

- `BankService._lock_holder`: `None` là rảnh, có ID là đang bận và chỉ rõ node giữ quyền; tương đương vai trò biến `busy`, không có một biến `busy` riêng.
- `BankService._lock_queue`: danh sách chờ FIFO, lấy phần tử đầu khi người giữ quyền gửi `RELEASE`.
- `_access_mutex` bảo vệ toàn bộ bước kiểm tra/cập nhật holder và FIFO trong `request_lock()`, `release_lock()`, `reset_lock()`. Khi trả quyền, việc lấy node kế tiếp và gán holder là một thao tác được bảo vệ; mutex được nhả trước khi ghi log, gửi mạng hoặc chạy giao dịch.
- Giao dịch lỗi vẫn đi qua `finally` để trả quyền. `RELEASE` từ node không giữ quyền bị bỏ qua. Nhận `GRANT` khi không còn giao dịch chờ thì trả quyền ngay.
- `TRANSACTION_DELAY = 5.0` trong `main.py` là độ trễ demo, đặt `0` để tắt. Runtime truyền callback `before_write` cho `deposit()`/`withdraw()`; callback chạy sau khi đọc số dư và kiểm tra đủ tiền, trước khi UPDATE/INSERT. Trong lúc chờ, node vẫn giữ quyền nhưng không giữ `_access_mutex`, nên coordinator vẫn tiếp nhận yêu cầu để xếp FIFO.
- Sự kiện `transaction_status` hiển thị chờ quyền, xếp hàng, đếm ngược theo thời gian còn lại và kết quả. `transaction_busy` vô hiệu hoá hai nút giao dịch trong lúc có đơn đang chờ/đang chạy và mở lại sau khi trả quyền hoặc huỷ đơn chờ. Đếm ngược chỉ bắt đầu khi được cấp quyền và đã đọc số dư; rút vượt số dư bị từ chối ngay.
- `_transaction_running` ngăn `GRANT` lặp tạo thêm worker khi giao dịch đang chạy. Đơn đang chạy không bị xoá như một đơn chỉ đang xếp hàng. Đóng node trong lúc đếm ngược làm callback báo huỷ và rollback trước khi ghi.
- Hệ thống đã bổ sung **Lock Lease** (`LOCK_LEASE_SECONDS = 15.0`, gia hạn mỗi `LEASE_RENEW_INTERVAL = 5.0` qua `RENEW_LOCK`, tự thu hồi qua `expire_stale_lock()`), **Fencing Token** (`WHERE id = 1 AND fencing_token < %s`) và **Persistent Lock Queue** (`lock_state`, `sync_from_db()`).

## 7. CSDL hiện tại
- Bảng `fund` (`id`, `balance bigint`, `fencing_token bigint`, `updated_at`): có một dòng duy nhất.
- Bảng `transactions` (`id`, `node_id`, `type` DEPOSIT/WITHDRAW, `amount`, `created_at`).
- Bảng `lock_state` (`id`, `holder_id`, `queue_json`, `fencing_token`, `lease_expires_at`, `updated_at`): lưu bền vững hàng đợi khoá, lease và fencing token.
- Kết nối qua Supabase Shared pooler chế độ session (cổng 5432) vì mạng nhà có thể chỉ có IPv4.
- Kiểm tra DB đang hoạt động và kết nối được trước buổi demo.
- Chuỗi kết nối lưu trong `.env`, không commit.
- `BankService(database_url=...)` ưu tiên chuỗi được truyền trực tiếp, sau đó tới biến môi trường `DATABASE_URL`, cuối cùng đọc `DATABASE_URL` trong `.env` ở gốc dự án. Không cần thư viện dotenv.

### Giao diện và log

- Tkinter/ttk, theme `clam`, dùng phông hệ thống; không thêm thư viện giao diện bên ngoài.
- Bố cục hai cột: nhật ký cuộn dọc bên trái; số dư, vai trò/điều phối viên, nhập số tiền và đếm ngược bên phải. Thời điểm cập nhật số dư là lúc giao diện nhận kết quả đọc DB, không phải thời gian commit giao dịch.
- Luồng nền chỉ gửi sự kiện qua `post_event()`; Tkinter xử lý hàng đợi ở luồng chính.
- Nhật ký giao diện (**Nhật ký hoạt động**) có giờ và màu theo thông báo: sự kiện cục bộ đi qua `NodeRuntime._ui_log()` (gắn `[Nút <id>]`, ghi `log_event()`, đẩy lên UI và broadcast `ACTIVITY_LOG` tới các peer đang kết nối), trong khi thông báo khởi động tại `main()` (`main.py`) và tin `ACTIVITY_LOG` nhận từ peer khác được đẩy trực tiếp qua `app.post_event("log", ...)` để tránh lặp. `log_event()` ghi đồng thời ra terminal và file `logs/node_<id>.log` (UTF-8); riêng `BankService.reset_lock()` ghi `ACCESS_RESET` với `node_id=-1` nên phát sinh thêm file `logs/node_-1.log`.
- Khi nhận `JOIN` hoặc `JOIN_ACK` hợp lệ, cả hai phía ghi lên nhật ký giao diện thông báo kết nối kèm ID, IP và port của thành viên. Log này được tạo từ bắt tay thực tế, không chỉ từ việc có IP trong cấu hình.
- Thư mục `logs/` và file log được tự tạo khi có sự kiện; không cần giữ trong cây mã nguồn. Cache `__pycache__/` do Python tự tạo. Cả cache, log và môi trường `venv/` được bỏ qua trong Git.
- Hướng dẫn và giới hạn kiểm thử nằm trong [TESTING.md](TESTING.md).

## 8. ĐÃ CHỐT
- Python + Tkinter.
- ID 0 đến 5.
- Port tự gán theo ID.
- JSON phân tách bằng `\n`.
- Bully với `ELECTION` / `ANSWER` / `COORDINATOR` + heartbeat.
- ID lớn hơn thắng.
- Khởi động vòng canh Bully ngay (không bầu chọn tức thì khi chưa có peer), đồng thời TCP tự kết nối theo cấu hình trong nền; không chờ các lần kết nối xong mới chạy Bully. Chỉ cần `--id`, không cần `--join`. `JOIN`/`JOIN_ACK` là thông điệp mạng nội bộ.
- Khoá tập trung tại coordinator (`REQUEST` / `GRANT` / `RELEASE`).
- Tên thông điệp cấp quyền đã bỏ hậu tố/tiền tố `LOCK`; phản hồi xếp hàng là `QUEUED`.
- Số dư trong DB Supabase.

## 9. CẦN CHỐT (sau khi các thành viên báo cáo)
- **a.** Duyệt đầy đủ cấu trúc trường JSON theo bảng code hiện tại ở mục 6. Tên thông điệp đã được đổi theo yêu cầu; trạng thái này không có nghĩa đã bổ sung xử lý yêu cầu trùng, mất thông điệp hoặc phân mảnh mạng.
- **b.** Tham số thời gian đang dùng (đơn vị giây):
  - `ELECTION_ANSWER_TIMEOUT = 5.0` (`core/bully/election.py`) — chờ `ANSWER` khi có thành viên ID cao hơn.
  - `ELECTION_RETRY_INTERVAL = 1.0` (`core/bully/election.py`) — khoảng cách gửi lại `ELECTION` cho thành viên ID cao hơn đã gửi thất bại khi đang bầu.
  - `HEARTBEAT_INTERVAL = 2.0` (`core/bully/heartbeat.py`) — chu kỳ coordinator gửi `HEARTBEAT` và chu kỳ vòng canh kiểm tra.
  - `HEARTBEAT_TIMEOUT = 3.0` (`core/bully/heartbeat.py`) — ngưỡng phân loại peer phản hồi `HEARTBEAT_ACK`.
  - `COORDINATOR_SILENCE_TIMEOUT = 6.0` (`core/bully/heartbeat.py`) — ngưỡng im lặng trước khi bầu lại (`WATCHDOG`).
  - `QUORUM_LOSS_CHECKS = 2` (`core/bully/heartbeat.py`) — số chu kỳ liên tiếp mất quorum trước khi Coordinator tự hạ cấp.
  - `LOCK_LEASE_SECONDS = 15.0` (`core/bank/lock_manager.py`) — thời hạn thuê khoá tối đa.
  - `LEASE_RENEW_INTERVAL = 5.0` (`main.py`) — chu kỳ gia hạn lease (`RENEW_LOCK`).
  - `REQUEST_REPLY_TIMEOUT = 10.0` (`main.py`) — chờ `GRANT`/`QUEUED` sau khi gửi `REQUEST`; quá hạn thì bầu lại.
- **c.** Xử lý khi node đang giữ quyền bị crash: **ĐÃ TRIỂN KHAI** bằng Lock Lease (`15.0s`, `expire_stale_lock()`) kết hợp Fencing Token ở tầng SQL.
- **d.** Xử lý khi đổi coordinator giữa chừng: **ĐÃ TRIỂN KHAI** — Coordinator mới gọi `sync_from_db()` khôi phục hàng đợi từ bảng `lock_state`; follower đang chờ tự động gửi lại `REQUEST` tới Coordinator mới (`_handle_pending_on_coordinator_change`).
- **e.** Kiểm tra phiên bản khi ghi DB: **ĐÃ TRIỂN KHAI** qua `fencing_token` tăng đơn điệu trên bảng `fund`.
- **f.** Driver DB: dùng `psycopg2-binary`, đã tách `core/bank/` (`lock_manager.py`, `service.py`).
- **g.** Đã bổ sung độ trễ mô phỏng 5 giây và đếm ngược cho nạp/rút.
