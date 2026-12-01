# DATABASE SCHEMA — TOEIC Tutor Agent

> **Phạm vi tài liệu:** mô tả schema theo ORM Models và Alembic migrations được cung cấp trong lần rà soát ngày 25/11/2026. Tài liệu này không thay thế việc truy vấn trực tiếp `data/toeic.sqlite3`; vì vậy trạng thái database trên máy cần được xác minh bằng `alembic current` và SQLite khi cần.

## 1. Mục đích và công nghệ

Thiết kế cơ sở dữ liệu cho hệ thống AI Agent gia sư cá nhân hóa hỗ trợ học và luyện thi TOEIC.

- Database: SQLite.
- ORM: SQLAlchemy 2.x (`Mapped`, `mapped_column`, `relationship`).
- Migration: Alembic.
- Database metadata: `backend/app/db/base.py`.
- ORM models: `backend/app/db/models/`.
- Alembic environment: `backend/alembic/env.py`.
- Migration revisions: `backend/alembic/versions/`.

Theo bộ ORM Models được rà soát, hiện có **15 model ứng dụng tương ứng 15 bảng**. Alembic còn quản lý bảng nội bộ `alembic_version`.

## 2. Danh sách bảng theo nhóm

| Nhóm | Bảng | Mục đích |
|---|---|---|
| Core | `users` | Tài khoản người dùng |
| Core | `student_profiles` | Hồ sơ và thiết lập học tập |
| Core | `skills` | Danh mục kỹ năng |
| Question Bank | `questions` | Ngân hàng câu hỏi TOEIC và metadata nguồn |
| Question Bank | `question_options` | Các lựa chọn của câu hỏi |
| Question Bank | `question_skills` | Liên kết nhiều-nhiều câu hỏi/kỹ năng |
| Quiz | `quiz_sessions` | Phiên luyện tập của người dùng |
| Quiz | `quiz_items` | Câu hỏi được gán vào một phiên, kèm snapshot |
| Quiz | `attempts` | Các lần người học nộp câu trả lời |
| Tutor Chat | `chat_sessions` | Phiên hội thoại với AI Tutor |
| Tutor Chat | `chat_messages` | Tin nhắn trong phiên hội thoại |
| RAG | `documents` | Tài liệu nguồn Global RAG hoặc Personal RAG |
| RAG | `document_chunks` | Các đoạn văn bản được tách từ tài liệu |
| Study Plan | `study_plans` | Kế hoạch học tập của người dùng |
| Study Plan | `study_plan_tasks` | Nhiệm vụ học tập theo ngày trong kế hoạch |

## 3. ERD tổng quan

```mermaid
erDiagram
    users ||--o| student_profiles : has
    users o|--o{ questions : owns
    questions ||--o{ question_options : has
    questions ||--o{ question_skills : maps
    skills ||--o{ question_skills : maps

    users ||--o{ quiz_sessions : owns
    quiz_sessions ||--o{ quiz_items : contains
    questions ||--o{ quiz_items : source
    quiz_items ||--o{ attempts : receives
    users ||--o{ attempts : submits

    users ||--o{ chat_sessions : owns
    chat_sessions ||--o{ chat_messages : contains

    users o|--o{ documents : owns
    documents ||--o{ document_chunks : contains

    users ||--o{ study_plans : owns
    study_plans ||--o{ study_plan_tasks : contains
    skills o|--o{ study_plan_tasks : categorizes
```

ERD trên thể hiện các quan hệ được khai báo trong ORM/foreign keys. `users` có thể không sở hữu `questions` hoặc `documents` dùng chung; `owner_user_id = NULL` biểu thị tài nguyên dùng chung theo thiết kế model.

## 4. Chi tiết các bảng

Kiểu dữ liệu dưới đây dùng tên kiểu SQLAlchemy/SQLite tương ứng ở mức khái quát. `PK`, `FK`, `UK` lần lượt là khóa chính, khóa ngoại và unique.

### 4.1. Core và Question Bank

#### `users`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `email` | String(320) | No | UNIQUE, collation `NOCASE` |
| `password_hash` | String(255) | No | Hash mật khẩu |
| `role` | String(20) | No | Default `student`; `student` hoặc `admin` |
| `is_active` | Boolean | No | Default `1` |
| `created_at` | DateTime | No | Default `CURRENT_TIMESTAMP` |

#### `student_profiles`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `user_id` | Integer | No | PK, FK → `users.id`, ON DELETE CASCADE |
| `target_score` | Integer | Yes | NULL hoặc 0–990 |
| `timezone` | String(64) | No | Default `Asia/Ho_Chi_Minh` |
| `updated_at` | DateTime | No | Default `CURRENT_TIMESTAMP`; ORM cập nhật khi update |

Quan hệ: `users` 1–0/1 `student_profiles`.

#### `skills`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `code` | String(64) | No | UNIQUE |
| `name` | String(150) | No | Tên kỹ năng |
| `category` | String(32) | No | `grammar`, `vocabulary`, `reading`, `other` |

#### `questions`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `owner_user_id` | Integer | Yes | FK → `users.id`, ON DELETE CASCADE |
| `part` | Integer | No | Default `5`; CHECK thuộc 5, 6, 7 |
| `content` | Text | No | Nội dung câu hỏi, không được rỗng |
| `explanation` | Text | Yes | Giải thích câu hỏi |
| `correct_option_key` | String(1) | No | `A`, `B`, `C` hoặc `D` |
| `difficulty` | Integer | Yes | NULL hoặc 1–5 |
| `review_status` | String(20) | No | Default `draft`; `draft`, `pending_review`, `approved`, `rejected` |
| `source_type` | String(32) | No | Default `original`; `original`, `licensed`, `ai_generated`, `user_uploaded`, `third_party` |
| `source_name` | String(255) | Yes | Tên nguồn |
| `source_reference` | Text | Yes | Tham chiếu nguồn |
| `source_license` | String(200) | Yes | Thông tin giấy phép |
| `usage_permission_status` | String(20) | No | Default `unknown`; `unknown`, `granted`, `restricted` |
| `visibility` | String(10) | No | Default `public`; `public` hoặc `private` |
| `content_hash` | String(64) | No | Hash nội dung; có index thường |
| `created_at` | DateTime | No | Default `CURRENT_TIMESTAMP` |

Quy tắc bổ sung: nếu `visibility = 'private'` thì `owner_user_id` phải khác NULL.

#### `question_options`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `question_id` | Integer | No | FK → `questions.id`, ON DELETE CASCADE |
| `option_key` | String(1) | No | A/B/C/D; UNIQUE cùng `question_id` |
| `content` | Text | No | Không được rỗng |

#### `question_skills`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `question_id` | Integer | No | PK một phần, FK → `questions.id`, ON DELETE CASCADE |
| `skill_id` | Integer | No | PK một phần, FK → `skills.id`, ON DELETE CASCADE |

Khóa chính ghép: (`question_id`, `skill_id`).

### 4.2. Quiz

#### `quiz_sessions`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `user_id` | Integer | No | FK → `users.id`, ON DELETE RESTRICT |
| `status` | String(20) | No | Default `in_progress`; `in_progress`, `submitted`, `abandoned` |
| `started_at` | DateTime | No | Default `CURRENT_TIMESTAMP` |
| `finished_at` | DateTime | Yes | Nếu có phải >= `started_at` |

#### `quiz_items`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `quiz_session_id` | Integer | No | FK → `quiz_sessions.id`, ON DELETE RESTRICT |
| `question_id` | Integer | No | FK → `questions.id`, ON DELETE RESTRICT |
| `position` | Integer | No | >= 1; UNIQUE theo phiên |
| `question_snapshot` | JSON | No | Snapshot nội dung câu hỏi tại thời điểm tạo phiên |
| `answer_key_snapshot` | String(1) | No | A/B/C/D; snapshot đáp án |

Unique constraints: (`quiz_session_id`, `position`) và (`quiz_session_id`, `question_id`).

#### `attempts`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `user_id` | Integer | No | FK → `users.id`, ON DELETE RESTRICT |
| `quiz_item_id` | Integer | No | FK → `quiz_items.id`, ON DELETE RESTRICT |
| `attempt_number` | Integer | No | >= 1; UNIQUE cùng `quiz_item_id` |
| `selected_option_key` | String(1) | No | A/B/C/D |
| `is_correct` | Boolean | No | Kết quả chấm |
| `is_retry` | Boolean | No | Default `0` |
| `time_spent_seconds` | Integer | Yes | NULL hoặc >= 0 |
| `submitted_at` | DateTime | No | Default `CURRENT_TIMESTAMP` |

### 4.3. Tutor Chat

#### `chat_sessions`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `user_id` | Integer | No | FK → `users.id`, ON DELETE CASCADE |
| `title` | String(150) | No | Default `Cuộc trò chuyện mới` |
| `created_at` | DateTime | No | Default `CURRENT_TIMESTAMP` |
| `updated_at` | DateTime | No | Default `CURRENT_TIMESTAMP`; ORM cập nhật khi update |

#### `chat_messages`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `chat_session_id` | Integer | No | FK → `chat_sessions.id`, ON DELETE CASCADE |
| `role` | String(20) | No | `user` hoặc `assistant` |
| `content` | Text | No | Không được rỗng |
| `created_at` | DateTime | No | Default `CURRENT_TIMESTAMP` |

### 4.4. RAG

#### `documents`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `owner_user_id` | Integer | Yes | FK → `users.id`, ON DELETE CASCADE; NULL biểu thị Global RAG |
| `title` | String(255) | No | Không được rỗng |
| `original_filename` | String(255) | No | Không được rỗng |
| `document_type` | String(20) | No | `pdf`, `docx`, `txt`, `md`, `html` |
| `storage_path` | String(500) | No | Đường dẫn tương đối trong data directory; không lưu absolute path hoặc bytes |
| `content_hash` | String(64) | No | Độ dài 64 ký tự |
| `source_name` | String(255) | Yes | Tên nguồn |
| `source_reference` | Text | Yes | Tham chiếu nguồn |
| `source_license` | String(200) | Yes | Thông tin giấy phép |
| `usage_permission_status` | String(20) | No | Default `unknown`; `unknown`, `granted`, `restricted` |
| `processing_status` | String(20) | No | Default `pending`; `pending`, `processing`, `indexed`, `failed`, `archived` |
| `embedding_model` | String(150) | Yes | Tên embedding model |
| `processing_error` | Text | Yes | Thông tin lỗi xử lý |
| `created_at` | DateTime | No | Default `CURRENT_TIMESTAMP` |
| `updated_at` | DateTime | No | Default `CURRENT_TIMESTAMP`; ORM cập nhật khi update |

Unique partial indexes:
- Global: `content_hash` unique khi `owner_user_id IS NULL`.
- Personal: (`owner_user_id`, `content_hash`) unique khi `owner_user_id IS NOT NULL`.

#### `document_chunks`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `document_id` | Integer | No | FK → `documents.id`, ON DELETE CASCADE |
| `chunk_index` | Integer | No | >= 0; UNIQUE cùng `document_id` |
| `page_number` | Integer | Yes | NULL hoặc >= 1 |
| `content` | Text | No | Không được rỗng |
| `content_hash` | String(64) | No | Độ dài 64 ký tự |
| `token_count` | Integer | Yes | NULL hoặc >= 0 |
| `vector_id` | String(100) | No | NOT NULL, không rỗng, UNIQUE |
| `created_at` | DateTime | No | Default `CURRENT_TIMESTAMP` |

`vector_id` dùng để xác định embedding tương ứng trong ChromaDB.

### 4.5. Study Plan

#### `study_plans`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `user_id` | Integer | No | FK → `users.id`, ON DELETE CASCADE |
| `title` | String(200) | No | Tiêu đề kế hoạch |
| `target_score` | Integer | No | 0–990 |
| `start_date` | Date | No | Ngày bắt đầu |
| `end_date` | Date | No | >= `start_date` |
| `daily_minutes` | Integer | No | > 0 |
| `status` | String(20) | No | Default `active`; `active`, `completed`, `paused`, `cancelled` |
| `created_at` | DateTime | No | Default `CURRENT_TIMESTAMP` |
| `updated_at` | DateTime | No | Default `CURRENT_TIMESTAMP`; ORM cập nhật khi update |

Partial unique index `uq_study_plans_one_active_per_user`: mỗi `user_id` chỉ có tối đa một kế hoạch có `status = 'active'`.

#### `study_plan_tasks`

| Cột | Kiểu | Null | Ghi chú |
|---|---|---:|---|
| `id` | Integer | No | PK, autoincrement |
| `study_plan_id` | Integer | No | FK → `study_plans.id`, ON DELETE CASCADE |
| `skill_id` | Integer | Yes | FK → `skills.id`, ON DELETE SET NULL |
| `task_type` | String(20) | No | `practice`, `review`, `quiz` |
| `scheduled_date` | Date | No | Ngày dự kiến |
| `estimated_minutes` | Integer | No | > 0 |
| `target_question_count` | Integer | No | > 0 |
| `status` | String(20) | No | Default `pending`; `pending`, `completed`, `skipped` |
| `completed_at` | DateTime | Yes | Thời điểm hoàn thành |

## 5. Khóa ngoại và quy tắc xóa

| Bảng/cột FK | Tham chiếu | ON DELETE |
|---|---|---|
| `student_profiles.user_id` | `users.id` | CASCADE |
| `questions.owner_user_id` | `users.id` | CASCADE |
| `question_options.question_id` | `questions.id` | CASCADE |
| `question_skills.question_id` | `questions.id` | CASCADE |
| `question_skills.skill_id` | `skills.id` | CASCADE |
| `quiz_sessions.user_id` | `users.id` | RESTRICT |
| `quiz_items.quiz_session_id` | `quiz_sessions.id` | RESTRICT |
| `quiz_items.question_id` | `questions.id` | RESTRICT |
| `attempts.user_id` | `users.id` | RESTRICT |
| `attempts.quiz_item_id` | `quiz_items.id` | RESTRICT |
| `chat_sessions.user_id` | `users.id` | CASCADE |
| `chat_messages.chat_session_id` | `chat_sessions.id` | CASCADE |
| `documents.owner_user_id` | `users.id` | CASCADE |
| `document_chunks.document_id` | `documents.id` | CASCADE |
| `study_plans.user_id` | `users.id` | CASCADE |
| `study_plan_tasks.study_plan_id` | `study_plans.id` | CASCADE |
| `study_plan_tasks.skill_id` | `skills.id` | SET NULL |

SQLite foreign key enforcement phải được bật trên từng connection. Cấu hình connection event trong `backend/app/db/session.py` chịu trách nhiệm bật `PRAGMA foreign_keys = ON`.

## 6. Unique Constraints và Indexes

### Unique constraints / unique indexes

- `users.email`.
- `skills.code`.
- `question_options(question_id, option_key)`.
- `question_skills(question_id, skill_id)` thông qua composite primary key.
- `quiz_items(quiz_session_id, position)`.
- `quiz_items(quiz_session_id, question_id)`.
- `attempts(quiz_item_id, attempt_number)`.
- `document_chunks(document_id, chunk_index)`.
- `document_chunks.vector_id`.
- `documents.content_hash` cho Global RAG, bằng partial unique index.
- `documents(owner_user_id, content_hash)` cho Personal RAG, bằng partial unique index.
- `study_plans.user_id` khi `status = 'active'`, bằng partial unique index.

### Các index được khai báo trong ORM

- `ix_questions_part_review_status` (`part`, `review_status`).
- `ix_questions_owner_user_id` (`owner_user_id`).
- `ix_questions_content_hash` (`content_hash`).
- `ix_question_options_question_id` (`question_id`).
- `ix_question_skills_skill_id` (`skill_id`).
- `ix_quiz_sessions_user_started` (`user_id`, `started_at`).
- `ix_quiz_items_question_id` (`question_id`).
- `ix_attempts_user_submitted` (`user_id`, `submitted_at`).
- `ix_chat_sessions_user_updated_at` (`user_id`, `updated_at`).
- `ix_chat_messages_session_id` (`chat_session_id`, `id`).
- `ix_documents_status_permission` (`processing_status`, `usage_permission_status`).
- `ix_documents_owner_status` (`owner_user_id`, `processing_status`).
- `ix_document_chunks_document_id` (`document_id`).
- `ix_study_plans_user_status` (`user_id`, `status`).
- `ix_study_plan_tasks_plan_date_status` (`study_plan_id`, `scheduled_date`, `status`).
- `ix_study_plan_tasks_skill_id` (`skill_id`).

## 7. CHECK Constraints

Các giá trị được giới hạn trong ORM:

- `users.role`: `student`, `admin`.
- `student_profiles.target_score`: NULL hoặc 0–990.
- `skills.category`: `grammar`, `vocabulary`, `reading`, `other`.
- `questions.part`: 5, 6, 7.
- `questions.correct_option_key`: A/B/C/D.
- `questions.difficulty`: NULL hoặc 1–5.
- `questions.review_status`: `draft`, `pending_review`, `approved`, `rejected`.
- `questions.source_type`: `original`, `licensed`, `ai_generated`, `user_uploaded`, `third_party`.
- `questions.usage_permission_status`: `unknown`, `granted`, `restricted`.
- `questions.visibility`: `public`, `private`; private question phải có owner.
- Nội dung `questions.content` và `question_options.content` không được rỗng.
- `quiz_sessions.status`: `in_progress`, `submitted`, `abandoned`.
- `quiz_sessions.finished_at` phải NULL hoặc >= `started_at`.
- `quiz_items.position` >= 1; `answer_key_snapshot` là A/B/C/D.
- `attempts.attempt_number` >= 1; `selected_option_key` là A/B/C/D; `time_spent_seconds` NULL hoặc >= 0.
- `chat_messages.role`: `user`, `assistant`; nội dung không được rỗng.
- `documents.document_type`: `pdf`, `docx`, `txt`, `md`, `html`.
- `documents.usage_permission_status`: `unknown`, `granted`, `restricted`.
- `documents.processing_status`: `pending`, `processing`, `indexed`, `failed`, `archived`.
- `documents.title`, `original_filename`, `storage_path` không được rỗng; `content_hash` dài 64 ký tự.
- `document_chunks.chunk_index` >= 0; content không rỗng; `content_hash` dài 64 ký tự; `vector_id` không rỗng; `token_count` NULL hoặc >= 0; `page_number` NULL hoặc >= 1.
- `study_plans.target_score` 0–990; `daily_minutes` > 0; `end_date` >= `start_date`; status thuộc `active`, `completed`, `paused`, `cancelled`.
- `study_plan_tasks.task_type`: `practice`, `review`, `quiz`; status: `pending`, `completed`, `skipped`; `estimated_minutes` và `target_question_count` > 0.

## 8. Quy tắc nghiệp vụ và tính toàn vẹn dữ liệu

1. Đáp án chính thức dùng để chấm nằm trong `questions.correct_option_key`; LLM không tự quyết định đáp án chấm điểm chính thức.
2. Câu hỏi có metadata nguồn, giấy phép/quyền sử dụng và trạng thái review.
3. Câu hỏi AI sinh cần qua quy trình kiểm duyệt trước khi được sử dụng theo chính sách sản phẩm.
4. `questions.part` hiện cho phép 5, 6, 7 ở tầng schema; điều này không tự khẳng định toàn bộ trải nghiệm Part 5–7 đã hoàn thành.
5. `quiz_items` giữ `question_snapshot` và `answer_key_snapshot` để bảo toàn nội dung/đáp án được gán vào phiên, kể cả khi câu hỏi nguồn thay đổi về sau.
6. Các FK của quiz history dùng `ON DELETE RESTRICT` để hạn chế xóa dữ liệu lịch sử đang được tham chiếu.
7. Không trả `answer_key_snapshot` cho client trước khi người học nộp bài; đây là quy tắc API/service, không chỉ là constraint database.
8. `attempts.is_correct` và `is_retry` là dữ liệu do tầng ứng dụng/service xác định; CHECK constraint không tự xác minh logic chấm hoặc lịch sử làm lại.
9. `documents.owner_user_id IS NULL` biểu thị tài liệu dùng chung; có owner biểu thị tài liệu cá nhân. Phân quyền truy cập vẫn phải được kiểm tra ở tầng service.
10. `document_chunks.vector_id` liên kết chunk trong SQLite với embedding tương ứng trong ChromaDB. Hai hệ lưu trữ cần được đồng bộ bởi tầng xử lý ứng dụng.
11. `study_plans` chỉ cho phép tối đa một plan active trên mỗi user thông qua partial unique index.
12. Schema Study Plan hiện lưu lịch và loại task tổng quát; không có bảng riêng cho flashcards, vocabulary items hoặc wrong-answer review.

## 9. Quy ước thời gian và SQLite

- Các cột `DateTime` trong ORM hiện khai báo `DateTime(timezone=False)`.
- Giá trị mặc định phía database thường dùng `CURRENT_TIMESTAMP`.
- Tài liệu thiết kế quy ước tầng ứng dụng chuẩn hóa timestamp theo UTC khi ghi/đọc; SQLite `DATETIME` không tự lưu timezone offset theo cấu hình này.
- `student_profiles.timezone` lưu timezone của người học, mặc định `Asia/Ho_Chi_Minh`.
- Bật SQLite foreign key enforcement trên mỗi connection bằng `PRAGMA foreign_keys = ON`.
- Không commit database SQLite chứa dữ liệu cá nhân hoặc dữ liệu runtime lên Git.

## 10. Alembic Migration History

Các revision trong bộ source được rà soát tạo thành chuỗi sau:

| Revision | Mục đích |
|---|---|
| `96035621403c` | Tạo Core tables |
| `da7ab3c9873a` | Tạo Quiz tables |
| `55db8077d91e` | Bổ sung nguồn `third_party` và explanation cho câu hỏi |
| `b7e4c91a2d63` | Bổ sung kỹ năng Grammar Part 5 |
| `c4d8e2a91f70` | Bổ sung kỹ năng Pronouns |
| `c725be9f9c89` | Tạo Tutor Chat tables |
| `a91e6c4d2f80` | Tạo Global RAG document tables |
| `e2f7a6c91d34` | Bổ sung metadata xử lý tài liệu, gồm page number cho chunks |
| `f1a9c3d7e205` | Bổ sung document ownership và quy tắc unique hash Global/Personal |
| `f2f8eab7a67a` | Tạo Study Plan tables |

Revision cuối trong tập migration được cung cấp: `f2f8eab7a67a`.

> Đây là revision cuối của các file được gửi để review. Muốn xác nhận revision đang áp dụng trên database local, chạy `alembic current`; muốn xác nhận migration head của source checkout, chạy `alembic heads`.

## 11. Quy trình migration an toàn

1. Xem `alembic current` và `alembic heads` trước khi thay đổi schema.
2. Xác minh database URL và đúng database đích.
3. Sao lưu SQLite trước khi upgrade database có dữ liệu cần giữ.
4. Review toàn bộ migration autogenerate; không áp dụng mù quáng.
5. Chạy migration trên SQLite tạm và kiểm thử constraint/FK trước khi nâng cấp database ứng dụng.
6. Sau upgrade, kiểm tra revision, `PRAGMA foreign_keys`, `PRAGMA integrity_check` và foreign key violations.
7. Không dùng `Base.metadata.create_all()` để cập nhật schema database ứng dụng.
8. Không dùng `alembic stamp` để thay thế migration thực sự.
9. Không downgrade database có dữ liệu thật khi chưa đánh giá ảnh hưởng và sao lưu.
10. Không commit database SQLite, backup database, `.env`, API keys hoặc dữ liệu cá nhân.

`Base.metadata.create_all()` chỉ phù hợp với isolated test database nếu test setup chủ động sử dụng cách này; không thay thế Alembic trong môi trường ứng dụng.

## 12. Những thành phần chưa có bảng riêng trong schema hiện tại

Các model và migration được cung cấp **không có** các bảng sau:

- `student_skill_mastery`.
- `passages`.
- Bảng flashcards/vocabulary items cá nhân.
- Bảng wrong-answer review riêng.

Điều này chỉ xác nhận chưa có ORM model/migration tạo các bảng riêng tương ứng trong source được rà soát. Một số logic có thể được xử lý ở service hoặc lưu trong cấu trúc hiện có; cần kiểm tra các tầng đó trước khi kết luận chức năng hoàn toàn chưa tồn tại.

## 13. Ghi chú phạm vi tính năng

- Schema `questions` cho phép `part` 5, 6, 7; không đồng nghĩa toàn bộ Reading Practice/Full Test Mode đã hoàn thiện.
- Schema có `study_plans` và `study_plan_tasks`; dữ liệu bảng không tự chứng minh người học đã có thể thực hiện toàn bộ bài tập trực tiếp từ từng task.
- Schema có `chat_sessions` và `chat_messages`; ngữ cảnh bôi đen văn bản trong Tutor không được biểu diễn thành một bảng riêng trong các model được rà soát.
- Student Modeling/Adaptive Recommendation có thể có logic service, nhưng bộ ORM này chưa có bảng `student_skill_mastery`.

## 14. File nguồn liên quan

- `backend/app/db/base.py`
- `backend/app/db/session.py`
- `backend/app/db/models/__init__.py`
- `backend/app/db/models/core.py`
- `backend/app/db/models/quiz.py`
- `backend/app/db/models/chat.py`
- `backend/app/db/models/documents.py`
- `backend/app/db/models/study_plan.py`
- `backend/alembic/env.py`
- `backend/alembic/versions/`

---

**Lưu ý cập nhật:** Khi thêm/sửa model hoặc migration, cập nhật tài liệu này cùng pull request/commit tương ứng. Luôn đối chiếu cả ORM Models và Alembic migrations; không chỉ sửa ERD theo ý tưởng hoặc roadmap.
