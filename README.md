# TOEIC AI Tutor Agent

**Đề tài:** Xây dựng hệ thống AI Agent gia sư cá nhân hóa hỗ trợ học và luyện thi TOEIC Reading.

## 1. Giới thiệu

TOEIC AI Tutor Agent là ứng dụng web full-stack kết hợp ngân hàng câu hỏi TOEIC Reading (Part 5–7), lộ trình học thích ứng theo mô hình năng lực Bayes, sổ tay lỗi sai, sổ từ vựng lặp lại ngắt quãng (SM-2), kho tài liệu cá nhân (Personal RAG) và Gia sư AI tích hợp Function Calling đa bước (Google Gemini 2.5 Flash).

Hệ thống áp dụng phân quyền theo vai trò (**RBAC**), tách biệt hoàn toàn không gian học tập của **Học viên (`student`)** và không gian quản trị của **Quản trị viên (`admin`)**.

## 2. Công nghệ sử dụng

| Thành phần | Công nghệ |
|---|---|
| Ngôn ngữ | Python 3.12 |
| Backend API | FastAPI, Uvicorn, Pydantic v2 |
| Frontend UI | Streamlit |
| Cơ sở dữ liệu | SQLite + SQLAlchemy 2.x + Alembic |
| Bảo mật & Xác thực | JWT Bearer Token, Argon2id (`pwdlib`), HMAC-SHA256 OTP + Lockout, Sliding-Window Rate Limit, SMTP Gmail |
| AI Tutor Agent | Google Gemini 2.5 Flash (`google-genai`) + Modular `tutor_tools/` (10 tools: 7 Read + 3 Action), SSE Streaming, Tool Trace, HITL Confirmation |
| Truy xuất tri thức (Dual-RAG) | Global RAG (ChromaDB + Multilingual-E5 + Hybrid Lexical RRF) & Personal RAG (PDF/DOCX/TXT/MD/HTML) |
| Triển khai & Kiểm thử | Docker, Docker Compose, GitHub Actions CI, Ruff, Pytest |

## 3. Tính năng chính

### 3.1. Xác thực, Bảo mật & Phân quyền (Auth + RBAC + Hardening)
* Đăng ký, đăng nhập và duy trì phiên làm việc bằng JWT + Argon2id (chống timing attack và đọc `role` trực tiếp từ DB).
* **Quên mật khẩu qua Email (SMTP + SQLite):** Mã OTP 6 chữ số được lưu dạng băm **HMAC-SHA256** (hiệu lực 15 phút), tự động hủy mã sau **5 lần nhập sai**.
* **Rate Limiting & AI Quota:** Giới hạn tần suất đăng nhập, đặt lại mật khẩu và hạn mức gọi Gemini theo từng người dùng mỗi ngày (`HTTP 429` + `Retry-After`).
* Phân tách hoàn toàn giao diện và quyền truy cập giữa `student` và `admin`.

### 3.2. Không gian Học viên (Student Workspace)
* **Tổng quan (Dashboard):** Thống kê điểm mục tiêu, độ chính xác, **Điểm Reading ước lượng heuristic kèm khoảng tin cậy (5–495)**, thẻ nhắc từ vựng SRS đến hạn hôm nay, biểu đồ hoạt động và phân tích kỹ năng yếu bằng **Bayesian Beta-Prior StudentModel**.
* **Lộ trình học (Adaptive Study Planner):** Tạo kế hoạch theo mục tiêu điểm & thời gian mỗi ngày, tự động tối ưu nhiệm vụ tương lai theo kỹ năng yếu và làm bài trực tiếp từ từng nhiệm vụ.
* **Luyện thi TOEIC (Part 5–7, Mini Test 25 câu / 20 phút & Full Test 100 câu / 75 phút):**
  * Giao diện chia đôi màn hình cho đoạn văn Part 6–7 (đoạn đơn, đôi, ba), chấm điểm hoàn toàn phía server theo `answer_key_snapshot`.
  * Hỗ trợ **bôi đen văn bản sau khi nộp bài** để hỏi Gia sư AI theo đúng ngữ cảnh câu hỏi (chống lộ đáp án khi đang thi).
* **Sổ tay lỗi sai (Mistake Notebook, Mistake Drill & Export):** Tự động gom các câu từng làm sai theo Part và kỹ năng yếu, luyện lại đến khi *Đã khắc phục*, hỗ trợ xuất báo cáo **Word (`.docx`)**, **Bản in PDF (`.html`)** và **Markdown (`.md`)**.
* **Sổ từ vựng & Flashcards (Vocabulary SRS — SM-2 & Anki Export):** Lưu từ/cụm từ TOEIC, ôn tập theo thuật toán lặp lại ngắt quãng SM-2 và xuất trực tiếp file **Anki CSV (`UTF-8 BOM`)**.
* **Tài liệu cá nhân (Personal RAG):** Tải lên ghi chú học tập (**PDF, DOCX, TXT, MD, HTML** tối đa 10 MB/tệp, quota 30 tệp / 50 MB mỗi học viên, chống DOCX zip bomb và đọc luồng không chặn event loop).
* **Gia sư AI (Full AI Tutor Agent):** Vòng lặp Gemini Function Calling đa bước (tối đa 5 vòng / 8 lượt gọi công cụ), **Streaming SSE + Nhật ký gọi công cụ (Tool Trace)**, **Xác nhận 2 pha (Human-in-the-loop)** cho hành động ghi, **Gợi ý chủ động hằng ngày (Proactive Check-in)** và **10 công cụ** chia module trong `backend/app/services/tutor_tools/`:
  * *7 Read Tools:* `get_student_profile`, `get_learning_progress`, `get_weak_skills`, `search_question`, `recommend_questions`, `retrieve_global_knowledge` (Hybrid RRF), `retrieve_personal_documents`.
  * *3 Action Tools (có HITL):* `add_vocab_card`, `update_target_score`, `adapt_active_study_plan`.

### 3.3. Không gian Quản trị viên (Admin Workspace)
* **Tổng quan hệ thống:** Thống kê người dùng, bài thi đã nộp, số lượng câu hỏi theo Part 5–6–7 và trạng thái kiểm duyệt.
* **Quản lý & Kiểm duyệt câu hỏi:** Tìm kiếm, thêm/sửa/xóa câu hỏi và duyệt câu hỏi AI sinh (mặc định ở trạng thái `pending_review` trước khi công khai).
* **Quản lý người dùng:** Tạo tài khoản, phân quyền (`student` / `admin`), khóa/mở khóa tài khoản và đặt lại mật khẩu.

## 4. Cấu trúc thư mục

```text
toeic-ai-agent/
├── .github/workflows/ci.yml # GitHub Actions CI (Ruff + Pytest)
├── backend/
│   ├── alembic/             # Migration cơ sở dữ liệu
│   └── app/
│       ├── api/routes/      # Auth, Quiz, Mistakes, Vocab, Documents, StudyPlans, Dashboard, Tutor, Admin
│       ├── db/models/       # SQLAlchemy ORM models
│       ├── schemas/         # Pydantic schemas
│       ├── security/        # JWT, Argon2id password hashing, Sliding-Window Rate Limiter
│       └── services/
│           ├── tutor_tools/ # Package 10 công cụ AI Agent (registry, student, quiz, rag, action)
│           └── ...          # Gemini Tutor (SSE), StudentModel, Adaptive Planner, Scoring, RAG, SRS, SMTP
├── frontend/                # Giao diện Streamlit tối giản (Student & Admin Workspaces)
├── tests/                   # Bộ kiểm thử tự động (API, Services, Security, DB, Frontend, Integration)
├── scripts/                 # CLI tạo Admin an toàn (create_admin.py) & data pipeline
├── Dockerfile.backend       # Docker image FastAPI Backend
├── Dockerfile.frontend      # Docker image Streamlit Frontend (tối ưu dung lượng)
├── docker-compose.yml       # Khởi chạy đồng bộ toàn hệ thống
├── pyproject.toml           # Cấu hình Pytest & Ruff
├── .env.example
├── requirements.txt
└── README.md
```

## 5. Cài đặt & Khởi chạy

### Cách 1: Chạy trực tiếp trên Windows / PowerShell

```powershell
cd D:\toeic-ai-agent
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
alembic upgrade head
python scripts/seed_full_bank.py
```

Điền `JWT_SECRET_KEY`, `TOEIC_COOKIE_PASSWORD`, `GEMINI_API_KEY` và thông tin `SMTP_*` vào `.env`, sau đó mở **2 cửa sổ PowerShell**:

**Terminal 1 — Backend FastAPI (`http://127.0.0.1:8765`):**
```powershell
python -m uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8765
```

**Terminal 2 — Frontend Streamlit (`http://localhost:8502`):**
```powershell
python -m streamlit run frontend/app.py --server.port 8502
```

### Cách 2: Khởi chạy bằng Docker Compose (1 lệnh)

Đảm bảo đã tạo tệp `.env` từ `.env.example`, sau đó chạy:

```powershell
docker compose up --build
```
* Backend API & Swagger Docs: `http://127.0.0.1:8765/docs`
* Frontend Web App: `http://localhost:8502`

### Tạo tài khoản Quản trị viên (Admin)

Chạy script CLI an toàn (nhập mật khẩu ẩn tương tác, không lưu mật khẩu cứng trong mã nguồn):

```powershell
python scripts/create_admin.py
```

Hoặc truyền qua biến môi trường (`ADMIN_EMAIL`, `ADMIN_PASSWORD`).

## 6. Kiểm thử tự động & CI/CD

Chạy toàn bộ bộ kiểm thử (không yêu cầu cấu hình `GEMINI_API_KEY`):

```powershell
python -m pytest --basetemp=D:	oeic-ai-agent\.pytest_tmp -q
Remove-Item -Path .\.pytest_tmp -Recurse -Force -ErrorAction SilentlyContinue
```

Workflow `.github/workflows/ci.yml` tự động chạy `ruff check` và bộ test unit/API/security/DB/frontend trên mỗi lần push hoặc tạo Pull Request vào nhánh `main`.

## 7. Hạn chế hiện tại & Hướng phát triển

Để giữ kiến trúc gọn nhẹ cho triển khai cục bộ và phạm vi đồ án, một số nâng cấp hạ tầng quy mô lớn được định hướng cho giai đoạn mở rộng:
1. **Cơ sở dữ liệu & Vector Search hợp nhất:** Chuyển từ SQLite + ChromaDB sang **PostgreSQL + `pgvector` + Full-Text Search** khi mở rộng đa node, đồng thời đưa toàn bộ bảng phụ trợ (`vocab_cards`, `password_reset_codes`, `pending_agent_actions`) về quản lý tập trung bằng SQLAlchemy ORM + Alembic.
2. **Personal RAG đa ngôn ngữ & Benchmark đánh giá:** Đưa luồng lập chỉ mục tài liệu cá nhân vào hàng đợi nền (Celery/ARQ) để sinh vector bằng `intfloat/multilingual-e5-small` (hỗ trợ hỏi tiếng Việt tìm ghi chú tiếng Anh), đi kèm bộ đánh giá `recall@k` và bộ kiểm thử hành vi Agent.
3. **Nâng cấp phiên đăng nhập & chế độ thi nghiêm ngặt:** Khi tách Frontend sang React/Next.js, chuyển JWT sang cookie `HttpOnly`, bổ sung cơ chế thu hồi phiên phía server (`token_version`) và gắn mốc hạn nộp bài `expires_at` phía server cho chế độ thi thử.
