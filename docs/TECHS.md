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
- `core/network/` vận chuyển JSON qua TCP, quản lý kết nối, ghi log (`logger.py`) và trao thông tin thành viên. Dùng được qua LAN hoặc mạng ảo ZeroTier khi các máy truy cập được IP và port của nhau.
- `core/bully/` quyết định bầu chọn (`election.py`, kèm `epoch`) và theo dõi hoạt động (`heartbeat.py`); `core/bank/` giữ người đang có quyền, hàng đợi FIFO, lease (`lock_manager.py`) và thao tác DB/fencing token (`service.py`); `main.py` ghép các luồng và xử lý thông điệp.
- Khi nhóm kết nối thông suốt và bầu chọn ổn định, node ID lớn nhất còn hoạt động trong nhóm làm coordinator. Chưa có cơ chế bảo đảm một coordinator duy nhất giữa các nhóm bị chia cắt hoàn toàn.

## 3. Module và người phụ trách
- `core/network/` (`__init__.py`, `connection.py`, `logger.py`, `server.py`): Thành viên 3 (Linux 1)
- `core/bully/` (`__init__.py`, `election.py`, `heartbeat.py`): Thành viên 2 (macOS ARM)
- `core/bank/` (`__init__.py`, `lock_manager.py`, `service.py`) + `db/schema.sql`: Thành viên 4 (Linux 2)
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
- `RENEW_LOCK`
- `RELEASE`
- `BALANCE_CHANGED`: nút vừa giao dịch thành công gửi trực tiếp tới các nút khác để thông báo số dư đã thay đổi.
- `ACTIVITY_LOG`: phát dòng nhật ký hoạt động (từ `NodeRuntime._ui_log()`) tới các peer đang kết nối để hiển thị trên UI.
- Ba loại thông điệp bầu chọn là `ELECTION`, `ANSWER`, `COORDINATOR` (kèm trường `epoch`). `ANSWER` tương đương `OK` trong mô tả Bully thường gặp; code dùng tên `ANSWER`. `HEARTBEAT` và `HEARTBEAT_ACK` phục vụ theo dõi hoạt động.
- Coordinator trả `QUEUED` cho node vừa vào FIFO để phân biệt đang xếp hàng với không được phản hồi. `GRANT` và `QUEUED` đều dừng đồng hồ chờ phản hồi của đơn xin quyền.
- Không bổ sung loại gói tin mới khi chuyển sang mô hình miền găng & Idle Timeout Lease: `RENEW_LOCK` đã có sẵn được dùng để gia hạn trượt sau mỗi giao dịch trong miền găng.

| `type` | Cấu trúc gói tin | Ai gửi → ai |
|---|---|---|
| `JOIN` / `JOIN_ACK` | `{"type": "JOIN", "from": 2, "node": {"id": 2, "ip": "10.130.28.64", "port": 3002}, "peers": [{"id": 0, "ip": "10.130.28.199", "port": 3000}]}` | Node kết nối → thành viên đang chạy; bên nhận trả cùng cấu trúc với type `JOIN_ACK`, địa chỉ của mình và các thành viên đã biết |
| `ELECTION` | `{"type": "ELECTION", "from": 2, "epoch": 1}` | Node bắt đầu bầu cử → các node có ID lớn hơn |
| `ANSWER` | `{"type": "ANSWER", "from": 4, "to": 2}` | Chỉ node có ID lớn hơn node khởi động bầu cử → node khởi động |
| `COORDINATOR` | `{"type": "COORDINATOR", "from": 4, "epoch": 1}` | Node thắng cử broadcast cho tất cả; coordinator đang tại vị cũng trả riêng cho node ID nhỏ hơn khi nhận `ELECTION` (FLOWS mục 2) |
| `HEARTBEAT` | `{"type": "HEARTBEAT", "from": 4, "epoch": 1}` | Coordinator → từng peer, mỗi `HEARTBEAT_INTERVAL`. Nhận từ ID cao hơn cũng là bằng chứng điều phối: node đang tự nhận coordinator thì nhường, node chưa biết coordinator thì theo (FLOWS mục 2.7) |
| `HEARTBEAT_ACK` | `{"type": "HEARTBEAT_ACK", "from": 2, "to": 4}` | Peer (không phải coordinator) → coordinator |
| `REQUEST` | `{"type": "REQUEST", "from": 2}` | Node xin vào miền găng → coordinator |
| `GRANT` | `{"type": "GRANT", "from": 4, "fencing_token": 1}` | Coordinator → node được cấp quyền (kèm `fencing_token`) |
| `QUEUED` | `{"type": "QUEUED", "from": 4}` | Coordinator → node vừa được đưa vào hàng đợi FIFO |
| `RENEW_LOCK` | `{"type": "RENEW_LOCK", "from": 2}` | Node trong miền găng → coordinator sau mỗi giao dịch (gia hạn trượt 15.0s) |
| `RELEASE` | `{"type": "RELEASE", "from": 2}` | Node rời miền găng / hết hạn nhàn rỗi → coordinator |
| `BALANCE_CHANGED` | `{"type": "BALANCE_CHANGED", "from": 2, "version": 1}` | Nút vừa commit giao dịch thành công → các thành viên đã phát hiện |
| `ACTIVITY_LOG` | `{"type": "ACTIVITY_LOG", "from": 2, "message": "<text>"}` | Nút ghi log qua `NodeRuntime._ui_log()` → các thành viên đang kết nối (chỉ hiển thị, không phát lại) |

### Đồng bộ số dư giao diện và ẩn số dư ngoài miền găng
- Chỉ gửi `BALANCE_CHANGED` (kèm `version`) sau khi giao dịch thành công trong miền găng; giao dịch bị từ chối hoặc phát sinh lỗi (`StaleFencingTokenError` / lỗi DB) không gửi thông báo.
- Số dư chỉ được đọc và hiển thị trên UI khi node đang ở trạng thái `_lock_state == "GRANTED"` (tức ngay khi nhận `GRANT` vào miền găng và sau mỗi giao dịch thành công trong miền găng).
- Khi node ở ngoài miền găng (`IDLE` / `REQUESTING` / `QUEUED`), UI hiển thị số dư ẩn (`••••••••`, `"Vào miền găng để xem số dư"`). Khi nhận `BALANCE_CHANGED` hoặc `JOIN`/`JOIN_ACK` lúc ngoài miền găng, node **không** đọc DB và **không** hiển thị số dư, chỉ ghi nhật ký `[Số dư] Nút <id> vừa giao dịch (vào miền găng để xem số dư)`.
- Các lần đọc số dư (`BankService.get_balance()`) dùng kết nối DB riêng và được tuần tự hoá qua `_balance_refresh_lock`, tránh dùng chung phiên ghi giao dịch `_conn`.
- Nếu gửi `BALANCE_CHANGED` tới peer thất bại, node gửi ghi nhận peer vào `_pending_balance_notifications` và phát lại (`_replay_pending_balance()`) khi nhận `JOIN`, `JOIN_ACK`, `HEARTBEAT` hoặc `HEARTBEAT_ACK` từ peer đó.
- Nội dung log và nhãn giao diện sử dụng tiếng Việt có dấu; mã gói tin, mã sự kiện nội bộ và tên cột DB giữ nguyên.
- Đây là thông báo qua TCP của ứng dụng, không sử dụng Supabase Realtime hay Socket.IO. Các node cần chạy cùng bản mã nguồn để xử lý thông báo mới.

### Trạng thái cấp quyền, Idle Timeout Lease và Fencing Token

- **`BankService` / `LockManagerMixin` (`core/bank/`)**:
  - `_lock_holder`: `None` là rảnh, có ID là node đang giữ khoá. `_lock_queue`: hàng đợi FIFO. `_fencing_token`: bộ đếm tăng đơn điệu mỗi lần cấp quyền mới (`request_lock` khi khoá rảnh hoặc `_advance_lock_locked`). `_lock_expires_at`: mốc epoch giây (`time.time() + LOCK_LEASE_SECONDS`, mặc định `LOCK_LEASE_SECONDS = 15.0`).
  - `_access_mutex` bảo vệ kiểm tra/cập nhật holder, queue, token, lease và ghi bảng `lock_state` (qua kết nối riêng `_lock_conn`); mutex được nhả trước khi ghi log hoặc gửi mạng.
  - `request_lock(node_id)` chống trùng lặp trong hàng đợi (`if node_id not in self._lock_queue`), giúp node gửi lại `REQUEST` khi đổi coordinator không bị xếp hàng 2 lần.
  - `renew_lock(node_id)` kiểm tra `self._lock_holder == node_id`, gia hạn `_lock_expires_at = time.time() + self.lease_seconds` và lưu xuống `lock_state`.
  - `expire_stale_lock()` kiểm tra quá hạn lease; nếu quá hạn, ghi log `LOCK_EXPIRED`, gọi `_advance_lock_locked()` để thu hồi và chuyển quyền cho node kế tiếp trong FIFO (tăng `_fencing_token`, mở lease 15.0s mới), trả về `(expired_holder, next_holder)`.
  - `sync_from_db()` đọc bảng `lock_state` và `fund.fencing_token` khi node lên làm coordinator (`_sync_coordinator_role`), lấy token lớn nhất đã thấy. `reset_lock()` xoá trạng thái khi coordinator hạ vai trò (`STEP_DOWN`). Nếu kết nối DB thất bại, thao tác lưu/khôi phục trạng thái khóa trả về mà không báo lỗi cho nơi gọi; dữ liệu khóa trong RAM có thể khác DB.
  - **Fencing Token SQL (`core/bank/service.py`)**: trong `BankService._apply_transaction()`, nếu có `fencing_token`, DB chạy:
    `UPDATE fund SET balance = %s, fencing_token = %s, updated_at = now() WHERE id = 1 AND fencing_token <= %s`
    Điều kiện `<= %s` cho phép nhiều giao dịch hợp lệ dùng chung một `fencing_token` trong cùng phiên giữ miền găng; khi `cursor.rowcount == 0`, DB rollback, ghi log `STALE_FENCING_TOKEN` và ném `StaleFencingTokenError`. Token mới chỉ được ghi vào `fund` khi giao dịch cập nhật thành công, nên việc cấp quyền mới tự nó chưa chặn được token cũ ở DB.
- **`NodeRuntime` (`main.py`)**:
  - Tham số thời gian runtime: `STATUS_UPDATE_INTERVAL = 1.0`, `REQUEST_REPLY_TIMEOUT = 10.0`, `NETWORK_RETRY_INTERVAL = 5.0`. Giao dịch không có bước chờ mô phỏng; lease chỉ được gia hạn sau giao dịch phù hợp.
  - Máy trạng thái cục bộ `_lock_state`: `"IDLE"` | `"REQUESTING"` | `"QUEUED"` | `"GRANTED"`, cùng `_lock_sent_at`, `_fencing_token`, `_lease_deadline`, `_transaction_running`.
  - Hai pha tách biệt: `request_lock_access()` (`on_request_lock`) xin vào miền găng; `request_transaction()` (`on_deposit`, `on_withdraw`) chỉ chạy khi `_lock_state == "GRANTED"` và `not _transaction_running`; `release_lock_access()` (`on_release_lock`) chủ động trả khoá.
  - `_do_transaction()` thực thi `deposit`/`withdraw` ngay lập tức mà không tự trả khoá. Nếu bắt `StaleFencingTokenError`, đưa cục bộ về `IDLE`, ẩn số dư (`balance_hidden`), báo `"Mất quyền miền găng do hết hạn lease"`, không gửi `RENEW_LOCK` và không broadcast `BALANCE_CHANGED`. Với giao dịch hợp lệ hoặc rút vượt số dư (`False`), gửi `RENEW_LOCK` (hoặc tự gọi `bank.renew_lock` nếu là coordinator), đặt lại `_lease_deadline` thêm `15.0` giây và cập nhật `lease_remaining`.
  - `_periodic_update()` chạy mỗi `STATUS_UPDATE_INTERVAL = 1.0` giây: coordinator gọi `bank.expire_stale_lock()` và cấp tiếp qua `_deliver_next()`; mọi node chạy `_check_pending_timeout()` và `_check_local_lease_expiry()` (cập nhật đếm ngược `lease_remaining` và tự thoát về `IDLE` với thông báo `"Hết thời gian nhàn rỗi (15s), đã tự rời miền găng"` khi quá hạn mà không có giao dịch đang chạy).
  - `_handle_grant_lock()` trả khoá ngay nếu nhận `GRANT` lạc (không ở `"REQUESTING"`/`"QUEUED"`). `_grant_to()` tự `release_lock()` và chuyển tiếp nếu gửi `GRANT` qua mạng thất bại. `_handle_pending_on_coordinator_change()` tự gửi lại `REQUEST` khi đổi coordinator lúc đang `"REQUESTING"`/`"QUEUED"`. `shutdown()` tự trả khoá nếu đang `"GRANTED"`.

## 7. CSDL hiện tại
- Bảng `fund` (`id`, `balance BIGINT`, `fencing_token BIGINT`, `updated_at TIMESTAMPTZ`): có một dòng duy nhất (`id = 1`).
- Bảng `transactions` (`id`, `node_id INT`, `type` DEPOSIT/WITHDRAW, `amount BIGINT`, `created_at TIMESTAMPTZ`).
- Bảng `lock_state` (`id INT PRIMARY KEY DEFAULT 1`, `holder_id INT`, `queue_json TEXT`, `fencing_token BIGINT`, `lease_expires_at DOUBLE PRECISION`, `updated_at TIMESTAMPTZ`): lưu trạng thái khoá tập trung và hàng đợi FIFO. `BankService._ensure_schema()` tự động bổ sung cột `fencing_token` trên `fund` và tạo bảng `lock_state` nếu DB chưa có.
- Kết nối qua Supabase Shared pooler chế độ session (cổng 5432) vì mạng nhà có thể chỉ có IPv4.
- Kiểm tra DB đang hoạt động và kết nối được trước buổi demo.
- Chuỗi kết nối lưu trong `.env`, không commit.
- `BankService(database_url=...)` ưu tiên chuỗi được truyền trực tiếp, sau đó tới biến môi trường `DATABASE_URL`, cuối cùng đọc `DATABASE_URL` trong `.env` ở gốc dự án. Không cần thư viện dotenv.

### Giao diện và log

- Tkinter/ttk, theme `clam`, dùng phông hệ thống; không thêm thư viện giao diện bên ngoài.
- Bố cục hai cột: nhật ký cuộn dọc bên trái; bên phải gồm thẻ **SỐ DƯ QUỸ**, thẻ **VAI TRÒ HIỆN TẠI** (vai trò, điều phối viên, `Trạng thái khóa`) và thẻ **Giao dịch** động theo trạng thái miền găng.
- **Thẻ SỐ DƯ QUỸ**: mặc định hiển thị `••••••••` và `"Vào miền găng để xem số dư"`; chỉ hiển thị số dư thực tế và `"Cập nhật lúc HH:MM:SS"` khi ở trạng thái `GRANTED`.
- **Thẻ VAI TRÒ HIỆN TẠI**: hiển thị `role_var`, `coordinator_var` và `lock_status_var` (`Trạng thái khóa: Không giữ` / `Đang xin quyền…` / `Đang xếp hàng…` / `Đang giữ (Xs)` — đổi màu đỏ `#B54738` khi `<= 5s`).
- **Thẻ Giao dịch** (`_set_lock_state()`):
  - Ngoài miền găng (`IDLE` / `REQUESTING` / `QUEUED`): ẩn `critical_frame` (ô nhập số tiền, nhãn hướng dẫn, nút **Nạp tiền**, **Rút tiền**, **Rời miền găng**) và `lease_label`; hiển thị nút **"Vào miền găng"** (`request_lock_button`, bật khi `IDLE`, tắt khi `REQUESTING`/`QUEUED`) và `transaction_status_var` mặc định `"Bạn chưa vào miền găng"`.
  - Trong miền găng (`GRANTED`): ẩn nút `"Vào miền găng"`, hiển thị `critical_frame` và `lease_label` (`Thời gian giữ còn lại: Xs`). Khi `transaction_busy = True`, khoá tạm 3 nút `Nạp tiền`, `Rút tiền`, `Rời miền găng`.
- Luồng nền chỉ gửi sự kiện qua `post_event(kind, payload)` (`log`, `role`, `coordinator`, `balance`, `balance_hidden`, `lock_state`, `lease_remaining`, `transaction_status`, `transaction_busy`); Tkinter xử lý hàng đợi ở luồng chính (`_poll_queue()` mỗi `100ms`).
- Nhật ký giao diện (**Nhật ký hoạt động**) có giờ và màu theo thông báo: sự kiện cục bộ đi qua `NodeRuntime._ui_log()` (gắn `[Nút <id>]`, ghi `log_event()`, đẩy lên UI và broadcast `ACTIVITY_LOG` tới các peer đang kết nối), trong khi thông báo khởi động tại `main()` (`main.py`) và tin `ACTIVITY_LOG` nhận từ peer khác được đẩy trực tiếp qua `app.post_event("log", ...)` để tránh lặp. `log_event()` ghi đồng thời ra terminal và file `logs/node_<id>.log` (UTF-8); riêng `BankService.reset_lock()` ghi `ACCESS_RESET` với `node_id=-1` nên phát sinh thêm file `logs/node_-1.log`.
- Khi nhận `JOIN` hoặc `JOIN_ACK` hợp lệ, cả hai phía ghi lên nhật ký giao diện thông báo kết nối kèm ID, IP và port của thành viên. Log này được tạo từ bắt tay thực tế, không chỉ từ việc có IP trong cấu hình.
- Thư mục `logs/` và file log được tự tạo khi có sự kiện; không cần giữ trong cây mã nguồn. Cache `__pycache__/` do Python tự tạo. Cả cache, log và môi trường `venv/` được bỏ qua trong Git.
- Hướng dẫn và giới hạn kiểm thử nằm trong [TESTING.md](TESTING.md).

## 8. ĐÃ CHỐT
- Python + Tkinter.
- ID 0 đến 5.
- Port tự gán theo ID.
- JSON phân tách bằng `\n`.
- Bully với `ELECTION` / `ANSWER` / `COORDINATOR` (kèm `epoch`) + `HEARTBEAT` / `HEARTBEAT_ACK`.
- ID lớn hơn thắng.
- Khởi động vòng canh Bully ngay (không bầu chọn tức thì khi chưa có peer), đồng thời TCP tự kết nối theo cấu hình trong nền; không chờ các lần kết nối xong mới chạy Bully. Chỉ cần `--id`, không cần `--join`. `JOIN`/`JOIN_ACK` là thông điệp mạng nội bộ.
- Khoá tập trung hai pha vào/rời miền găng (`REQUEST` / `GRANT` / `QUEUED` / `RENEW_LOCK` / `RELEASE`) kết hợp Idle Timeout Lease `15.0s` gia hạn trượt và ẩn số dư ngoài miền găng.
- Fencing token (`WHERE id = 1 AND fencing_token <= %s`, ném `StaleFencingTokenError` khi `rowcount == 0`), cố gắng lưu trạng thái khoá trong bảng `lock_state` (`sync_from_db()` khi đổi coordinator), tự gửi lại `REQUEST` khi đổi coordinator lúc đang chờ, và phát lại `BALANCE_CHANGED`.
- Số dư trong DB Supabase (`psycopg2-binary`).

## 9. Tham số thời gian & Ghi chú mở rộng
- **a. Tham số thời gian đang áp dụng (đơn vị giây)**:
  - `ELECTION_ANSWER_TIMEOUT = 5.0` (`core/bully/election.py`) — chờ `ANSWER` khi có thành viên ID cao hơn; không có thì tự làm coordinator ngay.
  - `ELECTION_RETRY_INTERVAL = 1.0` (`core/bully/election.py`) — khoảng cách gửi lại `ELECTION` cho thành viên ID cao hơn đã gửi thất bại khi đang bầu.
  - `HEARTBEAT_INTERVAL = 2.0` (`core/bully/heartbeat.py`) — chu kỳ coordinator gửi `HEARTBEAT` và chu kỳ vòng canh kiểm tra.
  - `HEARTBEAT_TIMEOUT = 3.0` (`core/bully/heartbeat.py`) — peer không trả `HEARTBEAT_ACK` quá ngần này bị coi là offline (chỉ ghi log `PEERS_ALIVE`).
  - `COORDINATOR_SILENCE_TIMEOUT = 6.0` (`core/bully/heartbeat.py`) — phát hiện coordinator im lặng hoặc node khởi động một mình chưa có coordinator (`WATCHDOG`).
  - `REQUEST_REPLY_TIMEOUT = 10.0` (`main.py`) — chờ `GRANT`/`QUEUED` sau khi gửi `REQUEST`; quá hạn thì bầu lại (`REQUEST_NO_REPLY`).
  - `LOCK_LEASE_SECONDS = 15.0` (`core/bank/lock_manager.py`) — thời hạn giữ miền găng khi nhàn rỗi; gia hạn trượt 15.0s qua `RENEW_LOCK` sau mỗi giao dịch.
  - `STATUS_UPDATE_INTERVAL = 1.0` (`main.py`) — chu kỳ vòng nền kiểm tra `expire_stale_lock()`, đếm ngược lease cục bộ và timeout `REQUEST`.
  - `NETWORK_RETRY_INTERVAL = 5.0` (`main.py`) — chu kỳ thử kết nối lại peer TCP chưa kết nối.
- **b. Ghi chú mở rộng**:
  - Công tắc "tắt khoá" để demo mất cập nhật trực tiếp trên UI và nút giả lập crash chưa triển khai.
  - Chia cắt mạng toàn phần (hai nhóm hoàn toàn cô lập) vẫn có thể tạo hai coordinator tạm thời trong mỗi phân vùng cho tới khi mạng thông trở lại.
  - Chưa có quorum hoặc DB dự phòng. `lock_state` được ghi theo cách cố gắng hết sức; lỗi kết nối DB có thể khiến trạng thái khóa trong RAM không được lưu. Fencing token trong `fund` chỉ tăng sau lần ghi thành công với token mới.
