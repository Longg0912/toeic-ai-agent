"""Tests for ReadingPassage ORM model and Part 6-7 question grouping."""

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.app.db.base import Base
import backend.app.db.models  # noqa: F401
from backend.app.db.models.core import (
    Question,
    QuestionOption,
    ReadingPassage,
)


def _create_test_session():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_reading_passage_links_part6_and_part7_questions():
    session = _create_test_session()

    passage = ReadingPassage(
        part=7,
        title="Office Relocation Notice",
        passage_type="double",
        content="Memo 1: We are moving.\n\nEmail 2: Please pack your desks.",
        documents_json=[
            {
                "title": "Memo",
                "document_type": "memo",
                "content": "We are moving.",
            },
            {
                "title": "Email",
                "document_type": "email",
                "content": "Please pack your desks.",
            },
        ],
        source_type="original",
        usage_permission_status="granted",
        visibility="public",
        content_hash="a" * 64,
    )

    q1 = Question(
        part=7,
        passage=passage,
        question_order=1,
        content="What is the purpose of the memo?",
        correct_option_key="A",
        review_status="approved",
        source_type="original",
        usage_permission_status="granted",
        visibility="public",
        content_hash="b" * 64,
        options=[
            QuestionOption(option_key="A", content="To announce a move"),
            QuestionOption(option_key="B", content="To hire staff"),
            QuestionOption(option_key="C", content="To cancel a meeting"),
            QuestionOption(option_key="D", content="To launch a product"),
        ],
    )

    q2 = Question(
        part=7,
        passage=passage,
        question_order=2,
        content="What are employees asked to do?",
        correct_option_key="B",
        review_status="approved",
        source_type="original",
        usage_permission_status="granted",
        visibility="public",
        content_hash="c" * 64,
        options=[
            QuestionOption(option_key="A", content="Submit invoices"),
            QuestionOption(option_key="B", content="Pack their desks"),
            QuestionOption(option_key="C", content="Call clients"),
            QuestionOption(option_key="D", content="Update software"),
        ],
    )

    session.add(passage)
    session.add_all([q1, q2])
    session.commit()

    loaded = session.get(ReadingPassage, passage.id)
    assert loaded is not None
    assert loaded.part == 7
    assert loaded.passage_type == "double"
    assert len(loaded.documents_json) == 2
    assert [q.question_order for q in loaded.questions] == [1, 2]
    assert loaded.questions[0].passage_id == loaded.id

    session.close()
