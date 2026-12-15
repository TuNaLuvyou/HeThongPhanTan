# Kiểm thử hệ thống quỹ chung

## 1. Bộ test tự động

Tại thư mục gốc dự án, sau khi kích hoạt venv và cài `requirements.txt`:

```bash
python -m unittest discover -s tests
```

Trên macOS ngoài venv, thay `python` bằng `python3`.

| File | Số test | Phạm vi |
|---|---:|---|
| `tests/test_bully.py` | 21 | Bầu chọn trên mạng giả lập, heartbeat, chuyển vai trò, dừng node, bỏ công bố ID thấp đến trễ, hỏi lại node ID cao mở lại giữa cuộc bầu, nhường quyền qua HEARTBEAT |
| `tests/test_lock_flow.py` | 11 | Quy trình miền găng 2 pha (`on_request_lock` → `GRANT` → nạp/rút giữ khoá → `on_release_lock`), FIFO, rút bị từ chối vẫn giữ khoá, chặn giao dịch ngoài miền găng, tự gửi lại `REQUEST` khi đổi điều phối viên, trả `GRANT` lạc, phát hiện mất phản hồi |
| `tests/test_balance_sync.py` | 9 | Phát `BALANCE_CHANGED` sau giao dịch thành công trong miền găng, bỏ qua giao dịch lỗi, giữ ẩn số dư ở node ngoài miền găng và chỉ làm mới khi ở `GRANTED`, retry gửi, kết nối đọc DB riêng và TCP khi rảnh |
| `tests/test_startup.py` | 7 | Gắn callback `on_request_lock`/`on_release_lock`/`on_deposit`/`on_withdraw` và khởi tạo `IDLE`/`balance_hidden`, Bully chạy trước khi kết nối xong, thử lại peer offline, bỏ qua peer đã kết nối, đóng node dừng thử lại và đường gửi ngược |
| `tests/test_membership.py` | 9 | TCP thật: tự kết nối theo cấu hình không cần join, node mở sau, ID cao/thấp gia nhập, phát hiện mesh, bầu lại, kết nối lại, log UI hai phía, `JOIN` trước khi gắn handler và coordinator cũ mở lại giữa cuộc bầu |
| `tests/test_concurrent_access.py` | 3 | Nhiều luồng xin quyền đồng thời chỉ cấp một node, giữ FIFO khi trả quyền đồng thời có yêu cầu mới, bỏ qua trả quyền sai người |
| `tests/test_transaction_delay.py` | 9 | Nạp/rút liên tiếp ngay trong miền găng, gia hạn trượt `RENEW_LOCK` (15s) cho giao dịch hợp lệ lẫn rút thiếu số dư, thu hồi hết hạn nhàn rỗi (`_check_local_lease_expiry` & `expire_stale_lock`), `StaleFencingTokenError`, `release_lock_access`, ẩn/hiện số dư theo miền găng, `GRANT` lặp và xếp hàng đồng thời |
| `tests/test_resilience.py` | 9 | Gia hạn & hết hạn lease, `StaleFencingTokenError` & nhiều giao dịch cùng `fencing_token` (`<= %s`), chống trùng `request_lock` trong hàng đợi, `sync_from_db`, `epoch`, phát lại `BALANCE_CHANGED` và thu hồi khi gửi `GRANT` thất bại |

Bộ test tự động gồm **78 test** (chạy bằng `python -m unittest discover -s tests`), không mở giao diện và không truy cập DB thật; test mạng dùng `socketpair()` và TCP localhost. Hết hạn lease nhàn rỗi và fencing token được kiểm tra bằng đồng hồ/DB giả lập để chạy nhanh mà không phải chờ 15 giây trong mỗi test. Chưa xác nhận Supabase và kết nối ứng dụng đầy đủ trên nhiều máy qua ZeroTier trong bộ test tự động này.

## 2. Điều kiện trước khi thử nhiều máy

- Các máy dùng cùng phiên bản mã nguồn và danh sách IP/port các node cần kết nối trong `config.json`. Mỗi máy chỉ cần chạy `--id`; TCP tự nối các địa chỉ cấu hình trong nền.
- Mỗi máy có node ID riêng, IP trong cấu hình là IP ZeroTier thực tế của máy đó.
- Thiết bị đã được duyệt trong cùng mạng ZeroTier; firewall cho phép Python nhận kết nối TCP ở cổng cấu hình của node.
- Từng máy đã cài Python, Tkinter và `requirements.txt`, tạo `.env` riêng với `DATABASE_URL` trỏ cùng DB Supabase.
- Đã chạy `db/schema.sql` để tạo dữ liệu cần thiết. Không chạy các lệnh xoá/reset dữ liệu nếu chưa chủ động muốn làm lại quỹ.

Cấu hình hiện tại (bỏ ĐạtWindow): nút `0` ĐạtMac (`10.130.28.199:3000`), nút `1` Hùng (`10.130.28.237:3001`), nút `2` Thuận (`10.130.28.64:3002`), nút `3` Thế (`10.130.28.175:3003`), nút `4` Đoàn (`10.130.28.127:3004`), nút `5` Trường (`10.130.28.50:3005`). Có thể bật số lượng nút tùy ý; cần ít nhất 2 nút để thử kết nối.

## 3. Chạy thử

macOS (nút 0, ĐạtMac):

```bash
python3 main.py --id 0
```

Linux (nút 2, Thuận):

```bash
python3 main.py --id 2
```

Sau khi node 2 tại `10.130.28.64` đã chạy, có thể kiểm tra cổng từ Windows:

```powershell
Test-NetConnection 10.130.28.64 -Port 3002
```

Mong đợi `TcpTestSucceeded: True`. Điều này xác nhận cổng TCP truy cập được; vẫn cần đối chiếu điều phối viên trên hai giao diện.

## 4. Kịch bản demo

Gọi số dư trước khi thử là `B`. Dùng giá trị thực tế trong DB, không giả định quỹ luôn còn 10 triệu.

| Thao tác | Kết quả mong đợi |
|---|---|
| Mở node 0 trước, sau đó mở node 2, mỗi máy chỉ dùng `--id` | Node 0 khởi đầu ở trạng thái chờ (`IDLE`, số dư ẩn `••••••••`, hiện nút `"Vào miền găng"`); TCP tự kết nối, hai phía hiện log kết nối `[Nút <id>]`, cả hai theo node 2 khi vai trò ổn định |
| Mở node 2 trước, sau đó mở node 0, mỗi máy chỉ dùng `--id` | Node 0 tự kết nối và theo điều phối viên 2; máy cũ không cần khởi động lại |
| Node 0 bấm **"Vào miền găng"** khi khoá rảnh | Node 0 nhận `GRANT`, thẻ vai trò chuyển `Trạng thái khóa: Đang giữ (15s)`, thẻ giao dịch mở khung nạp/rút/rời miền găng kèm đồng hồ `Thời gian giữ còn lại: 15s`, thẻ số dư hiển thị giá trị `B` từ DB |
| Trong miền găng, node 0 nạp 100000 rồi rút 50000 liên tiếp | Cả hai giao dịch không có bước chờ mô phỏng, DB cập nhật lần lượt `B + 100000` rồi `B + 50000`, đếm ngược lease tự gia hạn lại `15s` sau mỗi giao dịch; node 2 ở ngoài miền găng nhận `BALANCE_CHANGED` nhưng vẫn ẩn số dư (`••••••••`) và chỉ hiện log nhắc vào miền găng |
| Node 0 bấm **"Rời miền găng"**, sau đó node 2 bấm **"Vào miền găng"** | Node 0 trở về `IDLE`, số dư ẩn lại thành `••••••••`, dòng trạng thái trở về `"Bạn chưa vào miền găng"`; node 2 nhận `GRANT` và thấy số dư mới `B + 50000` |
| Node 0 đang trong miền găng, node 2 bấm **"Vào miền găng"** | Node 2 chuyển `Trạng thái khóa: Đang xếp hàng…` (`QUEUED`); khi node 0 bấm **"Rời miền găng"** (hoặc hết hạn nhàn rỗi 15s), node 2 tự động nhận `GRANT` và mở khung giao dịch |
| Nhập 0, số âm hoặc chữ khi đang trong miền găng | Ô nhập tiền (`_format_amount_entry`) tự lọc bỏ chữ và dấu `-` ngay khi gõ; bấm Nạp/Rút khi ô trống hoặc giá trị `0` sẽ hiện hộp thoại lỗi (`messagebox.showerror`), không ghi giao dịch |
| Rút vượt số dư trong miền găng | Giao dịch bị từ chối (`WITHDRAW_REJECT`); node vẫn giữ miền găng và gia hạn trượt lease 15s để nhập lại số tiền khác hoặc bấm **"Rời miền găng"** |
| Để node giữ miền găng nhàn rỗi quá 15 giây (không bấm Nạp/Rút) | Coordinator thu hồi khoá (`expire_stale_lock()`), cấp cho node đang xếp hàng (nếu có); node hết hạn tự rời về `IDLE`, ẩn số dư (`••••••••`) và hiện `"Hết thời gian nhàn rỗi (15s), đã tự rời miền găng"` |
| Đóng node 2 khi node 0 đang `QUEUED` hoặc đang giữ miền găng | Node 0 phát hiện mất điều phối viên và bầu lại; nếu node 0 đang chờ (`REQUESTING`/`QUEUED`) sẽ tự gửi lại `REQUEST` tới điều phối viên mới |
| Mở lại node 2 chỉ với `--id 2` | TCP tự kết nối lại, node 2 trở thành điều phối viên, node 0 hạ vai trò và node 2 đồng bộ trạng thái khoá từ DB (`sync_from_db()`) |
| Đóng cửa sổ ngay trong lúc giữ miền găng hoặc kết nối/bầu chọn | Nếu đang giữ miền găng, node trả khoá (`RELEASE`) trước khi dừng và không tự hoạt động lại sau khi đã dừng |
| Mở hai node với cấu hình địa chỉ đúng, không truyền `--join` | Các node tự kết nối trong nền và thống nhất coordinator; không phải đợi đủ tất cả địa chỉ cấu hình online |

Để xem riêng bố cục giao diện: `python -m ui.app_window`. Chế độ này khởi đầu ở `IDLE` (số dư ẩn `••••••••`, nút `"Vào miền găng"`), không chạy Bully, không truy cập DB và không thực hiện nạp/rút thật.

`logs/` và `__pycache__/` có thể xuất hiện lại sau khi chạy ứng dụng hoặc kiểm thử; đây là dữ liệu sinh ra, không cần có sẵn trong repo. Các script tạm trong `logs/` đã được dọn; dùng các lệnh ở trên để chạy và kiểm thử.

## 5. Ghi nhận vận hành

- Nếu node giữ quyền bị crash, lease hết hạn sau `15.0` giây kể từ lần cấp/gia hạn cuối; coordinator kiểm tra mỗi `1.0` giây rồi gọi `expire_stale_lock()`. Ghi trễ với token cũ chỉ bị DB chặn khi `fund.fencing_token` đã được cập nhật lên token mới bằng một giao dịch thành công.
- Khi DB không truy cập được, trạng thái khóa có thể không được lưu hoặc khôi phục; bộ test tự động không xác nhận khôi phục sau lỗi DB thật. Không có DB dự phòng hay quorum khi mạng chia cắt.
- Chia cắt mạng toàn phần (hai phân vùng hoàn toàn cô lập) vẫn có thể tạo hai coordinator tạm thời trong từng phân vùng; chưa kiểm chứng bằng bài test chia cắt mạng nhiều máy thật qua ZeroTier.
- Thay đổi DB trực tiếp từ bên ngoài ứng dụng (không qua các node) không tự phát thông báo `BALANCE_CHANGED`.
- Danh sách thành viên đã phát hiện (`NetworkServer._peers`) không bị xoá khi peer mất kết nối, nên node offline vẫn được tính là thành viên ID cao trong lúc bầu chọn (chờ hết `ELECTION_ANSWER_TIMEOUT` mới tự phong).
- Ghi lại lỗi terminal, vai trò/điều phối viên trên từng cửa sổ và file `logs/node_<id>.log` để đối chiếu. Không chia sẻ `.env` hoặc mật khẩu trong báo cáo.
