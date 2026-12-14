"""Regression tests for POST /tutor/explain on Part 6 and Part 7 reading passage questions."""

from __future__ import annotations

from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import Question, QuestionOption, ReadingPassage
from backend.app.main import app
from backend.app.security.rate_limit import reset_rate_limiters


def _setup_client():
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


def test_tutor_explain_supports_part6_and_part7_with_passage_context() -> None:
    client, SessionLocal = _setup_client()
    try:
        reg = client.post(
            "/auth/register",
            json={"email": "p7_explain@example.com", "password": "Part7Explain@2026"},
        )
        assert reg.status_code == 201
        login = client.post(
            "/auth/login",
            json={"email": "p7_explain@example.com", "password": "Part7Explain@2026"},
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        with SessionLocal() as db:
            passage = ReadingPassage(
                part=7,
                title="Office Chat - Party Planning",
                passage_type="single",
                content="Sarah: Remember to keep the surprise celebration a secret until 3 PM.",
                source_type="original",
                usage_permission_status="granted",
                visibility="public",
                content_hash="b" * 64,
            )
            db.add(passage)
            db.flush()

            q7 = Question(
                part=7,
                passage_id=passage.id,
                question_order=1,
                content="What are the speakers planning?",
                correct_option_key="B",
                difficulty=2,
                review_status="approved",
                source_type="original",
                usage_permission_status="granted",
                visibility="public",
                content_hash="c" * 64,
                options=[
                    QuestionOption(option_key="A", content="A training session"),
                    QuestionOption(option_key="B", content="A surprise celebration"),
                    QuestionOption(option_key="C", content="A job interview"),
                    QuestionOption(option_key="D", content="A budget meeting"),
                ],
            )
            db.add(q7)
            db.commit()
            q7_id = q7.id

        captured: dict[str, object] = {}

        def fake_explain(**kwargs):
            captured.update(kwargs)
            return "Đáp án đúng là B vì đoạn hội thoại nhắc đến 'surprise celebration'."

        with patch(
            "backend.app.api.routes.tutor.explain_toeic_question",
            side_effect=fake_explain,
        ):
            resp = client.post(
                "/tutor/explain",
                headers=headers,
                json={"question_id": q7_id},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["question_id"] == q7_id
        assert data["correct_option_key"] == "B"
        assert "surprise celebration" in str(captured["question_content"])
        assert "Office Chat - Party Planning" in str(captured["question_content"])
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()
