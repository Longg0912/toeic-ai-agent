"""Question bank search (anti-leakage) and weak-skill recommendation tools."""

from __future__ import annotations

from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from backend.app.db.models import (
    Attempt,
    Question,
    QuestionSkill,
    QuizItem,
    QuizSession,
    User,
)
from backend.app.services.student_model import get_student_weak_skills
from backend.app.services.tutor_tools.registry import (
    ToolDefinition,
    ToolExecutionError,
    ToolInputError,
    ToolRegistry,
)


def _search_question(
    db: Session,
    student_id: int,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Search approved questions accessible to the student.

    Answers and explanations are withheld if the question is currently
    part of an in-progress quiz session owned by the student.
    """

    user = db.get(User, student_id)

    if user is None:
        raise ToolExecutionError(
            "Authenticated student does not exist."
        )

    question_id = arguments.get("question_id")
    query = arguments.get("query")

    # Exactly one search method must be supplied.
    if (question_id is None) == (query is None):
        raise ToolInputError(
            "Provide exactly one of question_id or query."
        )

    statement = (
        select(Question)
        .where(
            Question.review_status == "approved",
            Question.usage_permission_status == "granted",
            or_(
                Question.visibility == "public",
                (
                    (Question.visibility == "private")
                    & (Question.owner_user_id == student_id)
                ),
            ),
        )
        .options(
            selectinload(Question.options),
            selectinload(
                Question.skill_links
            ).joinedload(QuestionSkill.skill),
        )
        .order_by(Question.id)
    )

    if question_id is not None:
        if (
            not isinstance(question_id, int)
            or isinstance(question_id, bool)
            or question_id <= 0
        ):
            raise ToolInputError(
                "question_id must be a positive integer."
            )

        statement = statement.where(
            Question.id == question_id
        ).limit(1)

    else:
        if not isinstance(query, str):
            raise ToolInputError(
                "query must be a string."
            )

        normalized_query = query.strip()

        if not normalized_query:
            raise ToolInputError(
                "query must not be empty."
            )

        if len(normalized_query) > 200:
            raise ToolInputError(
                "query must not exceed 200 characters."
            )

        statement = statement.where(
            Question.content.ilike(
                f"%{normalized_query}%"
            )
        ).limit(5)

    questions = db.scalars(statement).all()

    active_question_ids = set(
        db.scalars(
            select(QuizItem.question_id)
            .join(
                QuizSession,
                QuizSession.id == QuizItem.quiz_session_id,
            )
            .where(
                QuizSession.user_id == student_id,
                QuizSession.status == "in_progress",
            )
        ).all()
    )

    results = []

    for question in questions:
        is_in_active_quiz = question.id in active_question_ids

        results.append(
            {
                "question_id": question.id,
                "part": question.part,
                "content": question.content,
                "difficulty": question.difficulty,
                "options": [
                    {
                        "option_key": option.option_key,
                        "content": option.content,
                    }
                    for option in sorted(
                        question.options,
                        key=lambda item: item.option_key,
                    )
                ],
                "correct_option_key": (
                    None
                    if is_in_active_quiz
                    else question.correct_option_key
                ),
                "explanation": (
                    "Hidden because this question is in an "
                    "in-progress quiz session."
                    if is_in_active_quiz
                    else question.explanation
                ),
                "skill_codes": sorted(
                    {
                        link.skill.code
                        for link in question.skill_links
                    }
                ),
            }
        )

    return {
        "has_results": bool(results),
        "result_count": len(results),
        "results": results,
    }


def _recommend_questions(
    db: Session,
    student_id: int,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Recommend unattempted questions based on weak skills."""

    user = db.get(User, student_id)

    if user is None:
        raise ToolExecutionError(
            "Authenticated student does not exist."
        )

    limit = arguments.get("limit", 5)
    part = arguments.get("part")

    if part is not None and part not in (5, 6, 7):
        raise ToolInputError(
            "part must be 5, 6, or 7."
        )

    # ---------------------------------------------------------------
    # 1. Identify weak skills via the unified Bayesian StudentModel.
    # ---------------------------------------------------------------

    weak_stats = get_student_weak_skills(db, student_id, limit=5)
    weak_skill_ids = [stat.skill_id for stat in weak_stats]
    weak_skill_codes = [stat.skill_code for stat in weak_stats]

    # ---------------------------------------------------------------
    # 2. Exclude questions the student has already attempted.
    # ---------------------------------------------------------------

    attempted_question_ids = (
        select(QuizItem.question_id)
        .join(
            QuizSession,
            QuizSession.id == QuizItem.quiz_session_id,
        )
        .join(
            Attempt,
            Attempt.quiz_item_id == QuizItem.id,
        )
        .where(
            Attempt.user_id == student_id,
            QuizSession.user_id == student_id,
        )
    )

    # ---------------------------------------------------------------
    # 3. Build the base question query.
    # Only approved, permitted, accessible questions are eligible.
    # ---------------------------------------------------------------

    base_statement = (
        select(Question)
        .where(
            Question.review_status == "approved",
            Question.usage_permission_status == "granted",
            ~Question.id.in_(attempted_question_ids),
            or_(
                Question.visibility == "public",
                (
                    (Question.visibility == "private")
                    & (Question.owner_user_id == student_id)
                ),
            ),
        )
        .options(
            selectinload(Question.options),
            selectinload(
                Question.skill_links
            ).joinedload(QuestionSkill.skill),
        )
        .order_by(Question.id)
    )

    if part is not None:
        base_statement = base_statement.where(
            Question.part == part
        )

    if weak_skill_ids:
        # Prioritize questions linked to identified weak skills.
        weak_statement = base_statement.where(
            Question.id.in_(
                select(QuestionSkill.question_id).where(
                    QuestionSkill.skill_id.in_(weak_skill_ids)
                )
            )
        )
        questions = db.scalars(
            weak_statement.limit(limit)
        ).all()

        if questions:
            recommendation_basis = "weak_skills"
        else:
            # Fallback if all questions for weak skills were already attempted.
            questions = db.scalars(
                base_statement.limit(limit)
            ).all()
            recommendation_basis = (
                "general_practice_weak_skills_exhausted"
            )
    else:
        # Cold-start fallback: general practice.
        questions = db.scalars(
            base_statement.limit(limit)
        ).all()
        recommendation_basis = (
            "general_practice_no_identified_weak_skills"
        )

    recommendations = []

    for question in questions:
        question_skill_codes = sorted(
            {
                link.skill.code
                for link in question.skill_links
            }
        )

        matched_weak_skill_codes = [
            code
            for code in question_skill_codes
            if code in weak_skill_codes
        ]

        recommendations.append(
            {
                "question_id": question.id,
                "part": question.part,
                "content": question.content,
                "difficulty": question.difficulty,
                "options": [
                    {
                        "option_key": option.option_key,
                        "content": option.content,
                    }
                    for option in sorted(
                        question.options,
                        key=lambda item: item.option_key,
                    )
                ],
                "skill_codes": question_skill_codes,
                "matched_weak_skill_codes": (
                    matched_weak_skill_codes
                ),
            }
        )

    if recommendation_basis == "weak_skills":
        message = (
            "Questions were selected based on the student's "
            "weak skills."
        )
    elif recommendation_basis == "general_practice_weak_skills_exhausted":
        message = (
            "All available questions for the student's weak skills "
            "have been attempted. General practice questions are "
            "recommended instead."
        )
    else:
        message = (
            "No weak skills could be identified yet. "
            "General practice questions are recommended."
        )

    return {
        "has_recommendations": bool(recommendations),
        "recommendation_basis": recommendation_basis,
        "target_weak_skills": weak_skill_codes,
        "result_count": len(recommendations),
        "recommendations": recommendations,
        "message": message,
    }


def register_quiz_tools(registry: ToolRegistry) -> None:
    """Register TOEIC question search and recommendation tools."""
    registry.register(
        ToolDefinition(
            name="search_question",
            description=(
                "Search approved and permitted TOEIC questions "
                "by question ID or question text. "
                "Private questions are accessible only to their owner. "
                "Provide exactly one of question_id or query. "
                "This tool does not accept a student ID."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question_id": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Exact question ID.",
                    },
                    "query": {
                        "type": "string",
                        "description": (
                            "Text to search in the question content. "
                            "Maximum 200 characters."
                        ),
                    },
                },
                "required": [],
                "additionalProperties": False,
            },
            handler=_search_question,
        )
    )

    registry.register(
        ToolDefinition(
            name="recommend_questions",
            description=(
                "Recommend unattempted TOEIC questions for the "
                "authenticated student. Prioritize weak skills "
                "identified from first-attempt quiz results. "
                "If there is insufficient learning data, recommend "
                "general practice questions. Optionally filter by "
                "TOEIC Part 5, 6, or 7. Does not reveal correct answers. "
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
                            "Maximum number of questions to recommend. "
                            "Default is 5."
                        ),
                    },
                    "part": {
                        "type": "integer",
                        "minimum": 5,
                        "maximum": 7,
                        "description": (
                            "Optional TOEIC part filter: 5, 6, or 7."
                        ),
                    },
                },
                "required": [],
                "additionalProperties": False,
            },
            handler=_recommend_questions,
        )
    )
