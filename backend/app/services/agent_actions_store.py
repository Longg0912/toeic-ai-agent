"""Persistent Human-in-the-loop (HITL) action confirmation store for AI Tutor."""

from __future__ import annotations

import json
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.services.tutor_tools import TUTOR_TOOL_REGISTRY

ACTION_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "add_vocab_card",
        "update_target_score",
        "adapt_active_study_plan",
    }
)

ACTION_TOOL_LABELS_VI: dict[str, str] = {
    "add_vocab_card": "Lưu từ vào Sổ từ vựng SRS",
    "update_target_score": "Cập nhật điểm TOEIC mục tiêu",
    "adapt_active_study_plan": "Tối ưu lộ trình học đang hoạt động",
}


class PendingActionNotFoundError(Exception):
    """Raised when a pending action does not exist or is not owned by the user."""


class PendingActionStateError(Exception):
    """Raised when a pending action has already been resolved."""


def _ensure_actions_table(session: Session) -> None:
    session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS pending_agent_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                chat_session_id INTEGER,
                tool_name TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                summary TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                result_json TEXT,
                created_at REAL NOT NULL,
                resolved_at REAL
            )
            """
        )
    )
    session.execute(
        text(
            """
            CREATE INDEX IF NOT EXISTS ix_pending_agent_actions_user_status
            ON pending_agent_actions (user_id, status)
            """
        )
    )


def format_action_summary(tool_name: str, arguments: dict[str, Any]) -> str:
    """Create a clear Vietnamese preview of a proposed write action."""
    if tool_name == "add_vocab_card":
        word = str(arguments.get("word", "")).strip()
        meaning = str(arguments.get("meaning", "")).strip()
        pos = str(arguments.get("part_of_speech") or "").strip()
        pos_part = f" ({pos})" if pos else ""
        return f"Lưu từ '{word}'{pos_part} — nghĩa: {meaning} vào Sổ từ vựng SRS."

    if tool_name == "update_target_score":
        score = arguments.get("target_score")
        return f"Cập nhật điểm TOEIC mục tiêu trong hồ sơ học tập thành {score}."

    if tool_name == "adapt_active_study_plan":
        return (
            "Tự động điều chỉnh lại các nhiệm vụ luyện tập sắp tới trong lộ trình học "
            "đang hoạt động theo các kỹ năng yếu nhất."
        )

    return f"Thực thi công cụ {tool_name}."


def _row_to_dict(row: Any) -> dict[str, Any]:
    args = {}
    try:
        args = json.loads(row[4]) if row[4] else {}
    except ValueError:
        args = {}

    result = None
    if row[7]:
        try:
            result = json.loads(row[7])
        except ValueError:
            result = None

    return {
        "id": int(row[0]),
        "chat_session_id": int(row[2]) if row[2] is not None else None,
        "tool_name": str(row[3]),
        "tool_label": ACTION_TOOL_LABELS_VI.get(str(row[3]), str(row[3])),
        "arguments": args,
        "summary": str(row[5]),
        "status": str(row[6]),
        "result": result,
        "created_at": float(row[8]),
        "resolved_at": float(row[9]) if row[9] is not None else None,
    }


_COLS = """
    id, user_id, chat_session_id, tool_name, arguments_json,
    summary, status, result_json, created_at, resolved_at
"""


def create_pending_action(
    session: Session,
    *,
    user_id: int,
    tool_name: str,
    arguments: dict[str, Any],
    chat_session_id: int | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Queue a validated write tool call awaiting explicit student confirmation."""
    _ensure_actions_table(session)
    current_time = time.time() if now is None else now
    summary = format_action_summary(tool_name, arguments)

    res = session.execute(
        text(
            """
            INSERT INTO pending_agent_actions (
                user_id, chat_session_id, tool_name, arguments_json,
                summary, status, result_json, created_at, resolved_at
            )
            VALUES (
                :user_id, :chat_session_id, :tool_name, :arguments_json,
                :summary, 'pending', NULL, :created_at, NULL
            )
            """
        ),
        {
            "user_id": user_id,
            "chat_session_id": chat_session_id,
            "tool_name": tool_name,
            "arguments_json": json.dumps(arguments, ensure_ascii=False),
            "summary": summary,
            "created_at": current_time,
        },
    )
    session.commit()

    row = session.execute(
        text(f"SELECT {_COLS} FROM pending_agent_actions WHERE id = :id"),
        {"id": res.lastrowid},
    ).fetchone()
    return _row_to_dict(row)


def attach_pending_actions_to_session(
    session: Session,
    *,
    user_id: int,
    action_ids: list[int],
    chat_session_id: int,
) -> None:
    """Link queued pending actions to the persisted chat session."""
    if not action_ids:
        return
    _ensure_actions_table(session)
    for aid in action_ids:
        session.execute(
            text(
                """
                UPDATE pending_agent_actions
                SET chat_session_id = :chat_session_id
                WHERE id = :id AND user_id = :user_id
                """
            ),
            {
                "chat_session_id": chat_session_id,
                "id": aid,
                "user_id": user_id,
            },
        )
    session.commit()


def list_pending_actions(
    session: Session,
    *,
    user_id: int,
    chat_session_id: int | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return currently pending actions owned by the authenticated student."""
    _ensure_actions_table(session)
    if chat_session_id is not None:
        rows = session.execute(
            text(
                f"""
                SELECT {_COLS}
                FROM pending_agent_actions
                WHERE user_id = :user_id
                  AND status = 'pending'
                  AND (chat_session_id = :chat_session_id OR chat_session_id IS NULL)
                ORDER BY id DESC
                LIMIT :limit
                """
            ),
            {
                "user_id": user_id,
                "chat_session_id": chat_session_id,
                "limit": limit,
            },
        ).fetchall()
    else:
        rows = session.execute(
            text(
                f"""
                SELECT {_COLS}
                FROM pending_agent_actions
                WHERE user_id = :user_id AND status = 'pending'
                ORDER BY id DESC
                LIMIT :limit
                """
            ),
            {"user_id": user_id, "limit": limit},
        ).fetchall()

    return [_row_to_dict(row) for row in rows]


def confirm_pending_action(
    session: Session,
    *,
    user_id: int,
    action_id: int,
    now: float | None = None,
) -> dict[str, Any]:
    """Verify ownership, execute the queued tool against the DB, and mark executed."""
    _ensure_actions_table(session)
    current_time = time.time() if now is None else now

    row = session.execute(
        text(
            f"""
            SELECT {_COLS}
            FROM pending_agent_actions
            WHERE id = :id AND user_id = :user_id
            """
        ),
        {"id": action_id, "user_id": user_id},
    ).fetchone()

    if row is None:
        raise PendingActionNotFoundError("Không tìm thấy hành động chờ xác nhận.")

    action = _row_to_dict(row)
    if action["status"] != "pending":
        raise PendingActionStateError(
            f"Hành động này đã ở trạng thái '{action['status']}' và không thể xác nhận lại."
        )

    tool_result = TUTOR_TOOL_REGISTRY.execute(
        name=action["tool_name"],
        arguments=action["arguments"],
        db=session,
        student_id=user_id,
    )

    session.execute(
        text(
            """
            UPDATE pending_agent_actions
            SET status = 'executed',
                result_json = :result_json,
                resolved_at = :resolved_at
            WHERE id = :id AND user_id = :user_id
            """
        ),
        {
            "result_json": json.dumps(tool_result, ensure_ascii=False),
            "resolved_at": current_time,
            "id": action_id,
            "user_id": user_id,
        },
    )
    session.commit()

    updated = session.execute(
        text(f"SELECT {_COLS} FROM pending_agent_actions WHERE id = :id"),
        {"id": action_id},
    ).fetchone()
    return _row_to_dict(updated)


def cancel_pending_action(
    session: Session,
    *,
    user_id: int,
    action_id: int,
    now: float | None = None,
) -> dict[str, Any]:
    """Cancel a queued write action without modifying any learning records."""
    _ensure_actions_table(session)
    current_time = time.time() if now is None else now

    row = session.execute(
        text(
            f"""
            SELECT {_COLS}
            FROM pending_agent_actions
            WHERE id = :id AND user_id = :user_id
            """
        ),
        {"id": action_id, "user_id": user_id},
    ).fetchone()

    if row is None:
        raise PendingActionNotFoundError("Không tìm thấy hành động chờ xác nhận.")

    action = _row_to_dict(row)
    if action["status"] != "pending":
        raise PendingActionStateError(
            f"Hành động này đã ở trạng thái '{action['status']}'."
        )

    session.execute(
        text(
            """
            UPDATE pending_agent_actions
            SET status = 'cancelled',
                resolved_at = :resolved_at
            WHERE id = :id AND user_id = :user_id
            """
        ),
        {
            "resolved_at": current_time,
            "id": action_id,
            "user_id": user_id,
        },
    )
    session.commit()

    updated = session.execute(
        text(f"SELECT {_COLS} FROM pending_agent_actions WHERE id = :id"),
        {"id": action_id},
    ).fetchone()
    return _row_to_dict(updated)
