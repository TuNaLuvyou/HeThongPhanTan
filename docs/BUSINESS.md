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
- Số dư ban đầu: 10,000,000, được khởi tạo bởi `db/schema.sql` (và hằng số `INITIAL_BALANCE` trong `core/bank_service.py` khi bảng `fund` chưa có dòng).
- Trong giao dịch nạp/rút, node phải được coordinator cấp quyền trước khi đọc, tính và ghi số dư. Đọc số dư chỉ để hiển thị trên giao diện không xin khoá và không thay đổi quỹ.

## 4. Chức năng cho người dùng
- **Xem trạng thái node**: Vai trò (`Nút bình thường` / `Điều phối viên`), ID điều phối viên hiện tại, tự động cập nhật.
- **Nạp tiền**: Gửi yêu cầu xin quyền và nạp tiền vào quỹ.
- **Rút tiền**: Gửi yêu cầu xin quyền và rút tiền từ quỹ.
- **Xem Nhật ký hoạt động**: Theo dõi kết nối thành viên, xin/được cấp/trả quyền và các giao dịch trên khung **Nhật ký hoạt động** của giao diện (`NodeRuntime._ui_log()`). Mỗi dòng nhật ký gắn tiền tố `[Nút <id>]` và được gửi (`ACTIVITY_LOG`) tới các peer đang kết nối để các node cùng quan sát hoạt động của nhau. Các sự kiện bầu chọn Bully (`ELECTION_START`, `BECOME_COORDINATOR`, `STEP_DOWN`, `COORDINATOR_FAIL`...) được `log_event()` ghi ra terminal và file `logs/node_<id>.log`, không hiện từng dòng trên UI.
- **Đồng bộ số dư giữa các máy**: sau giao dịch thành công, node thông báo để các node khác đọc lại số dư từ DB. Node không nhận được thông báo có thể còn hiển thị số dư cũ; khi mở lại ứng dụng sẽ đọc số dư hiện tại.
- **Giao diện tối giản bằng tiếng Việt**: số dư được làm nổi bật, hiển thị vai trò và điều phối viên; nhật ký có thời gian và màu phân biệt thành công/lỗi.
- **Quan sát giao dịch**: sau khi được cấp quyền và đọc số dư, nạp/rút hợp lệ có thời gian mô phỏng 5 giây với đếm ngược trên giao diện (riêng rút vượt số dư bị từ chối ngay sau khi đọc số dư, bỏ qua 5 giây đếm ngược rồi vẫn gửi `RELEASE` trả khoá). Node khác có thể xin quyền và thấy trạng thái xếp hàng; node đang giao dịch không nhận thêm thao tác nạp/rút tới khi hoàn tất.

## 5. Quy tắc nghiệp vụ
- **Kiểm tra số dư**: Không rút vượt quá số dư hiện có.
- **Định dạng số tiền**: Số tiền phải là số nguyên dương.
- **Ghi vết giao dịch**: Giao dịch thành công được ghi lại (node, loại DEPOSIT/WITHDRAW, số tiền, thời điểm); yêu cầu bị từ chối không tạo bản ghi giao dịch.
- **Thứ tự cấp quyền**: Các node chờ quyền được phục vụ theo thứ tự đến trước được cấp trước (FIFO).
- **Cấp quyền tập trung**: node gửi `REQUEST`, coordinator trả `GRANT` nếu rảnh hoặc `QUEUED` nếu phải đợi; node thực hiện giao dịch rồi gửi `RELEASE`.

## 6. Khi Coordinator lỗi
- Hệ thống tự phát hiện và bầu coordinator mới bằng giải thuật Bully.
- Trên giao diện, khung **Nhật ký hoạt động** hiển thị thông báo khi gửi `REQUEST` thất bại/quá hạn phản hồi hoặc khi đơn xin quyền đang chờ bị huỷ do đổi điều phối viên; còn khi node đang rảnh mà watchdog phát hiện `COORDINATOR_FAIL`, sự kiện được ghi ra terminal/file `logs/node_<id>.log` và giao diện tự động cập nhật thẻ Vai trò / Điều phối viên.
- Khi đổi coordinator, đơn xin quyền đang chờ bị huỷ và người dùng cần bấm lại. Bầu lại coordinator chưa giải quyết đầy đủ giao dịch đang chạy hoặc node giữ quyền bị crash; xem [giới hạn kiểm thử](TESTING.md#5-giới-hạn-cần-ghi-nhận).

## 7. Ngoài phạm vi
- Web app.
- Đăng nhập/phân quyền người dùng.
- Phân mảnh mạng (hai coordinator cùng lúc).
- Mất gói tin giữa đường.
