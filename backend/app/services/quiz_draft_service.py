"""Persistent draft answer & flagged-question storage for in-progress quiz sessions."""

from __future__ import annotations

import json
import time
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app.db.models import QuizSession

_VALID_OPTION_KEYS = frozenset({"A", "B", "C", "D"})


class QuizDraftNotFoundError(Exception):
    """Raised when the quiz session does not exist or is not owned by the user."""


class QuizDraftNotActiveError(Exception):
    """Raised when attempting to update drafts on a non-active quiz session."""


def _ensure_quiz_draft_table(session: Session) -> None:
    cols = session.execute(text("PRAGMA table_info(quiz_session_drafts)")).fetchall()
    if cols:
        return

    session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS quiz_session_drafts (
                quiz_session_id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                answers_json TEXT NOT NULL,
                flagged_ids_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
    )
    session.execute(
        text(
            """
            CREATE INDEX IF NOT EXISTS ix_quiz_session_drafts_user
            ON quiz_session_drafts (user_id)
            """
        )
    )


def save_quiz_draft(
    session: Session,
    *,
    user_id: int,
    quiz_session_id: int,
    answers: dict[str, str],
    flagged_item_ids: list[int],
    now: float | None = None,
) -> dict[str, Any]:
    """Upsert draft answers and flagged quiz_item_ids for an owned in-progress session."""
    quiz_session = session.scalar(
        select(QuizSession).where(
            QuizSession.id == quiz_session_id,
            QuizSession.user_id == user_id,
        )
    )
    if quiz_session is None:
        raise QuizDraftNotFoundError("Quiz session not found.")
    if quiz_session.status != "in_progress":
        raise QuizDraftNotActiveError("Quiz session is not in progress.")

    _ensure_quiz_draft_table(session)

    clean_answers: dict[str, str] = {}
    for raw_k, raw_v in (answers or {}).items():
        k_str = str(raw_k).strip()
        v_str = str(raw_v).strip().upper()
        if k_str.isdigit() and int(k_str) > 0 and v_str in _VALID_OPTION_KEYS:
            clean_answers[k_str] = v_str

    clean_flags = sorted(
        {
            int(fid)
            for fid in (flagged_item_ids or [])
            if isinstance(fid, int) and not isinstance(fid, bool) and fid > 0
        }
    )

    updated_at = time.time() if now is None else now
    session.execute(
        text(
            """
            INSERT INTO quiz_session_drafts (
                quiz_session_id, user_id, answers_json, flagged_ids_json, updated_at
            )
            VALUES (
                :quiz_session_id, :user_id, :answers_json, :flagged_ids_json, :updated_at
            )
            ON CONFLICT(quiz_session_id) DO UPDATE SET
                answers_json = excluded.answers_json,
                flagged_ids_json = excluded.flagged_ids_json,
                updated_at = excluded.updated_at
            """
        ),
        {
            "quiz_session_id": quiz_session_id,
            "user_id": user_id,
            "answers_json": json.dumps(clean_answers, sort_keys=True),
            "flagged_ids_json": json.dumps(clean_flags),
            "updated_at": updated_at,
        },
    )
    session.commit()

    return {
        "session_id": quiz_session_id,
        "answers": clean_answers,
        "flagged_item_ids": clean_flags,
        "updated_at": updated_at,
    }


def get_quiz_draft(
    session: Session,
    *,
    user_id: int,
    quiz_session_id: int,
) -> dict[str, Any]:
    """Read saved draft answers & flagged items for an owned quiz session."""
    quiz_session = session.scalar(
        select(QuizSession).where(
            QuizSession.id == quiz_session_id,
            QuizSession.user_id == user_id,
        )
    )
    if quiz_session is None:
        raise QuizDraftNotFoundError("Quiz session not found.")

    _ensure_quiz_draft_table(session)
    row = session.execute(
        text(
            """
            SELECT answers_json, flagged_ids_json, updated_at
            FROM quiz_session_drafts
            WHERE quiz_session_id = :quiz_session_id AND user_id = :user_id
            """
        ),
        {"quiz_session_id": quiz_session_id, "user_id": user_id},
    ).fetchone()

    if row is None:
        return {
            "session_id": quiz_session_id,
            "answers": {},
            "flagged_item_ids": [],
            "updated_at": None,
        }

    answers: dict[str, str] = {}
    flagged: list[int] = []
    try:
        parsed_a = json.loads(row[0]) if row[0] else {}
        if isinstance(parsed_a, dict):
            answers = {str(k): str(v) for k, v in parsed_a.items()}
    except ValueError:
        answers = {}
    try:
        parsed_f = json.loads(row[1]) if row[1] else []
        if isinstance(parsed_f, list):
            flagged = [int(x) for x in parsed_f if isinstance(x, int)]
    except ValueError:
        flagged = []

    return {
        "session_id": quiz_session_id,
        "answers": answers,
        "flagged_item_ids": flagged,
        "updated_at": float(row[2]) if row[2] is not None else None,
    }


def clear_quiz_draft(
    session: Session,
    *,
    quiz_session_id: int,
) -> None:
    """Delete draft row inside caller's transaction once session is submitted."""
    cols = session.execute(text("PRAGMA table_info(quiz_session_drafts)")).fetchall()
    if not cols:
        return
    session.execute(
        text("DELETE FROM quiz_session_drafts WHERE quiz_session_id = :sid"),
        {"sid": quiz_session_id},
    )
