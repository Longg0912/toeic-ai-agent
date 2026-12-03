
"""Business logic for integrating Study Plan tasks with TOEIC quizzes."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import StudyPlan, StudyPlanTask


class StudyPlanQuizError(Exception):
    """Base exception for Study Plan quiz integration."""


class StudyPlanQuizTaskNotFoundError(StudyPlanQuizError):
    """The task does not exist or does not belong to the user."""


class StudyPlanQuizPlanNotActiveError(StudyPlanQuizError):
    """The study plan is not active."""


class StudyPlanQuizTaskNotPendingError(StudyPlanQuizError):
    """The task is not available for another practice session."""


def get_task_for_quiz_start(
    db: Session,
    *,
    plan_id: int,
    task_id: int,
    user_id: int,
) -> StudyPlanTask:
    """Return an owned pending task whose study plan is active.

    Ownership is checked through the parent study plan.
    A missing task and another user's task produce the same error.
    """

    statement = (
        select(StudyPlanTask)
        .join(
            StudyPlan,
            StudyPlan.id == StudyPlanTask.study_plan_id,
        )
        .where(
            StudyPlan.id == plan_id,
            StudyPlanTask.id == task_id,
            StudyPlan.user_id == user_id,
        )
    )

    task = db.scalar(statement)

    if task is None:
        raise StudyPlanQuizTaskNotFoundError(
            "Study plan task not found."
        )

    plan = task.study_plan

    if plan.status != "active":
        raise StudyPlanQuizPlanNotActiveError(
            "Study plan is not active."
        )

    if task.status != "pending":
        raise StudyPlanQuizTaskNotPendingError(
            "Only pending study plan tasks can be practiced."
        )

    return task


def complete_task_if_threshold_met(
    db: Session,
    *,
    task_id: int,
    user_id: int,
    correct_count: int,
    total_questions: int,
) -> bool:
    """Complete a pending task when a submitted quiz meets its threshold.

    The caller must invoke this function inside the same database
    transaction used to save the quiz attempts and submit the session.

    Accuracy is compared using integer arithmetic to avoid rounding
    errors. This function does not commit the transaction.

    Returns True only when this call changes the task to completed.
    """

    if total_questions <= 0:
        raise ValueError("total_questions must be greater than zero.")

    if correct_count < 0 or correct_count > total_questions:
        raise ValueError(
            "correct_count must be between zero and total_questions."
        )

    statement = (
        select(StudyPlanTask)
        .join(
            StudyPlan,
            StudyPlan.id == StudyPlanTask.study_plan_id,
        )
        .where(
            StudyPlanTask.id == task_id,
            StudyPlan.user_id == user_id,
        )
    )

    task = db.scalar(statement)

    # The task may have been deleted after the quiz session was created.
    # Its quiz session is intentionally retained with a NULL task FK.
    if task is None:
        return False

    # Never downgrade completed or skipped tasks.
    if task.status != "pending":
        return False

    meets_threshold = (
        correct_count * 100
        >= task.completion_threshold_percent * total_questions
    )

    if not meets_threshold:
        return False

    task.status = "completed"

    # Database DateTime columns in this project use naive UTC values.
    task.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)

    return True
