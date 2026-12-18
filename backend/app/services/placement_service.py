"""Placement assessment (Full 100-question TOEIC Reading test) storage and analytics."""

from __future__ import annotations

import json
import time
from typing import Any

from sqlalchemy import case, func, select, text
from sqlalchemy.orm import Session

from backend.app.db.models import Attempt, QuizItem, QuizSession, Skill
from backend.app.services.toeic_scoring import estimate_toeic_reading_score

FULL_PLACEMENT_MIN_QUESTIONS = 100
DEFAULT_BASELINE_READING_SCORE = 150

_REQUIRED_PLACEMENT_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "user_id",
        "quiz_session_id",
        "total_questions",
        "correct_count",
        "accuracy_percent",
        "estimated_reading_score",
        "score_min",
        "score_max",
        "cefr_level",
        "band_label",
        "part_breakdown_json",
        "weak_skills_json",
        "created_at",
    }
)


def _ensure_placement_table(session: Session) -> None:
    """Create placement_assessments table idempotently with fast read-only check."""
    cols_rows = session.execute(
        text("PRAGMA table_info(placement_assessments)")
    ).fetchall()
    existing_cols = {str(row[1]) for row in cols_rows}
    if _REQUIRED_PLACEMENT_COLUMNS.issubset(existing_cols):
        return

    session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS placement_assessments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                quiz_session_id INTEGER NOT NULL UNIQUE,
                total_questions INTEGER NOT NULL,
                correct_count INTEGER NOT NULL,
                accuracy_percent REAL NOT NULL,
                estimated_reading_score INTEGER NOT NULL,
                score_min INTEGER NOT NULL,
                score_max INTEGER NOT NULL,
                cefr_level TEXT NOT NULL,
                band_label TEXT NOT NULL,
                part_breakdown_json TEXT NOT NULL,
                weak_skills_json TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
    )
    session.execute(
        text(
            """
            CREATE INDEX IF NOT EXISTS ix_placement_assessments_user_created
            ON placement_assessments (user_id, created_at DESC)
            """
        )
    )


def _compute_part_and_skill_diagnostics(
    session: Session,
    result_items: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Compute per-part (5/6/7) accuracy and weakest skills from submitted items."""
    part_stats: dict[str, dict[str, Any]] = {}
    skill_stats: dict[str, dict[str, int]] = {}

    for item in result_items:
        part_key = str(int(item.get("part", 5)))
        is_correct = bool(item.get("is_correct"))
        p_entry = part_stats.setdefault(part_key, {"total": 0, "correct": 0})
        p_entry["total"] += 1
        if is_correct:
            p_entry["correct"] += 1

        for code in item.get("skill_codes") or []:
            s_entry = skill_stats.setdefault(str(code), {"attempts": 0, "incorrect": 0})
            s_entry["attempts"] += 1
            if not is_correct:
                s_entry["incorrect"] += 1

    part_breakdown: dict[str, dict[str, Any]] = {}
    for part_key in ("5", "6", "7"):
        if part_key in part_stats:
            total = part_stats[part_key]["total"]
            correct = part_stats[part_key]["correct"]
            acc = round(correct / total * 100.0, 1) if total > 0 else 0.0
            part_breakdown[part_key] = {
                "part": int(part_key),
                "total": total,
                "correct": correct,
                "accuracy_percent": acc,
            }

    skill_codes = list(skill_stats.keys())
    skill_names: dict[str, str] = {}
    if skill_codes:
        rows = session.execute(
            select(Skill.code, Skill.name).where(Skill.code.in_(skill_codes))
        ).all()
        skill_names = {str(code): str(name) for code, name in rows}

    weak_skills: list[dict[str, Any]] = []
    for code, counts in skill_stats.items():
        attempts = counts["attempts"]
        incorrect = counts["incorrect"]
        if attempts <= 0 or incorrect <= 0:
            continue
        acc = round((attempts - incorrect) / attempts * 100.0, 1)
        weak_skills.append(
            {
                "code": code,
                "name": skill_names.get(code, code),
                "attempts": attempts,
                "incorrect": incorrect,
                "accuracy_percent": acc,
            }
        )

    weak_skills.sort(
        key=lambda item: (
            item["accuracy_percent"],
            -item["incorrect"],
            -item["attempts"],
            item["code"],
        )
    )
    return part_breakdown, weak_skills[:6]


def record_placement_assessment_from_submission(
    session: Session,
    *,
    user_id: int,
    quiz_session_id: int,
    result_items: list[dict[str, Any]],
    score_info: dict[str, Any],
    now: float | None = None,
) -> dict[str, Any] | None:
    """Persist a placement assessment inside the caller's transaction when total >= 100.

    Does NOT call session.commit(); the caller commits atomically with quiz submission.
    """
    total_questions = len(result_items)
    if total_questions < FULL_PLACEMENT_MIN_QUESTIONS:
        return None

    _ensure_placement_table(session)
    part_breakdown, weak_skills = _compute_part_and_skill_diagnostics(
        session,
        result_items,
    )
    created_at = time.time() if now is None else now
    correct_count = sum(1 for item in result_items if item.get("is_correct"))
    accuracy_percent = round(correct_count / total_questions * 100.0, 2)

    params = {
        "user_id": user_id,
        "quiz_session_id": quiz_session_id,
        "total_questions": total_questions,
        "correct_count": correct_count,
        "accuracy_percent": accuracy_percent,
        "estimated_reading_score": int(score_info["estimated_reading_score"]),
        "score_min": int(score_info["score_min"]),
        "score_max": int(score_info["score_max"]),
        "cefr_level": str(score_info["cefr_level"]),
        "band_label": str(score_info["band_label"]),
        "part_breakdown_json": json.dumps(part_breakdown, ensure_ascii=False),
        "weak_skills_json": json.dumps(weak_skills, ensure_ascii=False),
        "created_at": created_at,
    }

    session.execute(
        text(
            """
            INSERT INTO placement_assessments (
                user_id, quiz_session_id, total_questions, correct_count,
                accuracy_percent, estimated_reading_score, score_min, score_max,
                cefr_level, band_label, part_breakdown_json, weak_skills_json,
                created_at
            )
            VALUES (
                :user_id, :quiz_session_id, :total_questions, :correct_count,
                :accuracy_percent, :estimated_reading_score, :score_min, :score_max,
                :cefr_level, :band_label, :part_breakdown_json, :weak_skills_json,
                :created_at
            )
            ON CONFLICT(quiz_session_id) DO UPDATE SET
                correct_count = excluded.correct_count,
                accuracy_percent = excluded.accuracy_percent,
                estimated_reading_score = excluded.estimated_reading_score,
                score_min = excluded.score_min,
                score_max = excluded.score_max,
                cefr_level = excluded.cefr_level,
                band_label = excluded.band_label,
                part_breakdown_json = excluded.part_breakdown_json,
                weak_skills_json = excluded.weak_skills_json,
                created_at = excluded.created_at
            """
        ),
        params,
    )

    return {
        "quiz_session_id": quiz_session_id,
        "total_questions": total_questions,
        "correct_count": correct_count,
        "accuracy_percent": accuracy_percent,
        "estimated_reading_score": params["estimated_reading_score"],
        "score_min": params["score_min"],
        "score_max": params["score_max"],
        "cefr_level": params["cefr_level"],
        "band_label": params["band_label"],
        "part_breakdown": part_breakdown,
        "weak_skills": weak_skills,
        "created_at": created_at,
    }


def _row_to_assessment_dict(row: Any) -> dict[str, Any]:
    part_breakdown: dict[str, Any] = {}
    weak_skills: list[dict[str, Any]] = []
    try:
        parsed_parts = json.loads(row[11]) if row[11] else {}
        if isinstance(parsed_parts, dict):
            part_breakdown = parsed_parts
    except ValueError:
        part_breakdown = {}
    try:
        parsed_weak = json.loads(row[12]) if row[12] else []
        if isinstance(parsed_weak, list):
            weak_skills = parsed_weak
    except ValueError:
        weak_skills = []

    return {
        "id": int(row[0]),
        "quiz_session_id": int(row[2]),
        "total_questions": int(row[3]),
        "correct_count": int(row[4]),
        "accuracy_percent": float(row[5]),
        "estimated_reading_score": int(row[6]),
        "score_min": int(row[7]),
        "score_max": int(row[8]),
        "cefr_level": str(row[9]),
        "band_label": str(row[10]),
        "part_breakdown": part_breakdown,
        "weak_skills": weak_skills,
        "created_at": float(row[13]),
    }


def _estimate_history_fallback(
    session: Session,
    *,
    user_id: int,
) -> dict[str, Any] | None:
    """Estimate a rough baseline Reading score from overall first attempts when no 100q test exists."""
    row = session.execute(
        select(
            func.count(Attempt.id),
            func.sum(case((Attempt.is_correct.is_(True), 1), else_=0)),
        )
        .select_from(Attempt)
        .join(QuizItem, QuizItem.id == Attempt.quiz_item_id)
        .join(QuizSession, QuizSession.id == QuizItem.quiz_session_id)
        .where(
            Attempt.user_id == user_id,
            QuizSession.user_id == user_id,
            QuizSession.status == "submitted",
            Attempt.attempt_number == 1,
        )
    ).one()

    total_attempts = int(row[0] or 0)
    correct_attempts = int(row[1] or 0)
    if total_attempts < 5:
        return None

    return estimate_toeic_reading_score(correct_attempts, total_attempts)


def get_placement_summary(
    session: Session,
    *,
    user_id: int,
) -> dict[str, Any]:
    """Return latest 100-question placement assessment or fallback baseline info."""
    _ensure_placement_table(session)
    row = session.execute(
        text(
            """
            SELECT
                id, user_id, quiz_session_id, total_questions, correct_count,
                accuracy_percent, estimated_reading_score, score_min, score_max,
                cefr_level, band_label, part_breakdown_json, weak_skills_json,
                created_at
            FROM placement_assessments
            WHERE user_id = :user_id
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """
        ),
        {"user_id": user_id},
    ).fetchone()

    if row is not None:
        assessment = _row_to_assessment_dict(row)
        return {
            "has_placement_test": True,
            "baseline_source": "placement_test",
            "baseline_reading_score": assessment["estimated_reading_score"],
            "baseline_band_label": assessment["band_label"],
            "latest_assessment": assessment,
        }

    history_est = _estimate_history_fallback(session, user_id=user_id)
    if history_est is not None:
        return {
            "has_placement_test": False,
            "baseline_source": "quiz_history",
            "baseline_reading_score": int(history_est["estimated_reading_score"]),
            "baseline_band_label": str(history_est["band_label"]),
            "latest_assessment": None,
        }

    return {
        "has_placement_test": False,
        "baseline_source": "default",
        "baseline_reading_score": DEFAULT_BASELINE_READING_SCORE,
        "baseline_band_label": "Sơ cấp (A2)",
        "latest_assessment": None,
    }


def get_student_baseline_score(
    session: Session,
    *,
    user_id: int,
) -> tuple[int, str]:
    """Return (baseline_reading_score, source) for study plan personalization."""
    summary = get_placement_summary(session, user_id=user_id)
    return int(summary["baseline_reading_score"]), str(summary["baseline_source"])
