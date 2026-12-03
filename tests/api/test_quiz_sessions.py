
"""Integration tests for POST /quiz-sessions."""

from collections.abc import Iterator
from datetime import date
from hashlib import sha256
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from backend.app.api.deps import get_db
from backend.app.db.models import (
    Attempt,
    Question,
    QuestionOption,
    QuestionSkill,
    QuizItem,
    QuizSession,
    Skill,
    StudyPlanTask,
    User,
)
from backend.app.services.study_plan_service import create_study_plan
from backend.app.db.session import make_engine
from backend.app.main import app
from backend.app.security.jwt_tokens import (
    JWTSettings,
    create_access_token,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG = PROJECT_ROOT / "alembic.ini"

TEST_SECRET = "test-secret-key-that-is-at-least-32-bytes-long"
GRAMMAR_CODE = "TEST_QUIZ_GRAMMAR"
VOCABULARY_CODE = "TEST_QUIZ_VOCABULARY"


def _insert_question(
    session: Session,
    *,
    content: str,
    skill_code: str,
    review_status: str = "approved",
    permission_status: str = "granted",
    option_keys: tuple[str, ...] = ("A", "B", "C", "D"),
) -> Question:
    """Insert a synthetic question for testing."""

    skill = session.scalar(
        select(Skill).where(Skill.code == skill_code)
    )
    assert skill is not None

    question = Question(
        part=5,
        content=content,
        explanation=f"Private explanation for {content}",
        correct_option_key="B",
        difficulty=2,
        review_status=review_status,
        source_type="ai_generated",
        source_name="quiz-session-test",
        source_reference=f"test:quiz-session:{content}",
        usage_permission_status=permission_status,
        visibility="public",
        content_hash=sha256(
            content.encode("utf-8")
        ).hexdigest(),
    )

    session.add(question)
    session.flush()

    for key in option_keys:
        session.add(
            QuestionOption(
                question_id=question.id,
                option_key=key,
                content=f"{key} option for {content}",
            )
        )

    session.add(
        QuestionSkill(
            question_id=question.id,
            skill_id=skill.id,
        )
    )

    session.flush()
    return question


@pytest.fixture
def quiz_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, Engine, dict[str, str]]]:
    """Create an isolated database and an authenticated test client."""

    monkeypatch.setenv("JWT_SECRET_KEY", TEST_SECRET)

    database_path = tmp_path / "quiz_sessions.sqlite3"
    database_url = (
        f"sqlite+pysqlite:///{database_path.as_posix()}"
    )
    test_engine = make_engine(database_url)

    config = Config(str(ALEMBIC_CONFIG))
    previous_overrides = app.dependency_overrides.copy()

    try:
        # Apply the real migrations to a temporary database.
        with test_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")

        with Session(test_engine) as session:
            user = User(
                email="quiz-student@example.com",
                password_hash="test-only-hash",
                role="student",
                is_active=True,
            )
            session.add(user)
            session.flush()
            user_id = user.id

            session.add_all(
                [
                    Skill(
                        code=GRAMMAR_CODE,
                        name="Test Grammar",
                        category="grammar",
                    ),
                    Skill(
                        code=VOCABULARY_CODE,
                        name="Test Vocabulary",
                        category="vocabulary",
                    ),
                ]
            )
            session.flush()

            # Five eligible grammar questions.
            for number in range(1, 6):
                _insert_question(
                    session,
                    content=f"Eligible grammar question {number}",
                    skill_code=GRAMMAR_CODE,
                )

            # Two eligible vocabulary questions.
            for number in range(1, 3):
                _insert_question(
                    session,
                    content=f"Eligible vocabulary question {number}",
                    skill_code=VOCABULARY_CODE,
                )

            # Pending questions must not enter a practice session.
            _insert_question(
                session,
                content="Pending question",
                skill_code=GRAMMAR_CODE,
                review_status="pending_review",
            )

            # Incomplete questions must not enter a practice session.
            _insert_question(
                session,
                content="Incomplete question",
                skill_code=GRAMMAR_CODE,
                option_keys=("A", "B", "C"),
            )

            session.commit()

        token = create_access_token(
            user_id,
            settings=JWTSettings(secret_key=TEST_SECRET),
        )
        headers = {
            "Authorization": f"Bearer {token}",
        }

        def override_get_db() -> Iterator[Session]:
            with Session(test_engine) as session:
                yield session

        app.dependency_overrides[get_db] = override_get_db

        with TestClient(app) as client:
            yield client, test_engine, headers

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        test_engine.dispose()

def _create_study_plan_task(
    engine: Engine,
    *,
    task_type: str = "practice",
    skill_code: str | None = GRAMMAR_CODE,
    question_count: int = 2,
    plan_status: str = "active",
    task_status: str = "pending",
    user_email: str = "quiz-student@example.com",
) -> tuple[int, int]:
    """Create a Study Plan and configure one task for API tests."""

    with Session(engine) as session:
        user = session.scalar(
            select(User).where(User.email == user_email)
        )
        assert user is not None

        plan = create_study_plan(
            session,
            student_id=user.id,
            title="Quiz Integration Test Plan",
            target_score=750,
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 1),
            daily_minutes=30,
        )

        task = session.scalar(
            select(StudyPlanTask)
            .where(StudyPlanTask.study_plan_id == plan.id)
            .order_by(StudyPlanTask.id)
        )
        assert task is not None

        skill = None
        if skill_code is not None:
            skill = session.scalar(
                select(Skill).where(Skill.code == skill_code)
            )
            assert skill is not None

        task.task_type = task_type
        task.skill_id = skill.id if skill is not None else None
        task.target_question_count = question_count
        task.status = task_status
        plan.status = plan_status

        session.commit()

        return plan.id, task.id


def test_create_quiz_session_saves_items_and_hides_answers(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """A session and its items are saved without leaking answers."""

    client, engine, headers = quiz_client

    response = client.post(
        "/quiz-sessions",
        json={"question_count": 3},
        headers=headers,
    )

    assert response.status_code == 201

    data = response.json()
    assert data["status"] == "in_progress"
    assert data["question_count"] == 3
    assert len(data["items"]) == 3

    items = data["items"]
    assert [item["position"] for item in items] == [1, 2, 3]
    assert len({item["question_id"] for item in items}) == 3

    for item in items:
        assert set(item) == {
            "id",
            "question_id",
            "position",
            "content",
            "difficulty",
            "options",
            "skill_codes",
            "part",
            "passage",
        }
        assert len(item["options"]) == 4
        assert [
            option["option_key"]
            for option in item["options"]
        ] == ["A", "B", "C", "D"]

        assert "correct_option_key" not in item
        assert "answer_key_snapshot" not in item
        assert "explanation" not in item

    assert "Private explanation" not in response.text
    assert "answer_key_snapshot" not in response.text
    assert "correct_option_key" not in response.text

    # Confirm that the session and answer-key snapshots were saved.
    with Session(engine) as session:
        saved_session = session.get(QuizSession, data["id"])
        assert saved_session is not None
        assert saved_session.user_id > 0
        assert saved_session.status == "in_progress"

        saved_items = session.scalars(
            select(QuizItem)
            .where(QuizItem.quiz_session_id == data["id"])
            .order_by(QuizItem.position)
        ).all()

        assert len(saved_items) == 3
        assert [item.position for item in saved_items] == [1, 2, 3]
        assert all(
            item.answer_key_snapshot == "B"
            for item in saved_items
        )

        for item in saved_items:
            assert "correct_option_key" not in item.question_snapshot
            assert "answer_key_snapshot" not in item.question_snapshot
            assert item.question_snapshot["explanation"] == (
                f"Private explanation for {item.question_snapshot['content']}"
            )


def test_create_quiz_session_filters_by_skill(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """Only questions matching the requested skill are selected."""

    client, _, headers = quiz_client

    response = client.post(
        "/quiz-sessions",
        json={
            "question_count": 2,
            "skill_code": VOCABULARY_CODE,
        },
        headers=headers,
    )

    assert response.status_code == 201

    data = response.json()
    assert data["question_count"] == 2

    assert all(
        item["skill_codes"] == [VOCABULARY_CODE]
        for item in data["items"]
    )
    assert all(
        item["content"].startswith("Eligible vocabulary")
        for item in data["items"]
    )


def test_insufficient_questions_do_not_create_session(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """An insufficient question bank returns HTTP 409 without writes."""

    client, engine, headers = quiz_client

    response = client.post(
        "/quiz-sessions",
        json={"question_count": 50},
        headers=headers,
    )

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "message": "Not enough eligible TOEIC Part 5 questions.",
        "requested": 50,
        "available": 7,
    }

    with Session(engine) as session:
        session_count = session.scalar(
            select(func.count()).select_from(QuizSession)
        )
        item_count = session.scalar(
            select(func.count()).select_from(QuizItem)
        )

        assert session_count == 0
        assert item_count == 0


def test_create_quiz_session_requires_authentication(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """Unauthenticated requests cannot create sessions."""

    client, engine, _ = quiz_client

    response = client.post(
        "/quiz-sessions",
        json={"question_count": 1},
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"

    with Session(engine) as session:
        count = session.scalar(
            select(func.count()).select_from(QuizSession)
        )
        assert count == 0


@pytest.mark.parametrize("question_count", [0, 51])
def test_invalid_question_count_is_rejected(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
    question_count: int,
) -> None:
    """Question counts outside the permitted range are rejected."""

    client, _, headers = quiz_client

    response = client.post(
        "/quiz-sessions",
        json={"question_count": question_count},
        headers=headers,
    )

    assert response.status_code == 422
    assert response.json() == {
        "detail": "Invalid request data.",
    }


def test_create_quiz_session_is_documented(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """The endpoint is included in OpenAPI."""

    client, _, _ = quiz_client

    response = client.get("/openapi.json")

    assert response.status_code == 200
    paths = response.json()["paths"]

    assert "/quiz-sessions" in paths
    assert "post" in paths["/quiz-sessions"]


def test_submit_quiz_session_grades_and_saves_attempts(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """Submitting answers grades them and stores one attempt per item."""

    client, engine, headers = quiz_client

    create_response = client.post(
        "/quiz-sessions",
        json={"question_count": 2},
        headers=headers,
    )

    assert create_response.status_code == 201

    session_data = create_response.json()
    session_id = session_data["id"]
    items = session_data["items"]

    # Test questions use B as the correct answer.
    submit_response = client.post(
        f"/quiz-sessions/{session_id}/submit",
        json={
            "answers": [
                {
                    "quiz_item_id": items[0]["id"],
                    "selected_option_key": "B",
                    "time_spent_seconds": 12,
                },
                {
                    "quiz_item_id": items[1]["id"],
                    "selected_option_key": "A",
                    "time_spent_seconds": 8,
                },
            ]
        },
        headers=headers,
    )

    assert submit_response.status_code == 200

    result = submit_response.json()

    assert result["session_id"] == session_id
    assert result["status"] == "submitted"
    assert result["total_questions"] == 2
    assert result["answered_count"] == 2
    assert result["correct_count"] == 1
    assert result["accuracy_percent"] == 50.0
    assert len(result["items"]) == 2

    graded_items = result["items"]

    assert graded_items[0]["selected_option_key"] == "B"
    assert graded_items[0]["correct_option_key"] == "B"
    assert graded_items[0]["is_correct"] is True

    assert graded_items[1]["selected_option_key"] == "A"
    assert graded_items[1]["correct_option_key"] == "B"
    assert graded_items[1]["is_correct"] is False

    for graded_item in graded_items:
        assert graded_item["explanation"] == (
            f"Private explanation for {graded_item['content']}"
        )
        assert len(graded_item["options"]) == 4

    with Session(engine) as session:
        saved_session = session.get(QuizSession, session_id)

        assert saved_session is not None
        assert saved_session.status == "submitted"
        assert saved_session.finished_at is not None

        saved_attempts = session.scalars(
            select(Attempt)
            .join(QuizItem, Attempt.quiz_item_id == QuizItem.id)
            .where(QuizItem.quiz_session_id == session_id)
            .order_by(QuizItem.position)
        ).all()

        assert len(saved_attempts) == 2
        assert [attempt.attempt_number for attempt in saved_attempts] == [
            1,
            1,
        ]
        assert [attempt.selected_option_key for attempt in saved_attempts] == [
            "B",
            "A",
        ]
        assert [attempt.is_correct for attempt in saved_attempts] == [
            True,
            False,
        ]
        assert [attempt.is_retry for attempt in saved_attempts] == [
            False,
            False,
        ]
        assert [
            attempt.time_spent_seconds
            for attempt in saved_attempts
        ] == [12, 8]


def test_submit_quiz_session_rejects_missing_answers(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """Every quiz item must be answered before submission."""

    client, engine, headers = quiz_client

    create_response = client.post(
        "/quiz-sessions",
        json={"question_count": 2},
        headers=headers,
    )
    assert create_response.status_code == 201

    session_data = create_response.json()
    first_item = session_data["items"][0]

    response = client.post(
        f"/quiz-sessions/{session_data['id']}/submit",
        json={
            "answers": [
                {
                    "quiz_item_id": first_item["id"],
                    "selected_option_key": "B",
                }
            ]
        },
        headers=headers,
    )

    assert response.status_code == 422

    with Session(engine) as session:
        saved_session = session.get(
            QuizSession,
            session_data["id"],
        )
        assert saved_session is not None
        assert saved_session.status == "in_progress"

        attempt_count = session.scalar(
            select(func.count()).select_from(Attempt)
        )
        assert attempt_count == 0


def test_submit_quiz_session_rejects_duplicate_answers(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """A quiz item cannot appear twice in one submission."""

    client, _, headers = quiz_client

    create_response = client.post(
        "/quiz-sessions",
        json={"question_count": 2},
        headers=headers,
    )
    assert create_response.status_code == 201

    session_data = create_response.json()
    first_item_id = session_data["items"][0]["id"]

    response = client.post(
        f"/quiz-sessions/{session_data['id']}/submit",
        json={
            "answers": [
                {
                    "quiz_item_id": first_item_id,
                    "selected_option_key": "A",
                },
                {
                    "quiz_item_id": first_item_id,
                    "selected_option_key": "B",
                },
            ]
        },
        headers=headers,
    )

    assert response.status_code == 422


def test_submit_quiz_session_cannot_be_submitted_twice(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """A successfully submitted session cannot be submitted again."""

    client, engine, headers = quiz_client

    create_response = client.post(
        "/quiz-sessions",
        json={"question_count": 1},
        headers=headers,
    )
    assert create_response.status_code == 201

    session_data = create_response.json()
    item = session_data["items"][0]

    payload = {
        "answers": [
            {
                "quiz_item_id": item["id"],
                "selected_option_key": "B",
            }
        ]
    }

    first_response = client.post(
        f"/quiz-sessions/{session_data['id']}/submit",
        json=payload,
        headers=headers,
    )
    assert first_response.status_code == 200

    second_response = client.post(
        f"/quiz-sessions/{session_data['id']}/submit",
        json=payload,
        headers=headers,
    )
    assert second_response.status_code == 409

    with Session(engine) as session:
        attempt_count = session.scalar(
            select(func.count()).select_from(Attempt)
        )
        assert attempt_count == 1


def test_list_quiz_sessions_paginates_and_shows_submitted_score(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """History is paginated and only submitted sessions have scores."""

    client, _, headers = quiz_client

    first_response = client.post(
        "/quiz-sessions",
        json={"question_count": 1},
        headers=headers,
    )
    second_response = client.post(
        "/quiz-sessions",
        json={"question_count": 2},
        headers=headers,
    )

    assert first_response.status_code == 201
    assert second_response.status_code == 201

    first_session = first_response.json()
    second_session = second_response.json()

    submit_response = client.post(
        f"/quiz-sessions/{second_session['id']}/submit",
        json={
            "answers": [
                {
                    "quiz_item_id": item["id"],
                    "selected_option_key": "B",
                }
                for item in second_session["items"]
            ]
        },
        headers=headers,
    )
    assert submit_response.status_code == 200

    page_one = client.get(
        "/quiz-sessions?limit=1&offset=0",
        headers=headers,
    )
    assert page_one.status_code == 200

    data_one = page_one.json()
    assert data_one["total"] == 2
    assert data_one["limit"] == 1
    assert data_one["offset"] == 0
    assert len(data_one["items"]) == 1
    assert data_one["items"][0]["id"] == second_session["id"]
    assert data_one["items"][0]["status"] == "submitted"
    assert data_one["items"][0]["question_count"] == 2
    assert data_one["items"][0]["answered_count"] == 2
    assert data_one["items"][0]["correct_count"] == 2
    assert data_one["items"][0]["accuracy_percent"] == 100.0

    # A history summary must not include answer details.
    assert "correct_option_key" not in page_one.text
    assert "explanation" not in page_one.text

    page_two = client.get(
        "/quiz-sessions?limit=1&offset=1",
        headers=headers,
    )
    assert page_two.status_code == 200

    data_two = page_two.json()
    assert data_two["items"][0]["id"] == first_session["id"]
    assert data_two["items"][0]["status"] == "in_progress"
    assert data_two["items"][0]["correct_count"] is None
    assert data_two["items"][0]["accuracy_percent"] is None


def test_quiz_session_detail_hides_answers_before_submission(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """An unfinished session must not reveal correct answers."""

    client, _, headers = quiz_client

    create_response = client.post(
        "/quiz-sessions",
        json={"question_count": 2},
        headers=headers,
    )
    assert create_response.status_code == 201

    session_data = create_response.json()
    response = client.get(
        f"/quiz-sessions/{session_data['id']}",
        headers=headers,
    )

    assert response.status_code == 200
    data = response.json()

    assert data["status"] == "in_progress"
    assert data["question_count"] == 2
    assert data["correct_count"] is None
    assert data["accuracy_percent"] is None
    assert len(data["items"]) == 2

    for item in data["items"]:
        assert item["selected_option_key"] is None
        assert item["correct_option_key"] is None
        assert item["is_correct"] is None
        assert item["explanation"] is None

    assert "Private explanation" not in response.text
    assert "answer_key_snapshot" not in response.text


def test_quiz_session_detail_shows_results_after_submission(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """A submitted session can be reviewed with its saved results."""

    client, _, headers = quiz_client

    create_response = client.post(
        "/quiz-sessions",
        json={"question_count": 2},
        headers=headers,
    )
    assert create_response.status_code == 201

    session_data = create_response.json()
    session_id = session_data["id"]
    items = session_data["items"]

    submit_response = client.post(
        f"/quiz-sessions/{session_id}/submit",
        json={
            "answers": [
                {
                    "quiz_item_id": items[0]["id"],
                    "selected_option_key": "B",
                },
                {
                    "quiz_item_id": items[1]["id"],
                    "selected_option_key": "A",
                },
            ]
        },
        headers=headers,
    )
    assert submit_response.status_code == 200

    response = client.get(
        f"/quiz-sessions/{session_id}",
        headers=headers,
    )
    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "submitted"
    assert data["question_count"] == 2
    assert data["answered_count"] == 2
    assert data["correct_count"] == 1
    assert data["accuracy_percent"] == 50.0
    assert len(data["items"]) == 2

    first_item = data["items"][0]
    assert first_item["selected_option_key"] == "B"
    assert first_item["correct_option_key"] == "B"
    assert first_item["is_correct"] is True
    assert first_item["explanation"].startswith("Private explanation")

    second_item = data["items"][1]
    assert second_item["selected_option_key"] == "A"
    assert second_item["correct_option_key"] == "B"
    assert second_item["is_correct"] is False
    assert second_item["explanation"].startswith("Private explanation")


def test_user_cannot_view_another_users_quiz_session(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """A user cannot retrieve another user's session or history."""

    client, engine, headers = quiz_client

    with Session(engine) as db:
        other_user = User(
            email="another-student@example.com",
            password_hash="test-only-hash",
            role="student",
            is_active=True,
        )
        db.add(other_user)
        db.commit()
        db.refresh(other_user)
        other_user_id = other_user.id

    other_token = create_access_token(
        other_user_id,
        settings=JWTSettings(secret_key=TEST_SECRET),
    )
    other_headers = {
        "Authorization": f"Bearer {other_token}",
    }

    create_response = client.post(
        "/quiz-sessions",
        json={"question_count": 1},
        headers=other_headers,
    )
    assert create_response.status_code == 201
    other_session_id = create_response.json()["id"]

    # The original user must not be able to view that session.
    response = client.get(
        f"/quiz-sessions/{other_session_id}",
        headers=headers,
    )
    assert response.status_code == 404

    # The other user's session must not appear in the original user's list.
    history_response = client.get(
        "/quiz-sessions",
        headers=headers,
    )
    assert history_response.status_code == 200
    assert history_response.json()["total"] == 0

    # The owner can still view their own session.
    owner_response = client.get(
        f"/quiz-sessions/{other_session_id}",
        headers=other_headers,
    )
    assert owner_response.status_code == 200


@pytest.mark.parametrize(
    ("task_type", "skill_code"),
    [
        ("practice", GRAMMAR_CODE),
        ("review", VOCABULARY_CODE),
        ("quiz", None),
    ],
)
def test_create_quiz_from_study_plan_task(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
    task_type: str,
    skill_code: str | None,
) -> None:
    """Create a Part 5 quiz using settings derived from the task."""

    client, engine, headers = quiz_client

    plan_id, task_id = _create_study_plan_task(
        engine,
        task_type=task_type,
        skill_code=skill_code,
        question_count=2,
    )

    response = client.post(
        f"/study-plans/{plan_id}/tasks/{task_id}/quiz-sessions",
        headers=headers,
    )

    assert response.status_code == 201

    data = response.json()
    assert data["status"] == "in_progress"
    assert data["question_count"] == 2
    assert len(data["items"]) == 2

    if skill_code is not None:
        assert all(
            skill_code in item["skill_codes"]
            for item in data["items"]
        )

    with Session(engine) as session:
        saved_quiz = session.get(QuizSession, data["id"])

        assert saved_quiz is not None
        assert saved_quiz.study_plan_task_id == task_id
        assert saved_quiz.status == "in_progress"

        saved_items = session.scalars(
            select(QuizItem).where(
                QuizItem.quiz_session_id == data["id"]
            )
        ).all()

        assert len(saved_items) == 2


def test_create_study_plan_quiz_rejects_another_users_plan(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """A user cannot start a quiz from another user's plan."""

    client, engine, headers = quiz_client

    with Session(engine) as session:
        another_user = User(
            email="another-quiz-student@example.com",
            password_hash="test-only-hash",
            role="student",
            is_active=True,
        )
        session.add(another_user)
        session.flush()

        plan = create_study_plan(
            session,
            student_id=another_user.id,
            title="Another user's plan",
            target_score=750,
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 1),
            daily_minutes=30,
        )

        task = session.scalar(
            select(StudyPlanTask)
            .where(StudyPlanTask.study_plan_id == plan.id)
            .order_by(StudyPlanTask.id)
        )
        assert task is not None

        plan_id = plan.id
        task_id = task.id

    response = client.post(
        f"/study-plans/{plan_id}/tasks/{task_id}/quiz-sessions",
        headers=headers,
    )

    assert response.status_code == 404


@pytest.mark.parametrize("plan_status", ["paused", "completed", "cancelled"])
def test_create_study_plan_quiz_rejects_inactive_plan(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
    plan_status: str,
) -> None:
    """Only an active Study Plan can start a task quiz."""

    client, engine, headers = quiz_client

    plan_id, task_id = _create_study_plan_task(
        engine,
        plan_status=plan_status,
    )

    response = client.post(
        f"/study-plans/{plan_id}/tasks/{task_id}/quiz-sessions",
        headers=headers,
    )

    assert response.status_code == 409


@pytest.mark.parametrize("task_status", ["completed", "skipped"])
def test_create_study_plan_quiz_rejects_non_pending_task(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
    task_status: str,
) -> None:
    """Only pending tasks can start another quiz."""

    client, engine, headers = quiz_client

    plan_id, task_id = _create_study_plan_task(
        engine,
        task_status=task_status,
    )

    response = client.post(
        f"/study-plans/{plan_id}/tasks/{task_id}/quiz-sessions",
        headers=headers,
    )

    assert response.status_code == 409


def test_insufficient_questions_do_not_create_study_plan_quiz(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """Insufficient questions must not create a partial session."""

    client, engine, headers = quiz_client

    # The vocabulary bank contains only two eligible questions.
    plan_id, task_id = _create_study_plan_task(
        engine,
        task_type="practice",
        skill_code=VOCABULARY_CODE,
        question_count=3,
    )

    response = client.post(
        f"/study-plans/{plan_id}/tasks/{task_id}/quiz-sessions",
        headers=headers,
    )

    assert response.status_code == 409

    with Session(engine) as session:
        quiz_count = session.scalar(
            select(func.count()).select_from(QuizSession)
        )
        item_count = session.scalar(
            select(func.count()).select_from(QuizItem)
        )

        assert quiz_count == 0
        assert item_count == 0

@pytest.mark.parametrize(
    ("correct_answers", "expected_task_status"),
    [
        (2, "completed"),
        (1, "pending"),
    ],
)
def test_submit_study_plan_quiz_updates_task_status(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
    correct_answers: int,
    expected_task_status: str,
) -> None:
    """Task completion follows the configured 80% threshold."""

    client, engine, headers = quiz_client

    plan_id, task_id = _create_study_plan_task(
        engine,
        task_type="practice",
        skill_code=GRAMMAR_CODE,
        question_count=2,
    )

    create_response = client.post(
        f"/study-plans/{plan_id}/tasks/{task_id}/quiz-sessions",
        headers=headers,
    )

    assert create_response.status_code == 201

    quiz_data = create_response.json()
    items = quiz_data["items"]

    answers = []

    for index, item in enumerate(items):
        selected_key = (
            "B" if index < correct_answers else "A"
        )

        answers.append(
            {
                "quiz_item_id": item["id"],
                "selected_option_key": selected_key,
                "time_spent_seconds": 10,
            }
        )

    submit_response = client.post(
        f"/quiz-sessions/{quiz_data['id']}/submit",
        json={"answers": answers},
        headers=headers,
    )

    assert submit_response.status_code == 200

    result = submit_response.json()
    assert result["correct_count"] == correct_answers
    assert result["total_questions"] == 2

    with Session(engine) as session:
        task = session.get(StudyPlanTask, task_id)
        saved_quiz = session.get(QuizSession, quiz_data["id"])

        assert task is not None
        assert saved_quiz is not None

        assert task.status == expected_task_status
        assert saved_quiz.status == "submitted"

        attempts = session.scalars(
            select(Attempt)
            .join(
                QuizItem,
                Attempt.quiz_item_id == QuizItem.id,
            )
            .where(
                QuizItem.quiz_session_id == quiz_data["id"]
            )
        ).all()

        assert len(attempts) == 2


def test_independent_quiz_does_not_complete_study_plan_task(
    quiz_client: tuple[TestClient, Engine, dict[str, str]],
) -> None:
    """An independent quiz must not update a Study Plan task."""

    client, engine, headers = quiz_client

    _, task_id = _create_study_plan_task(
        engine,
        task_type="practice",
        skill_code=GRAMMAR_CODE,
        question_count=2,
    )

    create_response = client.post(
        "/quiz-sessions",
        json={"question_count": 2},
        headers=headers,
    )

    assert create_response.status_code == 201

    quiz_data = create_response.json()

    submit_response = client.post(
        f"/quiz-sessions/{quiz_data['id']}/submit",
        json={
            "answers": [
                {
                    "quiz_item_id": item["id"],
                    "selected_option_key": "B",
                }
                for item in quiz_data["items"]
            ]
        },
        headers=headers,
    )

    assert submit_response.status_code == 200

    with Session(engine) as session:
        task = session.get(StudyPlanTask, task_id)
        saved_quiz = session.get(QuizSession, quiz_data["id"])

        assert task is not None
        assert saved_quiz is not None

        assert task.status == "pending"
        assert saved_quiz.study_plan_task_id is None
