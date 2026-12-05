# TOEIC AI Tutor Agent

**Đề tài:** Xây dựng hệ thống AI Agent gia sư cá nhân hóa hỗ trợ học và luyện thi TOEIC Reading.

## 1. Giới thiệu

TOEIC AI Tutor Agent là ứng dụng web full-stack kết hợp ngân hàng câu hỏi TOEIC Reading (Part 5–7), lộ trình học thích ứng, sổ tay lỗi sai, sổ từ vựng lặp lại ngắt quãng (SM-2), kho tài liệu cá nhân (Personal RAG) và Gia sư AI tích hợp Function Calling (Google Gemini).

Hệ thống áp dụng phân quyền theo vai trò (**RBAC**), tách biệt hoàn toàn không gian học tập của **Học viên (`student`)** và không gian quản trị của **Quản trị viên (`admin`)**.

## 2. Công nghệ sử dụng

| Thành phần | Công nghệ |
|---|---|
| Ngôn ngữ | Python 3.12 |
| Backend API | FastAPI, Uvicorn, Pydantic v2 |
| Frontend UI | Streamlit |
| Cơ sở dữ liệu | SQLite + SQLAlchemy 2.x + Alembic |
| Bảo mật & Xác thực | JWT Bearer Token, Argon2id (`pwdlib`), SMTP Gmail (App Password) |
| AI Tutor & Sinh đề | Google Gemini API (`google-genai`) + Tool Registry (10 tools: 7 Read + 3 Action) |
| Xử lý tài liệu & RAG | `pypdf`, `python-docx`, ChromaDB, Sentence Transformers, Personal RAG Search |
| Kiểm thử tự động | Pytest (`tests/api`, `tests/services`, `tests/frontend`) |

## 3. Tính năng chính

### 3.1. Xác thực & Phân quyền (Auth + RBAC)
* Đăng ký, đăng nhập và duy trì phiên đăng nhập an toàn bằng JWT + Cookie mã hóa.
* **Quên mật khẩu qua Email (SMTP + SQLite):** Gửi mã xác nhận 6 chữ số có thời hạn 15 phút lưu bền vững trong SQLite (`password_reset_codes`).
* Phân tách hoàn toàn giao diện và quyền truy cập giữa `student` và `admin`.

### 3.2. Không gian Học viên (Student Workspace)
* **Tổng quan (Dashboard):** Thống kê điểm mục tiêu, độ chính xác, thời gian luyện tập, biểu đồ hoạt động theo ngày và phân tích nhóm kỹ năng yếu.
* **Lộ trình học (Adaptive Study Planner):** Tạo kế hoạch theo mục tiêu điểm & thời gian mỗi ngày, tự động cập nhật nhiệm vụ theo kỹ năng yếu và làm bài trực tiếp từ từng nhiệm vụ.
* **Luyện thi TOEIC (Part 5–7 & Full Test 100 câu / 75 phút):**
  * Giao diện chia đôi màn hình cho đoạn văn Part 6–7 (đoạn đơn, đôi, ba).
  * Tự động chấm điểm theo đáp án chuẩn trong database.
  * Hỗ trợ **bôi đen văn bản sau khi nộp bài** để hỏi Gia sư AI theo đúng ngữ cảnh câu hỏi mà không lo lộ đáp án khi đang làm bài.
* **Sổ tay lỗi sai (Mistake Notebook & Mistake Drill):** Tự động gom các câu từng làm sai theo Part và kỹ năng yếu, cho phép tạo nhanh bài ôn tập lỗi sai và tự đánh dấu *Đã khắc phục* khi trả lời đúng.
* **Sổ từ vựng & Flashcards (Vocabulary SRS — SM-2):** Lưu từ/cụm từ TOEIC, quản lý danh sách và ôn tập theo thuật toán lặp lại ngắt quãng SM-2 (4 mức *Quên / Khó / Tốt / Dễ*).
* **Tài liệu cá nhân (Personal RAG):** Tải lên ghi chú học tập (**PDF, DOCX, TXT, MD, HTML** tối đa 10 MB), tự động trích xuất/chia đoạn, tra cứu nhanh và kết nối trực tiếp với Gia sư AI.
* **Gia sư AI (Multi-turn AI Tutor Agent):** Hội thoại nhiều lượt có lưu lịch sử và tích hợp **10 công cụ (7 Read + 3 Action Tools)**:
  * *Tra cứu & Đọc (Read Tools):* `get_student_profile`, `get_learning_progress`, `get_weak_skills`, `search_question`, `recommend_questions`, `retrieve_global_knowledge`, `retrieve_personal_documents`
  * *Hành động trực tiếp (Action Tools):* `add_vocab_card` (lưu từ vựng SRS), `update_target_score` (cập nhật điểm mục tiêu), `adapt_active_study_plan` (tự động tối ưu lộ trình học)

### 3.3. Không gian Quản trị viên (Admin Workspace)
* **Tổng quan hệ thống:** Thống kê tổng tài khoản, bài thi đã nộp, số lượng câu hỏi theo Part 5–6–7 và trạng thái kiểm duyệt.
* **Quản lý câu hỏi:** Tìm kiếm, thêm câu hỏi mới, chỉnh sửa nội dung/đáp án/giải thích, duyệt câu hỏi do AI sinh (`approved` / `pending_review` / `rejected`) và xóa câu hỏi chưa sử dụng.
* **Quản lý người dùng:** Tạo tài khoản mới, phân quyền (`student` / `admin`), khóa/mở khóa tài khoản (chặn tự khóa chính mình) và đặt lại mật khẩu trực tiếp.

## 4. Cấu trúc thư mục

```text
toeic-ai-agent/
├── backend/
│   ├── alembic/             # Migration cơ sở dữ liệu
│   └── app/
│       ├── api/routes/      # Auth, Quiz, Mistakes, Vocab, Documents, StudyPlans, Dashboard, Tutor, Admin
│       ├── db/models/       # SQLAlchemy ORM models
│       ├── schemas/         # Pydantic schemas
│       ├── security/        # JWT & Argon2id password hashing
│       └── services/        # Business logic, Gemini Tutor, RAG, SMTP, SRS
├── frontend/                # Giao diện Streamlit tối giản (Student & Admin Workspaces)
├── tests/                   # Bộ kiểm thử tự động (API, Services, Frontend)
├── scripts/                 # Tiện ích khởi tạo / bảo trì
├── data/                    # SQLite database, ChromaDB và tài liệu cá nhân (bỏ qua trong Git)
├── .env.example
├── requirements.txt
└── README.md
```

## 5. Cài đặt & Cấu hình (Windows / PowerShell)

### 5.1. Tạo môi trường ảo và cài thư viện

```powershell
cd D:	oeic-ai-agent
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 5.2. Cấu hình tệp `.env`

Sao chép `.env.example` thành `.env` và điền thông tin thật của bạn:

```powershell
Copy-Item .env.example .env
```

Các biến quan trọng trong `.env`:
* `JWT_SECRET_KEY`: Chuỗi bí mật ký JWT (tối thiểu 32 ký tự ngẫu nhiên).
* `TOEIC_COOKIE_PASSWORD`: Chuỗi bí mật mã hóa cookie phiên Streamlit.
* `GEMINI_API_KEY` & `GEMINI_MODEL`: API key Google Gemini (mặc định `gemini-2.5-flash`).
* `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`: Cấu hình Gmail App Password (16 ký tự viết liền) để gửi mã đặt lại mật khẩu cho người dùng.

> **Lưu ý bảo mật:** Không commit tệp `.env`, API key, mật khẩu SMTP hay dữ liệu cá nhân trong thư mục `data/` lên Git.

## 6. Khởi chạy ứng dụng

Mở **2 cửa sổ PowerShell** tại `D:	oeic-ai-agent` (đã kích hoạt `.venv`):

**Terminal 1 — Backend FastAPI (cổng `8765`):**
```powershell
python -m uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8765
```
* Swagger API Docs: `http://127.0.0.1:8765/docs`
* Health Check: `http://127.0.0.1:8765/health`

**Terminal 2 — Frontend Streamlit (cổng `8502`):**
```powershell
python -m streamlit run frontend/app.py --server.port 8502
```
* Ứng dụng web: `http://localhost:8502`

### Tạo tài khoản Quản trị viên (Admin)

Chạy lệnh sau để tạo (hoặc cập nhật) tài khoản quản trị mặc định:

```powershell
python -c "from backend.app.db.session import SessionLocal; from backend.app.db.models import User; from backend.app.security.password import hash_password; db=SessionLocal(); email='admin@admin.com'; u=db.query(User).filter(User.email==email).first(); u = u or User(email=email, password_hash=hash_password('Admin@123456'), role='admin', is_active=True); u.role='admin'; u.is_active=True; u.password_hash=hash_password('Admin@123456'); db.add(u); db.commit(); print('Admin ready:', u.email); db.close()"
```

## 7. Kiểm thử tự động

Chạy toàn bộ bộ kiểm thử bằng `pytest`:

```powershell
python -m pytest --basetemp=D:	oeic-ai-agent\.pytest_tmp -q
Remove-Item -Path .\.pytest_tmp -Recurse -Force -ErrorAction SilentlyContinue
```
