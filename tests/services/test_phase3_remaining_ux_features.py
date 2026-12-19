"""Tests for Phase 3 remaining UX features:
- Account Settings & Change Password
- Time-per-Question Pacing Analytics (/dashboard/pacing)
- Tutor Chat Management (Search / Rename / Delete)
- Generate Quiz from Personal RAG Document
- QuizAPIClient.save_draft payload fix
"""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import (
    ChatMessage,
    ChatSession,
    Document,
    DocumentChunk,
    Question,
    QuestionOption,
    User,
)
from backend.app.main import app
from backend.app.security.rate_limit import reset_rate_limiters
from frontend.quiz_api_client import QuizAPIClient


def _setup_env():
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
    reset_rate_limiters()
    return TestClient(app), TestingSessionLocal


def _register_and_login(
    client: TestClient,
    email: str,
    password: str = "Phase3StrongPass@2026",
) -> dict[str, str]:
    r = client.post("/auth/register", json={"email": email, "password": password})
    assert r.status_code == 201
    login = client.post("/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_account_settings_and_change_password() -> None:
    client, _ = _setup_env()
    try:
        headers = _register_and_login(client, "acct_user@example.com")

        resp = client.get("/auth/account-settings", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["email"] == "acct_user@example.com"
        assert body["timezone"] == "Asia/Ho_Chi_Minh"
        assert body["ai_quota_daily_limit"] > 0

        upd = client.patch(
            "/auth/account-settings",
            headers=headers,
            json={"target_score": 420, "timezone": "UTC"},
        )
        assert upd.status_code == 200
        assert upd.json()["target_score"] == 420
        assert upd.json()["timezone"] == "UTC"

        bad_score = client.patch(
            "/auth/account-settings",
            headers=headers,
            json={"target_score": 700},
        )
        assert bad_score.status_code == 422

        bad_tz = client.patch(
            "/auth/account-settings",
            headers=headers,
            json={"timezone": "Invalid/Timezone_XYZ"},
        )
        assert bad_tz.status_code == 422

        wrong_pwd = client.post(
            "/auth/change-password",
            headers=headers,
            json={
                "current_password": "WrongPassword@2026",
                "new_password": "BrandNewPassword@2026",
            },
        )
        assert wrong_pwd.status_code == 400

        ok_pwd = client.post(
            "/auth/change-password",
            headers=headers,
            json={
                "current_password": "Phase3StrongPass@2026",
                "new_password": "BrandNewPassword@2026",
            },
        )
        assert ok_pwd.status_code == 200

        login_new = client.post(
            "/auth/login",
            json={"email": "acct_user@example.com", "password": "BrandNewPassword@2026"},
        )
        assert login_new.status_code == 200
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_dashboard_pacing_analytics_by_part() -> None:
    client, SessionLocal = _setup_env()
    try:
        headers = _register_and_login(client, "pacing_user@example.com")

        with SessionLocal() as db:
            q5 = Question(
                part=5,
                content="Submit the form _______ Monday.",
                correct_option_key="A",
                review_status="approved",
                source_type="original",
                usage_permission_status="granted",
                visibility="public",
                content_hash="p5" + "1" * 62,
                options=[
                    QuestionOption(option_key="A", content="by"),
                    QuestionOption(option_key="B", content="at"),
                    QuestionOption(option_key="C", content="in"),
                    QuestionOption(option_key="D", content="to"),
                ],
            )
            db.add(q5)
            db.commit()

        sess = client.post(
            "/quiz-sessions",
            headers=headers,
            json={"part": 5, "question_count": 1},
        ).json()
        item_id = sess["items"][0]["id"]

        sub = client.post(
            f"/quiz-sessions/{sess['id']}/submit",
            headers=headers,
            json={
                "answers": [
                    {
                        "quiz_item_id": item_id,
                        "selected_option_key": "A",
                        "time_spent_seconds": 50,
                    }
                ]
            },
        )
        assert sub.status_code == 200

        pacing = client.get("/dashboard/pacing", headers=headers)
        assert pacing.status_code == 200
        data = pacing.json()
        assert data["has_timing_data"] is True
        assert data["total_timed_questions"] == 1
        assert len(data["parts"]) == 1
        p5 = data["parts"][0]
        assert p5["part"] == 5
        assert p5["avg_seconds"] == 50.0
        assert p5["status"] == "slow"
        assert len(data["warnings"]) == 1
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_tutor_chat_search_rename_and_delete_isolation() -> None:
    client, SessionLocal = _setup_env()
    try:
        h1 = _register_and_login(client, "chat_owner@example.com")
        h2 = _register_and_login(client, "chat_other@example.com")

        with SessionLocal() as db:
            u1 = db.scalar(select(User).where(User.email == "chat_owner@example.com"))
            assert u1 is not None
            s1 = ChatSession(user_id=u1.id, title="Hỏi ngữ pháp Đảo ngữ")
            s2 = ChatSession(user_id=u1.id, title="Từ vựng hợp đồng kinh tế")
            db.add_all([s1, s2])
            db.flush()
            db.add(ChatMessage(chat_session_id=s1.id, role="user", content="Giải thích đảo ngữ"))
            db.commit()
            s1_id = s1.id

        searched = client.get("/tutor/sessions", headers=h1, params={"search": "đảo ngữ"})
        assert searched.status_code == 200
        assert searched.json()["total"] == 1
        assert searched.json()["items"][0]["id"] == s1_id

        ren_other = client.patch(
            f"/tutor/sessions/{s1_id}",
            headers=h2,
            json={"title": "Hacked title"},
        )
        assert ren_other.status_code == 404

        ren_ok = client.patch(
            f"/tutor/sessions/{s1_id}",
            headers=h1,
            json={"title": "Ôn tập Đảo ngữ Part 5"},
        )
        assert ren_ok.status_code == 200
        assert ren_ok.json()["title"] == "Ôn tập Đảo ngữ Part 5"

        del_other = client.delete(f"/tutor/sessions/{s1_id}", headers=h2)
        assert del_other.status_code == 404

        del_ok = client.delete(f"/tutor/sessions/{s1_id}", headers=h1)
        assert del_ok.status_code == 204

        after = client.get("/tutor/sessions", headers=h1)
        assert after.json()["total"] == 1
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_generate_quiz_from_personal_document_and_save_draft_client() -> None:
    captured_body = {}

    def fake_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.path == "/quiz-sessions/12/draft"
        captured_body.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "session_id": 12,
                "answers": captured_body["answers"],
                "flagged_item_ids": captured_body["flagged_item_ids"],
                "updated_at": 1700000000.0,
            },
        )

    with QuizAPIClient(
        base_url="http://testserver",
        access_token="tok",
        transport=httpx.MockTransport(fake_handler),
    ) as qclient:
        res = qclient.save_draft(12, answers={"101": "C"}, flagged_item_ids=[101])
        assert res["answers"] == {"101": "C"}
        assert res["flagged_item_ids"] == [101]

    client, SessionLocal = _setup_env()
    try:
        h1 = _register_and_login(client, "doc_owner@example.com")
        h2 = _register_and_login(client, "doc_other@example.com")

        with SessionLocal() as db:
            u1 = db.scalar(select(User).where(User.email == "doc_owner@example.com"))
            assert u1 is not None
            doc = Document(
                owner_user_id=u1.id,
                title="Ghi chu Ngu phap Gioi tu TOEIC",
                document_type="txt",
                storage_path="personal_documents/1/notes.txt",
                original_filename="notes.txt",
                content_hash="f" * 64,
                processing_status="indexed",
                usage_permission_status="granted",
            )
            db.add(doc)
            db.flush()
            db.add(
                DocumentChunk(
                    document_id=doc.id,
                    chunk_index=0,
                    content=(
                        "Prepositions of deadline: Use 'by' for deadlines (by Friday). "
                        "Use 'until' for continuous actions up to a point in time."
                    ),
                    content_hash="e" * 64,
                    token_count=25, vector_id="vec-doc-1-chunk-0",
                )
            )
            db.commit()
            doc_id = doc.id

        other_resp = client.post(
            f"/documents/personal/{doc_id}/generate-quiz",
            headers=h2,
            json={"question_count": 2},
        )
        assert other_resp.status_code == 404

        mock_generated = [
            {
                "content": "All expense reports must be submitted _______ Friday afternoon.",
                "options": {"A": "by", "B": "until", "C": "during", "D": "between"},
                "correct_option_key": "A",
                "difficulty": 2,
                "explanation": "Dùng 'by' trước mốc thời gian hạn chót theo ghi chú của bạn.",
            },
            {
                "content": "The reception desk will remain open _______ 6:00 PM.",
                "options": {"A": "by", "B": "until", "C": "from", "D": "within"},
                "correct_option_key": "B",
                "difficulty": 2,
                "explanation": "Dùng 'until' cho hành động kéo dài liên tục đến mốc thời gian.",
            },
        ]

        with patch(
            "backend.app.services.personal_rag_service._call_gemini_for_document_quiz",
            return_value=mock_generated,
        ):
            gen_resp = client.post(
                f"/documents/personal/{doc_id}/generate-quiz",
                headers=h1,
                json={"question_count": 2},
            )

        assert gen_resp.status_code == 201
        quiz_sess = gen_resp.json()
        assert quiz_sess["status"] == "in_progress"
        assert quiz_sess["question_count"] == 2
        assert len(quiz_sess["items"]) == 2
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()
