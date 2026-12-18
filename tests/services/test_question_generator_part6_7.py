"""Unit tests for AI-powered TOEIC Part 6 and Part 7 passage + question generation."""

from __future__ import annotations

from unittest.mock import patch

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from backend.app.db.base import Base
import backend.app.db.models  # noqa: F401
from backend.app.db.models.core import Question, ReadingPassage, Skill
from backend.app.services.question_generator_service import (
    _validate_generated_passage_bundle,
    generate_missing_passage_questions,
)


def _create_db():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    s6 = Skill(code="READING_TEXT_COMPLETION", name="Text Completion", category="reading")
    s7 = Skill(code="READING_INFERENCE", name="Inference", category="reading")
    db.add_all([s6, s7])
    db.commit()
    return db


def test_validate_generated_passage_bundle_rejects_invalid_items() -> None:
    # Too short passage content
    assert _validate_generated_passage_bundle(
        {"title": "Short", "content": "Too short.", "questions": []},
        part=7,
    ) is None

    # Duplicate options in child question
    assert _validate_generated_passage_bundle(
        {
            "title": "Memo",
            "content": "This is a sufficiently long business memo for TOEIC Part 7 testing.",
            "questions": [
                {
                    "content": "Q1?",
                    "options": {"A": "same", "B": "Same", "C": "c", "D": "d"},
                    "correct_option_key": "A",
                },
                {
                    "content": "Q2?",
                    "options": {"A": "a", "B": "b", "C": "c", "D": "d"},
                    "correct_option_key": "B",
                },
            ],
        },
        part=7,
    ) is None


def test_generate_missing_part6_and_part7_passages_persists_approved_items() -> None:
    db = _create_db()
    try:
        mock_part6 = [
            {
                "title": "Memo: New Printer Policy",
                "passage_type": "text_completion",
                "content": (
                    "Dear Staff, starting Monday we will [1] _______ a new printing system "
                    "to reduce paper waste. Please [2] _______ your badge at the kiosk."
                ),
                "questions": [
                    {
                        "question_order": 1,
                        "content": "Choose the best answer for blank [1].",
                        "options": {"A": "implement", "B": "implements", "C": "implementing", "D": "implementation"},
                        "correct_option_key": "A",
                        "difficulty": 2,
                        "explanation": "Sau 'will' dùng động từ nguyên mẫu.",
                    },
                    {
                        "question_order": 2,
                        "content": "Choose the best answer for blank [2].",
                        "options": {"A": "scan", "B": "scanned", "C": "scanning", "D": "scanner"},
                        "correct_option_key": "A",
                        "difficulty": 2,
                        "explanation": "Câu mệnh lệnh sau 'Please' dùng động từ nguyên mẫu.",
                    },
                ],
            }
        ]

        with patch(
            "backend.app.services.question_generator_service._call_gemini_for_passages",
            return_value=mock_part6,
        ):
            created_p6 = generate_missing_passage_questions(
                db,
                part=6,
                needed_count=2,
                skill_code="READING_TEXT_COMPLETION",
            )
            db.commit()

        assert len(created_p6) == 2
        assert all(q.part == 6 for q in created_p6)
        assert all(q.review_status == "approved" for q in created_p6)
        assert all(q.passage_id is not None for q in created_p6)
        assert all(len(q.skill_links) == 1 for q in created_p6)

        passages_p6 = db.scalars(select(ReadingPassage).where(ReadingPassage.part == 6)).all()
        assert len(passages_p6) == 1
        assert passages_p6[0].passage_type == "text_completion"

        mock_part7 = [
            {
                "title": "Email: Quarterly Review Meeting",
                "passage_type": "single",
                "content": (
                    "From: HR Director. The quarterly review meeting has been moved to "
                    "Conference Room B on Thursday at 2:00 PM due to renovations."
                ),
                "questions": [
                    {
                        "question_order": 1,
                        "content": "Why was the meeting moved?",
                        "options": {"A": "Renovations", "B": "Weather", "C": "Holiday", "D": "Staff illness"},
                        "correct_option_key": "A",
                        "difficulty": 2,
                        "explanation": "Đoạn văn nêu rõ 'due to renovations'.",
                    },
                    {
                        "question_order": 2,
                        "content": "Where will the meeting take place?",
                        "options": {"A": "Room A", "B": "Conference Room B", "C": "Lobby", "D": "Cafeteria"},
                        "correct_option_key": "B",
                        "difficulty": 1,
                        "explanation": "Đoạn văn ghi rõ 'Conference Room B'.",
                    },
                ],
            }
        ]

        with patch(
            "backend.app.services.question_generator_service._call_gemini_for_passages",
            return_value=mock_part7,
        ):
            created_p7 = generate_missing_passage_questions(
                db,
                part=7,
                needed_count=2,
                skill_code="READING_INFERENCE",
            )
            db.commit()

            # Calling again with identical mock must deduplicate cleanly
            dup_p7 = generate_missing_passage_questions(
                db,
                part=7,
                needed_count=2,
                skill_code="READING_INFERENCE",
            )

        assert len(created_p7) == 2
        assert len(dup_p7) == 0
        all_p7 = db.scalars(select(Question).where(Question.part == 7)).all()
        assert len(all_p7) == 2
        assert all(q.passage is not None and q.passage.passage_type == "single" for q in all_p7)
    finally:
        db.close()
