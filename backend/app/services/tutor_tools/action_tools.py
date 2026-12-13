"""Write/Action tools for Vocabulary SRS and Adaptive Study Plan optimization."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import Skill, StudyPlan, User
from backend.app.services.adaptive_planner_service import (
    AdaptivePlanNotActiveError,
    AdaptivePlanNotFoundError,
    adapt_study_plan,
)
from backend.app.services.tutor_tools.registry import (
    ToolDefinition,
    ToolExecutionError,
    ToolInputError,
    ToolRegistry,
)
from backend.app.services.vocab_service import (
    VocabDuplicateError,
    create_vocab_card,
)


def _add_vocab_card(
    db: Session,
    student_id: int,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Save a TOEIC vocabulary card into the authenticated student's SRS notebook."""

    user = db.get(User, student_id)
    if user is None:
        raise ToolExecutionError("Authenticated student does not exist.")

    word = arguments.get("word")
    meaning = arguments.get("meaning")
    part_of_speech = arguments.get("part_of_speech")
    phonetic = arguments.get("phonetic")
    example = arguments.get("example")
    note = arguments.get("note")

    if not isinstance(word, str) or not word.strip():
        raise ToolInputError("word must be a non-empty string.")
    if len(word.strip()) > 120:
        raise ToolInputError("word must not exceed 120 characters.")

    if not isinstance(meaning, str) or not meaning.strip():
        raise ToolInputError("meaning must be a non-empty string.")
    if len(meaning.strip()) > 500:
        raise ToolInputError("meaning must not exceed 500 characters.")

    optional_limits = [
        ("part_of_speech", part_of_speech, 50),
        ("phonetic", phonetic, 100),
        ("example", example, 1000),
        ("note", note, 1000),
    ]
    for field_name, field_val, max_len in optional_limits:
        if field_val is not None:
            if not isinstance(field_val, str):
                raise ToolInputError(f"{field_name} must be a string.")
            if len(field_val.strip()) > max_len:
                raise ToolInputError(
                    f"{field_name} must not exceed {max_len} characters."
                )

    try:
        card = create_vocab_card(
            db,
            user_id=student_id,
            word=word,
            meaning=meaning,
            part_of_speech=part_of_speech,
            phonetic=phonetic,
            example=example,
            note=note,
        )
    except VocabDuplicateError as exc:
        return {
            "saved": False,
            "already_exists": True,
            "word": word.strip(),
            "message": str(exc),
        }

    return {
        "saved": True,
        "already_exists": False,
        "card_id": card["id"],
        "word": card["word"],
        "meaning": card["meaning"],
        "part_of_speech": card.get("part_of_speech"),
        "phonetic": card.get("phonetic"),
        "example": card.get("example"),
        "is_due": card["is_due"],
        "message": (
            f"Saved '{card['word']}' to the student's Vocabulary SRS notebook."
        ),
    }


def _adapt_active_study_plan(
    db: Session,
    student_id: int,
    _arguments: dict[str, Any],
) -> dict[str, Any]:
    """Re-optimize upcoming pending tasks in the student's active study plan based on weak skills."""

    user = db.get(User, student_id)
    if user is None:
        raise ToolExecutionError("Authenticated student does not exist.")

    active_plan = db.scalar(
        select(StudyPlan).where(
            StudyPlan.user_id == student_id,
            StudyPlan.status == "active",
        )
    )

    if active_plan is None:
        return {
            "adapted": False,
            "reason": "no_active_plan",
            "plan_id": None,
            "updated_task_count": 0,
            "prioritized_skills": [],
            "message": (
                "The student does not currently have an active study plan. "
                "Suggest creating one in the Study Planner."
            ),
        }

    plan_title = active_plan.title

    try:
        result = adapt_study_plan(
            db,
            student_id=student_id,
            plan_id=active_plan.id,
        )
    except (AdaptivePlanNotFoundError, AdaptivePlanNotActiveError) as exc:
        return {
            "adapted": False,
            "reason": "plan_not_active",
            "plan_id": active_plan.id,
            "updated_task_count": 0,
            "prioritized_skills": [],
            "message": str(exc),
        }

    prioritized_skills: list[dict[str, str]] = []
    if result.prioritized_skill_ids:
        skills_rows = db.scalars(
            select(Skill).where(Skill.id.in_(result.prioritized_skill_ids))
        ).all()
        skills_by_id = {s.id: s for s in skills_rows}
        for sid in result.prioritized_skill_ids:
            skill = skills_by_id.get(sid)
            if skill is not None:
                prioritized_skills.append(
                    {
                        "code": skill.code,
                        "name": skill.name,
                        "category": skill.category,
                    }
                )

    if not prioritized_skills:
        msg = (
            "Active study plan checked, but there is not enough first-attempt "
            "mistake data yet to prioritize weak skills."
        )
    elif result.updated_task_count > 0:
        msg = (
            f"Re-optimized {result.updated_task_count} upcoming pending task(s) "
            f"in '{plan_title}' to focus on the student's weak skills."
        )
    else:
        msg = (
            f"Active study plan '{plan_title}' is already aligned with the "
            "student's weak skills (or has no upcoming pending practice/review tasks)."
        )

    return {
        "adapted": True,
        "plan_id": result.plan_id,
        "plan_title": plan_title,
        "updated_task_count": result.updated_task_count,
        "prioritized_skills": prioritized_skills,
        "message": msg,
    }


def register_action_tools(registry: ToolRegistry) -> None:
    """Register state-mutating Action tools (vocab SRS and adaptive planner)."""
    registry.register(
        ToolDefinition(
            name="add_vocab_card",
            description=(
                "Save a new TOEIC word or phrase into the authenticated student's "
                "Vocabulary SRS Flashcard notebook for spaced repetition review. "
                "Call this only when the student explicitly asks to save or add a word. "
                "This tool does not accept a student ID."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "word": {
                        "type": "string",
                        "description": (
                            "The English TOEIC word or phrase to save (max 120 chars)."
                        ),
                    },
                    "meaning": {
                        "type": "string",
                        "description": (
                            "Clear Vietnamese meaning of the word (max 500 chars)."
                        ),
                    },
                    "part_of_speech": {
                        "type": "string",
                        "description": (
                            "Optional part of speech (e.g., noun, verb, adj, adv, phrase)."
                        ),
                    },
                    "phonetic": {
                        "type": "string",
                        "description": "Optional IPA pronunciation.",
                    },
                    "example": {
                        "type": "string",
                        "description": "Optional TOEIC-style example sentence.",
                    },
                    "note": {
                        "type": "string",
                        "description": "Optional usage note or collocation tip.",
                    },
                },
                "required": ["word", "meaning"],
                "additionalProperties": False,
            },
            handler=_add_vocab_card,
        )
    )

    registry.register(
        ToolDefinition(
            name="adapt_active_study_plan",
            description=(
                "Re-optimize upcoming pending practice and review tasks in the "
                "authenticated student's active study plan based on their weak skills "
                "from first-attempt quiz results. Call this only when the student "
                "explicitly asks to adapt, optimize, or adjust their study plan. "
                "This tool does not accept a student ID."
            ),
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
            handler=_adapt_active_study_plan,
        )
    )
