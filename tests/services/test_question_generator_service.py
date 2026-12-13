"""Tests for AI Part 5 question generation and unseen-first quiz prioritization."""

from datetime import datetime, timezone
from unittest.mock import patch

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from backend.app.db.base import Base
import backend.app.db.models  # noqa: F401
from backend.app.db.models.core import (
    Question,
    QuestionOption,
    QuestionSkill,
    Skill,
    User,
)
from backend.app.db.models.quiz import Attempt, QuizItem, QuizSession
from backend.app.services.question_generator_service import (
    generate_missing_part5_questions,
)
from backend.app.services.quiz_session_service import (
    create_quiz_session_for_user,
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

    user = User(
        email="learner@example.com",
        password_hash="hashed",
        role="student",
        is_active=True,
    )
    skill = Skill(
        code="GRAMMAR_PREPOSITIONS",
        name="Prepositions",
        category="grammar",
    )
    db.add_all([user, skill])
    db.commit()
    return db, user.id, skill.id


def test_generate_missing_part5_questions_persists_valid_items():
    db, _user_id, _skill_id = _create_db()

    mock_generated = [
        {
            "content": "The report must be submitted _______ Friday afternoon.",
            "options": {
                "A": "by",
                "B": "at",
                "C": "on",
                "D": "into",
            },
            "correct_option_key": "A",
            "difficulty": 2,
            "explanation": "Dùng 'by' để chỉ hạn chót.",
        },
        {
            "content": "All visitors must check in _______ the reception desk.",
            "options": {
                "A": "at",
                "B": "between",
                "C": "among",
                "D": "during",
            },
            "correct_option_key": "A",
            "difficulty": 2,
            "explanation": "Dùng 'at' cho một địa điểm cụ thể.",
        },
    ]

    with patch(
        "backend.app.services.question_generator_service._call_gemini_for_part5",
        return_value=mock_generated,
    ):
        created = generate_missing_part5_questions(
            db,
            needed_count=2,
            skill_code="GRAMMAR_PREPOSITIONS",
        )
        db.commit()

    assert len(created) == 2
    saved = db.scalars(select(Question)).all()
    assert len(saved) == 2
    assert all(q.source_type == "ai_generated" for q in saved)
    assert all(q.review_status == "pending_review" for q in saved)
    assert all(q.visibility == "public" for q in saved)
    assert all(q.owner_user_id is None for q in saved)
    assert all(len(q.options) == 4 for q in saved)
    assert all(len(q.skill_links) == 1 for q in saved)
    db.close()


def test_quiz_session_prioritizes_unseen_questions():
    db, user_id, _skill_id = _create_db()

    questions = []
    for i in range(1, 5):
        q = Question(
            part=5,
            content=f"Sample question {i} _______.",
            correct_option_key="A",
            review_status="approved",
            source_type="original",
            usage_permission_status="granted",
            visibility="public",
            content_hash=f"{i:064d}",
            options=[
                QuestionOption(option_key=k, content=f"Opt {k}")
                for k in ("A", "B", "C", "D")
            ],
        )
        db.add(q)
        questions.append(q)
    db.flush()

    # Mark questions 1 and 2 as already attempted by this user.
    past_session = QuizSession(
        user_id=user_id,
        status="submitted",
    )
    db.add(past_session)
    db.flush()

    for pos, q in enumerate(questions[:2], start=1):
        qi = QuizItem(
            quiz_session_id=past_session.id,
            question_id=q.id,
            position=pos,
            question_snapshot={"content": q.content, "options": []},
            answer_key_snapshot="A",
        )
        db.add(qi)
        db.flush()
        db.add(
            Attempt(
                user_id=user_id,
                quiz_item_id=qi.id,
                attempt_number=1,
                selected_option_key="A",
                is_correct=True,
                submitted_at=datetime.now(timezone.utc),
            )
        )

    db.commit()

    # Request 2 questions -> must pick the 2 unseen questions (3 and 4).
    new_session = create_quiz_session_for_user(
        db,
        user_id=user_id,
        question_count=2,
        part=5,
    )
    picked_ids = {item.question_id for item in new_session.items}
    assert picked_ids == {questions[2].id, questions[3].id}
    db.close()
