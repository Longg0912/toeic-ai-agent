"""Student profile, learning progress, weak-skill analytics, and target-score tools."""

from __future__ import annotations

from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from backend.app.db.models import (
    Attempt,
    QuizItem,
    QuizSession,
    StudentProfile,
    User,
)
from backend.app.services.student_model import get_student_weak_skills
from backend.app.services.tutor_tools.registry import (
    ToolDefinition,
    ToolExecutionError,
    ToolInputError,
    ToolRegistry,
)


def _get_student_profile(
    db: Session,
    student_id: int,
    _arguments: dict[str, Any],
) -> dict[str, Any]:
    """Return the authenticated student's learning profile."""

    user = db.get(User, student_id)

    if user is None:
        raise ToolExecutionError(
            "Authenticated student does not exist."
        )

    profile = db.get(StudentProfile, student_id)

    if profile is None:
        return {
            "profile_found": False,
            "target_score": None,
            "timezone": None,
            "message": "Student has not created a learning profile.",
        }

    return {
        "profile_found": True,
        "target_score": profile.target_score,
        "timezone": profile.timezone,
    }


def _get_weak_skills(
    db: Session,
    student_id: int,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Identify skills with the highest first-attempt error rates."""

    user = db.get(User, student_id)

    if user is None:
        raise ToolExecutionError(
            "Authenticated student does not exist."
        )

    limit = arguments.get("limit", 5)

    stats = get_student_weak_skills(
        db,
        student_id,
        limit=limit,
    )

    weak_skills = [
        {
            "skill_code": stat.skill_code,
            "skill_name": stat.skill_name,
            "category": stat.category,
            "attempt_count": stat.attempt_count,
            "incorrect_count": stat.incorrect_count,
            "correct_count": stat.correct_count,
            "accuracy_percent": stat.accuracy_percent,
            "smoothed_error_rate": stat.smoothed_error_rate,
        }
        for stat in stats
    ]

    return {
        "has_data": bool(weak_skills),
        "analysis_basis": "first_attempt_only",
        "minimum_attempts_per_skill": 2,
        "weak_skills": weak_skills,
        "message": (
            "Weak skills were identified from the student's "
            "first attempts."
            if weak_skills
            else (
                "Not enough practice data to identify weak skills. "
                "The student needs at least two first attempts "
                "with at least one incorrect answer for a skill."
            )
        ),
    }


def _get_learning_progress(
    db: Session,
    student_id: int,
    _arguments: dict[str, Any],
) -> dict[str, Any]:
    """Return the authenticated student's learning statistics."""

    user = db.get(User, student_id)

    if user is None:
        raise ToolExecutionError(
            "Authenticated student does not exist."
        )

    session_statement = select(
        func.count(QuizSession.id),
        func.sum(
            case(
                (QuizSession.status == "submitted", 1),
                else_=0,
            )
        ),
    ).where(
        QuizSession.user_id == student_id,
    )

    session_row = db.execute(session_statement).one()

    quiz_session_count = int(session_row[0] or 0)
    submitted_session_count = int(session_row[1] or 0)

    progress_statement = (
        select(
            func.count(Attempt.id),
            func.sum(
                case(
                    (Attempt.is_correct.is_(True), 1),
                    else_=0,
                )
            ),
            func.sum(
                case(
                    (Attempt.is_correct.is_(False), 1),
                    else_=0,
                )
            ),
        )
        .select_from(Attempt)
        .join(
            QuizItem,
            QuizItem.id == Attempt.quiz_item_id,
        )
        .join(
            QuizSession,
            QuizSession.id == QuizItem.quiz_session_id,
        )
        .where(
            Attempt.user_id == student_id,
            QuizSession.user_id == student_id,
            Attempt.attempt_number == 1,
        )
    )

    progress_row = db.execute(progress_statement).one()

    attempt_count = int(progress_row[0] or 0)
    correct_count = int(progress_row[1] or 0)
    incorrect_count = int(progress_row[2] or 0)

    accuracy_percent = (
        round(correct_count / attempt_count * 100, 1)
        if attempt_count > 0
        else 0.0
    )

    return {
        "has_data": attempt_count > 0,
        "quiz_session_count": quiz_session_count,
        "submitted_session_count": submitted_session_count,
        "first_attempt_count": attempt_count,
        "correct_count": correct_count,
        "incorrect_count": incorrect_count,
        "accuracy_percent": accuracy_percent,
        "analysis_basis": "first_attempt_only",
    }


def _update_target_score(
    db: Session,
    student_id: int,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Create or update the authenticated student's TOEIC target score."""

    user = db.get(User, student_id)
    if user is None:
        raise ToolExecutionError("Authenticated student does not exist.")

    target_score = arguments.get("target_score")
    if (
        not isinstance(target_score, int)
        or isinstance(target_score, bool)
        or not 0 <= target_score <= 495
    ):
        raise ToolInputError(
            "target_score must be an integer between 0 and 495 (TOEIC Reading scale)."
        )

    profile = db.get(StudentProfile, student_id)
    previous_score: int | None = None

    if profile is None:
        profile = StudentProfile(
            user_id=student_id,
            target_score=target_score,
        )
        db.add(profile)
    else:
        previous_score = profile.target_score
        profile.target_score = target_score

    db.commit()
    db.refresh(profile)

    return {
        "updated": True,
        "previous_target_score": previous_score,
        "target_score": profile.target_score,
        "timezone": profile.timezone,
        "message": (
            f"Updated the student's TOEIC target score to {profile.target_score}."
        ),
    }


def register_student_tools(registry: ToolRegistry) -> None:
    """Register student profile, analytics, and target score tools."""
    registry.register(
        ToolDefinition(
            name="get_student_profile",
            description=(
                "Get the authenticated student's TOEIC learning profile, "
                "including target score and timezone. "
                "This tool does not accept a student ID."
            ),
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            handler=_get_student_profile,
        )
    )

    registry.register(
        ToolDefinition(
            name="get_weak_skills",
            description=(
                "Identify the student's weakest TOEIC skills using "
                "first-attempt quiz results. "
                "Returns attempt counts, incorrect counts, and accuracy. "
                "This tool does not accept a student ID."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "description": (
                            "Maximum number of weak skills to return. "
                            "Default is 5."
                        ),
                    }
                },
                "required": [],
                "additionalProperties": False,
            },
            handler=_get_weak_skills,
        )
    )

    registry.register(
        ToolDefinition(
            name="get_learning_progress",
            description=(
                "Get the authenticated student's TOEIC learning "
                "statistics, including quiz sessions, first attempts, "
                "correct answers, incorrect answers, and accuracy. "
                "Retry attempts are excluded. "
                "This tool does not accept a student ID."
            ),
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            handler=_get_learning_progress,
        )
    )

    registry.register(
        ToolDefinition(
            name="update_target_score",
            description=(
                "Create or update the authenticated student's TOEIC target score "
                "(integer between 0 and 495 on the TOEIC Reading scale) in their learning profile. "
                "Call this only when the student explicitly asks to set or change "
                "their TOEIC target score. This tool does not accept a student ID."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "target_score": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 495,
                        "description": "Target TOEIC Reading score (0 to 495).",
                    },
                },
                "required": ["target_score"],
                "additionalProperties": False,
            },
            handler=_update_target_score,
        )
    )
