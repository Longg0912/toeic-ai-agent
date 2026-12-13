"""Security & Hardening regression tests (Group B fixes):
1. Hashed password reset OTP + lockout after 5 wrong attempts.
2. Sliding-window rate limit for Login/Reset & daily Gemini quota (HTTP 429).
3. AI-generated questions default to pending_review/private + duplicate-option rejection.
4. Bounded streaming upload (413), DOCX zip bomb rejection (422), and per-user document quota.
5. chat_with_tutor validates input BEFORE checking GEMINI_API_KEY (environment-independent).
6. Bayesian StudentModel ranks 40/100 above 1/2 + heuristic score interval bounds.
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.app.api.routes.documents as documents_route
import backend.app.services.personal_rag_service as personal_rag_service
from backend.app.api.deps import get_db
from backend.app.db.base import Base
from backend.app.db.models import (
    Attempt,
    Question,
    QuestionOption,
    QuestionSkill,
    QuizItem,
    QuizSession,
    Skill,
    User,
)
from backend.app.main import app
from backend.app.security.rate_limit import reset_rate_limiters
from backend.app.services.gemini_tutor import chat_with_tutor
from backend.app.services.password_reset import (
    MAX_RESET_VERIFY_ATTEMPTS,
    clear_reset_codes,
)
from backend.app.services.question_generator_service import (
    _validate_generated_item,
    generate_missing_part5_questions,
)
from backend.app.services.student_model import get_student_weak_skills
from backend.app.services.toeic_scoring import estimate_toeic_reading_score


def _setup_test_env():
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


def _register_and_login(client: TestClient, email: str, password: str = "HardeningPass@2026") -> str:
    reg = client.post("/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 201
    login = client.post("/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    return login.json()["access_token"]


def test_reset_otp_is_hashed_and_invalidated_after_five_wrong_attempts() -> None:
    client, SessionLocal = _setup_test_env()
    sent_codes: list[str] = []

    def fake_send(*, to_email: str, reset_code: str) -> None:
        sent_codes.append(reset_code)

    try:
        email = "otp_hardened@example.com"
        _register_and_login(client, email)

        with patch("backend.app.api.routes.auth.send_password_reset_email", side_effect=fake_send):
            resp = client.post("/auth/forgot-password", json={"email": email})
        assert resp.status_code == 200
        assert len(sent_codes) == 1
        real_code = sent_codes[0]

        # 1. Plaintext OTP must NEVER appear in the SQLite table
        with SessionLocal() as db:
            stored = db.execute(
                text("SELECT code_hash, failed_attempts FROM password_reset_codes WHERE email = :e"),
                {"e": email},
            ).fetchone()
            assert stored is not None
            assert stored[0] != real_code
            assert len(stored[0]) == 64  # SHA-256 hex digest
            assert stored[1] == 0

        # 2. Five wrong attempts lock out and delete the OTP
        wrong_code = "000000" if real_code != "000000" else "999999"
        for attempt_idx in range(MAX_RESET_VERIFY_ATTEMPTS):
            bad = client.post(
                "/auth/reset-password",
                json={
                    "email": email,
                    "reset_code": wrong_code,
                    "new_password": "NewStrongPass@2026",
                },
            )
            assert bad.status_code == 400
            if attempt_idx == MAX_RESET_VERIFY_ATTEMPTS - 1:
                assert "hủy" in bad.json()["detail"].lower()

        # 3. Even the real code now fails because the OTP was purged
        after_lockout = client.post(
            "/auth/reset-password",
            json={
                "email": email,
                "reset_code": real_code,
                "new_password": "NewStrongPass@2026",
            },
        )
        assert after_lockout.status_code == 400
    finally:
        with SessionLocal() as db:
            clear_reset_codes(db)
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_rate_limit_login_and_daily_ai_quota_return_429(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = _setup_test_env()
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_LOGIN_MAX", "2")
    monkeypatch.setenv("RATE_LIMIT_LOGIN_WINDOW_SECONDS", "60")
    monkeypatch.setenv("GEMINI_DAILY_QUOTA_PER_USER", "2")
    monkeypatch.setenv("RATE_LIMIT_AI_PER_MINUTE", "10")
    reset_rate_limiters()

    try:
        email = "ratelimit@example.com"
        reg = client.post("/auth/register", json={"email": email, "password": "RateLimitPass@2026"})
        assert reg.status_code == 201

        # 1. Login allowed twice, 3rd returns 429
        r1 = client.post("/auth/login", json={"email": email, "password": "RateLimitPass@2026"})
        assert r1.status_code == 200
        token = r1.json()["access_token"]
        r2 = client.post("/auth/login", json={"email": email, "password": "WrongPassword@2026"})
        assert r2.status_code == 401
        r3 = client.post("/auth/login", json={"email": email, "password": "RateLimitPass@2026"})
        assert r3.status_code == 429
        assert "Retry-After" in r3.headers

        # 2. Daily Gemini quota: 2 calls succeed, 3rd returns 429 before calling Gemini
        headers = {"Authorization": f"Bearer {token}"}
        with patch("backend.app.api.routes.tutor_chat.chat_with_tutor", return_value="OK"):
            c1 = client.post("/tutor/chat", headers=headers, json={"message": "Hello 1"})
            assert c1.status_code == 200
            c2 = client.post("/tutor/chat", headers=headers, json={"message": "Hello 2"})
            assert c2.status_code == 200
            c3 = client.post("/tutor/chat", headers=headers, json={"message": "Hello 3"})
            assert c3.status_code == 429
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()


def test_ai_question_validation_and_pending_review_governance() -> None:
    # Rejects duplicate options and missing blank
    assert _validate_generated_item(
        {
            "content": "No blank sentence here.",
            "options": {"A": "a", "B": "b", "C": "c", "D": "d"},
            "correct_option_key": "A",
        }
    ) is None
    assert _validate_generated_item(
        {
            "content": "Choose _______ option.",
            "options": {"A": "same", "B": "Same", "C": "other", "D": "fourth"},
            "correct_option_key": "A",
        }
    ) is None

    _, SessionLocal = _setup_test_env()
    try:
        with SessionLocal() as db:
            skill = Skill(code="TEST_SKILL", name="Test Skill", category="grammar")
            db.add(skill)
            db.commit()

            mock_item = [
                {
                    "content": "The contract was signed _______ the director.",
                    "options": {"A": "by", "B": "at", "C": "on", "D": "for"},
                    "correct_option_key": "A",
                    "difficulty": 2,
                    "explanation": "Passive voice uses 'by'.",
                }
            ]
            with patch(
                "backend.app.services.question_generator_service._call_gemini_for_part5",
                return_value=mock_item,
            ):
                created = generate_missing_part5_questions(
                    db,
                    needed_count=1,
                    skill_code="TEST_SKILL",
                )
            assert len(created) == 1
            assert created[0].review_status == "pending_review"
            assert created[0].visibility == "public"
            assert created[0].owner_user_id is None

            # When an owner_user_id is provided, it is stored as private + pending_review
            owner = User(
                email="ai_owner@example.com",
                password_hash="hashed",
                role="student",
                is_active=True,
            )
            db.add(owner)
            db.flush()

            mock_item_private = [
                {
                    "content": "Please forward the invoice _______ the accounting department.",
                    "options": {"A": "to", "B": "at", "C": "with", "D": "between"},
                    "correct_option_key": "A",
                    "difficulty": 2,
                    "explanation": "Use 'forward ... to'.",
                }
            ]
            with patch(
                "backend.app.services.question_generator_service._call_gemini_for_part5",
                return_value=mock_item_private,
            ):
                created_priv = generate_missing_part5_questions(
                    db,
                    needed_count=1,
                    skill_code="TEST_SKILL",
                    owner_user_id=owner.id,
                )
            assert len(created_priv) == 1
            assert created_priv[0].review_status == "pending_review"
            assert created_priv[0].visibility == "private"
            assert created_priv[0].owner_user_id == owner.id
    finally:
        app.dependency_overrides.clear()


def test_document_upload_streaming_size_limit_zip_bomb_and_user_quota(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(personal_rag_service, "DATA_DIR", tmp_path)
    orig_upload = personal_rag_service.upload_and_index_personal_document

    def patched_upload(*args, **kwargs):
        kwargs.setdefault("data_dir", tmp_path)
        return orig_upload(*args, **kwargs)

    monkeypatch.setattr(documents_route, "upload_and_index_personal_document", patched_upload)
    monkeypatch.setenv("MAX_PERSONAL_DOCUMENTS_PER_USER", "1")

    client, _ = _setup_test_env()
    try:
        token = _register_and_login(client, "upload_sec@example.com")
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Streaming cap rejects >10 MB with 413 Payload Too Large
        oversized = b"A" * (personal_rag_service.MAX_UPLOAD_BYTES + 1024)
        resp_big = client.post(
            "/documents/personal/upload",
            headers=headers,
            files={"file": ("huge.txt", oversized, "text/plain")},
        )
        assert resp_big.status_code == 413

        # 2. DOCX zip bomb (highly compressed repeated zeros) rejected with 422
        bomb_buf = io.BytesIO()
        with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", b"0" * (2 * 1024 * 1024))
        resp_bomb = client.post(
            "/documents/personal/upload",
            headers=headers,
            files={"file": ("bomb.docx", bomb_buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        assert resp_bomb.status_code == 422

        # 3. Per-user document quota (max 1): first succeeds, second rejected with 422
        ok1 = client.post(
            "/documents/personal/upload",
            headers=headers,
            files={"file": ("note1.txt", b"TOEIC rule one: use gerund after avoid.", "text/plain")},
        )
        assert ok1.status_code == 201

        over_quota = client.post(
            "/documents/personal/upload",
            headers=headers,
            files={"file": ("note2.txt", b"TOEIC rule two: use bare infinitive after let.", "text/plain")},
        )
        assert over_quota.status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_chat_input_validation_independent_of_gemini_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    with pytest.raises(ValueError):
        chat_with_tutor([])
    with pytest.raises(ValueError):
        chat_with_tutor([{"role": "system", "content": "invalid"}])
    with pytest.raises(ValueError):
        chat_with_tutor([{"role": "user", "content": "   "}])


def test_bayesian_student_model_and_heuristic_score_intervals() -> None:
    _, SessionLocal = _setup_test_env()
    try:
        with SessionLocal() as db:
            user = User(email="bayes@example.com", password_hash="x", role="student", is_active=True)
            s_noisy = Skill(code="NOISY_SMALL", name="Small Sample", category="grammar")
            s_chronic = Skill(code="CHRONIC_LARGE", name="Chronic Weak", category="grammar")
            db.add_all([user, s_noisy, s_chronic])
            db.flush()

            qs = QuizSession(user_id=user.id, status="submitted", started_at=datetime.now(timezone.utc))
            db.add(qs)
            db.flush()

            def _record(skill: Skill, idx: int, is_correct: bool) -> None:
                q = Question(
                    part=5,
                    content=f"Q {skill.code} #{idx} _____.",
                    correct_option_key="A",
                    review_status="approved",
                    source_type="original",
                    usage_permission_status="granted",
                    visibility="public",
                    content_hash=f"{skill.id:08x}{idx:056x}",
                )
                db.add(q)
                db.flush()
                db.add(QuestionSkill(question_id=q.id, skill_id=skill.id))
                qi = QuizItem(
                    quiz_session_id=qs.id,
                    question_id=q.id,
                    position=idx,
                    question_snapshot={"content": q.content, "options": []},
                    answer_key_snapshot="A",
                )
                db.add(qi)
                db.flush()
                db.add(
                    Attempt(
                        user_id=user.id,
                        quiz_item_id=qi.id,
                        attempt_number=1,
                        selected_option_key="A" if is_correct else "B",
                        is_correct=is_correct,
                        submitted_at=datetime.now(timezone.utc),
                    )
                )

            # Small noisy sample: 1 wrong / 2 attempts (raw 50%, smoothed 0.3333)
            _record(s_noisy, 1, False)
            _record(s_noisy, 2, True)

            # Large chronic weakness: 40 wrong / 100 attempts (raw 40%, smoothed 0.3942)
            for i in range(1, 101):
                _record(s_chronic, 100 + i, is_correct=(i > 40))

            db.commit()

            ranked = get_student_weak_skills(db, user.id)
            assert len(ranked) == 2
            assert ranked[0].skill_code == "CHRONIC_LARGE"
            assert ranked[1].skill_code == "NOISY_SMALL"
            assert ranked[0].smoothed_error_rate > ranked[1].smoothed_error_rate

        # Heuristic score interval widens for smaller quizzes and narrows for 100Q
        mini = estimate_toeic_reading_score(20, 25)
        full = estimate_toeic_reading_score(80, 100)
        assert mini["margin_of_error"] > full["margin_of_error"]
        assert full["score_min"] <= full["estimated_reading_score"] <= full["score_max"]
        assert mini["score_min"] <= mini["estimated_reading_score"] <= mini["score_max"]
    finally:
        app.dependency_overrides.clear()
