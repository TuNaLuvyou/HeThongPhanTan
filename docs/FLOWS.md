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
   - (a) Vòng canh của node phụ: quá `COORDINATOR_SILENCE_TIMEOUT` (6 giây, xem TECHS mục 9b) không nhận được dấu hiệu coordinator còn sống (không `HEARTBEAT`, không `COORDINATOR`) thì ghi log `COORDINATOR_FAIL` và tự bắt đầu bầu lại. Việc một peer không trả `HEARTBEAT_ACK` chỉ có nghĩa peer đó offline, không được kích hoạt bầu lại.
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
2. Coordinator cũ nhận `COORDINATOR` từ node có ID lớn hơn thì hạ vai trò xuống thành node bình thường (ghi log `STEP_DOWN`) và gọi `reset_lock()`, trong khi Coordinator mới gọi `sync_from_db()` để khôi phục trạng thái khoá/hàng đợi từ bảng `lock_state` (không bị mất dữ liệu hàng đợi).
3. Ngược lại, coordinator đang tại vị nhận `ELECTION` từ node ID thấp hơn thì KHÔNG hạ vai trò: trả `ANSWER` + `COORDINATOR` cho node kia theo lại (TECHS mục 6, FLOWS mục 2.4).
4. Đơn xin quyền còn treo ở coordinator cũ: node đang chờ phát hiện đổi coordinator sẽ tự động gửi lại `REQUEST` tới Coordinator mới (`_handle_pending_on_coordinator_change`).

## 4. Nạp/Rút
1. Node gửi `REQUEST` cho coordinator.
2. Coordinator cấp `GRANT` nếu khoá đang rảnh; nếu đang có node khác giữ thì đưa node vào hàng đợi FIFO và trả `QUEUED` ("đã nhận đơn, đang xếp hàng").
   - Coordinator dùng mutex nội bộ để kiểm tra/cập nhật người giữ quyền và FIFO; nhả mutex ngay sau đó, không giữ suốt giao dịch. Nhiều yêu cầu đến đồng thời chỉ có một node được cấp quyền ngay; thứ tự FIFO theo thứ tự vào hàng đợi, không theo ID.
3. `GRANT` hoặc `QUEUED` đều được tính là coordinator đã phản hồi; node ngừng đồng hồ phát hiện coordinator lỗi (FLOWS mục 2b). Thiếu cả hai phản hồi quá `REQUEST_REPLY_TIMEOUT` (10 giây) thì node bầu lại.
4. Node được cấp quyền tự đọc số dư từ DB, tính giá trị mới, đếm ngược 5 → 4 → 3 → 2 → 1 → 0 giây rồi mới ghi số dư (kiểm tra `fencing_token` tại SQL) và bảng `transactions`. Trong lúc đếm ngược, node định kỳ gia hạn lease mỗi `5.0s` qua `RENEW_LOCK`. Nhãn giao dịch hiển thị loại nạp/rút, số tiền và thời gian còn lại. Khi chỉ đang xếp hàng thì hiển thị chờ quyền, chưa đếm ngược. Hai nút nạp/rút của node đó bị vô hiệu hoá tới khi trả quyền; các node khác vẫn bấm xin quyền bình thường.
5. Node gửi `RELEASE` cho coordinator. Nếu bản thân node đang là coordinator thì tự giải phóng khoá trực tiếp (không gửi qua mạng cho chính mình).
6. Coordinator nhận `RELEASE`, bỏ node giữ quyền và cấp `GRANT` (kèm `fencing_token`) cho node kế tiếp trong hàng đợi FIFO (nếu gửi `GRANT` thất bại do node nhận đã tắt, Coordinator tự giải phóng và chuyển tiếp).
7. Trường hợp node giữ quyền crash mà không gửi `RELEASE`: Coordinator kiểm tra `expire_stale_lock()` định kỳ; quá hạn `LOCK_LEASE_SECONDS = 15.0s` sẽ tự thu hồi khoá và cấp cho node kế tiếp.

Sau giao dịch thành công và trả khoá, nút gửi `BALANCE_CHANGED` (kèm `version`) tới các nút khác; nếu peer offline, `peer_id` được lưu lại để phát lại khi kết nối lại (`JOIN`/`HEARTBEAT_ACK`). Nút nhận đọc lại số dư từ DB trong luồng nền, rồi cập nhật giao diện qua hàng đợi. Giao dịch thất bại không gửi thông báo; các nút nhận không gửi tiếp `BALANCE_CHANGED`. Ngoài ra, các dòng nhật ký qua `NodeRuntime._ui_log()` cũng được gắn `[Nút <id>]` và gửi qua gói tin `ACTIVITY_LOG` tới các peer đang kết nối (nút nhận chỉ hiển thị lên UI, không gửi tiếp).

> **Lưu ý cho luồng 4**: Code dùng trình tự đọc, tính, chờ mô phỏng, ghi giá trị đã tính; không dùng UPDATE kiểu `balance = balance + x`. Thời gian chờ lấy từ `TRANSACTION_DELAY` trong `main.py`; mặc định 5 giây, đặt 0 để tắt. Chờ chạy trong worker, không chặn Tkinter, heartbeat hoặc mutex quản lý FIFO. Chưa có công tắc tắt điều phối.

## 5. Rút vượt số dư
1. Sau khi nhận quyền và đọc số dư từ DB, phát hiện số dư không đủ.
2. Từ chối giao dịch ngay sau khi đọc số dư (bỏ qua 5 giây đếm ngược mô phỏng), ghi log `WITHDRAW_REJECT` và hiển thị báo lỗi trên UI.
3. Vẫn gửi `RELEASE` về cho coordinator để giải phóng khoá.

## 6. Node giữ quyền bị crash và đổi coordinator giữa chừng
- **Trạng thái**: **ĐÃ TRIỂN KHAI** — Lock Lease (`15.0s`) thu hồi khoá khi holder crash; Quorum (`>= N//2 + 1`) + Fencing Token chống Split-Brain và ghi đè cũ; `sync_from_db()` khôi phục hàng đợi từ `lock_state` và follower tự gửi lại `REQUEST` khi đổi Coordinator.
