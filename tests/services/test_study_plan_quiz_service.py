
"""Tests for Study Plan and Quiz integration service."""

from collections.abc import Iterator
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import backend.app.db.models  # noqa: F401
from backend.app.db.base import Base
from backend.app.db.models import StudyPlan, StudyPlanTask, User
from backend.app.services.study_plan_service import create_study_plan
from backend.app.services.study_plan_quiz_service import (
    StudyPlanQuizPlanNotActiveError,
    StudyPlanQuizTaskNotFoundError,
    StudyPlanQuizTaskNotPendingError,
    complete_task_if_threshold_met,
    get_task_for_quiz_start,
)


@pytest.fixture
def db() -> Iterator[Session]:
    """Create an isolated in-memory SQLite database."""

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        yield session

    engine.dispose()


def create_user(
    db: Session,
    email: str = "student@example.test",
) -> User:
    """Create a test student."""

    user = User(
        email=email,
        password_hash="test-only-password-hash",
    )
    db.add(user)
    db.flush()
    return user


def create_plan(
    db: Session,
    user_id: int,
    *,
    status: str = "active",
) -> StudyPlan:
    """Create a plan and its generated tasks."""

    start = date(2026, 12, 1)
    plan = create_study_plan(
        db,
        student_id=user_id,
        title="Test TOEIC Plan",
        target_score=750,
        start_date=start,
        end_date=start + timedelta(days=6),
        daily_minutes=30,
    )
    plan.status = status
    db.flush()
    return plan


def get_first_pending_task(
    db: Session,
    plan_id: int,
) -> StudyPlanTask:
    """Return one pending task belonging to a plan."""

    task = (
        db.query(StudyPlanTask)
        .filter(
            StudyPlanTask.study_plan_id == plan_id,
            StudyPlanTask.status == "pending",
        )
        .order_by(StudyPlanTask.id)
        .first()
    )
    assert task is not None
    return task


def test_get_task_for_quiz_start_returns_owned_pending_task(
    db: Session,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id)
    task = get_first_pending_task(db, plan.id)

    result = get_task_for_quiz_start(
        db,
        plan_id=plan.id,
        task_id=task.id,
        user_id=user.id,
    )

    assert result.id == task.id
    assert result.study_plan_id == plan.id
    assert result.status == "pending"


def test_get_task_for_quiz_start_rejects_another_users_task(
    db: Session,
) -> None:
    owner = create_user(db, "owner@example.test")
    another_user = create_user(db, "another@example.test")
    plan = create_plan(db, owner.id)
    task = get_first_pending_task(db, plan.id)

    with pytest.raises(StudyPlanQuizTaskNotFoundError):
        get_task_for_quiz_start(
            db,
            plan_id=plan.id,
            task_id=task.id,
            user_id=another_user.id,
        )


def test_get_task_for_quiz_start_rejects_wrong_plan_id(
    db: Session,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id)
    task = get_first_pending_task(db, plan.id)

    with pytest.raises(StudyPlanQuizTaskNotFoundError):
        get_task_for_quiz_start(
            db,
            plan_id=plan.id + 999,
            task_id=task.id,
            user_id=user.id,
        )


def test_get_task_for_quiz_start_rejects_missing_task(
    db: Session,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id)

    with pytest.raises(StudyPlanQuizTaskNotFoundError):
        get_task_for_quiz_start(
            db,
            plan_id=plan.id,
            task_id=999999,
            user_id=user.id,
        )


def test_get_task_for_quiz_start_rejects_inactive_plan(
    db: Session,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id, status="paused")
    task = get_first_pending_task(db, plan.id)

    with pytest.raises(StudyPlanQuizPlanNotActiveError):
        get_task_for_quiz_start(
            db,
            plan_id=plan.id,
            task_id=task.id,
            user_id=user.id,
        )


@pytest.mark.parametrize("task_status", ["completed", "skipped"])
def test_get_task_for_quiz_start_rejects_non_pending_task(
    db: Session,
    task_status: str,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id)
    task = get_first_pending_task(db, plan.id)
    task.status = task_status
    db.flush()

    with pytest.raises(StudyPlanQuizTaskNotPendingError):
        get_task_for_quiz_start(
            db,
            plan_id=plan.id,
            task_id=task.id,
            user_id=user.id,
        )


def test_below_threshold_keeps_task_pending(
    db: Session,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id)
    task = get_first_pending_task(db, plan.id)
    task.completion_threshold_percent = 80

    changed = complete_task_if_threshold_met(
        db,
        task_id=task.id,
        user_id=user.id,
        correct_count=7,
        total_questions=10,
    )

    assert changed is False
    assert task.status == "pending"
    assert task.completed_at is None


def test_exact_threshold_completes_task(
    db: Session,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id)
    task = get_first_pending_task(db, plan.id)
    task.completion_threshold_percent = 80

    changed = complete_task_if_threshold_met(
        db,
        task_id=task.id,
        user_id=user.id,
        correct_count=8,
        total_questions=10,
    )

    assert changed is True
    assert task.status == "completed"
    assert task.completed_at is not None


def test_integer_comparison_does_not_round_up_below_threshold(
    db: Session,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id)
    task = get_first_pending_task(db, plan.id)
    task.completion_threshold_percent = 80

    # 7/9 is approximately 77.78%, so it must not complete the task.
    changed = complete_task_if_threshold_met(
        db,
        task_id=task.id,
        user_id=user.id,
        correct_count=7,
        total_questions=9,
    )

    assert changed is False
    assert task.status == "pending"


def test_integer_comparison_completes_when_fraction_meets_threshold(
    db: Session,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id)
    task = get_first_pending_task(db, plan.id)
    task.completion_threshold_percent = 80

    # 8/9 is above 80%, so it must complete the task.
    changed = complete_task_if_threshold_met(
        db,
        task_id=task.id,
        user_id=user.id,
        correct_count=8,
        total_questions=9,
    )

    assert changed is True
    assert task.status == "completed"


def test_already_completed_task_is_not_changed_again(
    db: Session,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id)
    task = get_first_pending_task(db, plan.id)
    original_completed_at = datetime(2026, 12, 1, 20, 0, 0)
    task.status = "completed"
    task.completed_at = original_completed_at
    db.flush()

    changed = complete_task_if_threshold_met(
        db,
        task_id=task.id,
        user_id=user.id,
        correct_count=10,
        total_questions=10,
    )

    assert changed is False
    assert task.status == "completed"
    assert task.completed_at == original_completed_at


def test_skipped_task_is_not_completed(
    db: Session,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id)
    task = get_first_pending_task(db, plan.id)
    task.status = "skipped"
    db.flush()

    changed = complete_task_if_threshold_met(
        db,
        task_id=task.id,
        user_id=user.id,
        correct_count=10,
        total_questions=10,
    )

    assert changed is False
    assert task.status == "skipped"
    assert task.completed_at is None


def test_task_owned_by_another_user_is_not_completed(
    db: Session,
) -> None:
    owner = create_user(db, "owner@example.test")
    another_user = create_user(db, "another@example.test")
    plan = create_plan(db, owner.id)
    task = get_first_pending_task(db, plan.id)

    changed = complete_task_if_threshold_met(
        db,
        task_id=task.id,
        user_id=another_user.id,
        correct_count=10,
        total_questions=10,
    )

    assert changed is False
    assert task.status == "pending"


def test_missing_task_does_not_raise_or_complete_anything(
    db: Session,
) -> None:
    user = create_user(db)

    changed = complete_task_if_threshold_met(
        db,
        task_id=999999,
        user_id=user.id,
        correct_count=10,
        total_questions=10,
    )

    assert changed is False


@pytest.mark.parametrize(
    ("correct_count", "total_questions"),
    [
        (0, 0),
        (1, 0),
        (-1, 10),
        (11, 10),
    ],
)
def test_invalid_quiz_result_is_rejected(
    db: Session,
    correct_count: int,
    total_questions: int,
) -> None:
    user = create_user(db)
    plan = create_plan(db, user.id)
    task = get_first_pending_task(db, plan.id)

    with pytest.raises(ValueError):
        complete_task_if_threshold_met(
            db,
            task_id=task.id,
            user_id=user.id,
            correct_count=correct_count,
            total_questions=total_questions,
        )
