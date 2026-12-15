# Luồng Hoạt động (FLOWS)

## 1. Khởi động node
1. Đọc tham số `--id` và cấu hình từ `config.json`.
2. Tự bind port của mình theo cấu hình.
3. Bật vòng canh nền Bully ngay (khởi đầu ở trạng thái `IDLE`, `coordinator_id = None`), không chờ kết nối TCP hoàn tất và không tự bầu ngay khi khởi động. Bầu chọn chỉ chạy khi phát hiện thành viên kết nối (`PEER_JOINED`) hoặc khi hết `COORDINATOR_SILENCE_TIMEOUT` (6 giây) mà vẫn chưa có điều phối viên (`WATCHDOG`).
4. Tự mở TCP tới các IP/port peer trong `config.json`, mỗi peer một worker nền. Peer chưa mở hoặc mất kết nối được thử lại sau 5 giây; peer đang kết nối được bỏ qua. Không cần `--join`. Khi TCP nối được, tự trao `JOIN`/`JOIN_ACK` (ID, IP, port của mình và các thành viên đã biết).
5. Từ các địa chỉ được giới thiệu, kết nối tới các thành viên khác. Coordinator gặp ID thấp hơn gửi `COORDINATOR`; gặp ID cao hơn gửi `ELECTION` để node đó công bố/bầu chọn. Node thường chỉ yêu cầu bầu chọn khi chưa biết coordinator hoặc gặp ID cao hơn coordinator, không huỷ đơn chờ chỉ vì có node ID thấp hơn gia nhập.
6. Bầu chọn và heartbeat dùng danh sách thành viên đã phát hiện trong lúc chạy; địa chỉ trong cấu hình là đầu mối kết nối, không phải bằng chứng online. Node mở sau được nhận biết qua worker thử lại và bắt tay, không cần khởi động lại các node cũ.
7. Bắt tay `JOIN`/`JOIN_ACK` được xử lý ngay cả khi chưa đăng ký hàm xử lý tin nhắn (máy mở cổng trước rồi mới gắn handler). Nếu bỏ qua, hai phía không biết địa chỉ của nhau mà TCP đã nối sẵn nên cũng không thử lại, và mỗi bên tự làm coordinator mãi mãi.

Khi nhận gói tin đầu tiên có trường `from`, server lưu kết nối nhận làm đường gửi ngược nếu chưa có kết nối tới node đó. Vì vậy node đang chạy có thể gửi heartbeat/cấp quyền tới node vừa mở mà không cần khởi động lại. Nếu đóng ứng dụng khi đang kết nối hoặc bầu chọn, node không được khởi động Bully lại hay tự nhận điều phối viên sau khi đã dừng.

## 2. Bully khi coordinator lỗi
1. Phát hiện bằng hai cách:
   - (a) Vòng canh của node phụ: quá `COORDINATOR_SILENCE_TIMEOUT` (6 giây, xem TECHS mục 9a) không nhận được dấu hiệu coordinator còn sống (không `HEARTBEAT`, không `COORDINATOR`) thì ghi log `COORDINATOR_FAIL` và tự bắt đầu bầu lại. Việc một peer không trả `HEARTBEAT_ACK` chỉ có nghĩa peer đó offline, không được kích hoạt bầu lại.
   - (b) Gửi `REQUEST` mà quá `REQUEST_REPLY_TIMEOUT` (10 giây) không nhận `GRANT` lẫn `QUEUED` (hiện cảnh báo: "Điều phối viên không phản hồi, bắt đầu bầu chọn") thì kích hoạt bầu lại. Gửi `REQUEST` mà kết nối thất bại cũng bầu lại ngay.
2. Node phát hiện gửi `ELECTION` chỉ cho các node có ID lớn hơn.
3. Node nhận `ELECTION` chỉ trả `ANSWER` nếu ID của mình lớn hơn ID người gửi. `ANSWER` là phản hồi tương đương `OK`; code không có thông điệp tên `OK`. Nếu chưa có coordinator đang phản hồi, node nhận tiếp tục bầu chọn bằng cách gửi `ELECTION` tới các ID cao hơn mình đã biết.
   - Nếu node nhận vẫn đang theo một coordinator vừa phản hồi trong 6 giây gần nhất, nó trả `ANSWER` và nhờ coordinator xác nhận lại qua `ELECTION`, giữ nguyên coordinator và đơn xin khoá đang chờ. Node mới biết coordinator qua kết nối thành viên được giới thiệu khi gia nhập.
4. Node đang là coordinator mà nhận `ELECTION` từ node ID nhỏ hơn thì trả `ANSWER` kèm `COORDINATOR` để node khởi động theo lại ngay, tránh hai coordinator cùng tại vị.
5. Có thành viên ID cao hơn nhưng không nhận `ANSWER` nào sau `ELECTION_ANSWER_TIMEOUT` (5 giây) thì tự làm coordinator. Không có thành viên ID cao hơn thì nhận vai trò ngay. Node thắng gửi `COORDINATOR` tới tất cả thành viên đã biết, gồm cả ID thấp hơn. Danh sách ID cao hơn được lấy lại sau mỗi vòng lặp và node gửi thất bại được thử lại mỗi `ELECTION_RETRY_INTERVAL` (1 giây) cho tới hết thời gian chờ, nên node tắt rồi mở lại giữa cuộc bầu vẫn được hỏi.
6. Node nhận `ANSWER` khi đang bầu chọn thì nhường quyền, về `IDLE` và chờ `COORDINATOR`; trả `ANSWER` không có nghĩa là nhường quyền. Nếu chờ công bố quá 6 giây không có dấu hiệu coordinator, watchdog bầu lại. Khi đã `ELECTING` hoặc `COORDINATOR`, lời gọi khởi động bầu chọn không tạo thêm cuộc bầu chọn mới.
7. `HEARTBEAT` chỉ do node đang tự nhận là coordinator gửi, nên nó cũng là bằng chứng điều phối. Nhận `HEARTBEAT` từ ID cao hơn: node đang là coordinator thì nhường (`STEP_DOWN`), node chưa biết coordinator thì theo; cả hai trường hợp đều dùng cùng xử lý như `COORDINATOR`. Đây là đường khôi phục khi công bố `COORDINATOR` một lần bị gửi lúc chưa phát hiện thành viên nào. `HEARTBEAT` từ node thấp hơn hoặc không phải coordinator đang theo không được coi là dấu hiệu coordinator còn sống.
8. Node đã chủ động tắt cửa sổ thì từ chối nhận vai trò: bỏ qua mọi gói tin Bully kể cả `ELECTION`, ghi log `IGNORE_AFTER_STOP`; trạng thái về `IDLE` và không còn giữ ID coordinator nào. Vòng canh cũng đã dừng nên node không tự phát hiện lỗi hay khởi động bầu cử nữa.
9. Khi đã theo một coordinator ID cao hơn, bỏ qua công bố ID thấp đến trễ từ vòng gia nhập trước. Khi watchdog thực sự bầu lại, coordinator cũ được xoá để có thể nhận node ID thấp hơn thay thế.

## 3. Node ID cao hơn tham gia mạng
1. Node mới mở với `--id`, TCP tự kết nối các địa chỉ trong cấu hình ở nền. Khi bắt tay `JOIN`/`JOIN_ACK` phát hiện peer (hoặc sau 6 giây chưa có coordinator), Bully chạy bầu chọn: các node trao địa chỉ, so ID và thống nhất coordinator có ID lớn nhất trong nhóm. Trong cuộc bầu chọn, nếu không có thành viên ID cao hơn thì tự làm coordinator ngay; nếu có, gửi `ELECTION` và chờ tối đa 5 giây để nhận `ANSWER`.
2. Coordinator cũ nhận `COORDINATOR` từ node có ID lớn hơn thì hạ vai trò xuống thành node bình thường (ghi log `STEP_DOWN`) và gọi `BankService.reset_lock()` để xoá trạng thái khoá trong RAM và ghi trạng thái rỗng xuống DB nếu kết nối được (log `ACCESS_RESET`). Khi node mới trở thành coordinator, `NodeRuntime._sync_coordinator_role()` gọi `BankService.sync_from_db()` để đọc `holder_id`, `queue_json`, `fencing_token` và `lease_expires_at` từ bảng `lock_state` (cùng `fencing_token` trong bảng `fund`) nếu DB truy cập được. Thứ tự hai thao tác này không được điều phối giữa các node, nên không bảo đảm giữ nguyên hàng đợi khi đổi vai trò đồng thời.
3. Ngược lại, coordinator đang tại vị nhận `ELECTION` từ node ID thấp hơn thì KHÔNG hạ vai trò: trả `ANSWER` + `COORDINATOR` cho node kia theo lại (TECHS mục 6, FLOWS mục 2.4).
4. Đơn xin quyền đang chờ khi đổi coordinator: khi `update_status()` phát hiện `coordinator_id` thay đổi trong lúc node đang ở trạng thái `REQUESTING` hoặc `QUEUED`, `_handle_pending_on_coordinator_change()` tự động chuyển về `REQUESTING`, đặt lại đồng hồ timeout và gửi lại `REQUEST` tới coordinator mới (hàm `BankService.request_lock()` kiểm tra `if node_id not in self._lock_queue` để không chèn trùng).

## 4. Vào miền găng, Nạp/Rút và Rời miền găng (Idle Timeout Lease 15s)
1. **Ngoài miền găng (`IDLE`)**:
   - Giao diện ẩn số dư (`••••••••` + `"Vào miền găng để xem số dư"`), ẩn ô nhập số tiền và các nút Nạp tiền / Rút tiền / Rời miền găng; chỉ hiện nút **"Vào miền găng"** và thông báo `"Bạn chưa vào miền găng"`. Thẻ vai trò hiển thị `Trạng thái khóa: Không giữ`.
   - Khi node chưa ở trong miền găng (`_lock_state != "GRANTED"`), `refresh_balance_async()` và thông báo `BALANCE_CHANGED` từ peer khác không tải hay hiển thị số dư lên UI (chỉ ghi log nhắc `"vào miền găng để xem số dư"`).
2. **Xin vào miền găng (`REQUEST` → `GRANT` / `QUEUED`)**:
   - Người dùng bấm **"Vào miền găng"** (`request_lock_access()`): node chuyển `_lock_state = "REQUESTING"` (`Trạng thái khóa: Đang xin quyền…`, khoá nút "Vào miền găng"), ghi nhận `_lock_sent_at` và gửi `REQUEST` cho coordinator (hoặc gọi trực tiếp `bank.request_lock(node_id)` nếu tự là coordinator). Nếu gửi TCP thất bại, node giữ `"REQUESTING"` và kích hoạt bầu chọn (`REQUEST_SEND_FAIL`).
   - Coordinator chạy `request_lock(node_id)` dưới `_access_mutex` và lưu vào bảng `lock_state`:
     - Nếu khoá rảnh (`_lock_holder is None`) hoặc `node_id` đã là người giữ: gán `_lock_holder = node_id`, tăng `_fencing_token` (khi khoá rảnh), đặt `_lock_expires_at = time.time() + 15.0`, trả `GRANTED`. Coordinator gửi `GRANT` kèm `fencing_token` tới requester (`_grant_to()`); nếu gửi thất bại, tự động `release_lock()` và cấp cho node kế tiếp.
     - Nếu khoá đang bận: thêm `node_id` vào `_lock_queue` FIFO (tránh trùng lặp), trả `QUEUED` và gửi gói `QUEUED` cho requester. Node nhận chuyển `_lock_state = "QUEUED"` (`Trạng thái khóa: Đang xếp hàng…`) và ngừng đồng hồ `REQUEST_REPLY_TIMEOUT`.
   - Cả `GRANT` và `QUEUED` đều dừng đồng hồ chờ `REQUEST_REPLY_TIMEOUT` (10.0 giây); quá hạn không nhận phản hồi nào thì node kích hoạt bầu chọn (`REQUEST_NO_REPLY`).
   - Nếu nhận `GRANT` khi không ở trạng thái `"REQUESTING"` hoặc `"QUEUED"` (trừ gói `GRANT` trùng cùng `fencing_token` lúc đang `"GRANTED"`), node coi là `GRANT` lạc và gửi `RELEASE` trả quyền ngay.
3. **Vào miền găng (`GRANTED`) & Xem số dư**:
   - Node nhận `GRANT` hợp lệ (`_handle_grant_lock(fencing_token)`): đặt `_lock_state = "GRANTED"`, lưu `_fencing_token`, đặt `_lease_deadline = time.monotonic() + lease_seconds` (mặc định `15.0` giây).
   - Giao diện chuyển sang chế độ miền găng: ẩn nút "Vào miền găng", hiển thị khung nhập số tiền + các nút **Nạp tiền**, **Rút tiền**, **Rời miền găng** và nhãn đếm ngược `Thời gian giữ còn lại: 15s` (đổi sang màu đỏ `#B54738` khi còn `<= 5s`).
   - Ngay khi vào miền găng, node gọi `refresh_balance_async()` để đọc số dư hiện tại từ DB (kết nối riêng) và hiển thị lên thẻ **SỐ DƯ QUỸ**.
4. **Thực hiện nhiều giao dịch liên tiếp & Gia hạn trượt (`RENEW_LOCK`)**:
   - Khi đang ở `"GRANTED"`, người dùng có thể bấm **Nạp tiền** hoặc **Rút tiền** nhiều lần liên tiếp. Trong lúc một giao dịch đang chạy (`_transaction_running = True`), ba nút Nạp tiền / Rút tiền / Rời miền găng tạm vô hiệu hoá (`transaction_busy`), sau khi xong mở lại mà **không tự động trả khoá**.
   - `_do_transaction()` gọi `bank.deposit` / `bank.withdraw` ngay, không có bước chờ mô phỏng, kèm `fencing_token`.
   - Trong `BankService._apply_transaction()`, sau khi đọc số dư, tính giá trị mới và kiểm tra đủ tiền (nếu rút), DB chạy `UPDATE fund SET balance = %s, fencing_token = %s, updated_at = now() WHERE id = 1 AND fencing_token <= %s`. Nếu `cursor.rowcount == 0`, DB rollback, ghi log `STALE_FENCING_TOKEN` và ném `StaleFencingTokenError`.
   - Nếu gặp `StaleFencingTokenError`: node xoá trạng thái khoá về `IDLE`, ẩn số dư (`balance_hidden`), báo `"Mất quyền miền găng do hết hạn lease"`, không gửi `RENEW_LOCK` và không broadcast `BALANCE_CHANGED`.
   - Nếu không có `StaleFencingTokenError` hay ngoại lệ kết nối DB (bao gồm cả giao dịch hợp lệ lẫn rút tiền bị từ chối vì không đủ số dư): node đặt lại `_lease_deadline` thêm `15.0` giây, cập nhật `lease_remaining` trên UI và gửi `RENEW_LOCK` tới coordinator (hoặc tự gọi `bank.renew_lock(node_id)`).
   - Nếu giao dịch thành công (`succeeded`): node gọi `refresh_balance_async()` để cập nhật số dư trên UI của mình và gửi `BALANCE_CHANGED` (kèm `version`) tới các peer khác (peer offline được lưu vào `_pending_balance_notifications` để phát lại khi nhận `JOIN`, `JOIN_ACK`, `HEARTBEAT`, hoặc `HEARTBEAT_ACK`).
5. **Rời miền găng (`RELEASE`) hoặc Tự động thu hồi khi nhàn rỗi (15.0s)**:
   - **Rời chủ động**: Người dùng bấm **"Rời miền găng"** (`release_lock_access()`). Node đưa `_lock_state` về `IDLE`, gửi `RELEASE` cho coordinator, ẩn số dư (`••••••••`) và đưa vùng giao dịch về nút `"Vào miền găng"` + `"Bạn chưa vào miền găng"`. Khi nhận `RELEASE`, coordinator gọi `bank.release_lock(holder)` và cấp `GRANT` cho node kế tiếp trong hàng đợi FIFO.
   - **Tự động thu hồi sau 15.0s nhàn rỗi**: Vòng nền `_periodic_update()` chạy mỗi `STATUS_UPDATE_INTERVAL = 1.0` giây:
     - Coordinator gọi `bank.expire_stale_lock()`; nếu `time.time() >= _lock_expires_at`, thu hồi khoá (`LOCK_EXPIRED`), chuyển quyền cho node kế tiếp trong hàng đợi FIFO (tăng `fencing_token`, mở lease 15.0s mới) và gửi `GRANT`.
     - Mỗi node gọi `_check_local_lease_expiry()` để cập nhật đếm ngược `lease_remaining` mỗi giây; khi quá `_lease_deadline` mà không có giao dịch đang chạy, node tự thoát về `IDLE`, gọi `release_lock()` (nếu cần), ẩn số dư và hiển thị `"Hết thời gian nhàn rỗi (15s), đã tự rời miền găng"`.
   - Ngoài ra, khi đóng cửa sổ (`shutdown()`), nếu node đang ở `"GRANTED"`, runtime tự trả khoá (`release_lock()`) trước khi dừng dịch vụ.

## 5. Rút vượt số dư
1. Node phải đang ở trong miền găng (`GRANTED`); sau khi đọc số dư từ DB, phát hiện `balance < amount`.
2. Giao dịch bị từ chối ngay, ghi log `WITHDRAW_REJECT` và hiển thị lỗi trên UI (`"Rút <amount> thất bại (số dư không đủ hoặc số tiền không hợp lệ)"`). Không tạo bản ghi trong bảng `transactions` và không gửi `BALANCE_CHANGED`.
3. Node **vẫn giữ quyền trong miền găng** và vẫn gửi `RENEW_LOCK` để gia hạn trượt lease thêm 15.0 giây, cho phép người dùng nhập số tiền khác hoặc bấm **"Rời miền găng"**.

## 6. Node giữ quyền bị crash và đổi coordinator giữa chừng
- **Node giữ quyền bị crash**: Khi không có giao dịch nào gửi `RENEW_LOCK`, sau khi lease 15 giây hết hạn, vòng kiểm tra 1 giây của coordinator gọi `expire_stale_lock()`, ghi log `LOCK_EXPIRED` và cấp `GRANT` kèm token mới cho node kế tiếp trong hàng đợi FIFO. DB chỉ từ chối token cũ sau khi `fund.fencing_token` đã được nâng lên bởi một giao dịch mang token mới; chỉ cấp quyền mới chưa đủ để chặn ghi trễ.
- **Đổi coordinator giữa chừng**: Coordinator mới gọi `sync_from_db()` để khôi phục trạng thái khoá nếu DB truy cập được; các node ở trạng thái `REQUESTING` hoặc `QUEUED` tự động gửi lại `REQUEST` cho coordinator mới và `request_lock()` tránh thêm trùng ID vào hàng đợi. Coordinator cũ cũng có thể ghi trạng thái khóa rỗng khi hạ vai trò, nên việc khôi phục không bảo đảm trong mọi thứ tự chuyển vai trò.
