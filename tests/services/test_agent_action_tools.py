"""Unit tests for AI Tutor Action (Write) Tools: add_vocab_card, update_target_score, adapt_active_study_plan."""

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.db.base import Base
from backend.app.db.models import (
    Attempt,
    Question,
    QuestionOption,
    QuestionSkill,
    QuizItem,
    QuizSession,
    Skill,
    StudentProfile,
    StudyPlan,
    StudyPlanTask,
    User,
)
from backend.app.services.tutor_tools import (
    TUTOR_TOOL_REGISTRY,
    ToolInputError,
)
from backend.app.services.vocab_service import list_vocab_cards


def _make_db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    return SessionLocal()


def _create_user(db, email: str) -> User:
    user = User(
        email=email,
        password_hash="hashed_pw",
        role="student",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_add_vocab_card_tool_saves_handles_duplicate_and_isolates_users() -> None:
    db = _make_db_session()
    try:
        user_a = _create_user(db, "action_a@example.com")
        user_b = _create_user(db, "action_b@example.com")

        result = TUTOR_TOOL_REGISTRY.execute(
            name="add_vocab_card",
            arguments={
                "word": "reimbursement",
                "meaning": "sự hoàn tiền, bồi hoàn công tác phí",
                "part_of_speech": "noun",
                "phonetic": "/ˌriː.ɪmˈbɜːrs.mənt/",
                "example": "Employees must submit receipts for reimbursement.",
            },
            db=db,
            student_id=user_a.id,
        )

        assert result["saved"] is True
        assert result["already_exists"] is False
        assert result["word"] == "reimbursement"
        assert result["card_id"] > 0

        # Duplicate for same user handled gracefully without throwing
        dup = TUTOR_TOOL_REGISTRY.execute(
            name="add_vocab_card",
            arguments={
                "word": "Reimbursement",
                "meaning": "hoàn tiền",
            },
            db=db,
            student_id=user_a.id,
        )
        assert dup["saved"] is False
        assert dup["already_exists"] is True

        # Strict user isolation: user B has 0 cards
        assert list_vocab_cards(db, user_id=user_a.id)["total"] == 1
        assert list_vocab_cards(db, user_id=user_b.id)["total"] == 0

        # Invalid arguments rejected
        with pytest.raises(ToolInputError):
            TUTOR_TOOL_REGISTRY.execute(
                name="add_vocab_card",
                arguments={"word": "   ", "meaning": "test"},
                db=db,
                student_id=user_a.id,
            )
    finally:
        db.close()


def test_update_target_score_tool_creates_updates_and_validates() -> None:
    db = _make_db_session()
    try:
        user = _create_user(db, "score@example.com")

        # Creates profile if missing
        first = TUTOR_TOOL_REGISTRY.execute(
            name="update_target_score",
            arguments={"target_score": 750},
            db=db,
            student_id=user.id,
        )
        assert first["updated"] is True
        assert first["previous_target_score"] is None
        assert first["target_score"] == 750

        # Updates existing profile
        second = TUTOR_TOOL_REGISTRY.execute(
            name="update_target_score",
            arguments={"target_score": 850},
            db=db,
            student_id=user.id,
        )
        assert second["updated"] is True
        assert second["previous_target_score"] == 750
        assert second["target_score"] == 850

        profile = db.get(StudentProfile, user.id)
        assert profile is not None
        assert profile.target_score == 850

        # Rejects out-of-range score and unexpected student_id
        with pytest.raises(ToolInputError):
            TUTOR_TOOL_REGISTRY.execute(
                name="update_target_score",
                arguments={"target_score": 1000},
                db=db,
                student_id=user.id,
            )

        with pytest.raises(ToolInputError):
            TUTOR_TOOL_REGISTRY.execute(
                name="update_target_score",
                arguments={"target_score": 800, "student_id": 999},
                db=db,
                student_id=user.id,
            )
    finally:
        db.close()


def test_adapt_active_study_plan_tool_prioritizes_weak_skills_and_handles_missing_plan() -> None:
    db = _make_db_session()
    try:
        user = _create_user(db, "planner@example.com")

        # 1. No active plan yet
        no_plan = TUTOR_TOOL_REGISTRY.execute(
            name="adapt_active_study_plan",
            arguments={},
            db=db,
            student_id=user.id,
        )
        assert no_plan["adapted"] is False
        assert no_plan["reason"] == "no_active_plan"

        # 2. Seed two skills, weak attempts on skill_weak, and an active study plan
        skill_strong = Skill(code="GRAMMAR_TENSES", name="Tenses", category="grammar")
        skill_weak = Skill(code="GRAMMAR_PREPOSITIONS", name="Prepositions", category="grammar")
        db.add_all([skill_strong, skill_weak])
        db.flush()

        q1 = Question(
            part=5,
            content="She arrived _____ the airport early.",
            correct_option_key="A",
            review_status="approved",
            source_type="original",
            usage_permission_status="granted",
            visibility="public",
            content_hash="1" * 64,
        )
        q2 = Question(
            part=5,
            content="The meeting begins _____ Monday morning.",
            correct_option_key="B",
            review_status="approved",
            source_type="original",
            usage_permission_status="granted",
            visibility="public",
            content_hash="2" * 64,
        )
        db.add_all([q1, q2])
        db.flush()

        for q in (q1, q2):
            for k in ("A", "B", "C", "D"):
                db.add(QuestionOption(question_id=q.id, option_key=k, content=f"Opt {k}"))
            db.add(QuestionSkill(question_id=q.id, skill_id=skill_weak.id))

        now = datetime.now(timezone.utc)
        qs = QuizSession(user_id=user.id, status="submitted", started_at=now, finished_at=now)
        db.add(qs)
        db.flush()

        for pos, q in enumerate((q1, q2), start=1):
            qi = QuizItem(
                quiz_session_id=qs.id,
                question_id=q.id,
                position=pos,
                question_snapshot={"part": 5, "content": q.content, "options": []},
                answer_key_snapshot=q.correct_option_key,
            )
            db.add(qi)
            db.flush()
            db.add(
                Attempt(
                    user_id=user.id,
                    quiz_item_id=qi.id,
                    attempt_number=1,
                    selected_option_key="D",
                    is_correct=False,
                    is_retry=False,
                    submitted_at=now,
                )
            )

        today = date.today()
        plan = StudyPlan(
            user_id=user.id,
            title="TOEIC 800 Sprint",
            target_score=800,
            start_date=today,
            end_date=today + timedelta(days=14),
            daily_minutes=60,
            status="active",
        )
        db.add(plan)
        db.flush()

        future_task = StudyPlanTask(
            study_plan_id=plan.id,
            skill_id=skill_strong.id,
            task_type="practice",
            scheduled_date=today + timedelta(days=2),
            estimated_minutes=30,
            target_question_count=10,
            status="pending",
        )
        db.add(future_task)
        db.commit()

        # 3. Execute action tool
        adapted = TUTOR_TOOL_REGISTRY.execute(
            name="adapt_active_study_plan",
            arguments={},
            db=db,
            student_id=user.id,
        )
        assert adapted["adapted"] is True
        assert adapted["plan_id"] == plan.id
        assert adapted["updated_task_count"] == 1
        assert adapted["prioritized_skills"][0]["code"] == "GRAMMAR_PREPOSITIONS"

        db.refresh(future_task)
        assert future_task.skill_id == skill_weak.id
    finally:
        db.close()
