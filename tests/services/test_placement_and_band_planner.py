"""Tests for Full 100-question Reading Placement Test, 0-495 scale, dynamic daily minutes,
and band-differentiated study plan generation."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import (
    Question,
    QuestionOption,
    QuestionSkill,
    ReadingPassage,
    Skill,
    StudyPlanTask,
    User,
)
from backend.app.main import app
from backend.app.security.rate_limit import reset_rate_limiters
from backend.app.services.placement_service import (
    record_placement_assessment_from_submission,
)
from backend.app.services.study_plan_service import (
    create_study_plan,
    recommend_study_plan_parameters,
    resolve_part_for_skill_code,
)
from backend.app.services.toeic_scoring import estimate_toeic_reading_score


def _setup_env():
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
    TestingSessionLocal = sessionmaker(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    reset_rate_limiters()
    return TestClient(app), TestingSessionLocal


def _seed_full_skills(db) -> dict[str, Skill]:
    skill_specs = [
        ("GRAMMAR_WORD_FORM", "Word Forms", "grammar"),
        ("GRAMMAR_PRONOUNS", "Pronouns", "grammar"),
        ("GRAMMAR_TENSES", "Verb Tenses", "grammar"),
        ("GRAMMAR_PREPOSITIONS", "Prepositions", "grammar"),
        ("GRAMMAR_CLAUSES_CONJUNCTIONS", "Conjunctions", "grammar"),
        ("GRAMMAR_INVERSION", "Inversion", "grammar"),
        ("GRAMMAR_SUBJUNCTIVE", "Subjunctive Mood", "grammar"),
        ("GRAMMAR_PARTICIPLE_CLAUSES", "Participle Clauses", "grammar"),
        ("GRAMMAR_PARALLELISM", "Parallel Structure", "grammar"),
        ("VOCAB_BUSINESS", "Business Vocabulary", "vocabulary"),
        ("READING_TEXT_COMPLETION", "Part 6 Text Completion", "reading"),
        ("READING_SENTENCE_INSERTION", "Sentence Insertion", "reading"),
        ("READING_DETAIL", "Part 7 Detail", "reading"),
        ("READING_MAIN_IDEA", "Part 7 Main Idea", "reading"),
        ("READING_INFERENCE", "Part 7 Inference", "reading"),
        ("READING_CROSS_TEXT", "Part 7 Cross-Text", "reading"),
        ("READING_VOCAB_IN_CONTEXT", "Vocab in Context", "reading"),
    ]
    out: dict[str, Skill] = {}
    for code, name, category in skill_specs:
        skill = Skill(code=code, name=name, category=category)
        db.add(skill)
        out[code] = skill
    db.commit()
    return out


def _register_and_login(client: TestClient, email: str) -> str:
    reg = client.post(
        "/auth/register",
        json={"email": email, "password": "BandPlannerPass@2026"},
    )
    assert reg.status_code == 201
    login = client.post(
        "/auth/login",
        json={"email": email, "password": "BandPlannerPass@2026"},
    )
    assert login.status_code == 200
    return login.json()["access_token"]


def test_dynamic_daily_minutes_depends_on_duration_and_band_gap() -> None:
    start = date(2026, 12, 20)
    end_30 = start + timedelta(days=29)  # 30 days
    end_60 = start + timedelta(days=59)  # 60 days

    rec_325_30d = recommend_study_plan_parameters(
        current_score=200,
        target_score=325,
        start_date=start,
        end_date=end_30,
    )
    rec_495_30d = recommend_study_plan_parameters(
        current_score=200,
        target_score=495,
        start_date=start,
        end_date=end_30,
    )
    rec_495_60d = recommend_study_plan_parameters(
        current_score=200,
        target_score=495,
        start_date=start,
        end_date=end_60,
    )

    # Higher target requires substantially more study hours and daily minutes
    assert rec_495_30d["estimated_total_hours"] > rec_325_30d["estimated_total_hours"] * 2
    assert rec_495_30d["recommended_daily_minutes"] > rec_325_30d["recommended_daily_minutes"]
    assert rec_495_30d["recommended_daily_minutes"] >= 180
    assert rec_495_30d["feasibility"] == "very_ambitious"

    # Longer duration (60 days vs 30 days) reduces recommended daily minutes
    assert rec_495_30d["recommended_daily_minutes"] > rec_495_60d["recommended_daily_minutes"]

    # Band pedagogy parameters differ clearly
    assert rec_325_30d["completion_threshold_percent"] == 80
    assert rec_495_30d["completion_threshold_percent"] == 90
    assert rec_495_30d["focus_parts"]["part7"] > rec_325_30d["focus_parts"]["part7"]
    assert rec_495_30d["quiz_frequency_days"] < rec_325_30d["quiz_frequency_days"]


def test_plans_for_different_target_bands_have_distinct_curriculum_and_thresholds() -> None:
    client, SessionLocal = _setup_env()
    try:
        _register_and_login(client, "band_low@example.com")
        _register_and_login(client, "band_high@example.com")

        with SessionLocal() as db:
            _seed_full_skills(db)
            u_low = db.scalar(select(User).where(User.email == "band_low@example.com"))
            u_high = db.scalar(select(User).where(User.email == "band_high@example.com"))
            assert u_low is not None and u_high is not None

            start = date(2026, 12, 20)
            end = start + timedelta(days=29)

            plan_low = create_study_plan(
                db,
                student_id=u_low.id,
                title="Target 260 Reading",
                target_score=260,
                current_score=150,
                start_date=start,
                end_date=end,
                daily_minutes=60,
            )
            plan_high = create_study_plan(
                db,
                student_id=u_high.id,
                title="Target 495 Reading",
                target_score=495,
                current_score=380,
                start_date=start,
                end_date=end,
                daily_minutes=120,
            )

            low_tasks = db.scalars(
                select(StudyPlanTask).where(StudyPlanTask.study_plan_id == plan_low.id)
            ).all()
            high_tasks = db.scalars(
                select(StudyPlanTask).where(StudyPlanTask.study_plan_id == plan_high.id)
            ).all()

            # Distinct completion thresholds: 70% vs 90%
            assert {t.completion_threshold_percent for t in low_tasks} == {70}
            assert {t.completion_threshold_percent for t in high_tasks} == {90}

            # High-band plan has more tasks (3 blocks/day at 120m + quiz every 4 days)
            assert len(high_tasks) > len(low_tasks)
            low_quizzes = [t for t in low_tasks if t.task_type == "quiz"]
            high_quizzes = [t for t in high_tasks if t.task_type == "quiz"]
            assert len(high_quizzes) > len(low_quizzes)

            # Distinct skill focus: 260 focuses on foundation grammar, 495 focuses on mastery/Part 7
            skill_map = {s.id: s.code for s in db.scalars(select(Skill)).all()}
            low_codes = {skill_map[t.skill_id] for t in low_tasks if t.skill_id is not None}
            high_codes = {skill_map[t.skill_id] for t in high_tasks if t.skill_id is not None}
            assert "GRAMMAR_WORD_FORM" in low_codes
            assert "READING_CROSS_TEXT" in high_codes
            assert "GRAMMAR_INVERSION" in high_codes
            assert "GRAMMAR_WORD_FORM" not in high_codes

            # Question counts are always capped at <= 50 so Quiz API never fails
            assert all(1 <= t.target_question_count <= 50 for t in high_tasks)
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_placement_assessment_api_scale_495_and_part67_task_launch() -> None:
    client, SessionLocal = _setup_env()
    try:
        token = _register_and_login(client, "placement_student@example.com")
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Target score > 495 is rejected with 422
        bad_resp = client.post(
            "/study-plans",
            headers=headers,
            json={
                "title": "Invalid 650 Reading",
                "target_score": 650,
                "start_date": "2026-12-20",
                "end_date": "2027-01-19",
                "daily_minutes": 60,
            },
        )
        assert bad_resp.status_code == 422

        # 2. Record a 100-question placement test result and verify /placement-summary & /recommend
        with SessionLocal() as db:
            skills = _seed_full_skills(db)
            user = db.scalar(select(User).where(User.email == "placement_student@example.com"))
            assert user is not None

            fake_items = (
                [
                    {"part": 5, "is_correct": i < 20, "skill_codes": ["GRAMMAR_TENSES"]}
                    for i in range(30)
                ]
                + [
                    {"part": 6, "is_correct": i < 8, "skill_codes": ["READING_TEXT_COMPLETION"]}
                    for i in range(16)
                ]
                + [
                    {"part": 7, "is_correct": i < 32, "skill_codes": ["READING_INFERENCE"]}
                    for i in range(54)
                ]
            )
            score_info = estimate_toeic_reading_score(60, 100)
            saved = record_placement_assessment_from_submission(
                db,
                user_id=user.id,
                quiz_session_id=999,
                result_items=fake_items,
                score_info=score_info,
            )
            db.commit()
            assert saved is not None
            assert saved["estimated_reading_score"] == 275

            # Seed one Part 6 passage + 2 questions so launching a Part 6 task works
            passage = ReadingPassage(
                part=6,
                title="Memo",
                passage_type="text_completion",
                content="Dear staff, please [1] _______ this notice and [2] _______ on time.",
                source_type="original",
                usage_permission_status="granted",
                visibility="public",
                content_hash="p" * 64,
            )
            db.add(passage)
            db.flush()
            for idx in (1, 2):
                q = Question(
                    part=6,
                    passage_id=passage.id,
                    question_order=idx,
                    content=f"Choose blank [{idx}].",
                    correct_option_key="A",
                    review_status="approved",
                    source_type="original",
                    usage_permission_status="granted",
                    visibility="public",
                    content_hash=f"{idx}" * 64,
                    options=[
                        QuestionOption(option_key=k, content=f"Opt {idx}{k}")
                        for k in ("A", "B", "C", "D")
                    ],
                )
                db.add(q)
                db.flush()
                db.add(
                    QuestionSkill(
                        question_id=q.id,
                        skill_id=skills["READING_TEXT_COMPLETION"].id,
                    )
                )
            db.commit()

        summary_resp = client.get("/study-plans/placement-summary", headers=headers)
        assert summary_resp.status_code == 200
        summary = summary_resp.json()
        assert summary["has_placement_test"] is True
        assert summary["baseline_reading_score"] == 275
        assert summary["latest_assessment"]["part_breakdown"]["6"]["accuracy_percent"] == 50.0

        # /recommend uses the placement baseline automatically when current_score is omitted
        rec_resp = client.post(
            "/study-plans/recommend",
            headers=headers,
            json={
                "target_score": 495,
                "start_date": "2026-12-20",
                "end_date": "2027-01-18",
            },
        )
        assert rec_resp.status_code == 200
        rec = rec_resp.json()
        assert rec["current_score"] == 275
        assert rec["target_score"] == 495
        assert rec["recommended_daily_minutes"] >= 180

        # Part resolver maps Part 6/7 reading skills accurately
        assert resolve_part_for_skill_code("READING_TEXT_COMPLETION") == 6
        assert resolve_part_for_skill_code("READING_SENTENCE_INSERTION") == 6
        assert resolve_part_for_skill_code("READING_INFERENCE") == 7
        assert resolve_part_for_skill_code("READING_CROSS_TEXT") == 7
        assert resolve_part_for_skill_code("GRAMMAR_TENSES") == 5
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()
