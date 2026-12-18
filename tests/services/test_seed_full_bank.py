"""Tests for exporting and idempotently seeding the full TOEIC Part 5-7 question bank."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from backend.app.db.base import Base
import backend.app.db.models  # noqa: F401
from backend.app.db.models.core import (
    Question,
    QuestionOption,
    QuestionSkill,
    ReadingPassage,
    Skill,
    User,
)
from scripts.export_question_bank import export_question_bank
from scripts.seed_full_bank import seed_full_bank


def _make_file_db(db_path: Path):
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")

    @event.listens_for(engine, "connect")
    def _pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def test_export_and_seed_full_bank_roundtrip_and_idempotent(tmp_path: Path) -> None:
    source_db_path = tmp_path / "source.sqlite3"
    target_db_path = tmp_path / "target.sqlite3"
    seed_json_path = tmp_path / "toeic_question_bank.json"

    src_engine, SrcSession = _make_file_db(source_db_path)
    tgt_engine, TgtSession = _make_file_db(target_db_path)

    try:
        with SrcSession() as db:
            user = User(
                email="private_owner@example.com",
                password_hash="hashed",
                role="student",
                is_active=True,
            )
            s_prep = Skill(code="GRAMMAR_PREPOSITIONS", name="Prepositions", category="grammar")
            s_infer = Skill(code="READING_INFERENCE", name="Inference", category="reading")
            db.add_all([user, s_prep, s_infer])
            db.flush()

            # 1. Public approved Part 5 question (MUST be exported)
            q5 = Question(
                part=5,
                content="Submit the report _______ Friday.",
                correct_option_key="A",
                difficulty=2,
                review_status="approved",
                source_type="original",
                usage_permission_status="granted",
                visibility="public",
                content_hash="1" * 64,
                options=[
                    QuestionOption(option_key="A", content="by"),
                    QuestionOption(option_key="B", content="at"),
                    QuestionOption(option_key="C", content="on"),
                    QuestionOption(option_key="D", content="into"),
                ],
            )
            db.add(q5)
            db.flush()
            db.add(QuestionSkill(question_id=q5.id, skill_id=s_prep.id))

            # 2. Public approved Part 7 passage + question (MUST be exported)
            passage = ReadingPassage(
                part=7,
                title="Office Notice",
                passage_type="single",
                content="The office will close early on Friday for maintenance.",
                source_type="original",
                usage_permission_status="granted",
                visibility="public",
                content_hash="2" * 64,
            )
            db.add(passage)
            db.flush()

            q7 = Question(
                part=7,
                passage_id=passage.id,
                question_order=1,
                content="Why will the office close early?",
                correct_option_key="B",
                difficulty=2,
                review_status="approved",
                source_type="original",
                usage_permission_status="granted",
                visibility="public",
                content_hash="3" * 64,
                options=[
                    QuestionOption(option_key="A", content="A holiday"),
                    QuestionOption(option_key="B", content="Maintenance"),
                    QuestionOption(option_key="C", content="A party"),
                    QuestionOption(option_key="D", content="Training"),
                ],
            )
            db.add(q7)
            db.flush()
            db.add(QuestionSkill(question_id=q7.id, skill_id=s_infer.id))

            # 3. Private / pending_review question (MUST NOT be exported)
            q_private = Question(
                owner_user_id=user.id,
                part=5,
                content="Private draft _______.",
                correct_option_key="A",
                review_status="pending_review",
                source_type="ai_generated",
                usage_permission_status="granted",
                visibility="private",
                content_hash="4" * 64,
                options=[
                    QuestionOption(option_key=k, content=f"Opt {k}")
                    for k in ("A", "B", "C", "D")
                ],
            )
            db.add(q_private)
            db.commit()

        # Export to JSON
        export_stats = export_question_bank(
            db_path=source_db_path,
            output_path=seed_json_path,
        )
        assert export_stats["skills"] == 2
        assert export_stats["reading_passages"] == 1
        assert export_stats["questions"] == 2
        assert export_stats["part_counts"] == {5: 1, 6: 0, 7: 1}

        # Seed into fresh target DB
        with TgtSession() as db:
            first_run = seed_full_bank(db, seed_path=seed_json_path)
            assert first_run["skills_inserted"] == 2
            assert first_run["passages_inserted"] == 1
            assert first_run["questions_inserted"] == 2
            assert first_run["questions_skipped"] == 0

            saved_questions = db.scalars(select(Question).order_by(Question.part.asc())).all()
            assert len(saved_questions) == 2
            assert saved_questions[0].part == 5
            assert len(saved_questions[0].options) == 4
            assert len(saved_questions[0].skill_links) == 1
            assert saved_questions[1].part == 7
            assert saved_questions[1].passage is not None
            assert saved_questions[1].passage.title == "Office Notice"

            # Re-running seed must be 100% idempotent
            second_run = seed_full_bank(db, seed_path=seed_json_path)
            assert second_run["skills_inserted"] == 0
            assert second_run["passages_inserted"] == 0
            assert second_run["passages_skipped"] == 1
            assert second_run["questions_inserted"] == 0
            assert second_run["questions_skipped"] == 2
    finally:
        src_engine.dispose()
        tgt_engine.dispose()
