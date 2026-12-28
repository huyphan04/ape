# APE v2.1 — Autonomous Project Executor

Trình chấp hành project tự chủ: intake project → task graph (DAG) → orchestrator loop → Strata gateway (llama.cpp) → evidence-gated completion. Toàn bộ giao diện (Web Dashboard, CLI) đi qua một **Backend service** duy nhất: REST + WebSocket + dashboard tĩnh, stdlib Python thuần (ADR-002, ADR-009).

## Yêu cầu

| Thành phần | Đã kiểm chứng |
|---|---|
| Python | 3.12+ (system install; **chỉ stdlib — không cài pip**) |
| Git | 2.55+ |
| Strata gateway | llama.cpp tương thích, có `/health`, `/v1/models`, `/v1/chat/completions` |
| OS | Windows (đã test); POSIX chạy cùng code path |

Không có bước cài đặt: APE là package Python thuần, zero dependency.

## Cấu trúc thư mục

```
ape/               package chính
  app/             orchestrator, runner, intake, control, verify
  delivery/        CLI + Backend service (serve, REST, WS, dashboard)
  domain/          policy, DAG, FSM, roles, ports
  infra/           store (SQLite), exec engine, lock file, strata adapter
web/               Web Dashboard (static, do Backend phục vụ)
data/              dữ liệu runtime: ape.db, server.token, agent.lock
docs/               tài liệu (install, api-contract, rfc, adr/, ...)
scripts/            script hỗ trợ (doctor, smoke, evidence)
tests/              test suite (unittest)
pilot/              project E2E (taskmaster)
```

## Cấu hình

Nguồn cấu hình, ưu tiên từ trên xuống (nguồn cao thắng nguồn thấp):

1. **Cờ CLI** (`--strata-url`, `--strata-key`, `--api-url`, `--api-token`, `--data-dir`)
2. **File cấu hình** `<APE_DATA_DIR>/config.json` (tùy chọn):
   ```json
   {
     "strata_url": "http://192.168.1.200:8080",
     "strata_key_env": "APE_STRATA_KEY",
     "strata_key_file": "E:\\strata_llm\\api.txt",
     "ape_server_url": "http://127.0.0.1:8420"
   }
   ```
3. **Biến môi trường** set trong shell/CI:
   - `APE_DATA_DIR` — thư mục dữ liệu APE (mặc định `E:\job\ape\data`), chứa `ape.db` và `agent.lock`.
   - `APE_STRATA_URL` — base URL của gateway (mặc định `http://192.168.1.200:8080`).
   - `APE_STRATA_KEY` — API key của gateway.
   - `APE_TOKEN` — token Backend cho client (đè file `server.token`).
   - `APE_SERVER_URL` — URL API mặc định cho client mode (mặc định `http://127.0.0.1:8420`).
4. **File `.env`** tại gốc repo — xem phần dưới.
5. **Default** trong code.

### File `.env` và `.env.sample`

Các giá trị private (API key, URL, đường dẫn, token) nằm trong `.env` tại gốc repo. `.env` bị `.gitignore` chặn; `.env.sample` là mẫu được commit sẵn. Tạo `.env` từ mẫu:

```powershell
copy .env.sample .env
```

`.env` được nạp một lần lúc import package (`ape/infra/envfile.py`, stdlib thuần). Biến đã set trong process thắng giá trị `.env`.

| Biến | Nghĩa | Default code |
|---|---|---|
| `APE_DATA_DIR` | thư mục dữ liệu (`ape.db`, `server.token`, `agent.lock`) | `E:\job\ape\data` |
| `APE_STRATA_URL` | base URL của gateway Strata | `http://192.168.1.200:8080` |
| `APE_STRATA_KEY` | API key của gateway (`sk-strata-*`) | fallback key file |
| `APE_TOKEN` | token Backend cho client | file `server.token` |
| `APE_SERVER_URL` | URL API mặc định cho client mode | `http://127.0.0.1:8420` |

**Key file fallback**: nếu `APE_STRATA_KEY` chưa đặt, token `sk-strata-*` đầu tiên tìm thấy trong `strata_key_file` (mặc định `E:\strata_llm\api.txt`) được dùng.


## Hướng dẫn start server

### Bước 1 — Kiểm tra Strata gateway

```powershell
cd E:\job\ape
python -m ape doctor
```

Lệnh in health check + danh sách model của gateway. Lỗi `UNAVAILABLE` nghĩa là gateway chưa chạy hoặc sai URL/key.

### Bước 2 — Khởi động Backend service

```powershell
python -m ape serve --host 127.0.0.1 --port 8420
```

Process độc lập (chạy foreground; mở terminal riêng để giữ nó sau khi client đóng). Lần đầu start, server in ra URL, đường dẫn token file và token:

```
APE backend listening on http://127.0.0.1:8420
startup recovery: ...
token file: E:\job\ape\data\server.token
token: <hex 32 ký tự>
```

- Token sinh bằng `secrets.token_hex(16)`, persist tại `data\server.token` — **restart không đổi token**.
- In `Ctrl+C` để dừng (server shutdown, runner đóng).
- Khi restart, project bị gián đoạn (task ở trạng thái RUNNING/TESTING/REVIEWING/VERIFYING/RECOVERING) được **re-arm** tự động lúc serve; project paused/stopped giữ control state, resume bằng control command.
- Chỉ **một execution active** tại một thời điểm; `start` project thứ hai khi đã có execution active trả về 409.

### Bước 3 — Mở Web Dashboard

Mở `http://127.0.0.1:8420/` trên trình duyệt.

- Lần truy cập đầu mở **Token Modal** (nhấn nút **token** trên topbar để kiểm tra/đổi/xóa).
- Token lấy từ `python -m ape token` hoặc file `data\server.token`.
- Dashboard lưu token vào `localStorage` (`ape_token`) và project đang chọn vào `ape_current_project`; hỗ trợ điều khiển trực tiếp (`Start / Pause / Resume / Stop / Recover / Unblock`), sơ đồ **DAG thuần SVG**, **Inspector Drawer** cho Event/Task, stream WebSocket tăng dần và telemetry thật (RAM, dung lượng DB+WAL, % Context).

### Bước 4 — Tạo & điều khiển project qua API (client mode)

Client mode không cần mở dashboard — các lệnh sau gọi thẳng Backend:

```powershell
# tạo project (intake qua API)
python -m ape --api-url http://127.0.0.1:8420 project create `
  --name taskmaster --objective "<objective>" --workspace E:\job\ape\pilot

# điều khiển
python -m ape --api-url http://127.0.0.1:8420 project start taskmaster
python -m ape --api-url http://127.0.0.1:8420 project status taskmaster
python -m ape --api-url http://127.0.0.1:8420 project pause taskmaster
python -m ape --api-url http://127.0.0.1:8420 project resume taskmaster
python -m ape --api-url http://127.0.0.1:8420 project stop taskmaster

# quan sát
python -m ape --api-url http://127.0.0.1:8420 project list
python -m ape --api-url http://127.0.0.1:8420 logs taskmaster --limit 50
python -m ape --api-url http://127.0.0.1:8420 inference health
python -m ape --api-url http://127.0.0.1:8420 status
```

- `--api-url` mặc định lấy từ config `ape_server_url` (mặc định `http://127.0.0.1:8420`) — sau khi serve một lần có thể bỏ cờ này.
- Token client resolve từ `APE_TOKEN` hoặc `data\server.token` — **chỉ cần server từng start một lần** là client mode hoạt động.
- `python -m ape status` (không arg) = health check service (`/api/health`, route duy nhất không cần token).

### Lệnh token

```powershell
python -m ape token        # in token Backend (từ data\server.token)
```

- Header `X-APE-Token: <token>` trên mọi request `/api/*`.
- WebSocket upgrade mang `?token=<token>` (trình duyệt không set header được).
- `GET /api/health` là route duy nhất không cần auth.

## Lỗi thường gặp

| triệu chứng | cách xử lý |
|---|---|
| `serve` báo port bận | đổi `--port`, ví dụ `--port 8421` (cập nhật `--api-url`/`ape_server_url` cho client) |
| `doctor` / `inference health` UNAVAILABLE | gateway chưa chạy, hoặc sai `APE_STRATA_URL` / key (`APE_STRATA_KEY`, key file `E:\strata_llm\api.txt`) |
| Dashboard hỏi token / 401 | lấy token bằng `python -m ape token` hoặc mở `data\server.token`, dán vào prompt |
| `start` trả 409 | đã có execution active — pause/stop project đang chạy trước |
| lock cũ sau khi process chết | `python -m ape recover taskmaster` (stale lock + task gián đoạn) |
| Client mode báo connection failed | server chưa chạy — start lại `python -m ape serve` |

## Chế độ trực tiếp (direct mode — fallback v2.0)

Ngoài Backend service, có thể drive orchestrator thẳng qua CLI (operator fallback):

```powershell
python -m ape doctor
python -m ape init --name taskmaster `
  --objective "<objective text>" `
  --workspace E:\job\ape\pilot
python -m ape policy taskmaster --set max_output_tokens=8192
python -m ape run taskmaster          # orchestrator loop tới hết task eligible
python -m ape status taskmaster -v
python -m ape events taskmaster --limit 30
```

Bảng lệnh đầy đủ: `init`, `run`, `status <project>`, `tasks`, `events`, `policy`, `recover`, `doctor`, `verify`, `handoff` — chi tiết trong [docs/install.md](docs/install.md).

## Tests

```powershell
cd E:\job\ape
python -m unittest discover -s tests -v
```

Unit (DAG, FSM, lock, engine, `edit_file`, adapter Keep-Alive/fast cancel, anti-recursion, anti-slop, verification), integration (intake, happy path, lifecycle), 14 scenario bắt buộc, control plane, và Backend service (REST, auth, control, runner, unblock/detail/telemetry, WebSocket push, CLI-over-API). Hiện có **148 tests** chạy pass với fake in-process HTTP server — không cần gateway.

## Tài liệu thêm

- [docs/install.md](docs/install.md) — installation & startup guide đầy đủ
- [docs/api-contract.md](docs/api-contract.md) — REST API + WebSocket contract
- [docs/rfc.md](docs/rfc.md) / [docs/rfc-v2.1.md](docs/rfc-v2.1.md) — spec
- [docs/architecture.md](docs/architecture.md), [docs/adr/](docs/adr/) — kiến trúc & ADR
- [docs/limitations.md](docs/limitations.md) — giới hạn đã biết
