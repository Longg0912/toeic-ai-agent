"""Tests for /mistakes/summary, /mistakes, and /mistakes/drill."""

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import (
    Attempt,
    Question,
    QuestionOption,
    QuizItem,
    QuizSession,
    User,
)
from backend.app.main import app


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
    password = "TestPassword@2026"
    reg = client.post(
        "/auth/register",
        json={"email": email, "password": password},
    )
    assert reg.status_code == 201
    login = client.post(
        "/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    return login.json()["access_token"]


def _seed_question_and_wrong_attempt(
    db,
    *,
    user_id: int,
    part: int,
    content: str,
    correct_key: str,
    selected_key: str,
    content_hash: str,
) -> int:
    q = Question(
        part=part,
        content=content,
        explanation="Grammar explanation.",
        correct_option_key=correct_key,
        difficulty=2,
        review_status="approved",
        source_type="original",
        usage_permission_status="granted",
        visibility="public",
        content_hash=content_hash,
    )
    db.add(q)
    db.flush()

    options = [
        {"option_key": k, "content": f"Option {k}"}
        for k in ("A", "B", "C", "D")
    ]
    for opt in options:
        db.add(
            QuestionOption(
                question_id=q.id,
                option_key=opt["option_key"],
                content=opt["content"],
            )
        )

    now = datetime.now(timezone.utc)
    qs = QuizSession(
        user_id=user_id,
        status="submitted",
        started_at=now,
        finished_at=now,
    )
    db.add(qs)
    db.flush()

    qi = QuizItem(
        quiz_session_id=qs.id,
        question_id=q.id,
        position=1,
        question_snapshot={
            "part": part,
            "content": content,
            "difficulty": 2,
            "options": options,
            "skill_codes": ["grammar_tense"],
            "passage": None,
            "explanation": "Grammar explanation.",
        },
        answer_key_snapshot=correct_key,
    )
    db.add(qi)
    db.flush()

    db.add(
        Attempt(
            user_id=user_id,
            quiz_item_id=qi.id,
            attempt_number=1,
            selected_option_key=selected_key,
            is_correct=(selected_key == correct_key),
            is_retry=False,
            submitted_at=now,
        )
    )
    db.commit()
    return q.id


def test_mistake_notebook_and_drill_end_to_end():
    client, SessionLocal = _setup_test_env()
    try:
        token_a = _register_and_login(client, "student_a@example.com")
        token_b = _register_and_login(client, "student_b@example.com")
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        with SessionLocal() as db:
            user_a = db.query(User).filter(User.email == "student_a@example.com").one()
            q5_id = _seed_question_and_wrong_attempt(
                db,
                user_id=user_a.id,
                part=5,
                content="The report _____ submitted yesterday.",
                correct_key="B",
                selected_key="A",
                content_hash="a" * 64,
            )
            _seed_question_and_wrong_attempt(
                db,
                user_id=user_a.id,
                part=7,
                content="What is the purpose of the memo?",
                correct_key="C",
                selected_key="D",
                content_hash="b" * 64,
            )

        # 1. Summary reflects 2 unresolved mistakes (1 Part 5, 1 Part 7)
        summary = client.get("/mistakes/summary", headers=headers_a)
        assert summary.status_code == 200
        s_data = summary.json()
        assert s_data["total_mistakes"] == 2
        assert s_data["unresolved_count"] == 2
        assert s_data["resolved_count"] == 0
        assert s_data["unresolved_by_part"]["part_5"] == 1
        assert s_data["unresolved_by_part"]["part_7"] == 1

        # 2. User B sees 0 mistakes (strict user isolation)
        summary_b = client.get("/mistakes/summary", headers=headers_b)
        assert summary_b.status_code == 200
        assert summary_b.json()["total_mistakes"] == 0

        # 3. Filter list by Part 5
        list_p5 = client.get("/mistakes?part=5&status=unresolved", headers=headers_a)
        assert list_p5.status_code == 200
        assert list_p5.json()["total"] == 1
        assert list_p5.json()["items"][0]["question_id"] == q5_id

        # 4. Create Mistake Drill for Part 5 and answer it correctly
        drill = client.post(
            "/mistakes/drill",
            headers=headers_a,
            json={"question_count": 5, "part": 5},
        )
        assert drill.status_code == 201
        drill_data = drill.json()
        assert drill_data["question_count"] == 1
        quiz_item_id = drill_data["items"][0]["quiz_item_id"]

        submit = client.post(
            f"/quiz-sessions/{drill_data['session_id']}/submit",
            headers=headers_a,
            json={
                "answers": [
                    {
                        "quiz_item_id": quiz_item_id,
                        "selected_option_key": "B",
                    }
                ]
            },
        )
        assert submit.status_code == 200
        assert submit.json()["correct_count"] == 1

        # 5. Summary now shows 1 unresolved and 1 resolved
        summary_after = client.get("/mistakes/summary", headers=headers_a)
        assert summary_after.status_code == 200
        sa = summary_after.json()
        assert sa["unresolved_count"] == 1
        assert sa["resolved_count"] == 1
        assert sa["unresolved_by_part"]["part_5"] == 0
    finally:
        app.dependency_overrides.clear()
