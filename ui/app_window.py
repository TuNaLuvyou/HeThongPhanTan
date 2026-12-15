# ui/app_window.py - Thành viên 5 (Windows 1)
"""Giao diện Tkinter của một node (thread-safe qua hàng đợi sự kiện)."""

import queue
import tkinter as tk
from datetime import datetime
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from typing import Callable, Optional


class AppWindow:
    """Cửa sổ giao diện chính của một node."""

    def __init__(self, root: tk.Tk, node_id: int):
        self.root = root
        self.node_id = node_id
        self.root.title(f"Quỹ chung phân tán - Nút {node_id}")
        self.root.geometry("1100x740")
        self.root.minsize(1000, 640)
        self.root.configure(background="#F5F6F8")
        self._font = tkfont.nametofont("TkDefaultFont").actual("family")
        self._log_count = 0
        self._lock_state = "IDLE"
        self._transaction_busy = False
        self._event_queue: queue.Queue = queue.Queue()

        # Callback do main.py gắn vào sau khi khởi tạo.
        self.on_deposit: Optional[Callable[[int], None]] = None
        self.on_withdraw: Optional[Callable[[int], None]] = None
        self.on_request_lock: Optional[Callable[[], None]] = None
        self.on_release_lock: Optional[Callable[[], None]] = None

        self._build_ui()
        self._poll_queue()

    # --- Dựng giao diện (UI Layout) ---

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            "Fund.TButton", font=(self._font, 11), padding=(20, 11),
            background="#FFFFFF", foreground="#263449", borderwidth=1,
            bordercolor="#DCE2E8", focuscolor="#FFFFFF", relief="flat",
        )
        style.map("Fund.TButton", background=[("active", "#EFF3F6"), ("pressed", "#E4EAF0")])
        style.configure(
            "Deposit.Fund.TButton", background="#176B54", foreground="#FFFFFF",
            bordercolor="#176B54", focuscolor="#176B54",
        )
        style.map(
            "Deposit.Fund.TButton",
            background=[("pressed", "#104B3B"), ("active", "#125C48")],
            foreground=[("active", "#FFFFFF")],
        )
        style.configure(
            "Danger.Fund.TButton", background="#B54738", foreground="#FFFFFF",
            bordercolor="#B54738", focuscolor="#B54738",
        )
        style.map(
            "Danger.Fund.TButton",
            background=[("pressed", "#8A3227"), ("active", "#9E3B2E")],
            foreground=[("active", "#FFFFFF")],
        )
        style.configure(
            "Fund.TEntry", padding=(12, 10), fieldbackground="#FFFFFF", foreground="#172B3A",
            bordercolor="#DCE2E8", lightcolor="#DCE2E8", darkcolor="#DCE2E8",
        )
        style.map("Fund.TEntry", bordercolor=[("focus", "#176B54")])
        style.configure(
            "Fund.Vertical.TScrollbar", background="#DCE2E8", troughcolor="#FFFFFF",
            borderwidth=0, arrowsize=12,
        )

    def _build_ui(self) -> None:
        """Tạo toàn bộ widget của cửa sổ."""
        self._configure_styles()

        layout = tk.Frame(self.root, background="#F5F6F8", padx=28, pady=24)
        layout.pack(fill=tk.BOTH, expand=True)
        layout.rowconfigure(0, weight=1)
        layout.columnconfigure(0, weight=1, minsize=300)
        layout.columnconfigure(1, weight=2, minsize=580)

        self.log_column = tk.Frame(layout, background="#F5F6F8")
        self.log_column.grid(row=0, column=0, sticky="nsew", padx=(0, 20))
        self.content = tk.Frame(layout, background="#F5F6F8")
        self.content.grid(row=0, column=1, sticky="nsew")
        self._build_header()
        self._build_action_area()
        self._build_log_area()

    def _label(self, parent, text="", size=11, color="#172B3A", bold=False, **kwargs):
        """Dùng chung kiểu chữ và màu nền cho các nhãn trong ứng dụng."""
        return tk.Label(
            parent, text=text, font=(self._font, size, "bold" if bold else "normal"),
            foreground=color, background=parent.cget("background"),
            anchor="w", **kwargs,
        )

    def _card(self, parent):
        return tk.Frame(
            parent, background="#FFFFFF", padx=22, pady=20,
            highlightbackground="#E2E7EC", highlightthickness=1,
        )

    def _build_header(self) -> None:
        """Phần đầu cửa sổ: vai trò, coordinator, số dư."""
        header = tk.Frame(self.content, background="#F5F6F8")
        header.pack(fill=tk.X, pady=(0, 22))
        heading = tk.Frame(header, background="#F5F6F8")
        heading.pack(side=tk.LEFT)
        self._label(heading, "Quỹ chung", size=24, bold=True).pack(anchor="w")
        self._label(heading, "Hệ thống quỹ phân tán", color="#697586").pack(anchor="w", pady=(4, 0))
        tk.Label(
            header, text=f"NÚT {self.node_id:02d}", background="#E8EDF2",
            foreground="#435469", font=(self._font, 10, "bold"), padx=14, pady=8,
        ).pack(side=tk.RIGHT)

        overview = tk.Frame(self.content, background="#F5F6F8")
        overview.pack(fill=tk.X, pady=(0, 16))
        overview.columnconfigure(0, weight=3, uniform="overview")
        overview.columnconfigure(1, weight=2, uniform="overview")

        balance_card = self._card(overview)
        balance_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self._label(balance_card, "SỐ DƯ QUỸ", size=10, color="#697586", bold=True).pack(anchor="w")
        balance_row = tk.Frame(balance_card, background="#FFFFFF")
        balance_row.pack(fill=tk.X, pady=(10, 8))
        self.balance_var = tk.StringVar(value="••••••••")
        self._label(
            balance_row, size=32, bold=True, color="#176B54", textvariable=self.balance_var,
        ).pack(side=tk.LEFT)
        self._label(balance_row, "VND", size=10, color="#697586").pack(side=tk.LEFT, padx=(8, 0), anchor="s", pady=7)
        self.updated_var = tk.StringVar(value="Vào miền găng để xem số dư")
        self._label(balance_card, size=10, color="#697586", textvariable=self.updated_var).pack(anchor="w")

        status_card = self._card(overview)
        status_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self._label(status_card, "VAI TRÒ HIỆN TẠI", size=10, color="#697586", bold=True).pack(anchor="w")
        self.role_var = tk.StringVar(value="Nút bình thường")
        self.role_label = self._label(status_card, size=15, bold=True, textvariable=self.role_var)
        self.role_label.pack(anchor="w", pady=(12, 10))
        self.coordinator_var = tk.StringVar(value="Điều phối viên: chưa xác định")
        self._label(status_card, size=10, color="#697586", textvariable=self.coordinator_var).pack(anchor="w")
        self.lock_status_var = tk.StringVar(value="Trạng thái khóa: Không giữ")
        self.lock_status_label = self._label(
            status_card, size=10, color="#697586", bold=True, textvariable=self.lock_status_var,
        )
        self.lock_status_label.pack(anchor="w", pady=(6, 0))

    def _build_action_area(self) -> None:
        """Khu vực vào/rời miền găng, nhập số tiền và bấm Nạp/Rút."""
        action_frame = self._card(self.content)
        action_frame.pack(fill=tk.X, pady=(0, 22))

        action_header = tk.Frame(action_frame, background="#FFFFFF")
        action_header.pack(fill=tk.X)
        self._label(action_header, "Giao dịch", size=14, bold=True).pack(side=tk.LEFT)
        self.lease_var = tk.StringVar(value="")
        self.lease_label = self._label(
            action_header, size=10, color="#176B54", bold=True, textvariable=self.lease_var,
        )

        # Vùng nội dung động thay đổi theo trạng thái miền găng.
        self.action_body = tk.Frame(action_frame, background="#FFFFFF")
        self.action_body.pack(fill=tk.X)

        self.request_lock_button = ttk.Button(
            self.action_body, text="Vào miền găng", style="Deposit.Fund.TButton",
            command=self._handle_request_lock,
        )

        self.critical_frame = tk.Frame(self.action_body, background="#FFFFFF")
        self.amount_label = self._label(
            self.critical_frame, "Số tiền (VND)", size=10, color="#697586",
        )
        self.amount_label.pack(anchor="w", pady=(14, 7))

        controls = tk.Frame(self.critical_frame, background="#FFFFFF")
        controls.pack(fill=tk.X)
        controls.columnconfigure(0, weight=1)
        self.amount_entry = ttk.Entry(controls, style="Fund.TEntry", width=14, font=(self._font, 14))
        self.amount_entry.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        self.amount_entry.bind("<KeyRelease>", self._format_amount_entry)
        self.deposit_button = ttk.Button(
            controls, text="Nạp tiền", style="Deposit.Fund.TButton", command=self._handle_deposit,
        )
        self.deposit_button.grid(row=0, column=1, padx=(0, 8))
        self.withdraw_button = ttk.Button(
            controls, text="Rút tiền", style="Fund.TButton", command=self._handle_withdraw,
        )
        self.withdraw_button.grid(row=0, column=2)

        self.hint_label = self._label(
            self.critical_frame, "Nhập số nguyên dương, ví dụ: 100000", size=10, color="#697586",
        )
        self.hint_label.pack(anchor="w", pady=(9, 0))

        bottom_row = tk.Frame(action_frame, background="#FFFFFF")
        bottom_row.pack(fill=tk.X, pady=(12, 0))
        self.transaction_status_var = tk.StringVar(value="Bạn chưa vào miền găng")
        self.transaction_status_label = self._label(
            bottom_row, size=11, color="#697586", bold=True,
            textvariable=self.transaction_status_var, wraplength=400,
        )
        self.transaction_status_label.pack(side=tk.LEFT, anchor="w")
        self.release_lock_button = ttk.Button(
            bottom_row, text="Rời miền găng", style="Danger.Fund.TButton",
            command=self._handle_release_lock,
        )

        self._set_lock_state("IDLE")

    def _build_log_area(self) -> None:
        """Cột nhật ký bên trái, kéo dài theo chiều cao cửa sổ."""
        log_header = tk.Frame(self.log_column, background="#F5F6F8")
        log_header.pack(fill=tk.X, pady=(0, 10))
        self._label(log_header, "Nhật ký hoạt động", size=13, bold=True).pack(side=tk.LEFT)
        self.log_count_var = tk.StringVar(value="0 sự kiện")
        self._label(log_header, size=10, color="#697586", textvariable=self.log_count_var).pack(side=tk.RIGHT)

        log_frame = tk.Frame(
            self.log_column, background="#FFFFFF", highlightbackground="#E2E7EC", highlightthickness=1,
        )
        log_frame.pack(fill=tk.BOTH, expand=True)
        self.log_text = tk.Text(
            log_frame, width=30, height=1, state=tk.DISABLED, wrap=tk.WORD,
            background="#FFFFFF", foreground="#435469", font=(self._font, 10),
            borderwidth=0, highlightthickness=0, padx=16, pady=12,
            spacing1=3, spacing3=7, selectbackground="#DDEDE7", selectforeground="#172B3A",
        )
        scrollbar = ttk.Scrollbar(
            log_frame, orient=tk.VERTICAL, command=self.log_text.yview, style="Fund.Vertical.TScrollbar",
        )
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self.log_text.pack(fill=tk.BOTH, expand=True)
        self.log_text.tag_configure("time", foreground="#8993A1")
        self.log_text.tag_configure("success", foreground="#176B54")
        self.log_text.tag_configure("error", foreground="#B54738")

    # --- Hàng đợi sự kiện (Thread-safe Event Queue) ---

    def post_event(self, kind: str, payload=None) -> None:
        """Đẩy sự kiện vào hàng đợi để luồng chính vẽ lại giao diện."""
        self._event_queue.put((kind, payload))

    def _poll_queue(self) -> None:
        """Lấy hết sự kiện đang chờ và vẽ lên giao diện, rồi hẹn lần sau."""
        try:
            while True:
                kind, payload = self._event_queue.get_nowait()
                self._apply_event(kind, payload)
        except queue.Empty:
            pass

        self.root.after(100, self._poll_queue)

    def _hide_balance(self) -> None:
        """Ẩn số dư quỹ khi nút không giữ quyền miền găng."""
        self.balance_var.set("••••••••")
        self.updated_var.set("Vào miền găng để xem số dư")

    def _apply_transaction_busy(self, is_busy: bool) -> None:
        """Khóa hoặc mở khóa các nút thao tác trong miền găng."""
        self._transaction_busy = bool(is_busy)
        state = "disabled" if self._transaction_busy else "normal"
        self.deposit_button.configure(state=state)
        self.withdraw_button.configure(state=state)
        self.release_lock_button.configure(state=state)

    def _set_lock_state(self, lock_state: str) -> None:
        """Chuyển đổi giao diện theo trạng thái miền găng (IDLE/REQUESTING/QUEUED/GRANTED)."""
        normalized = str(lock_state).upper()
        if normalized not in ("IDLE", "REQUESTING", "QUEUED", "GRANTED"):
            normalized = "IDLE"

        self._lock_state = normalized

        if normalized == "GRANTED":
            self.request_lock_button.pack_forget()
            if not self.critical_frame.winfo_manager():
                self.critical_frame.pack(fill=tk.X)
            if not self.lease_label.winfo_manager():
                self.lease_label.pack(side=tk.RIGHT)
            self.lock_status_var.set("Trạng thái khóa: Đang giữ")
            self.lock_status_label.configure(foreground="#176B54")
            if not self.release_lock_button.winfo_manager():
                self.release_lock_button.pack(side=tk.RIGHT)
            if not self.lease_var.get():
                self.lease_var.set("Thời gian giữ còn lại: --")
            self.lease_label.configure(foreground="#176B54")
            self._apply_transaction_busy(self._transaction_busy)
            return

        # Ngoài miền găng: ẩn toàn bộ vùng nhập giao dịch và ẩn số dư.
        self._transaction_busy = False
        self.critical_frame.pack_forget()
        self.release_lock_button.pack_forget()
        self.lease_label.pack_forget()
        self.lease_var.set("")
        if not self.request_lock_button.winfo_manager():
            self.request_lock_button.pack(anchor="w", pady=(14, 0))

        if normalized == "IDLE":
            self.request_lock_button.configure(state="normal")
            self.lock_status_var.set("Trạng thái khóa: Không giữ")
            self.lock_status_label.configure(foreground="#697586")
        elif normalized == "REQUESTING":
            self.request_lock_button.configure(state="disabled")
            self.lock_status_var.set("Trạng thái khóa: Đang xin quyền…")
            self.lock_status_label.configure(foreground="#B45309")
        else:
            self.request_lock_button.configure(state="disabled")
            self.lock_status_var.set("Trạng thái khóa: Đang xếp hàng…")
            self.lock_status_label.configure(foreground="#B45309")

        self._hide_balance()

    def _apply_event(self, kind: str, payload) -> None:
        """Áp dụng một sự kiện lên widget tương ứng."""
        if kind == "log":
            self._append_log(str(payload))
        elif kind == "role":
            self.role_var.set(str(payload))
            self.role_label.configure(foreground="#176B54" if payload == "Điều phối viên" else "#172B3A")
        elif kind == "coordinator":
            self.coordinator_var.set(f"Điều phối viên: {payload}")
        elif kind == "balance":
            self.balance_var.set(str(payload))
            self.updated_var.set(f"Cập nhật lúc {datetime.now():%H:%M:%S}")
        elif kind == "balance_hidden":
            self._hide_balance()
        elif kind == "lock_state":
            self._set_lock_state(str(payload))
        elif kind == "lease_remaining":
            if self._lock_state != "GRANTED":
                return
            seconds = max(0, int(payload)) if payload is not None else 0
            color = "#B54738" if seconds <= 5 else "#176B54"
            self.lock_status_var.set(f"Trạng thái khóa: Đang giữ ({seconds}s)")
            self.lock_status_label.configure(foreground=color)
            self.lease_var.set(f"Thời gian giữ còn lại: {seconds}s")
            self.lease_label.configure(foreground=color)
        elif kind == "transaction_status":
            text = str(payload)
            self.transaction_status_var.set(text)
            lowered = text.lower()
            if any(word in lowered for word in ("lỗi", "thất bại", "không đủ", "hết hạn", "mất quyền")):
                color = "#B54738"
            elif text == "Bạn chưa vào miền găng":
                color = "#697586"
            else:
                color = "#176B54"
            self.transaction_status_label.configure(foreground=color)
        elif kind == "transaction_busy":
            self._apply_transaction_busy(bool(payload))

    def _append_log(self, line: str) -> None:
        """Thêm một dòng vào cuối Nhật ký hoạt động."""
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, f"{datetime.now():%H:%M:%S}   ", "time")
        lowered = line.lower()
        tag = "error" if any(word in lowered for word in ("lỗi", "thất bại", "không đủ")) else ""
        if not tag and "thành công" in lowered:
            tag = "success"
        self.log_text.insert(tk.END, line + "\n", tag)
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)
        self._log_count += 1
        self.log_count_var.set(f"{self._log_count} sự kiện")

    # --- Thao tác giao dịch (User Actions) ---

    @staticmethod
    def _cursor_after_digits(formatted: str, digit_count: int) -> int:
        seen = 0
        cursor = 0
        for idx, ch in enumerate(formatted):
            if seen >= digit_count:
                break
            if ch.isdigit():
                seen += 1
            cursor = idx + 1
        return cursor

    def _format_amount_entry(self, _event=None) -> None:
        """Tự động định dạng dấu chấm phân cách hàng nghìn khi nhập số tiền."""
        text = self.amount_entry.get()
        cursor = self.amount_entry.index(tk.INSERT)
        digits_before = sum(1 for ch in text[:cursor] if ch.isdigit())

        digits = "".join(ch for ch in text if ch.isdigit())
        formatted = f"{int(digits):,}".replace(",", ".") if digits else ""
        if formatted != text:
            self.amount_entry.delete(0, tk.END)
            self.amount_entry.insert(0, formatted)

        self.amount_entry.icursor(self._cursor_after_digits(formatted, digits_before))

    def _get_amount(self) -> Optional[int]:
        """Đọc số tiền từ ô nhập. Trả về None nếu không hợp lệ."""
        text = self.amount_entry.get().strip().replace(".", "")
        if text.isdigit():
            amount = int(text)
            if amount > 0:
                return amount

        messagebox.showerror("Lỗi", "Số tiền phải là số nguyên dương.")
        return None

    def _submit_transaction(
        self, action_label: str, callback: Optional[Callable[[int], None]]
    ) -> None:
        """Kiểm tra số tiền và chuyển yêu cầu nạp/rút tới callback đã gắn."""
        amount = self._get_amount()
        if amount is None:
            return

        if callback is None:
            self._append_log(f"[Giao diện] Yêu cầu {action_label} {amount:,} (chưa tích hợp)")
            return

        callback(amount)

    def _handle_request_lock(self) -> None:
        """Xử lý khi người dùng bấm nút Vào miền găng."""
        if self.on_request_lock is None:
            self._append_log("[Giao diện] Yêu cầu vào miền găng (chế độ xem trước, chưa tích hợp)")
            return
        self.on_request_lock()

    def _handle_release_lock(self) -> None:
        """Xử lý khi người dùng bấm nút Rời miền găng."""
        if self.on_release_lock is None:
            self._append_log("[Giao diện] Yêu cầu rời miền găng (chưa tích hợp)")
            return
        self.on_release_lock()

    def _handle_deposit(self) -> None:
        self._submit_transaction("nạp", self.on_deposit)

    def _handle_withdraw(self) -> None:
        self._submit_transaction("rút", self.on_withdraw)


# --- Chạy độc lập (Standalone) ---

def run_standalone(node_id: int = 0) -> None:
    """Chạy riêng giao diện để kiểm thử mà không cần mạng hay DB."""
    root = tk.Tk()
    app = AppWindow(root, node_id)

    app.post_event("log", f"Giao diện khởi động cho nút {node_id} (chế độ xem trước)")
    app.post_event("role", "Nút bình thường")
    app.post_event("coordinator", "chưa xác định")
    app.post_event("lock_state", "IDLE")
    app.post_event("balance_hidden")
    app.post_event("transaction_status", "Bạn chưa vào miền găng")

    root.mainloop()


if __name__ == "__main__":
    run_standalone(0)
