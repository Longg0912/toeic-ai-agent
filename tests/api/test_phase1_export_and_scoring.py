"""Tests for Phase 1 features: TOEIC 5-495 scoring, Mini Test 25Q, Anki CSV & Mistake exports."""

import csv
import io

from docx import Document as DocxDocument
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import (
    Question,
    QuestionOption,
    ReadingPassage,
    User,
)
from backend.app.main import app
from backend.app.services.toeic_scoring import estimate_toeic_reading_score


def _setup_test_env():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    TestingSessionLocal = sessionmaker(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app), TestingSessionLocal


def _register_and_login(client: TestClient, email: str) -> str:
    password = "Phase1Password@2026"
    reg = client.post("/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 201
    login = client.post("/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    return login.json()["access_token"]


def test_toeic_reading_score_estimator_curve() -> None:
    zero = estimate_toeic_reading_score(0, 100)
    mid = estimate_toeic_reading_score(50, 100)
    high = estimate_toeic_reading_score(80, 100)
    perfect = estimate_toeic_reading_score(100, 100)

    assert zero["estimated_reading_score"] == 5
    assert zero["cefr_level"] == "A1"
    assert mid["estimated_reading_score"] == 215
    assert high["estimated_reading_score"] == 395
    assert high["cefr_level"] == "B2"
    assert perfect["estimated_reading_score"] == 495
    assert perfect["cefr_level"] == "C1"
    assert perfect["is_full_test_calibration"] is True

    for correct in range(0, 26):
        res = estimate_toeic_reading_score(correct, 25)
        score = res["estimated_reading_score"]
        assert 5 <= score <= 495
        assert score % 5 == 0


def test_vocab_anki_csv_export_and_user_isolation() -> None:
    client, _ = _setup_test_env()
    try:
        token_a = _register_and_login(client, "anki_a@example.com")
        token_b = _register_and_login(client, "anki_b@example.com")
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        create = client.post(
            "/vocab",
            headers=headers_a,
            json={
                "word": "reimbursement",
                "part_of_speech": "noun",
                "phonetic": "/ˌriː.ɪmˈbɜːrs.mənt/",
                "meaning": "sự hoàn tiền công tác phí",
                "example": "Submit receipts for reimbursement.",
            },
        )
        assert create.status_code == 201

        resp_a = client.get("/vocab/export/anki", headers=headers_a)
        assert resp_a.status_code == 200
        assert "text/csv" in resp_a.headers["content-type"]
        assert "toeic_vocab_anki.csv" in resp_a.headers["content-disposition"]

        rows_a = list(csv.reader(io.StringIO(resp_a.content.decode("utf-8-sig"))))
        assert rows_a[0] == ["Front", "Back", "Tags"]
        assert len(rows_a) == 2
        assert "reimbursement" in rows_a[1][0]
        assert "sự hoàn tiền công tác phí" in rows_a[1][1]
        assert "toeic_srs" in rows_a[1][2]

        # User B gets only header row (strict isolation)
        resp_b = client.get("/vocab/export/anki", headers=headers_b)
        assert resp_b.status_code == 200
        rows_b = list(csv.reader(io.StringIO(resp_b.content.decode("utf-8-sig"))))
        assert len(rows_b) == 1
    finally:
        app.dependency_overrides.clear()


def test_mistake_exports_docx_html_md_and_mini_test_scoring() -> None:
    client, SessionLocal = _setup_test_env()
    try:
        token = _register_and_login(client, "phase1_user@example.com")
        headers = {"Authorization": f"Bearer {token}"}

        # Seed 8 Part 5, 4 Part 6 (1 passage), and 13 Part 7 (4 passages) approved questions
        with SessionLocal() as db:
            _ = db.query(User).filter(User.email == "phase1_user@example.com").one()
            counter = 1

            def add_q(part: int, passage_id: int | None = None, order: int | None = None) -> Question:
                nonlocal counter
                q = Question(
                    part=part,
                    passage_id=passage_id,
                    question_order=order,
                    content=f"Sample TOEIC Part {part} question #{counter} _____ here.",
                    explanation="Giải thích tiếng Việt chuẩn.",
                    correct_option_key="A",
                    difficulty=2,
                    review_status="approved",
                    source_type="original",
                    usage_permission_status="granted",
                    visibility="public",
                    content_hash=f"{counter:064x}",
                )
                counter += 1
                db.add(q)
                db.flush()
                for key in ("A", "B", "C", "D"):
                    db.add(
                        QuestionOption(
                            question_id=q.id,
                            option_key=key,
                            content=f"Choice {key}",
                        )
                    )
                return q

            for _ in range(8):
                add_q(5)

            p6 = ReadingPassage(
                part=6,
                title="Office Memo",
                passage_type="text_completion",
                content="Dear team, please review the updated schedule [1] before Friday.",
                source_type="original",
                usage_permission_status="granted",
                visibility="public",
                content_hash="a" * 64,
            )
            db.add(p6)
            db.flush()
            for idx in range(1, 5):
                add_q(6, passage_id=p6.id, order=idx)

            for p_idx in range(4):
                q_count = 4 if p_idx < 3 else 1
                p7 = ReadingPassage(
                    part=7,
                    title=f"Notice #{p_idx + 1}",
                    passage_type="single",
                    content=f"Company announcement #{p_idx + 1} regarding quarterly operations.",
                    source_type="original",
                    usage_permission_status="granted",
                    visibility="public",
                    content_hash=f"{(1000 + p_idx):064x}",
                )
                db.add(p7)
                db.flush()
                for q_ord in range(1, q_count + 1):
                    add_q(7, passage_id=p7.id, order=q_ord)

            db.commit()

        # 1. Start Mini Reading Test (25 questions: 8 P5 + 4 P6 + 13 P7)
        mini = client.post("/quiz-sessions/mini-reading-test", headers=headers)
        assert mini.status_code == 201
        mini_data = mini.json()
        assert mini_data["question_count"] == 25
        parts = [it["part"] for it in mini_data["items"]]
        assert parts.count(5) == 8
        assert parts.count(6) == 4
        assert parts.count(7) == 13

        # 2. Submit with 20 correct ("A") and 5 wrong ("B") -> 80% -> 395/495
        answers = [
            {
                "quiz_item_id": item["id"],
                "selected_option_key": "A" if idx < 20 else "B",
            }
            for idx, item in enumerate(mini_data["items"])
        ]
        submit = client.post(
            f"/quiz-sessions/{mini_data['id']}/submit",
            headers=headers,
            json={"answers": answers},
        )
        assert submit.status_code == 200
        sub_data = submit.json()
        assert sub_data["correct_count"] == 20
        assert sub_data["estimated_reading_score"] == 395

        # 3. History list also includes estimated_reading_score
        hist = client.get("/quiz-sessions", headers=headers)
        assert hist.status_code == 200
        assert hist.json()["items"][0]["estimated_reading_score"] == 395

        # 4. Export Mistake Notebook in all 3 formats (DOCX, HTML, MD)
        docx_resp = client.get("/mistakes/export?format=docx&status=unresolved", headers=headers)
        assert docx_resp.status_code == 200
        doc = DocxDocument(io.BytesIO(docx_resp.content))
        full_docx_text = "\n".join(p.text for p in doc.paragraphs)
        assert "Sổ Tay Lỗi Sai TOEIC Reading" in full_docx_text
        assert "Giải thích tiếng Việt chuẩn." in full_docx_text

        html_resp = client.get("/mistakes/export?format=html&status=unresolved", headers=headers)
        assert html_resp.status_code == 200
        html_text = html_resp.content.decode("utf-8")
        assert "@media print" in html_text
        assert "Sổ Tay Lỗi Sai TOEIC Reading" in html_text

        md_resp = client.get("/mistakes/export?format=md&status=unresolved", headers=headers)
        assert md_resp.status_code == 200
        md_text = md_resp.content.decode("utf-8")
        assert "# Sổ Tay Lỗi Sai TOEIC Reading" in md_text
        assert "[Đáp án đúng]" in md_text
    finally:
        app.dependency_overrides.clear()
