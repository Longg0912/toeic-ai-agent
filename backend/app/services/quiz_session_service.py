"""Shared business logic for creating TOEIC Reading (Part 5-7) quiz sessions."""

from __future__ import annotations

import os
import random
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from backend.app.db.models import (
    Attempt,
    Question,
    QuestionOption,
    QuestionSkill,
    QuizItem,
    QuizSession,
    ReadingPassage,
    Skill,
)
from backend.app.schemas.questions import Part5OptionPublic
from backend.app.schemas.quiz_sessions import (
    QuizSessionCreateResponse,
    QuizSessionItemPublic,
    ReadingPassagePublic,
)
from backend.app.services.question_generator_service import (
    generate_missing_part5_questions,
    generate_missing_passage_questions,
)


FULL_READING_TEST_DISTRIBUTION: dict[int, int] = {
    5: 30,
    6: 16,
    7: 54,
}

MINI_READING_TEST_DISTRIBUTION: dict[int, int] = {
    5: 8,
    6: 4,
    7: 13,
}


class InsufficientQuizQuestionsError(Exception):
    """Raised when the question bank cannot satisfy a quiz request."""

    def __init__(
        self,
        *,
        requested: int,
        available: int,
        message: str | None = None,
    ) -> None:
        self.requested = requested
        self.available = available
        super().__init__(
            message or "Not enough eligible TOEIC Reading questions."
        )


def _serialize_passage(
    passage: ReadingPassage | None,
) -> dict[str, Any] | None:
    """Serialize a ReadingPassage ORM object for frozen quiz snapshots."""
    if passage is None:
        return None

    return {
        "id": passage.id,
        "part": passage.part,
        "title": passage.title,
        "passage_type": passage.passage_type,
        "content": passage.content,
        "documents_json": passage.documents_json,
    }


def _get_user_last_attempted_map(
    db: Session,
    *,
    user_id: int,
) -> dict[int, datetime]:
    """Return {question_id: most_recent_submitted_at} for a user."""
    rows = db.execute(
        select(
            QuizItem.question_id,
            func.max(Attempt.submitted_at),
        )
        .join(Attempt, Attempt.quiz_item_id == QuizItem.id)
        .where(Attempt.user_id == user_id)
        .group_by(QuizItem.question_id)
    ).all()

    return {
        question_id: last_seen
        for question_id, last_seen in rows
        if last_seen is not None
    }


def _prioritize_unseen_questions(
    questions: list[Question],
    last_attempted_map: dict[int, datetime],
) -> list[Question]:
    """Shuffle and place unseen questions before previously attempted ones."""
    unseen = [q for q in questions if q.id not in last_attempted_map]
    seen = [q for q in questions if q.id in last_attempted_map]

    random.shuffle(unseen)
    # Among already-seen questions, prefer those seen longest ago (with slight shuffle for ties).
    random.shuffle(seen)
    seen.sort(key=lambda q: last_attempted_map[q.id])

    return unseen + seen


def _select_questions_for_part(
    db: Session,
    *,
    user_id: int,
    part: int,
    question_count: int,
    skill_code: str | None = None,
    allow_ai_generation: bool = True,
) -> list[Question]:
    """Select eligible questions for a given Reading part.

    Prioritizes questions the user has not attempted yet.
    For Part 5, optionally calls Gemini to generate missing questions when
    running in production/dev (skipped automatically during pytest unless
    explicitly enabled).
    """
    questions_with_four_options = (
        select(QuestionOption.question_id)
        .group_by(QuestionOption.question_id)
        .having(func.count(QuestionOption.id) == 4)
    )

    filters = [
        Question.part == part,
        Question.review_status == "approved",
        Question.usage_permission_status == "granted",
        Question.visibility == "public",
        Question.id.in_(questions_with_four_options),
    ]

    if skill_code is not None:
        matching_question_ids = (
            select(QuestionSkill.question_id)
            .join(
                Skill,
                Skill.id == QuestionSkill.skill_id,
            )
            .where(Skill.code == skill_code)
        )
        filters.append(Question.id.in_(matching_question_ids))

    total_available = (
        db.scalar(select(func.count(Question.id)).where(*filters)) or 0
    )

    # Always auto-generate missing Part 5, 6, or 7 questions directly into the approved
    # public bank when running outside pytest so students never hit "insufficient questions".
    if (
        total_available < question_count
        and part in (5, 6, 7)
        and allow_ai_generation
        and not os.getenv("PYTEST_CURRENT_TEST")
    ):
        missing = question_count - total_available
        if part == 5:
            generated = generate_missing_part5_questions(
                db,
                needed_count=missing,
                skill_code=skill_code,
            )
        else:
            generated = generate_missing_passage_questions(
                db,
                part=part,
                needed_count=missing,
                skill_code=skill_code,
            )
        if generated:
            total_available = (
                db.scalar(select(func.count(Question.id)).where(*filters)) or 0
            )

    if total_available < question_count:
        raise InsufficientQuizQuestionsError(
            requested=question_count,
            available=total_available,
            message=f"Not enough eligible TOEIC Part {part} questions.",
        )

    last_attempted_map = _get_user_last_attempted_map(db, user_id=user_id)

    if part == 5:
        statement = (
            select(Question)
            .where(*filters)
            .options(
                selectinload(Question.options),
                selectinload(Question.skill_links).joinedload(
                    QuestionSkill.skill
                ),
            )
        )
        all_eligible = list(db.scalars(statement).all())
        prioritized = _prioritize_unseen_questions(
            all_eligible,
            last_attempted_map,
        )
        selected = prioritized[:question_count]
        if len(selected) < question_count:
            raise InsufficientQuizQuestionsError(
                requested=question_count,
                available=len(selected),
                message=f"Not enough eligible TOEIC Part {part} questions.",
            )
        return selected

    # Part 6 & Part 7: load eligible questions with passages and group by passage_id.
    statement = (
        select(Question)
        .where(*filters)
        .options(
            selectinload(Question.options),
            selectinload(Question.passage),
            selectinload(Question.skill_links).joinedload(
                QuestionSkill.skill
            ),
        )
    )
    all_eligible = list(db.scalars(statement).all())

    groups: dict[int | None, list[Question]] = {}
    for q in all_eligible:
        groups.setdefault(q.passage_id, []).append(q)

    passage_buckets: list[list[Question]] = []
    for passage_id, qs in groups.items():
        if passage_id is not None:
            qs.sort(key=lambda item: (item.question_order or 0, item.id))
            passage_buckets.append(qs)
        else:
            for orphan in qs:
                passage_buckets.append([orphan])

    # Prioritize passage buckets containing unseen questions.
    unseen_buckets = [
        b for b in passage_buckets
        if any(q.id not in last_attempted_map for q in b)
    ]
    seen_buckets = [
        b for b in passage_buckets
        if all(q.id in last_attempted_map for q in b)
    ]
    random.shuffle(unseen_buckets)
    random.shuffle(seen_buckets)
    ordered_buckets = unseen_buckets + seen_buckets

    selected: list[Question] = []
    for bucket in ordered_buckets:
        remaining = question_count - len(selected)
        if remaining <= 0:
            break
        if len(bucket) <= remaining:
            selected.extend(bucket)
        else:
            selected.extend(bucket[:remaining])

    if len(selected) < question_count:
        raise InsufficientQuizQuestionsError(
            requested=question_count,
            available=len(selected),
            message=f"Not enough eligible TOEIC Part {part} questions.",
        )

    return selected


def _persist_quiz_session(
    db: Session,
    *,
    user_id: int,
    questions: list[Question],
    study_plan_task_id: int | None = None,
) -> QuizSessionCreateResponse:
    """Persist a QuizSession and its frozen QuizItem snapshots atomically."""
    try:
        quiz_session = QuizSession(
            user_id=user_id,
            study_plan_task_id=study_plan_task_id,
            status="in_progress",
        )
        db.add(quiz_session)
        db.flush()

        prepared_items: list[
            tuple[
                QuizItem,
                Question,
                list[Part5OptionPublic],
                list[str],
                ReadingPassagePublic | None,
            ]
        ] = []

        for position, question in enumerate(questions, start=1):
            sorted_options = sorted(
                question.options,
                key=lambda option: option.option_key,
            )

            options_data = [
                {
                    "option_key": option.option_key,
                    "content": option.content,
                }
                for option in sorted_options
            ]

            skill_codes = sorted(
                {link.skill.code for link in question.skill_links}
            )

            passage_data = _serialize_passage(question.passage)

            question_snapshot = {
                "part": question.part,
                "content": question.content,
                "difficulty": question.difficulty,
                "options": options_data,
                "skill_codes": skill_codes,
                "explanation": question.explanation,
                "passage": passage_data,
            }

            quiz_item = QuizItem(
                quiz_session_id=quiz_session.id,
                question_id=question.id,
                position=position,
                question_snapshot=question_snapshot,
                answer_key_snapshot=question.correct_option_key,
            )

            db.add(quiz_item)

            public_options = [
                Part5OptionPublic(**option) for option in options_data
            ]
            public_passage = (
                ReadingPassagePublic(**passage_data)
                if passage_data is not None
                else None
            )

            prepared_items.append(
                (
                    quiz_item,
                    question,
                    public_options,
                    skill_codes,
                    public_passage,
                )
            )

        db.flush()

        response_items = [
            QuizSessionItemPublic(
                id=quiz_item.id,
                question_id=question.id,
                position=quiz_item.position,
                part=question.part,
                content=question.content,
                difficulty=question.difficulty,
                options=public_options,
                skill_codes=skill_codes,
                passage=public_passage,
            )
            for (
                quiz_item,
                question,
                public_options,
                skill_codes,
                public_passage,
            ) in prepared_items
        ]

        response = QuizSessionCreateResponse(
            id=quiz_session.id,
            study_plan_task_id=quiz_session.study_plan_task_id,
            status=quiz_session.status,
            started_at=quiz_session.started_at,
            question_count=len(response_items),
            items=response_items,
        )

        db.commit()
        return response

    except Exception:
        db.rollback()
        raise


def create_quiz_session_for_user(
    db: Session,
    *,
    user_id: int,
    question_count: int,
    part: int = 5,
    skill_code: str | None = None,
    study_plan_task_id: int | None = None,
) -> QuizSessionCreateResponse:
    """Create a TOEIC Reading practice session (Part 5, 6, or 7)."""
    questions = _select_questions_for_part(
        db,
        user_id=user_id,
        part=part,
        question_count=question_count,
        skill_code=skill_code,
    )

    return _persist_quiz_session(
        db,
        user_id=user_id,
        questions=questions,
        study_plan_task_id=study_plan_task_id,
    )


def create_full_reading_test_for_user(
    db: Session,
    *,
    user_id: int,
) -> QuizSessionCreateResponse:
    """Create a standard 100-question TOEIC Reading test (30 P5 + 16 P6 + 54 P7)."""
    all_questions: list[Question] = []

    for part, count in FULL_READING_TEST_DISTRIBUTION.items():
        part_questions = _select_questions_for_part(
            db,
            user_id=user_id,
            part=part,
            question_count=count,
        )
        all_questions.extend(part_questions)

    return _persist_quiz_session(
        db,
        user_id=user_id,
        questions=all_questions,
    )


def create_mini_reading_test_for_user(
    db: Session,
    *,
    user_id: int,
) -> QuizSessionCreateResponse:
    """Create a 25-question TOEIC Reading Mini Test (8 P5 + 4 P6 + 13 P7)."""
    all_questions: list[Question] = []

    for part, count in MINI_READING_TEST_DISTRIBUTION.items():
        part_questions = _select_questions_for_part(
            db,
            user_id=user_id,
            part=part,
            question_count=count,
        )
        all_questions.extend(part_questions)

    return _persist_quiz_session(
        db,
        user_id=user_id,
        questions=all_questions,
    )
