"""Tests for Part 6-7 passage-grouped quizzes and Full Reading Test generation."""

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.app.db.base import Base
import backend.app.db.models  # noqa: F401
from backend.app.db.models.core import (
    Question,
    QuestionOption,
    ReadingPassage,
    User,
)
from backend.app.services.quiz_session_service import (
    InsufficientQuizQuestionsError,
    create_full_reading_test_for_user,
    create_quiz_session_for_user,
)


def _create_session_with_bank():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()

    user = User(
        email="reader@example.com",
        password_hash="hashed",
        role="student",
        is_active=True,
    )
    db.add(user)
    db.flush()

    def _add_question(part: int, idx: int, passage=None, order=None):
        q = Question(
            part=part,
            passage=passage,
            question_order=order,
            content=f"Part {part} question {idx}",
            correct_option_key="A",
            review_status="approved",
            source_type="original",
            usage_permission_status="granted",
            visibility="public",
            content_hash=f"{part:02d}{idx:062d}",
            options=[
                QuestionOption(option_key=k, content=f"Option {k}")
                for k in ("A", "B", "C", "D")
            ],
        )
        db.add(q)

    # 30 Part 5 questions
    for i in range(1, 31):
        _add_question(5, i)

    # 4 Part 6 passages x 4 questions = 16
    q_idx = 1
    for p_idx in range(1, 5):
        passage = ReadingPassage(
            part=6,
            title=f"Part 6 Passage {p_idx}",
            passage_type="text_completion",
            content=f"Part 6 text {p_idx}",
            source_type="original",
            usage_permission_status="granted",
            visibility="public",
            content_hash=f"60{p_idx:062d}",
        )
        db.add(passage)
        for order in range(1, 5):
            _add_question(6, q_idx, passage=passage, order=order)
            q_idx += 1

    # 18 Part 7 passages x 3 questions = 54
    q_idx = 1
    for p_idx in range(1, 19):
        passage = ReadingPassage(
            part=7,
            title=f"Part 7 Passage {p_idx}",
            passage_type="single",
            content=f"Part 7 text {p_idx}",
            source_type="original",
            usage_permission_status="granted",
            visibility="public",
            content_hash=f"70{p_idx:062d}",
        )
        db.add(passage)
        for order in range(1, 4):
            _add_question(7, q_idx, passage=passage, order=order)
            q_idx += 1

    db.commit()
    return db, user.id


def test_create_part6_quiz_includes_passages():
    db, user_id = _create_session_with_bank()
    session = create_quiz_session_for_user(
        db,
        user_id=user_id,
        question_count=4,
        part=6,
    )
    assert session.question_count == 4
    assert all(item.part == 6 for item in session.items)
    assert all(item.passage is not None for item in session.items)
    # All 4 questions come from the same passage in order
    passage_ids = {item.passage.id for item in session.items}
    assert len(passage_ids) == 1
    db.close()


def test_create_full_reading_test_100_questions():
    db, user_id = _create_session_with_bank()
    session = create_full_reading_test_for_user(db, user_id=user_id)
    assert session.question_count == 100
    parts = [item.part for item in session.items]
    assert parts[:30] == [5] * 30
    assert parts[30:46] == [6] * 16
    assert parts[46:] == [7] * 54
    assert all(item.passage is None for item in session.items[:30])
    assert all(item.passage is not None for item in session.items[30:])
    db.close()


def test_full_reading_test_raises_when_insufficient():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    user = User(
        email="empty@example.com",
        password_hash="hashed",
        role="student",
        is_active=True,
    )
    db.add(user)
    db.commit()

    with pytest.raises(InsufficientQuizQuestionsError):
        create_full_reading_test_for_user(db, user_id=user.id)
    db.close()
