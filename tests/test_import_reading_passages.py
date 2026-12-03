"""Tests for TOEIC Reading Part 6-7 passage and question importer."""

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from backend.app.db.base import Base
import backend.app.db.models  # noqa: F401
from backend.app.db.models.core import (
    Question,
    ReadingPassage,
    Skill,
    User,
)
from scripts.data_pipeline.import_reading_passages import (
    extract_passages_from_guides,
    import_passages_into_session,
    parse_reading_guides_js,
)


SAMPLE_JS = """
window.TOEIC_READING_EXERCISE_GUIDES = {
  "6": {
    "part": "6",
    "sourceName": "ESL Lounge Student",
    "exercises": [
      {
        "exercise": 1,
        "sourceUrl": "https://example.com/p6-1",
        "documents": [
          {
            "document": 1,
            "title": "Office Notice",
            "text": "The company approved a _____ [1] yesterday.",
            "questions": [
              {
                "number": 1,
                "prompt": "Choose the best answer for blank (1).",
                "choices": ["proposed", "propose", "proposing", "proposal"],
                "correctOption": "D",
                "testPoint": "word form",
                "explanation": "Need a singular noun after 'a'."
              }
            ]
          }
        ]
      }
    ]
  },
  "7": {
    "part": "7",
    "sourceName": "ESL Lounge Student",
    "exercises": [
      {
        "exercise": 1,
        "sourceUrl": "https://example.com/p7-1",
        "documents": [
          {
            "document": 1,
            "title": "Team Memo",
            "sourceType": "single",
            "text": "All staff must attend the safety briefing on Friday.",
            "questions": [
              {
                "number": 1,
                "prompt": "What is the main purpose of the memo?",
                "choices": [
                  "To announce a briefing",
                  "To hire new staff",
                  "To cancel a trip",
                  "To request feedback"
                ],
                "correctOption": "A",
                "testPoint": "main purpose",
                "explanation": "The memo announces a Friday safety briefing."
              }
            ]
          }
        ]
      }
    ]
  }
};
"""


def _create_test_session():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()

    user = User(
        email="owner@example.com",
        password_hash="hashed",
        role="student",
        is_active=True,
    )
    session.add(user)
    session.add_all(
        [
            Skill(
                code="READING_TEXT_COMPLETION",
                name="Part 6",
                category="reading",
            ),
            Skill(
                code="READING_MAIN_IDEA",
                name="Main Idea",
                category="reading",
            ),
        ]
    )
    session.commit()
    return session, user.id


def test_parse_and_import_reading_passages_idempotent():
    session, user_id = _create_test_session()

    guides = parse_reading_guides_js(SAMPLE_JS)
    passages_data = extract_passages_from_guides(guides, parts=(6, 7))
    assert len(passages_data) == 2

    # Dry run does not write to DB
    dry_report = import_passages_into_session(
        session,
        passages_data,
        owner_user_id=user_id,
        apply=False,
    )
    assert dry_report["would_insert_passages"] == 2
    assert dry_report["inserted_passages"] == 0
    assert session.scalars(select(ReadingPassage)).all() == []

    # Apply inserts passages, questions, options, and skill links
    apply_report = import_passages_into_session(
        session,
        passages_data,
        owner_user_id=user_id,
        apply=True,
    )
    session.commit()
    assert apply_report["inserted_passages"] == 2
    assert apply_report["inserted_questions"] == 2

    passages = session.scalars(select(ReadingPassage)).all()
    questions = session.scalars(select(Question)).all()
    assert len(passages) == 2
    assert len(questions) == 2
    assert all(q.passage_id is not None for q in questions)

    # Re-running apply is idempotent
    rerun_report = import_passages_into_session(
        session,
        passages_data,
        owner_user_id=user_id,
        apply=True,
    )
    assert rerun_report["inserted_passages"] == 0
    assert rerun_report["skipped_passages"] == 2

    session.close()
