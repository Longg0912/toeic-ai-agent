"""Unit tests for auto-resuming an in-progress TOEIC quiz session after F5 reload."""

from __future__ import annotations

import frontend.quiz_ui as quiz_ui


def test_normalize_detail_to_active_quiz_maps_quiz_item_id() -> None:
    detail = {
        "id": 42,
        "study_plan_task_id": None,
        "status": "in_progress",
        "started_at": "2026-12-14T04:00:00Z",
        "question_count": 1,
        "items": [
            {
                "quiz_item_id": 501,
                "question_id": 88,
                "position": 1,
                "part": 7,
                "content": "What are the speakers planning?",
                "difficulty": 2,
                "options": [
                    {"option_key": "A", "content": "A training session"},
                    {"option_key": "B", "content": "A surprise celebration"},
                    {"option_key": "C", "content": "A job interview"},
                    {"option_key": "D", "content": "A budget meeting"},
                ],
                "skill_codes": ["READING_INFERENCE"],
                "passage": {
                    "id": 9,
                    "part": 7,
                    "title": "Office Chat",
                    "passage_type": "single",
                    "content": "Let's plan a surprise party.",
                },
                "selected_option_key": None,
                "correct_option_key": None,
                "is_correct": None,
                "explanation": None,
            }
        ],
    }

    active = quiz_ui._normalize_detail_to_active_quiz(detail)
    assert active["id"] == 42
    assert active["status"] == "in_progress"
    assert len(active["items"]) == 1
    assert active["items"][0]["id"] == 501
    assert active["items"][0]["question_id"] == 88
    assert active["items"][0]["part"] == 7
    assert "correct_option_key" not in active["items"][0]


def test_try_restore_in_progress_quiz_restores_once(monkeypatch) -> None:
    fake_state: dict = {}

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def list_sessions(self, limit=5, offset=0):
            return {
                "items": [
                    {"id": 100, "status": "submitted"},
                    {"id": 101, "status": "in_progress"},
                ],
                "total": 2,
            }

        def get_session(self, session_id: int):
            assert session_id == 101
            return {
                "id": 101,
                "status": "in_progress",
                "started_at": "2026-12-14T04:00:00Z",
                "question_count": 1,
                "items": [
                    {
                        "quiz_item_id": 901,
                        "question_id": 15,
                        "position": 1,
                        "part": 5,
                        "content": "Choose _______ option.",
                        "options": [],
                        "skill_codes": [],
                    }
                ],
            }

    monkeypatch.setattr(quiz_ui.st, "session_state", fake_state)
    monkeypatch.setattr(quiz_ui, "_get_client", lambda url, tok: FakeClient())

    restored = quiz_ui._try_restore_in_progress_quiz("http://testserver", "tok")
    assert restored is not None
    assert restored["id"] == 101
    assert restored["items"][0]["id"] == 901
    assert fake_state[quiz_ui.ACTIVE_QUIZ_KEY]["id"] == 101
    assert fake_state[quiz_ui.RESUMED_NOTICE_KEY] == 101
    assert fake_state[quiz_ui.RESUME_CHECKED_KEY] is True

    # Second call in the same session does not re-fetch
    assert quiz_ui._try_restore_in_progress_quiz("http://testserver", "tok") is None
