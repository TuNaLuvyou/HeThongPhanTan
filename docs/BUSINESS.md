# Nghiệp vụ Hệ thống (BUSINESS)

## 1. Bài toán
- Hệ thống được thiết kế cho 6 máy trạm cùng nạp/rút một quỹ chung; không cần mở đủ 6 máy mới hoạt động.
- Nếu nhiều máy ghi cùng lúc thì mất cập nhật, nên cần loại trừ tương hỗ: tại một thời điểm chỉ một node được truy cập số dư.

## 2. Tác nhân
- **Node**: Người dùng trên một máy trạm, định danh bằng ID từ 0 đến 5.
- **Coordinator**: Vai trò tạm thời của một node (node có ID lớn nhất còn hoạt động trong nhóm đã kết nối, được bầu bằng Bully; cấp quyền truy cập cho các node khác).

## 2a. Khởi động và gia nhập
- Node mở server và chạy Bully ngay ở trạng thái chờ (`IDLE`, chưa xác định coordinator). Bầu chọn chỉ bắt đầu khi phát hiện thành viên kết nối (`PEER_JOINED`) hoặc sau khi hết thời gian chờ `COORDINATOR_SILENCE_TIMEOUT` (6 giây) mà vẫn chưa có coordinator (`WATCHDOG`).
- TCP tự kết nối các IP/port trong `config.json` ở nền ngay khi mở ứng dụng, thử lại peer chưa mở sau 5 giây; không cần tham số `--join` và không chờ các lần kết nối hoàn tất trước khi chạy Bully.
- Các thành viên trao đổi ID và địa chỉ, rồi thống nhất coordinator theo ID. Chuyển vai trò trong ứng dụng đang chạy, không cần khởi động lại.
- Các máy cần có địa chỉ của nhau trong cấu hình và kết nối TCP thông suốt. Trước khi kết nối được với nhóm (hoặc nếu chạy riêng quá 6 giây), node có thể chưa có điều phối viên hoặc tạm thời tự làm coordinator; cần đợi vai trò ổn định trước khi giao dịch chung DB.

## 3. Quỹ chung
- Số dư lưu trong CSDL (Supabase Postgres).
- Số dư ban đầu: 10,000,000, được khởi tạo bởi `db/schema.sql` (và hằng số `INITIAL_BALANCE` trong `core/bank/service.py` khi bảng `fund` chưa có dòng).
- Ngoài bảng `fund` và `transactions`, DB còn lưu bảng `lock_state` để ghi nhận node giữ khoá, hàng đợi FIFO, `fencing_token` và thời điểm hết hạn lease nhằm phục hồi khi đổi coordinator.
- Node chỉ được đọc/hiển thị số dư thực tế và thực hiện giao dịch nạp/rút khi đang ở trong **miền găng** (được coordinator cấp quyền). Khi ở ngoài miền găng (`IDLE`/`REQUESTING`/`QUEUED`), số dư trên giao diện luôn bị ẩn (`••••••••`).

## 4. Chức năng cho người dùng
- **Xem trạng thái node**: Thẻ **VAI TRÒ HIỆN TẠI** hiển thị vai trò (`Nút bình thường` / `Điều phối viên`), ID điều phối viên hiện tại và **Trạng thái khóa** (`Không giữ` / `Đang xin quyền…` / `Đang xếp hàng…` / `Đang giữ (Xs)`), tự động cập nhật.
- **Vào miền găng**: Người dùng bấm **"Vào miền găng"** để gửi `REQUEST` tới coordinator. Nếu khoá đang rảnh, node nhận `GRANT` và vào miền găng ngay; nếu có node khác đang giữ, node nhận `QUEUED` và chờ theo thứ tự FIFO.
- **Nạp tiền / Rút tiền trong miền găng**: Khi ở trạng thái `GRANTED`, giao diện hiển thị số dư quỹ, đồng hồ đếm ngược thời gian giữ còn lại (`15s`), ô nhập số tiền và các nút **Nạp tiền**, **Rút tiền**, **Rời miền găng**. Giao dịch không có bước chờ mô phỏng; người dùng có thể nạp/rút nhiều lần liên tiếp trong cùng một phiên giữ miền găng.
- **Rời miền găng & tự động thu hồi khi nhàn rỗi**: Người dùng bấm **"Rời miền găng"** để gửi `RELEASE` trả quyền, hoặc hệ thống tự động thu hồi sau **15.0 giây nhàn rỗi** (`LOCK_LEASE_SECONDS = 15.0`) nếu không có giao dịch mới gia hạn lease (hoặc khi phát hiện `StaleFencingTokenError`). Sau khi rời miền găng, số dư bị ẩn lại thành `••••••••` và khung nhập giao dịch được thay bằng nút **"Vào miền găng"** cùng dòng trạng thái `"Bạn chưa vào miền găng"`.
- **Xem Nhật ký hoạt động**: Theo dõi kết nối thành viên, xin/được cấp/trả quyền và các giao dịch trên khung **Nhật ký hoạt động** của giao diện (`NodeRuntime._ui_log()`). Mỗi dòng nhật ký gắn tiền tố `[Nút <id>]` và được gửi (`ACTIVITY_LOG`) tới các peer đang kết nối để các node cùng quan sát hoạt động của nhau. Các sự kiện bầu chọn Bully (`ELECTION_START`, `BECOME_COORDINATOR`, `STEP_DOWN`, `COORDINATOR_FAIL`...) được `log_event()` ghi ra terminal và file `logs/node_<id>.log`, không hiện từng dòng trên UI.
- **Đồng bộ số dư giữa các máy**: Sau mỗi giao dịch thành công trong miền găng, node giữ quyền tự tải lại số dư và phát `BALANCE_CHANGED` tới các node khác (kèm cơ chế phát lại khi peer kết nối lại). Tuy nhiên, node nhận ở ngoài miền găng vẫn giữ số dư ẩn (`••••••••`) và chỉ ghi nhật ký nhắc vào miền găng để xem; số dư mới nhất sẽ được đọc từ DB khi node đó vào miền găng.
- **Giao diện tối giản bằng tiếng Việt**: Thẻ số dư làm nổi bật trạng thái ẩn/hiện (`••••••••` hoặc số dư VND), thẻ vai trò hiển thị rõ trạng thái khoá, thẻ giao dịch chuyển đổi động theo trạng thái miền găng, nhật ký có thời gian và màu phân biệt thành công/lỗi.

## 5. Quy tắc nghiệp vụ
- **Kiểm tra số dư**: Không rút vượt quá số dư hiện có; yêu cầu rút vượt số dư bị từ chối (`WITHDRAW_REJECT`) nhưng vẫn giữ quyền trong miền găng và vẫn gia hạn lease thêm 15 giây.
- **Định dạng số tiền**: Số tiền phải là số nguyên dương.
- **Ghi vết giao dịch**: Giao dịch thành công được ghi lại (node, loại DEPOSIT/WITHDRAW, số tiền, thời điểm); yêu cầu bị từ chối không tạo bản ghi giao dịch.
- **Thứ tự cấp quyền**: Các node chờ quyền được phục vụ theo thứ tự đến trước được cấp trước (FIFO).
- **Cấp quyền hai pha & Idle Timeout Lease**: Node gửi `REQUEST` khi bấm "Vào miền găng", nhận `GRANT` (kèm `fencing_token`) hoặc `QUEUED`; giữ quyền trong miền găng với thời hạn nhàn rỗi `15.0` giây (`LOCK_LEASE_SECONDS = 15.0`). Mỗi giao dịch hợp lệ hoặc bị từ chối do thiếu số dư đều gửi `RENEW_LOCK` để gia hạn trượt (sliding renewal) thêm 15.0 giây, kết thúc khi node gửi `RELEASE` hoặc hết hạn nhàn rỗi.
- **Bảo vệ ghi DB bằng Fencing Token**: Mỗi lần cấp quyền sinh `fencing_token` tăng trong trạng thái khóa; giao dịch mang token chỉ được ghi nếu token không nhỏ hơn `fund.fencing_token`. Token mới được ghi vào `fund` khi có giao dịch thành công, nên token cũ chưa chắc bị chặn ngay lúc vừa chuyển quyền nếu người giữ mới chưa ghi giao dịch.

## 6. Khi Coordinator lỗi
- Hệ thống tự phát hiện và bầu coordinator mới bằng giải thuật Bully (kèm `epoch`).
- Coordinator mới gọi `sync_from_db()` để khôi phục hàng đợi và người giữ khoá từ bảng `lock_state` khi DB truy cập được. Việc lưu/đọc trạng thái khóa có thể bị bỏ qua khi kết nối DB lỗi.
- Các node đang chờ ở trạng thái `REQUESTING` hoặc `QUEUED` khi thấy đổi coordinator sẽ tự động gửi lại `REQUEST` cho coordinator mới mà không làm trùng bản ghi trong hàng đợi FIFO.
- Trên giao diện, khung **Nhật ký hoạt động** hiển thị thông báo khi gửi `REQUEST` thất bại/quá hạn phản hồi hoặc khi gửi lại yêu cầu do đổi điều phối viên; còn khi watchdog phát hiện `COORDINATOR_FAIL`, sự kiện được ghi ra terminal/file `logs/node_<id>.log` và giao diện tự động cập nhật thẻ Vai trò / Điều phối viên.

## 7. Ngoài phạm vi
- Web app.
- Đăng nhập/phân quyền người dùng.
- Xử lý chia cắt mạng bằng quorum: hai phân vùng cô lập có thể tạm thời có hai coordinator.
- Tự chuyển sang DB dự phòng khi DB dùng chung không truy cập được.
