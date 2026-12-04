"""Business logic for the TOEIC Mistake Notebook & Mistake Drill."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.db.models import (
    Attempt,
    Question,
    QuizItem,
    QuizSession,
    ReadingPassage,
)


class NoMistakesAvailableError(Exception):
    """Raised when the user has no matching mistakes to build a drill."""


def _serialize_passage(passage: ReadingPassage | None) -> dict[str, Any] | None:
    if passage is None:
        return None
    return {
        "id": passage.id,
        "part": passage.part,
        "title": passage.title,
        "passage_type": passage.passage_type,
        "content": passage.content,
        "documents": passage.documents_json,
    }


def _collect_user_mistake_records(
    session: Session,
    *,
    user_id: int,
) -> list[dict[str, Any]]:
    """Aggregate all questions the user has ever answered incorrectly.

    A question is considered:
    - unresolved: if the user's most recent attempt on that question_id is incorrect.
    - resolved: if the user missed it before, but their most recent attempt is correct.
    """
    rows = session.execute(
        select(Attempt, QuizItem)
        .join(QuizItem, Attempt.quiz_item_id == QuizItem.id)
        .where(Attempt.user_id == user_id)
        .order_by(Attempt.submitted_at.asc(), Attempt.id.asc())
    ).all()

    by_question: dict[int, dict[str, Any]] = {}

    for attempt, quiz_item in rows:
        qid = quiz_item.question_id
        snapshot = quiz_item.question_snapshot or {}
        record = by_question.get(qid)
        if record is None:
            record = {
                "question_id": qid,
                "wrong_count": 0,
                "total_attempts": 0,
                "last_is_correct": False,
                "last_selected_option_key": attempt.selected_option_key,
                "correct_option_key": quiz_item.answer_key_snapshot,
                "last_attempted_at": attempt.submitted_at,
                "snapshot": snapshot,
            }
            by_question[qid] = record

        record["total_attempts"] += 1
        if not attempt.is_correct:
            record["wrong_count"] += 1
        record["last_is_correct"] = bool(attempt.is_correct)
        record["last_selected_option_key"] = attempt.selected_option_key
        record["correct_option_key"] = quiz_item.answer_key_snapshot
        record["last_attempted_at"] = attempt.submitted_at
        if snapshot:
            record["snapshot"] = snapshot

    mistakes = [
        rec for rec in by_question.values() if rec["wrong_count"] > 0
    ]

    # Sort: unresolved first, then most recently attempted, then highest wrong_count
    mistakes.sort(
        key=lambda rec: (
            rec["last_is_correct"],  # False (unresolved) comes before True
            -(rec["last_attempted_at"].timestamp() if isinstance(rec["last_attempted_at"], datetime) else 0.0),
            -rec["wrong_count"],
        )
    )
    return mistakes


def get_mistake_summary(
    session: Session,
    *,
    user_id: int,
) -> dict[str, Any]:
    """Return high-level mistake metrics grouped by TOEIC Part and skill."""
    records = _collect_user_mistake_records(session, user_id=user_id)

    unresolved_count = sum(1 for r in records if not r["last_is_correct"])
    resolved_count = sum(1 for r in records if r["last_is_correct"])

    part_counts = {5: 0, 6: 0, 7: 0}
    unresolved_by_part = {5: 0, 6: 0, 7: 0}
    skill_counter: Counter[str] = Counter()

    for rec in records:
        snap = rec["snapshot"]
        part = int(snap.get("part", 5))
        if part in part_counts:
            part_counts[part] += 1
            if not rec["last_is_correct"]:
                unresolved_by_part[part] += 1

        if not rec["last_is_correct"]:
            for code in snap.get("skill_codes", []) or []:
                if isinstance(code, str) and code.strip():
                    skill_counter[code.strip()] += 1

    top_weak_skills = [
        {"skill_code": code, "mistake_count": count}
        for code, count in skill_counter.most_common(5)
    ]

    return {
        "total_mistakes": len(records),
        "unresolved_count": unresolved_count,
        "resolved_count": resolved_count,
        "by_part": {
            "part_5": part_counts[5],
            "part_6": part_counts[6],
            "part_7": part_counts[7],
        },
        "unresolved_by_part": {
            "part_5": unresolved_by_part[5],
            "part_6": unresolved_by_part[6],
            "part_7": unresolved_by_part[7],
        },
        "top_weak_skills": top_weak_skills,
    }


def list_user_mistakes(
    session: Session,
    *,
    user_id: int,
    part: int | None = None,
    status_filter: str = "unresolved",
    limit: int = 50,
) -> dict[str, Any]:
    """Return a filtered list of the user's missed questions."""
    records = _collect_user_mistake_records(session, user_id=user_id)

    filtered: list[dict[str, Any]] = []
    for rec in records:
        snap = rec["snapshot"]
        rec_part = int(snap.get("part", 5))
        is_resolved = bool(rec["last_is_correct"])

        if part is not None and rec_part != part:
            continue
        if status_filter == "unresolved" and is_resolved:
            continue
        if status_filter == "resolved" and not is_resolved:
            continue

        filtered.append(
            {
                "question_id": rec["question_id"],
                "part": rec_part,
                "content": snap.get("content", ""),
                "difficulty": snap.get("difficulty"),
                "options": snap.get("options", []),
                "skill_codes": snap.get("skill_codes", []),
                "passage": snap.get("passage"),
                "explanation": snap.get("explanation"),
                "wrong_count": rec["wrong_count"],
                "total_attempts": rec["total_attempts"],
                "last_selected_option_key": rec["last_selected_option_key"],
                "correct_option_key": rec["correct_option_key"],
                "is_resolved": is_resolved,
                "last_attempted_at": rec["last_attempted_at"],
            }
        )

    total = len(filtered)
    return {
        "total": total,
        "items": filtered[:limit],
    }


def create_mistake_drill_session(
    session: Session,
    *,
    user_id: int,
    question_count: int = 10,
    part: int | None = None,
    include_resolved: bool = False,
) -> dict[str, Any]:
    """Create a real QuizSession composed exclusively of the user's mistakes."""
    records = _collect_user_mistake_records(session, user_id=user_id)

    candidates = []
    for rec in records:
        rec_part = int(rec["snapshot"].get("part", 5))
        if part is not None and rec_part != part:
            continue
        if not include_resolved and rec["last_is_correct"]:
            continue
        candidates.append(rec)

    if not candidates:
        raise NoMistakesAvailableError(
            "Không có câu lỗi sai nào phù hợp để tạo bài ôn tập."
        )

    selected = candidates[:question_count]
    question_ids = [rec["question_id"] for rec in selected]

    # Load fresh Question rows from DB when available so snapshots stay complete
    db_questions = session.scalars(
        select(Question)
        .where(Question.id.in_(question_ids))
        .options(
            selectinload(Question.options),
            selectinload(Question.skill_links),
            selectinload(Question.passage),
        )
    ).all()
    questions_by_id = {q.id: q for q in db_questions}

    now = datetime.now(timezone.utc)
    quiz_session = QuizSession(
        user_id=user_id,
        status="in_progress",
        started_at=now,
    )
    session.add(quiz_session)
    session.flush()

    quiz_items: list[QuizItem] = []
    for position, rec in enumerate(selected, start=1):
        qid = rec["question_id"]
        q = questions_by_id.get(qid)
        if q is not None:
            options = [
                {"option_key": opt.option_key, "content": opt.content}
                for opt in sorted(q.options, key=lambda o: o.option_key)
            ]
            snapshot = {
                "part": q.part,
                "content": q.content,
                "difficulty": q.difficulty,
                "options": options,
                "skill_codes": rec["snapshot"].get("skill_codes", []),
                "passage": _serialize_passage(q.passage),
                "explanation": q.explanation,
            }
            answer_key = q.correct_option_key
        else:
            snapshot = dict(rec["snapshot"])
            answer_key = rec["correct_option_key"]

        quiz_item = QuizItem(
            quiz_session_id=quiz_session.id,
            question_id=qid,
            position=position,
            question_snapshot=snapshot,
            answer_key_snapshot=answer_key,
        )
        session.add(quiz_item)
        quiz_items.append(quiz_item)

    session.commit()
    for item in quiz_items:
        session.refresh(item)

    response_items = []
    for item in quiz_items:
        snap = item.question_snapshot
        response_items.append(
            {
                "quiz_item_id": item.id,
                "question_id": item.question_id,
                "position": item.position,
                "part": snap.get("part", 5),
                "content": snap.get("content", ""),
                "difficulty": snap.get("difficulty"),
                "options": snap.get("options", []),
                "skill_codes": snap.get("skill_codes", []),
                "passage": snap.get("passage"),
            }
        )

    return {
        "session_id": quiz_session.id,
        "status": quiz_session.status,
        "started_at": quiz_session.started_at,
        "question_count": len(response_items),
        "items": response_items,
    }
