"""Unified Student Mastery & Weak-Skill Model with Bayesian Beta-Prior Smoothing.

Single source of truth shared by Adaptive Study Planner and AI Tutor Tools.

Smoothing rationale:
- Raw error rate (`incorrect / attempts`) over-ranks small noisy samples
  (e.g., 1 wrong / 2 attempts = 50% would outrank 40 wrong / 100 attempts = 40%).
- Using a Beta(alpha=1.0, beta=3.0) prior (prior mean error = 25%, pseudo-count = 4):
    smoothed_error_rate = (incorrect + 1.0) / (attempts + 4.0)
  Examples:
    * 2 wrong / 2 attempts  -> 3 / 6   = 0.500
    * 40 wrong / 100 attempts -> 41 / 104 = 0.394
    * 1 wrong / 2 attempts  -> 2 / 6   = 0.333
  Thus 40/100 properly outranks 1/2, while 2/2 still outranks 1/2.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from backend.app.db.models import (
    Attempt,
    QuestionSkill,
    QuizItem,
    QuizSession,
    Skill,
)

BAYESIAN_PRIOR_ERRORS = 1.0
BAYESIAN_PRIOR_TOTAL = 4.0
MIN_FIRST_ATTEMPTS_FOR_WEAK_SKILL = 2


@dataclass(frozen=True)
class WeakSkillStat:
    """Aggregated first-attempt weakness statistics for one TOEIC skill."""

    skill_id: int
    skill_code: str
    skill_name: str
    category: str
    attempt_count: int
    incorrect_count: int
    correct_count: int
    accuracy_percent: float
    smoothed_error_rate: float


def compute_bayesian_error_rate(incorrect_count: int, attempt_count: int) -> float:
    """Compute Beta-prior smoothed error rate."""
    if attempt_count <= 0:
        return 0.0
    return round(
        (incorrect_count + BAYESIAN_PRIOR_ERRORS)
        / (attempt_count + BAYESIAN_PRIOR_TOTAL),
        4,
    )


def get_student_weak_skills(
    db: Session,
    student_id: int,
    *,
    limit: int | None = None,
    min_attempts: int = MIN_FIRST_ATTEMPTS_FOR_WEAK_SKILL,
) -> list[WeakSkillStat]:
    """Return weak skills for a student ranked by Bayesian smoothed first-attempt error rate."""
    incorrect_count = func.sum(
        case(
            (Attempt.is_correct.is_(False), 1),
            else_=0,
        )
    )
    attempt_count = func.count(Attempt.id)
    smoothed_error = (
        (incorrect_count + BAYESIAN_PRIOR_ERRORS)
        / (attempt_count + BAYESIAN_PRIOR_TOTAL)
    )

    statement = (
        select(
            Skill.id.label("skill_id"),
            Skill.code.label("skill_code"),
            Skill.name.label("skill_name"),
            Skill.category.label("category"),
            attempt_count.label("attempt_count"),
            incorrect_count.label("incorrect_count"),
        )
        .select_from(Attempt)
        .join(QuizItem, QuizItem.id == Attempt.quiz_item_id)
        .join(QuizSession, QuizSession.id == QuizItem.quiz_session_id)
        .join(QuestionSkill, QuestionSkill.question_id == QuizItem.question_id)
        .join(Skill, Skill.id == QuestionSkill.skill_id)
        .where(
            Attempt.user_id == student_id,
            QuizSession.user_id == student_id,
            Attempt.attempt_number == 1,
        )
        .group_by(
            Skill.id,
            Skill.code,
            Skill.name,
            Skill.category,
        )
        .having(
            attempt_count >= min_attempts,
            incorrect_count > 0,
        )
        .order_by(
            smoothed_error.desc(),
            attempt_count.desc(),
            Skill.name.asc(),
        )
    )

    if limit is not None:
        statement = statement.limit(limit)

    rows = db.execute(statement).all()
    results: list[WeakSkillStat] = []

    for row in rows:
        total = int(row.attempt_count)
        incorrect = int(row.incorrect_count or 0)
        correct = total - incorrect
        results.append(
            WeakSkillStat(
                skill_id=int(row.skill_id),
                skill_code=str(row.skill_code),
                skill_name=str(row.skill_name),
                category=str(row.category),
                attempt_count=total,
                incorrect_count=incorrect,
                correct_count=correct,
                accuracy_percent=round(correct / total * 100.0, 1),
                smoothed_error_rate=compute_bayesian_error_rate(incorrect, total),
            )
        )

    return results
