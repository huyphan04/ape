# Hướng dẫn sử dụng APE (Autonomous Project Executor)

Tài liệu này hướng dẫn cách cấu hình, khởi chạy và sử dụng **APE v2.1** qua **Web Dashboard** (`http://127.0.0.1:8420`), **CLI (Client Mode)**, **CLI (Direct Mode)** và **REST/WebSocket API**.

> **Lưu ý về phiên bản**: Tài liệu bám theo mã nguồn hiện tại trong repo (`ape/`, `web/`). APE chạy bằng **Python 3.12+ stdlib thuần** (không cần cài `pip`).

---

## 1. APE là gì và hoạt động ra sao?

APE là trình thực thi project tự chủ theo chu trình:

```text
Intake (tạo project + task graph DAG)
  → Orchestrator (chọn task sẵn sàng, giữ lock, kiểm soát ngân sách)
  → Agent Runtime (6 role tuần tự qua Strata gateway / llama.cpp)
  → Execution Engine (chạy lệnh/đọc/ghi/sửa file/git trong workspace jail)
  → Evidence-gated completion (TESTING → REVIEWING → VERIFYING → COMPLETED)
```

Một task **chỉ** có thể chuyển sang `COMPLETED` sau khi đi qua `VERIFYING` và có bằng chứng kiểm chứng (`evidence`). Mọi giao diện (Web Dashboard và CLI Client Mode) đều đi qua một **Backend service** duy nhất (`python -m ape serve`).

### Các chế độ sử dụng

| Chế độ | Khi nào dùng | Cần chạy `ape serve`? |
|---|---|---|
| **Web Dashboard** | Tạo/theo dõi project trực quan, xem DAG, Inspector, logs real-time | Có |
| **CLI Client Mode** (`ape project ...`, `ape logs ...`) | Tự động hóa, script, thao tác nhanh từ terminal qua Backend API | Có |
| **CLI Direct Mode** (`ape init`, `ape run`, `ape policy`, ...) | Fallback khi không chạy Backend service | Không |

---

## 2. Yêu cầu & cấu hình

### Yêu cầu môi trường

- **Python 3.12+** (chỉ dùng thư viện chuẩn — không có bước `pip install`)
- **Git 2.55+**
- **Strata gateway** (hoặc server tương thích `llama.cpp` có `/health`, `/v1/models`, `/v1/chat/completions`)
- **Hệ điều hành**: Windows (đã kiểm chứng); POSIX dùng cùng code path nhưng chưa kiểm thử đầy đủ.

### Tạo file `.env`

Copy từ file mẫu [.env.sample](../.env.sample) tại gốc repo:

```powershell
cd E:\job\ape
copy .env.sample .env
```

Các biến môi trường chính (được nạp một lần khi import package bởi `ape/infra/envfile.py`):

| Biến | Ý nghĩa | Mặc định trong code |
|---|---|---|
| `APE_DATA_DIR` | Thư mục chứa `ape.db`, `server.token`, `agent.lock`, `config.json` | `E:\job\ape\data` |
| `APE_STRATA_URL` | Base URL của Strata gateway | `http://192.168.1.200:8080` |
| `APE_STRATA_KEY` | API key của gateway (`sk-strata-...`) | Fallback từ `strata_key_file` |
| `APE_SERVER_URL` | URL Backend API mặc định cho CLI Client Mode | `http://127.0.0.1:8420` |
| `APE_TOKEN` | Token Backend cho client (ghi đè file `server.token`) | Đọc từ `<APE_DATA_DIR>/server.token` |

### Thứ tự ưu tiên cấu hình

Từ cao xuống thấp:

1. Cờ CLI (`--strata-url`, `--strata-key`, `--api-url`, `--api-token`, `--data-dir`)
2. File `<APE_DATA_DIR>/config.json` (tùy chọn)
3. Biến môi trường của process (shell / CI)
4. File `.env` ở gốc repo
5. Giá trị mặc định trong code

Nếu không đặt `APE_STRATA_KEY`, APE sẽ đọc token `sk-strata-*` đầu tiên trong `strata_key_file` (mặc định `E:\strata_llm\api.txt`).

---

## 3. Khởi động nhanh (3 bước)

### Bước 1 — Kiểm tra Strata gateway

```powershell
cd E:\job\ape
python -m ape doctor
```

Thành công sẽ in ra `health` và danh sách model (`id`, `status`, `context`). Nếu báo `UNAVAILABLE`, kiểm tra gateway đã chạy chưa hoặc xem lại `APE_STRATA_URL` / `APE_STRATA_KEY`.

### Bước 2 — Chạy Backend service

Mở một terminal riêng để giữ server chạy nền:

```powershell
python -m ape serve --host 127.0.0.1 --port 8420
```

Server sẽ in ra:

```text
APE backend listening on http://127.0.0.1:8420
startup recovery: ...
token file: E:\job\ape\data\server.token
token: <chuỗi hex 32 ký tự>
```

- Token được lưu tại `<APE_DATA_DIR>/server.token` và **không đổi khi restart**.
- Có thể xem lại token bất kỳ lúc nào bằng lệnh:
  ```powershell
  python -m ape token
  ```
- Nhấn `Ctrl+C` để dừng server an toàn.
- Khi restart, các task bị gián đoạn (`RUNNING`, `TESTING`, `REVIEWING`, `VERIFYING`, `RECOVERING`) sẽ được tự động **re-arm** bởi startup recovery.

### Bước 3 — Mở Web Dashboard

Truy cập `http://127.0.0.1:8420/` trên trình duyệt.

1. Lần đầu mở, hộp thoại **Backend API Token** sẽ hiện ra (hoặc bấm nút **token** ở góc phải thanh trên cùng).
2. Dán token lấy từ `python -m ape token` (hoặc file `data\server.token`).
3. Bấm **Verify & Save** — Dashboard sẽ kiểm tra token qua `/api/projects` rồi lưu vào `localStorage` (`ape_token`).

---

## 4. Hướng dẫn sử dụng Web Dashboard

### Thanh trên cùng (Topbar)

- **Project pill** (`PROJECT <name> (<id>)`): hiển thị project đang được chọn.
- **Gateway pill** (`gateway`): trạng thái kết nối tới Strata gateway.
- **Connection status** (`connected` / `connecting…`): trạng thái kết nối WebSocket nhận event real-time.
- **Nút `token`**: mở modal để xem/đổi/xóa API token.

### 4.1. `Overview`

Tổng quan nhanh toàn hệ thống: các thẻ thống kê và bảng danh sách tất cả project hiện có.

### 4.2. `Projects` (`/#projects`)

Nơi tạo mới và mở project:

- **Form `NEW PROJECT`**:
  - **Name** *(bắt buộc)*: tên ngắn gọn của project (ví dụ: `my-project`).
  - **Objective** *(bắt buộc)*: mục tiêu APE cần xây dựng/thực hiện.
  - **Workspace** *(bắt buộc)*: **đường dẫn tuyệt đối** tới thư mục code của project (ví dụ: `E:\job\ape\pilot`). Execution Engine chỉ được phép thao tác trong thư mục này.
  - **Requirements (one per line)**: các yêu cầu chức năng/kỹ thuật, mỗi dòng một mục.
  - **Acceptance criteria (one per line)**: tiêu chí nghiệm thu, mỗi dòng một mục.
  - Bấm **Create project** để thực hiện intake (tạo project, lưu requirement/acceptance và sinh task khởi đầu trong DAG).
- **Bảng danh sách project**: hiển thị `ID`, `NAME`, `STATUS`, `TASKS`, `BY STATUS`. Bấm nút **open** để chọn project đó và mở chi tiết / chuyển sang theo dõi.

### 4.3. `Live Execution`

Màn hình chính để điều khiển và giám sát quá trình chạy:

1. Chọn project ở dropdown **Project**.
2. Dùng thanh công cụ điều khiển (**Control toolbar**):
   - **Start** / **Resume**: đặt `desired_state = run` và khởi động Orchestrator loop.
     *(Chỉ có **1 execution active** tại một thời điểm — start project thứ hai khi đang có project chạy sẽ trả HTTP `409`.)*
   - **Pause**: lưu checkpoint và tạm dừng ở ranh giới chu kỳ (giữa các cycle / giữa các task).
   - **Stop**: yêu cầu dừng và **ngắt ngay** request Strata đang chạy (`runner.interrupt()`). Task giữ nguyên trạng thái để có thể recover/resume sau.
   - **Recover**: chạy khôi phục thủ công (stale lock / task gián đoạn).
   - **Unblock** (trên từng task `BLOCKED` / `FAILED`): đưa task về `READY`, xóa chữ ký lỗi cũ và reset bộ đếm `calls:task:<tid>`.
3. Chuyển đổi hai chế độ xem task:
   - **Table View**: danh sách task dạng bảng kèm trạng thái và nút thao tác.
   - **DAG View**: sơ đồ phụ thuộc dạng SVG; **bấm vào bất kỳ node task nào** để mở **Inspector Drawer** bên phải (xem chi tiết task, transitions, evidence, error signatures và 20 inference call gần nhất).
4. **Event log**:
   - Lọc theo task, theo loại event (`kind`) hoặc tìm kiếm trong payload (`Search payload…`).
   - Bật **Follow logs** để tự cuộn theo event mới qua WebSocket.
   - Bấm **Refresh** để tải lại thủ công.

### 4.4. `Code & Verification`

Xem thay đổi code và bằng chứng kiểm chứng của project đang chọn:

- **Git view**: chọn `status`, `diff`, `log`, hoặc `head` (chạy qua Execution Engine bên trong workspace jail).
- **Evidence**: danh sách kết quả `test_run`, `review`, `verification`.
- **Checkpoints**: danh sách các Git commit checkpoint do Orchestrator tạo ra.

### 4.5. `System Monitoring`

Hiển thị telemetry thật từ Backend (`/api/health`, `/api/telemetry`):

- RAM sử dụng (stdlib)
- Dung lượng `ape.db` + WAL
- Tỉ lệ context (`last_prompt_tokens / max_context_tokens`)
- **Gateway**: thông tin probe từ Strata gateway
- **Inference usage (selected project)**: tổng số call, `prompt_tokens`, `completion_tokens`

> **Lưu ý**: GPU/VRAM hiện chưa được Backend API expose nên sẽ được đánh dấu trung thực là `unavailable` (không tạo số liệu giả).

### 4.6. `Settings & Policies`

Xem và tinh chỉnh giới hạn (**policy**) riêng cho từng project:

- **Budget Counters**: theo dõi mức tiêu thụ hiện tại so với giới hạn.
- **Policy Parameters**: bảng toàn bộ tham số đang có hiệu lực (giá trị mặc định + override của project).
- **Set policy value (raw / JSON)**: nhập `Key` và `Value` (hỗ trợ JSON như số, boolean) rồi bấm **Set**.

---

## 5. Hướng dẫn sử dụng CLI

### 5.1. Client Mode (gọi qua Backend API)

`--api-url` mặc định lấy từ `APE_SERVER_URL` / `config.json` (`http://127.0.0.1:8420`). Token lấy từ `APE_TOKEN` hoặc `<APE_DATA_DIR>/server.token`.

```powershell
# Kiểm tra Backend service (route duy nhất không cần token)
python -m ape status

# Kiểm tra Strata gateway thông qua Backend
python -m ape inference health

# Tạo project
python -m ape project create `
  --name my-app `
  --objective "Build a REST API service" `
  --workspace E:\path\to\workspace `
  --req "Use Python stdlib only" `
  --acc "All unit tests pass"

# Xem danh sách & chi tiết
python -m ape project list
python -m ape project status my-app

# Điều khiển thực thi
python -m ape project start my-app
python -m ape project pause my-app --reason "manual check"
python -m ape project resume my-app
python -m ape project stop my-app --reason "abort run"

# Xem event log (có thể lọc theo task, giới hạn, hoặc cursor id)
python -m ape logs my-app --limit 50
python -m ape logs my-app --task T-xxxx --after 100
# (cũng hỗ trợ dạng: python -m ape project logs my-app --limit 50)
```

### 5.2. Direct Mode (fallback không qua Backend)

Dùng khi cần thao tác trực tiếp với SQLite và Orchestrator mà không bật `ape serve`:

```powershell
# Kiểm tra gateway
python -m ape doctor

# Intake project trực tiếp
python -m ape init `
  --name taskmaster `
  --objective "<mục tiêu>" `
  --workspace E:\job\ape\pilot

# Xem / chỉnh policy cho project
python -m ape policy taskmaster
python -m ape policy taskmaster --set max_output_tokens=8192
python -m ape policy taskmaster --set max_model_calls_per_task=20

# Chạy orchestrator loop
python -m ape run taskmaster
# (tuỳ chọn: --max-tasks 5)

# Theo dõi & kiểm tra
python -m ape status taskmaster -v
python -m ape tasks taskmaster
python -m ape events taskmaster --limit 30
python -m ape verify taskmaster --command "go test ./..."
python -m ape recover taskmaster
python -m ape handoff taskmaster
```

---

## 6. Các tham số Policy thường dùng

Định nghĩa mặc định tại `ape/domain/policy.py` và lưu snapshot riêng cho từng project trong bảng `policy`:

| Policy key | Mặc định | Ý nghĩa |
|---|---|---|
| `max_output_tokens` | `4096` | Giới hạn token đầu ra mỗi lần gọi model. **Lưu ý**: nếu model có `reasoning_content`, nên tăng lên `8192` để tránh bị cắt JSON action. |
| `max_model_calls_per_task` | `12` | Số lần gọi model tối đa cho một task |
| `max_model_calls_per_project` | `400` | Tổng số lần gọi model tối đa cho cả project |
| `max_retries_per_signature` | `2` | Số lần retry tối đa cho cùng một chữ ký lỗi |
| `no_progress_threshold` | `2` | Ngưỡng phát hiện vòng lặp không tạo tiến triển |
| `max_decomposition_depth` | `3` | Độ sâu tối đa khi chia nhỏ task (`decompose`) |
| `max_tasks_per_project` | `100` | Số lượng task tối đa trong một project |
| `max_task_duration_s` | `3600` | Timeout tối đa của một task (giây) |
| `max_command_duration_s` | `900` | Timeout tối đa của một lệnh shell (giây) |
| `max_context_tokens` | `524288` | Ngân sách context tối đa |
| `temperature` | `0.2` | Nhiệt độ sinh token |
| `agent_concurrency` | `1` | Số agent chạy đồng thời (mặc định tuần tự) |
| `concurrent_inference_requests` | `1` | Số request inference đồng thời |
| `lock_stale_s` | `300` | Thời gian coi lock file là stale (giây) |
| `lock_heartbeat_s` | `15` | Chu kỳ cập nhật heartbeat lock (giây) |
| `deploy_requires_approval` | `true` | Yêu cầu phê duyệt khi deploy |

---

## 7. Vòng đời task & xử lý khi task bị `FAILED` / `BLOCKED`

Các trạng thái chính của task:

```text
PENDING → READY → RUNNING → TESTING → REVIEWING → VERIFYING → COMPLETED
                     │          │           │            │
                     └──────► FAILED / BLOCKED ◄─────────┘
```

Khi gặp project/task bị dừng hoặc kẹt:

1. Mở tab **Live Execution**, chuyển sang **Table View** hoặc **DAG View**, bấm vào task để xem trong **Inspector Drawer** (đặc biệt là `error_signatures`, `transitions`, `evidence` và `inference_calls`).
2. Nếu nguyên nhân là cắt ngắn output của model có reasoning: vào **Settings & Policies** tăng `max_output_tokens` (ví dụ `8192`).
3. Nếu nguyên nhân do hết quota call / lỗi tạm thời sau khi đã sửa workspace: bấm **Unblock** trên task (hoặc gọi `POST /api/projects/<id>/tasks/<tid>/unblock`) để đưa task về `READY` và reset chữ ký lỗi + bộ đếm `calls:task:<tid>`.
4. Nếu process bị chết đột ngột để lại stale lock: chạy **Recover** trên UI hoặc:
   ```powershell
   python -m ape recover <project>
   ```
5. Bấm **Resume** / **Start** để tiếp tục chạy.

---

## 8. REST API & WebSocket (tóm tắt)

Chi tiết đầy đủ xem tại [docs/api-contract.md](api-contract.md).

- **Xác thực**:
  - Header `X-APE-Token: <token>` cho mọi request `/api/*`.
  - WebSocket `/ws?token=<token>`.
  - Ngoại lệ duy nhất không cần auth: `GET /api/health`.
- **Các endpoint hay dùng**:
  - `GET /api/health` (thêm `?strata=1` để probe gateway)
  - `GET /api/telemetry`
  - `GET /api/projects`, `POST /api/projects`, `GET /api/projects/<id>`
  - `GET /api/projects/<id>/tasks`, `GET /api/projects/<id>/tasks/<tid>`
  - `POST /api/projects/<id>/tasks/<tid>/unblock`
  - `GET /api/projects/<id>/events?after=<id>&limit=<n>&task=<tid>`
  - `GET /api/projects/<id>/git?view=status|diff|log|head`
  - `GET /api/projects/<id>/evidence`, `GET /api/projects/<id>/checkpoints`
  - `GET /api/projects/<id>/policy`, `PUT /api/projects/<id>/policy`
  - `POST /api/projects/<id>/control` (`{"command": "start|pause|resume|stop"}`)
  - `POST /api/projects/<id>/recover`
  - `GET /ws?token=<token>` (nhận event real-time từ server)

---

## 9. Xử lý sự cố thường gặp

| Triệu chứng | Nguyên nhân / Cách xử lý |
|---|---|
| `serve` báo cổng `8420` đang bận | Đổi cổng: `python -m ape serve --port 8421` và cập nhật `APE_SERVER_URL` hoặc `--api-url`. |
| `doctor` / `inference health` báo `UNAVAILABLE` | Strata gateway chưa chạy hoặc sai `APE_STRATA_URL` / `APE_STRATA_KEY` (hoặc key file `E:\strata_llm\api.txt`). |
| Dashboard hỏi token hoặc trả `401` | Chạy `python -m ape token` (hoặc mở `data\server.token`), bấm nút **token** trên topbar và dán lại. |
| `start` trả HTTP `409` | Đang có một project khác chạy active. Hãy `pause` hoặc `stop` project đó trước. |
| CLI Client Mode báo không kết nối được | Backend service chưa chạy — khởi động lại `python -m ape serve`. |
| Task fail do parse action bị cắt | Tăng `max_output_tokens` (ví dụ `8192`) trong **Settings & Policies** hoặc qua `ape policy`. |
| Stale lock sau khi crash | Chạy `python -m ape recover <project>` hoặc bấm **Recover** trên tab **Live Execution**. |

---

## 10. Chạy test suite

```powershell
cd E:\job\ape
python -m unittest discover -s tests -v
```

Test suite dùng fake HTTP server in-process cho Strata adapter và Backend service nên **không cần** bật Strata gateway thật.

---

## 11. Tài liệu liên quan

- [README.md](../README.md) — tổng quan ngắn và quickstart
- [docs/install.md](install.md) — hướng dẫn cài đặt & tham chiếu CLI (tiếng Anh)
- [docs/api-contract.md](api-contract.md) — hợp đồng REST API & WebSocket đầy đủ
- [docs/architecture.md](architecture.md) — sơ đồ kiến trúc, FSM và Backend service
- [docs/limitations.md](limitations.md) — các giới hạn đã biết
- [docs/adr/](adr/) — Architecture Decision Records
