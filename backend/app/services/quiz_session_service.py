
"""Shared business logic for creating TOEIC Part 5 quiz sessions."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from backend.app.db.models import (
    Question,
    QuestionOption,
    QuestionSkill,
    QuizItem,
    QuizSession,
    Skill,
)
from backend.app.schemas.questions import Part5OptionPublic
from backend.app.schemas.quiz_sessions import (
    QuizSessionCreateResponse,
    QuizSessionItemPublic,
)


class InsufficientQuizQuestionsError(Exception):
    """Raised when the question bank cannot satisfy a quiz request."""

    def __init__(
        self,
        *,
        requested: int,
        available: int,
    ) -> None:
        self.requested = requested
        self.available = available
        super().__init__(
            "Not enough eligible TOEIC Part 5 questions."
        )


def create_quiz_session_for_user(
    db: Session,
    *,
    user_id: int,
    question_count: int,
    skill_code: str | None = None,
    study_plan_task_id: int | None = None,
) -> QuizSessionCreateResponse:
    """Create a quiz session and its frozen question snapshots.

    This function is shared by independent quiz creation and
    Study Plan task quiz creation.

    It commits the session and all quiz items atomically.
    """

    questions_with_four_options = (
        select(QuestionOption.question_id)
        .group_by(QuestionOption.question_id)
        .having(func.count(QuestionOption.id) == 4)
    )

    filters = [
        Question.part == 5,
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

        filters.append(
            Question.id.in_(matching_question_ids)
        )

    total_available = (
        db.scalar(
            select(func.count(Question.id)).where(*filters)
        )
        or 0
    )

    if total_available < question_count:
        raise InsufficientQuizQuestionsError(
            requested=question_count,
            available=total_available,
        )

    statement = (
        select(Question)
        .where(*filters)
        .options(
            selectinload(Question.options),
            selectinload(
                Question.skill_links
            ).joinedload(QuestionSkill.skill),
        )
        .order_by(func.random())
        .limit(question_count)
    )

    questions = db.scalars(statement).all()

    if len(questions) < question_count:
        raise InsufficientQuizQuestionsError(
            requested=question_count,
            available=len(questions),
        )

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
                {
                    link.skill.code
                    for link in question.skill_links
                }
            )

            question_snapshot = {
                "content": question.content,
                "difficulty": question.difficulty,
                "options": options_data,
                "skill_codes": skill_codes,
                "explanation": question.explanation,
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
                Part5OptionPublic(**option)
                for option in options_data
            ]

            prepared_items.append(
                (
                    quiz_item,
                    question,
                    public_options,
                    skill_codes,
                )
            )

        db.flush()

        response_items = [
            QuizSessionItemPublic(
                id=quiz_item.id,
                question_id=question.id,
                position=quiz_item.position,
                content=question.content,
                difficulty=question.difficulty,
                options=public_options,
                skill_codes=skill_codes,
            )
            for (
                quiz_item,
                question,
                public_options,
                skill_codes,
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
