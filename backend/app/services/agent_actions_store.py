"""Persistent, concurrency-safe Human-in-the-loop (HITL) action store for AI Tutor."""

from __future__ import annotations

import json
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.services.tutor_tools import (
    TUTOR_TOOL_REGISTRY,
    ToolError,
    ToolInputError,
)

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

DEFAULT_ACTION_TTL_SECONDS = 15 * 60  # 15 minutes


class PendingActionNotFoundError(Exception):
    """Raised when a pending action does not exist or is not owned by the user."""


class PendingActionStateError(Exception):
    """Raised when a pending action is expired, already claimed, or already resolved."""


class PendingActionExecutionError(Exception):
    """Raised when executing a confirmed action fails after claiming it."""

    def __init__(self, message: str, *, is_input_error: bool = False) -> None:
        super().__init__(message)
        self.is_input_error = is_input_error


_REQUIRED_ACTION_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "user_id",
        "chat_session_id",
        "tool_name",
        "arguments_json",
        "summary",
        "status",
        "result_json",
        "error_message",
        "triggered_after_rag",
        "created_at",
        "expires_at",
        "resolved_at",
    }
)


def _ensure_actions_table(session: Session) -> None:
    # Fast read-only check avoids unnecessary DDL/write-lock contention on concurrent calls.
    cols_rows = session.execute(text("PRAGMA table_info(pending_agent_actions)")).fetchall()
    existing_cols = {str(row[1]) for row in cols_rows}
    if _REQUIRED_ACTION_COLUMNS.issubset(existing_cols):
        return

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
                error_message TEXT,
                triggered_after_rag INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                resolved_at REAL
            )
            """
        )
    )
    cols_rows = session.execute(text("PRAGMA table_info(pending_agent_actions)")).fetchall()
    existing_cols = {str(row[1]) for row in cols_rows}

    if "error_message" not in existing_cols:
        session.execute(
            text("ALTER TABLE pending_agent_actions ADD COLUMN error_message TEXT")
        )
    if "triggered_after_rag" not in existing_cols:
        session.execute(
            text(
                "ALTER TABLE pending_agent_actions "
                "ADD COLUMN triggered_after_rag INTEGER NOT NULL DEFAULT 0"
            )
        )
    if "expires_at" not in existing_cols:
        session.execute(
            text(
                "ALTER TABLE pending_agent_actions "
                "ADD COLUMN expires_at REAL NOT NULL DEFAULT 0"
            )
        )
        session.execute(
            text(
                """
                UPDATE pending_agent_actions
                SET expires_at = created_at + :ttl
                WHERE expires_at <= 0
                """
            ),
            {"ttl": DEFAULT_ACTION_TTL_SECONDS},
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
        return f"Cập nhật điểm TOEIC Reading mục tiêu trong hồ sơ học tập thành {score}/495."

    if tool_name == "adapt_active_study_plan":
        return (
            "Tự động điều chỉnh lại các nhiệm vụ luyện tập sắp tới trong lộ trình học "
            "đang hoạt động theo các kỹ năng yếu nhất."
        )

    return f"Thực thi công cụ {tool_name}."


def _row_to_dict(row: Any) -> dict[str, Any]:
    args: dict[str, Any] = {}
    try:
        parsed_args = json.loads(row[4]) if row[4] else {}
        if isinstance(parsed_args, dict):
            args = parsed_args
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
        "error_message": str(row[8]) if row[8] is not None else None,
        "triggered_after_rag": bool(row[9]),
        "created_at": float(row[10]),
        "expires_at": float(row[11]) if row[11] is not None else None,
        "resolved_at": float(row[12]) if row[12] is not None else None,
    }


_COLS = """
    id, user_id, chat_session_id, tool_name, arguments_json,
    summary, status, result_json, error_message, triggered_after_rag,
    created_at, expires_at, resolved_at
"""


def _expire_stale_pending_actions(
    session: Session,
    *,
    user_id: int,
    now: float,
) -> None:
    session.execute(
        text(
            """
            UPDATE pending_agent_actions
            SET status = 'expired',
                resolved_at = :now
            WHERE user_id = :user_id
              AND status = 'pending'
              AND expires_at <= :now
            """
        ),
        {"now": now, "user_id": user_id},
    )


def create_pending_action(
    session: Session,
    *,
    user_id: int,
    tool_name: str,
    arguments: dict[str, Any],
    chat_session_id: int | None = None,
    triggered_after_rag: bool = False,
    ttl_seconds: int = DEFAULT_ACTION_TTL_SECONDS,
    now: float | None = None,
) -> dict[str, Any]:
    """Queue a validated write tool call awaiting explicit student confirmation."""
    _ensure_actions_table(session)
    current_time = time.time() if now is None else now
    expires_at = current_time + max(1, ttl_seconds)
    summary = format_action_summary(tool_name, arguments)

    res = session.execute(
        text(
            """
            INSERT INTO pending_agent_actions (
                user_id, chat_session_id, tool_name, arguments_json,
                summary, status, result_json, error_message,
                triggered_after_rag, created_at, expires_at, resolved_at
            )
            VALUES (
                :user_id, :chat_session_id, :tool_name, :arguments_json,
                :summary, 'pending', NULL, NULL,
                :triggered_after_rag, :created_at, :expires_at, NULL
            )
            """
        ),
        {
            "user_id": user_id,
            "chat_session_id": chat_session_id,
            "tool_name": tool_name,
            "arguments_json": json.dumps(arguments, ensure_ascii=False),
            "summary": summary,
            "triggered_after_rag": 1 if triggered_after_rag else 0,
            "created_at": current_time,
            "expires_at": expires_at,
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
    action_ids: list[int] | None,
    chat_session_id: int,
) -> None:
    """Link queued pending actions to the persisted chat session."""
    _ensure_actions_table(session)
    if action_ids is None:
        session.execute(
            text(
                """
                UPDATE pending_agent_actions
                SET chat_session_id = :chat_session_id
                WHERE user_id = :user_id
                  AND status = 'pending'
                  AND chat_session_id IS NULL
                """
            ),
            {"chat_session_id": chat_session_id, "user_id": user_id},
        )
        session.commit()
        return

    if not action_ids:
        return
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
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Return active non-expired pending actions owned by the authenticated student."""
    _ensure_actions_table(session)
    current_time = time.time() if now is None else now
    _expire_stale_pending_actions(session, user_id=user_id, now=current_time)
    session.commit()

    if chat_session_id is not None:
        rows = session.execute(
            text(
                f"""
                SELECT {_COLS}
                FROM pending_agent_actions
                WHERE user_id = :user_id
                  AND status = 'pending'
                  AND expires_at > :now
                  AND (chat_session_id = :chat_session_id OR chat_session_id IS NULL)
                ORDER BY id DESC
                LIMIT :limit
                """
            ),
            {
                "user_id": user_id,
                "now": current_time,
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
                WHERE user_id = :user_id
                  AND status = 'pending'
                  AND expires_at > :now
                ORDER BY id DESC
                LIMIT :limit
                """
            ),
            {"user_id": user_id, "now": current_time, "limit": limit},
        ).fetchall()

    return [_row_to_dict(row) for row in rows]


def confirm_pending_action(
    session: Session,
    *,
    user_id: int,
    action_id: int,
    now: float | None = None,
) -> dict[str, Any]:
    """Atomically claim a pending action, execute its tool once, and record outcome.

    Concurrency safety:
    - Uses `UPDATE ... SET status = 'executing' WHERE id = :id AND user_id = :user_id
      AND status = 'pending' AND expires_at > :now` and checks `rowcount == 1`.
    - Duplicate/concurrent confirmation calls cannot execute the tool twice.
    - ToolError or unexpected runtime failures transition the action to `failed`
      with `error_message` instead of leaving it stuck in `pending`.
    """
    _ensure_actions_table(session)
    current_time = time.time() if now is None else now

    # 1. Atomically claim if pending and not expired.
    claim = session.execute(
        text(
            """
            UPDATE pending_agent_actions
            SET status = 'executing'
            WHERE id = :id
              AND user_id = :user_id
              AND status = 'pending'
              AND expires_at > :now
            """
        ),
        {"id": action_id, "user_id": user_id, "now": current_time},
    )
    session.commit()

    if claim.rowcount != 1:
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
        if action["status"] == "pending" and (action["expires_at"] or 0.0) <= current_time:
            session.execute(
                text(
                    """
                    UPDATE pending_agent_actions
                    SET status = 'expired', resolved_at = :now
                    WHERE id = :id AND user_id = :user_id AND status = 'pending'
                    """
                ),
                {"now": current_time, "id": action_id, "user_id": user_id},
            )
            session.commit()
            raise PendingActionStateError(
                "Đề xuất hành động đã hết hạn hiệu lực (15 phút). Vui lòng yêu cầu AI tạo lại."
            )

        raise PendingActionStateError(
            f"Hành động này đã ở trạng thái '{action['status']}' và không thể xác nhận lại."
        )

    # 2. Load claimed payload and execute tool safely.
    claimed_row = session.execute(
        text(f"SELECT {_COLS} FROM pending_agent_actions WHERE id = :id"),
        {"id": action_id},
    ).fetchone()
    action = _row_to_dict(claimed_row)

    try:
        tool_result = TUTOR_TOOL_REGISTRY.execute(
            name=action["tool_name"],
            arguments=action["arguments"],
            db=session,
            student_id=user_id,
        )
    except ToolInputError as exc:
        session.rollback()
        err_msg = str(exc)[:500]
        session.execute(
            text(
                """
                UPDATE pending_agent_actions
                SET status = 'failed',
                    error_message = :error_message,
                    resolved_at = :resolved_at
                WHERE id = :id AND user_id = :user_id
                """
            ),
            {
                "error_message": err_msg,
                "resolved_at": current_time,
                "id": action_id,
                "user_id": user_id,
            },
        )
        session.commit()
        raise PendingActionExecutionError(
            f"Tham số hành động không hợp lệ: {err_msg}",
            is_input_error=True,
        ) from None
    except (ToolError, Exception) as exc:
        session.rollback()
        err_msg = str(exc)[:500] or "Tool execution failed."
        session.execute(
            text(
                """
                UPDATE pending_agent_actions
                SET status = 'failed',
                    error_message = :error_message,
                    resolved_at = :resolved_at
                WHERE id = :id AND user_id = :user_id
                """
            ),
            {
                "error_message": err_msg,
                "resolved_at": current_time,
                "id": action_id,
                "user_id": user_id,
            },
        )
        session.commit()
        raise PendingActionExecutionError(
            "Không thể thực thi hành động đã xác nhận. Hành động đã được đánh dấu lỗi."
        ) from None

    session.execute(
        text(
            """
            UPDATE pending_agent_actions
            SET status = 'executed',
                result_json = :result_json,
                error_message = NULL,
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
    """Atomically cancel a queued pending action without modifying learning records."""
    _ensure_actions_table(session)
    current_time = time.time() if now is None else now

    res = session.execute(
        text(
            """
            UPDATE pending_agent_actions
            SET status = 'cancelled',
                resolved_at = :resolved_at
            WHERE id = :id
              AND user_id = :user_id
              AND status = 'pending'
            """
        ),
        {"resolved_at": current_time, "id": action_id, "user_id": user_id},
    )
    session.commit()

    if res.rowcount != 1:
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
        raise PendingActionStateError(
            f"Hành động này đã ở trạng thái '{action['status']}'."
        )

    updated = session.execute(
        text(f"SELECT {_COLS} FROM pending_agent_actions WHERE id = :id"),
        {"id": action_id},
    ).fetchone()
    return _row_to_dict(updated)
